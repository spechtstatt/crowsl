#!/usr/bin/env python3
"""Run authorized Git operations against the configured workspace.

Network operations use a fresh, clean bare Git directory whose object store
alternates to the selected checkout. Repository config and hooks are never used
for credentialed Git commands. Fetched packs and one approved ref are promoted
back to the workspace without serializing a Git bundle through the socket.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tempfile
from typing import BinaryIO, Callable
from urllib.parse import urlsplit


class AccessOperationError(RuntimeError):
    """A broker-owned Git operation could not be completed."""


CredentialProvider = Callable[[str | os.PathLike, str, str], tuple[str, str]]
_OID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z", re.ASCII)
_HELPER = r'''#!/usr/bin/python3
import json
import sys
from pathlib import Path
try:
    value = json.loads(Path(__file__).with_name("credential.json").read_text(encoding="utf-8"))
    operation = sys.argv[1] if len(sys.argv) == 2 else ""
    fields = {}
    for line in sys.stdin:
        line = line.rstrip("\n")
        if not line:
            break
        key, separator, item = line.partition("=")
        if separator:
            fields[key] = item
    host = fields.get("host", "").lower()
    if (operation == "get" and fields.get("protocol") == "https"
            and host == value["host"] and fields.get("path", "").rstrip("/") == value["path"].rstrip("/")):
        print("username=" + value["username"])
        print("password=" + value["token"])
        print()
except Exception:
    pass
'''


def _git_directory(workspace: Path, trusted_root: Path) -> Path:
    """Resolve a normal repo or worktree gitdir without following a workspace escape."""
    marker = workspace / ".git"
    if marker.is_symlink():
        raise AccessOperationError("Configured workspace Git directory is unsafe")
    if marker.is_dir():
        gitdir = marker.resolve(strict=True)
    elif marker.is_file():
        try:
            line = marker.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeError) as exc:
            raise AccessOperationError("Configured workspace Git directory is unavailable") from exc
        if not line.startswith("gitdir: ") or "\n" in line:
            raise AccessOperationError("Configured workspace Git directory is invalid")
        raw = Path(line[7:])
        gitdir = (raw if raw.is_absolute() else marker.parent / raw).resolve(strict=True)
    else:
        raise AccessOperationError("Configured workspace is not a Git checkout")
    try:
        gitdir.relative_to(trusted_root)
    except ValueError as exc:
        raise AccessOperationError("Configured workspace Git directory escapes its root") from exc
    if not gitdir.is_dir() or gitdir.is_symlink():
        raise AccessOperationError("Configured workspace Git directory is unsafe")
    return gitdir


def _read_ref(gitdir: Path, ref: str) -> str | None:
    """Read one direct ref, including packed refs, without loading repo config."""
    path = gitdir.joinpath(*ref.split("/"))
    current = gitdir
    for part in ref.split("/"):
        current = current / part
        if current.is_symlink():
            raise AccessOperationError("Workspace Git ref is unsafe")
    try:
        value = path.read_text(encoding="ascii").strip()
    except FileNotFoundError:
        value = ""
    except (OSError, UnicodeError) as exc:
        raise AccessOperationError("Workspace Git ref is unavailable") from exc
    if value:
        if not _OID.fullmatch(value):
            raise AccessOperationError("Workspace Git ref is not a direct object ID")
        return value
    packed = gitdir / "packed-refs"
    if packed.is_symlink():
        raise AccessOperationError("Workspace packed refs are unsafe")
    try:
        for line in packed.read_text(encoding="ascii").splitlines():
            if line and not line.startswith(("#", "^")):
                oid, separator, name = line.partition(" ")
                if separator and name == ref:
                    if not _OID.fullmatch(oid):
                        raise AccessOperationError("Packed Git ref is invalid")
                    return oid
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError) as exc:
        raise AccessOperationError("Packed Git refs are unavailable") from exc
    return None


def _write_ref(gitdir: Path, ref: str, oid: str, expected: str | None) -> None:
    """Atomically create/update a CroWSL incoming ref with compare-and-swap."""
    path = gitdir.joinpath(*ref.split("/"))
    current = _read_ref(gitdir, ref)
    if current != expected:
        raise AccessOperationError("Workspace ref changed during fetch")
    current_path = gitdir
    for part in ref.split("/")[:-1]:
        current_path = current_path / part
        if current_path.is_symlink():
            raise AccessOperationError("Workspace Git ref directory is unsafe")
        try:
            current_path.mkdir(mode=0o700)
        except FileExistsError:
            if not current_path.is_dir():
                raise AccessOperationError("Workspace Git ref directory is unsafe")
    lock = path.with_name(path.name + ".lock")
    try:
        descriptor = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    except FileExistsError as exc:
        raise AccessOperationError("Workspace ref is locked by another Git operation") from exc
    try:
        with os.fdopen(descriptor, "w", encoding="ascii") as stream:
            stream.write(oid + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        if _read_ref(gitdir, ref) != expected:
            raise AccessOperationError("Workspace ref changed during fetch")
        os.replace(lock, path)
    finally:
        try:
            lock.unlink()
        except FileNotFoundError:
            pass


class GitOperationHandler:
    """Callable broker handler for exact Git fetch/push requests."""

    def __init__(self, credential_provider: CredentialProvider, *,
                 credential_root: str | os.PathLike,
                 workspace_for_instance: Callable[[str], str | os.PathLike],
                 workspace_root: str | os.PathLike,
                 git: str = "/usr/bin/git", timeout: float = 120):
        if not callable(credential_provider) or not callable(workspace_for_instance):
            raise TypeError("credential and workspace providers must be callable")
        self.credential_provider = credential_provider
        self.credential_root = Path(credential_root)
        self.workspace_for_instance = workspace_for_instance
        self.workspace_root = Path(workspace_root).resolve()
        self.git = git
        self.timeout = timeout

    def _run(self, gitdir: Path, args: list[str], helper: Path) -> str:
        command = [self.git, f"--git-dir={gitdir}",
                   "-c", "core.hooksPath=/dev/null",
                   "-c", "credential.helper=",
                   "-c", f"credential.helper=!{shlex.quote(str(helper))}",
                   "-c", "credential.useHttpPath=true",
                   "-c", "http.followRedirects=false",
                   "-c", "protocol.allow=never",
                   "-c", "protocol.https.allow=always", *args]
        environment = {"PATH": "/usr/bin:/bin", "HOME": "/tmp", "LANG": "C",
                       "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
                       "GIT_TERMINAL_PROMPT": "0", "GIT_PAGER": "cat"}
        try:
            result = subprocess.run(command, env=environment, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    timeout=self.timeout, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise AccessOperationError("Git operation failed") from exc
        if result.returncode:
            raise AccessOperationError("Git operation failed")
        try:
            return result.stdout.decode("ascii").strip()
        except UnicodeDecodeError as exc:
            raise AccessOperationError("Git returned an invalid result") from exc

    @staticmethod
    def _promote_packs(source: Path, destination: Path) -> None:
        source_pack = source / "objects" / "pack"
        destination_pack = destination / "objects" / "pack"
        destination_pack.mkdir(mode=0o700, parents=True, exist_ok=True)
        for pack in source_pack.glob("pack-*.pack"):
            index = pack.with_suffix(".idx")
            if pack.is_symlink() or index.is_symlink() or not pack.is_file() or not index.is_file():
                raise AccessOperationError("Fetched Git pack is invalid")
            staged = []
            try:
                for item in (pack, index):
                    target = destination_pack / item.name
                    temporary = destination_pack / (item.name + ".crowsl-tmp")
                    if target.exists():
                        if target.read_bytes() != item.read_bytes():
                            raise AccessOperationError("Fetched Git pack name collision")
                        continue
                    with item.open("rb") as reader, temporary.open("xb") as writer:
                        shutil.copyfileobj(reader, writer, 1024 * 1024)
                        writer.flush()
                        os.fsync(writer.fileno())
                    staged.append((temporary, target))
                for temporary, target in staged:
                    os.replace(temporary, target)
            finally:
                for temporary, _ in staged:
                    try:
                        temporary.unlink()
                    except FileNotFoundError:
                        pass

    def __call__(self, request: dict, target_url: str,
                 payload: BinaryIO) -> tuple[dict, bytes]:
        del payload
        operation, ref, target = request.get("operation"), request.get("ref"), request.get("target")
        if operation not in ("git.fetch", "git.push") or not all(
                isinstance(item, str) and item for item in (target, ref, target_url)):
            raise AccessOperationError("Invalid authorized operation")
        try:
            username, token = self.credential_provider(self.credential_root, target, target_url)
            if not isinstance(username, str) or not username or not isinstance(token, str) or not token:
                raise AccessOperationError("Credentials are unavailable")
            workspace = Path(self.workspace_for_instance(request["instance"]))
            if workspace.is_symlink() or not workspace.is_dir():
                raise AccessOperationError("Configured workspace is unavailable")
            workspace = workspace.resolve(strict=True)
            workspace.relative_to(self.workspace_root)
            gitdir = _git_directory(workspace, self.workspace_root)
            objects = gitdir / "objects"
            if objects.is_symlink() or not objects.is_dir():
                raise AccessOperationError("Workspace Git object store is unsafe")
            object_alternates = objects / "info" / "alternates"
            if object_alternates.is_symlink() or object_alternates.exists():
                raise AccessOperationError("Workspace Git object alternates are not supported")
            current = None
            if operation == "git.push":
                current = _read_ref(gitdir, ref)
                if current is None:
                    raise AccessOperationError("Workspace branch does not exist")
                if request.get("oid") != current:
                    raise AccessOperationError("Workspace branch changed before push")
            parsed = urlsplit(target_url)
            with tempfile.TemporaryDirectory(prefix="crowsl-access-git-") as temporary:
                root = Path(temporary)
                os.chmod(root, 0o700)
                repo = root / "repo.git"
                clean_env = {"PATH": "/usr/bin:/bin", "HOME": "/tmp", "LANG": "C",
                             "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
                created = subprocess.run([self.git, "init", "--bare", "--quiet", str(repo)],
                                          env=clean_env, stdin=subprocess.DEVNULL,
                                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                          timeout=self.timeout, check=False)
                if created.returncode:
                    raise AccessOperationError("Clean Git context could not be created")
                (repo / "objects" / "info" / "alternates").write_text(str(objects) + "\n", encoding="utf-8")
                url = urlsplit(target_url)
                credential_file = root / "credential.json"
                credential_file.write_text(json.dumps({
                    "host": url.hostname.lower(), "path": url.path.lstrip("/"),
                    "username": username, "token": token,
                }), encoding="utf-8")
                os.chmod(credential_file, 0o600)
                helper = root / "credential-helper"
                helper.write_text(_HELPER, encoding="utf-8")
                os.chmod(helper, 0o500)
                if operation == "git.push":
                    expected = request.get("expected_old_oid")
                    lease = f"--force-with-lease={ref}:{expected or ''}"
                    self._run(repo, ["cat-file", "-e", f"{current}^{{commit}}"], helper)
                    self._run(repo, ["update-ref", ref, current], helper)
                    self._run(repo, ["push", "--porcelain", lease, target_url, f"{ref}:{ref}"], helper)
                    oid = current
                else:
                    incoming = "refs/crowsl/incoming/" + target + "/" + ref.removeprefix("refs/heads/")
                    previous = _read_ref(gitdir, incoming)
                    self._run(repo, ["fetch", "--no-tags", "--no-recurse-submodules",
                                     target_url, f"+{ref}:{incoming}"], helper)
                    oid = self._run(repo, ["rev-parse", "--verify", f"{incoming}^{{commit}}"], helper)
                    if not _OID.fullmatch(oid):
                        raise AccessOperationError("Git returned an invalid object ID")
                    self._run(repo, ["repack", "-a", "-d"], helper)
                    self._promote_packs(repo, gitdir)
                    _write_ref(gitdir, incoming, oid, previous)
                return {"ref": ref, "oid": oid}, b""
        except AccessOperationError:
            raise
        except Exception as exc:
            raise AccessOperationError("Git operation failed") from exc


def make_git_operation_handler(credential_provider: CredentialProvider, **kwargs):
    """Construct the callable expected by :class:`access_broker.AccessBroker`."""
    return GitOperationHandler(credential_provider, **kwargs)
