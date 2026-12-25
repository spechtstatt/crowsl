#!/usr/bin/env python3
"""Import one explicitly approved Git bundle into a broker-owned bare repository.

This is a constrained local exchange primitive, not a complete broker. It has no
remote, credential, policy-store, or agent endpoint support. The Git worker must
run under bubblewrap; callers are responsible for providing an isolated,
broker-owned repository that is not writable by an agent. Imported objects are
untrusted; this module never checks them out or executes project hooks.
The worker has a timeout plus CPU, address-space, and per-file-size limits; the
file-size limit is not a total disk quota. These limits do not isolate against
every process running as the same WSL user.
"""

import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import tempfile
import threading
import time
import uuid


MAX_BUNDLE_BYTES = 2 * 1024 * 1024
MAX_WORKER_OUTPUT_BYTES = 64 * 1024
WORKER_CPU_SECONDS = 30
WORKER_ADDRESS_SPACE_BYTES = 1024 * 1024 * 1024
WORKER_FILE_SIZE_BYTES = 64 * 1024 * 1024
_REF = re.compile(r"^refs/heads/[A-Za-z0-9][A-Za-z0-9._/-]*$")
_OID = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")


class BundleImportError(ValueError):
    """The bundle could not be safely imported or promoted."""


def _validate_ref(ref):
    if (not isinstance(ref, str) or not _REF.fullmatch(ref) or ".." in ref
            or "//" in ref or ref.endswith((".", ".lock", "/"))
            or any(part.startswith(".") for part in ref.split("/"))):
        raise BundleImportError("Invalid approved branch reference")
    return ref


def _validate_oid(oid, *, optional=False):
    if optional and oid is None:
        return None
    if not isinstance(oid, str) or not _OID.fullmatch(oid):
        raise BundleImportError("Invalid expected object ID")
    return oid


def _path_without_symlinks(path, *, final_regular=False):
    """Return an absolute path after rejecting symlinks in every component."""
    path = Path(os.path.abspath(os.fspath(path)))
    current = Path(path.anchor)
    for index, part in enumerate(path.parts[1:]):
        current = current / part
        try:
            info = current.lstat()
        except OSError as exc:
            raise BundleImportError("Input or repository path is unavailable") from exc
        if stat.S_ISLNK(info.st_mode):
            raise BundleImportError("Symlink paths are not accepted")
        if index < len(path.parts[1:]) - 1 and not stat.S_ISDIR(info.st_mode):
            raise BundleImportError("Input or repository path is not a directory")
    if final_regular:
        if not stat.S_ISREG(info.st_mode):
            raise BundleImportError("Bundle input must be a regular file")
    elif not stat.S_ISDIR(info.st_mode):
        raise BundleImportError("Broker repository must be a directory")
    return path


def _snapshot(bundle_path, incoming_dir, max_bytes):
    path = Path(os.path.abspath(os.fspath(bundle_path)))
    if os.name == "posix" and os.open in os.supports_dir_fd:
        # Walk from the filesystem root with directory FDs so parent symlinks
        # cannot be substituted between validation and opening the bundle.
        directory_fd = os.open(path.anchor, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            for part in path.parts[1:-1]:
                next_fd = os.open(part, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
                                  | getattr(os, "O_NOFOLLOW", 0), dir_fd=directory_fd)
                os.close(directory_fd)
                directory_fd = next_fd
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
            try:
                fd = os.open(path.name, flags, dir_fd=directory_fd)
            except OSError as exc:
                raise BundleImportError("Bundle input could not be opened safely") from exc
        except OSError as exc:
            raise BundleImportError("Bundle input path could not be opened safely") from exc
        finally:
            os.close(directory_fd)
    else:
        # Platforms without dirfd/openat support only get a check followed by
        # open; callers must keep the bundle's parent directory private there.
        _path_without_symlinks(path, final_regular=True)
        try:
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
            fd = os.open(path, flags)
        except OSError as exc:
            raise BundleImportError("Bundle input could not be opened safely") from exc
    target = incoming_dir / "input.bundle"
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > max_bytes:
            raise BundleImportError("Bundle input has an unsupported type or size")
        with os.fdopen(fd, "rb", closefd=False) as stream, target.open("xb") as output:
            copied = 0
            while copied <= max_bytes:
                chunk = stream.read(min(65536, max_bytes + 1 - copied))
                if not chunk:
                    break
                if copied + len(chunk) > max_bytes:
                    raise BundleImportError("Bundle input exceeds the size limit")
                output.write(chunk)
                copied += len(chunk)
        os.chmod(target, 0o400)
    finally:
        os.close(fd)
    return target


def _worker_command(repo, incoming, bwrap, git, args, *, prlimit="/usr/bin/prlimit",
                    repo_writable=True, output_dir=None):
    """Build the only supported worker invocation; no caller-supplied shell."""
    command = [
        prlimit,
        f"--cpu={WORKER_CPU_SECONDS}",
        f"--as={WORKER_ADDRESS_SPACE_BYTES}",
        f"--fsize={WORKER_FILE_SIZE_BYTES}",
        "--",
        bwrap, "--die-with-parent", "--unshare-all",
        "--ro-bind", "/usr", "/usr",
        "--ro-bind", "/lib", "/lib",
        "--ro-bind", "/lib64", "/lib64",
        "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp",
        "--bind" if repo_writable else "--ro-bind", str(repo), "/broker-repo",
    ]
    if incoming is not None:
        command.extend(["--ro-bind", str(incoming), "/incoming"])
    if output_dir is not None:
        command.extend(["--bind", str(output_dir), "/output"])
    command.extend([
        "--chdir", "/tmp", "--clearenv",
        "--setenv", "PATH", "/usr/bin:/bin",
        "--setenv", "HOME", "/tmp",
        "--setenv", "LANG", "C",
        "--setenv", "GIT_CONFIG_NOSYSTEM", "1",
        "--setenv", "GIT_CONFIG_GLOBAL", "/dev/null",
        "--setenv", "GIT_TERMINAL_PROMPT", "0",
        "--", git, "-c", "core.hooksPath=/dev/null",
        "-c", "credential.helper=", "-c", "protocol.file.allow=always", *args,
    ])
    return command


def _drain_pipe(stream, limit, chunks, overflow):
    collected = 0
    while True:
        chunk = stream.read(4096)
        if not chunk:
            return
        remaining = limit - collected
        if remaining > 0:
            chunks.append(chunk[:remaining])
            collected += min(len(chunk), remaining)
        if len(chunk) > remaining:
            overflow.set()


def _run(repo, incoming, bwrap, git, args, *, timeout, prlimit="/usr/bin/prlimit",
         max_output_bytes=MAX_WORKER_OUTPUT_BYTES, repo_writable=True, output_dir=None):
    if not isinstance(max_output_bytes, int) or max_output_bytes < 1:
        raise BundleImportError("Invalid worker output limit")
    command = _worker_command(repo, incoming, bwrap, git, args, prlimit=prlimit,
                              repo_writable=repo_writable, output_dir=output_dir)
    stdout_chunks = []
    stderr_chunks = []
    overflow = threading.Event()
    process_group = os.name == "posix"
    try:
        process = subprocess.Popen(command, env={"PATH": os.environ.get("PATH", "")},
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   start_new_session=process_group)
    except OSError as exc:
        raise BundleImportError("Constrained Git worker failed or timed out") from exc
    stdout_reader = threading.Thread(target=_drain_pipe,
                                     args=(process.stdout, max_output_bytes, stdout_chunks, overflow),
                                     daemon=True)
    stderr_reader = threading.Thread(target=_drain_pipe,
                                     args=(process.stderr, max_output_bytes, stderr_chunks, overflow),
                                     daemon=True)
    stdout_reader.start()
    stderr_reader.start()
    deadline = time.monotonic() + timeout
    timed_out = False
    try:
        while process.poll() is None:
            if overflow.is_set():
                if process_group:
                    os.killpg(process.pid, signal.SIGKILL)
                else:
                    process.kill()
                break
            if time.monotonic() >= deadline:
                timed_out = True
                if process_group:
                    os.killpg(process.pid, signal.SIGKILL)
                else:
                    process.kill()
                break
            time.sleep(0.01)
        returncode = process.wait()
    finally:
        stdout_reader.join(timeout=2)
        stderr_reader.join(timeout=2)
        if process.stdout:
            process.stdout.close()
        if process.stderr:
            process.stderr.close()
    if timed_out:
        raise BundleImportError("Constrained Git worker timed out")
    if overflow.is_set():
        raise BundleImportError("Constrained Git worker output exceeded the limit")
    if returncode:
        raise BundleImportError("Constrained Git operation was rejected")
    return b"".join(stdout_chunks).decode("utf-8", "replace").strip()


def import_bundle(bundle_path, broker_repo, approved_ref, expected_oid, *,
                  expected_old_oid=None, max_bundle_bytes=MAX_BUNDLE_BYTES,
                  bwrap="/usr/bin/bwrap", git="/usr/bin/git", prlimit="/usr/bin/prlimit", timeout=30):
    """Import one bundle head and compare-and-swap one approved bare-repo ref.

    ``expected_old_oid=None`` means the destination ref must not exist. Supplying
    an old OID allows an exact compare-and-swap, preventing races and blind ref
    replacement. Repeating an import whose ref already equals ``expected_oid``
    is an idempotent success. The only imported ref is ``approved_ref`` and its
    bundle head must equal ``expected_oid`` exactly.
    """
    approved_ref = _validate_ref(approved_ref)
    expected_oid = _validate_oid(expected_oid)
    expected_old_oid = _validate_oid(expected_old_oid, optional=True)
    if expected_old_oid is not None and len(expected_old_oid) != len(expected_oid):
        raise BundleImportError("Expected old and new object IDs use different formats")
    if (not isinstance(max_bundle_bytes, int) or isinstance(max_bundle_bytes, bool)
            or max_bundle_bytes < 1):
        raise BundleImportError("Invalid bundle size limit")
    if not os.path.isabs(bwrap) or not os.path.isabs(git) or not os.path.isabs(prlimit):
        raise BundleImportError("Worker executable paths must be absolute")
    if not Path(bwrap).is_file() or not Path(git).is_file() or not Path(prlimit).is_file():
        raise BundleImportError("Constrained Git worker is unavailable")

    repo = _path_without_symlinks(broker_repo)
    try:
        with tempfile.TemporaryDirectory(prefix="crowsl-access-bundle-") as temp:
            incoming = Path(temp)
            snapshot = _snapshot(bundle_path, incoming, max_bundle_bytes)
            heads = _run(repo, incoming, bwrap, git,
                         ["bundle", "list-heads", "/incoming/input.bundle"],
                         timeout=timeout, repo_writable=False)
            if heads.splitlines() != [f"{expected_oid} {approved_ref}"]:
                raise BundleImportError("Bundle does not contain exactly the approved ref and object ID")
            _run(repo, incoming, bwrap, git,
                 ["--git-dir=/broker-repo", "bundle", "verify", "/incoming/input.bundle"],
                 timeout=timeout, repo_writable=False)

            current_records = _run(repo, incoming, bwrap, git,
                                   ["--git-dir=/broker-repo", "for-each-ref",
                                    "--format=%(refname) %(objectname)", approved_ref],
                                   timeout=timeout, repo_writable=False)
            current_lines = current_records.splitlines()
            parsed_current = [line.split(" ", 1) for line in current_lines]
            if any(len(fields) != 2 or fields[0] != approved_ref for fields in parsed_current):
                raise BundleImportError("Approved ref namespace is already occupied")
            if len(parsed_current) > 1:
                raise BundleImportError("Approved destination ref lookup was ambiguous")
            current = parsed_current[0][1] if parsed_current else ""
            if current == expected_oid:
                _run(repo, incoming, bwrap, git,
                     ["--git-dir=/broker-repo", "cat-file", "-e", f"{expected_oid}^{{commit}}"],
                     timeout=timeout, repo_writable=False)
                return expected_oid
            if expected_old_oid is None:
                if current:
                    raise BundleImportError("Approved destination ref already exists")
            elif current != expected_old_oid:
                raise BundleImportError("Approved destination ref changed since authorization")

            stage_ref = f"refs/crowsl/import-staging/{uuid.uuid4().hex}"
            stage_created = False
            try:
                # The ref is unique to this attempt, so cleanup is safe even if
                # fetch fails after creating it but before returning success.
                stage_created = True
                _run(repo, incoming, bwrap, git,
                     ["--git-dir=/broker-repo", "fetch", "--no-tags", "--no-recurse-submodules",
                      "/incoming/input.bundle", f"+{approved_ref}:{stage_ref}"], timeout=timeout)
                stage_record = _run(repo, incoming, bwrap, git,
                                    ["--git-dir=/broker-repo", "for-each-ref",
                                     "--format=%(refname) %(objectname)", stage_ref],
                                    timeout=timeout, repo_writable=False)
                stage_lines = stage_record.splitlines()
                if stage_lines != [f"{stage_ref} {expected_oid}"]:
                    raise BundleImportError("Imported staging ref did not match authorization")
                staged = stage_lines[0].split(" ", 1)[1]
                if staged != expected_oid:
                    raise BundleImportError("Imported object ID did not match authorization")
                try:
                    _run(repo, incoming, bwrap, git,
                         ["--git-dir=/broker-repo", "cat-file", "-e", f"{expected_oid}^{{commit}}"],
                         timeout=timeout, repo_writable=False)
                except BundleImportError as exc:
                    raise BundleImportError("Approved ref does not identify a commit") from exc

                if expected_old_oid is not None:
                    try:
                        _run(repo, incoming, bwrap, git,
                             ["--git-dir=/broker-repo", "merge-base", "--is-ancestor",
                              expected_old_oid, expected_oid], timeout=timeout, repo_writable=False)
                    except BundleImportError as exc:
                        raise BundleImportError("Non-fast-forward ref updates are not accepted") from exc

                old = expected_old_oid or ("0" * len(expected_oid))
                _run(repo, incoming, bwrap, git,
                     ["--git-dir=/broker-repo", "update-ref", approved_ref, expected_oid, old], timeout=timeout)
                return expected_oid
            finally:
                if stage_created:
                    try:
                        _run(repo, incoming, bwrap, git,
                             ["--git-dir=/broker-repo", "update-ref", "-d", stage_ref], timeout=timeout)
                    except BundleImportError:
                        pass
    except BundleImportError:
        raise


def _publish_bundle(source, output_path, max_bundle_bytes):
    """Copy a generated bundle to a new caller path with private file mode."""
    output = Path(os.path.abspath(os.fspath(output_path)))
    _path_without_symlinks(output.parent)
    try:
        output.lstat()
    except FileNotFoundError:
        pass
    except OSError as exc:
        raise BundleImportError("Bundle output path is unavailable") from exc
    else:
        raise BundleImportError("Bundle output already exists")

    source_fd = None
    output_fd = None
    try:
        source_fd = os.open(source, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        info = os.fstat(source_fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > max_bundle_bytes:
            raise BundleImportError("Generated bundle has an unsupported type or size")
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        output_fd = os.open(output, flags, 0o600)
        copied = 0
        try:
            with os.fdopen(source_fd, "rb", closefd=False) as reader, os.fdopen(output_fd, "wb", closefd=False) as writer:
                while copied <= max_bundle_bytes:
                    chunk = reader.read(min(65536, max_bundle_bytes + 1 - copied))
                    if not chunk:
                        break
                    if copied + len(chunk) > max_bundle_bytes:
                        raise BundleImportError("Generated bundle exceeds the size limit")
                    writer.write(chunk)
                    copied += len(chunk)
                writer.flush()
                os.fsync(writer.fileno())
        except Exception:
            try:
                os.unlink(output)
            except OSError:
                pass
            raise
    except BundleImportError:
        raise
    except OSError as exc:
        raise BundleImportError("Bundle output could not be created safely") from exc
    finally:
        if output_fd is not None:
            os.close(output_fd)
        if source_fd is not None:
            os.close(source_fd)
    return output


def export_bundle(broker_repo, output_path, approved_ref, expected_oid, *,
                  max_bundle_bytes=MAX_BUNDLE_BYTES, bwrap="/usr/bin/bwrap",
                  git="/usr/bin/git", prlimit="/usr/bin/prlimit", timeout=30):
    """Export exactly one approved ref from the broker repo to a new private file.

    The source repository is mounted read-only in the bubblewrap worker. Git
    writes only to a private temporary output directory; the result is checked
    for exactly the requested ref/OID before it is copied to ``output_path``.
    Existing output paths are never replaced.
    """
    approved_ref = _validate_ref(approved_ref)
    expected_oid = _validate_oid(expected_oid)
    if (not isinstance(max_bundle_bytes, int) or isinstance(max_bundle_bytes, bool)
            or max_bundle_bytes < 1):
        raise BundleImportError("Invalid bundle size limit")
    if not os.path.isabs(bwrap) or not os.path.isabs(git) or not os.path.isabs(prlimit):
        raise BundleImportError("Worker executable paths must be absolute")
    if not Path(bwrap).is_file() or not Path(git).is_file() or not Path(prlimit).is_file():
        raise BundleImportError("Constrained Git worker is unavailable")

    repo = _path_without_symlinks(broker_repo)
    output = Path(os.path.abspath(os.fspath(output_path)))
    _path_without_symlinks(output.parent)
    if output.exists() or output.is_symlink():
        raise BundleImportError("Bundle output already exists")
    try:
        with tempfile.TemporaryDirectory(prefix="crowsl-access-export-") as temp:
            output_dir = Path(temp)
            records = _run(repo, None, bwrap, git,
                           ["--git-dir=/broker-repo", "for-each-ref",
                            "--format=%(refname) %(objectname)", approved_ref],
                           timeout=timeout, repo_writable=False)
            lines = records.splitlines()
            fields = [line.split(" ", 1) for line in lines]
            if len(fields) != 1 or len(fields[0]) != 2 or fields[0] != [approved_ref, expected_oid]:
                raise BundleImportError("Broker ref does not match the approved object ID")
            _run(repo, None, bwrap, git,
                 ["--git-dir=/broker-repo", "cat-file", "-e", f"{expected_oid}^{{commit}}"],
                 timeout=timeout, repo_writable=False)
            _run(repo, None, bwrap, git,
                 ["--git-dir=/broker-repo", "bundle", "create", "/output/output.bundle", approved_ref],
                 timeout=timeout, repo_writable=False, output_dir=output_dir)
            heads = _run(repo, output_dir, bwrap, git,
                         ["bundle", "list-heads", "/incoming/output.bundle"], timeout=timeout,
                         repo_writable=False)
            if heads.splitlines() != [f"{expected_oid} {approved_ref}"]:
                raise BundleImportError("Exported bundle contains an unexpected ref or object ID")
            generated = output_dir / "output.bundle"
            if not generated.is_file() or generated.is_symlink():
                raise BundleImportError("Git did not create a regular bundle")
            return _publish_bundle(generated, output, max_bundle_bytes)
    except BundleImportError:
        raise
