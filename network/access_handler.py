"""Experimental Git operation handler for :mod:`access_broker`.

Each authorized request receives a fresh private bare repository. The module
does not retain refs or objects across requests and never executes Git in an
agent checkout. Remote network and credential isolation remain experimental.
"""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import tempfile
from typing import BinaryIO, Callable

import access_git
import access_remote


class AccessOperationError(RuntimeError):
    """A broker-owned Git operation could not be completed."""


CredentialProvider = Callable[[str | os.PathLike, str, str], tuple[str, str]]


class GitOperationHandler:
    """Callable ``AccessBroker`` handler for exact ``git.fetch``/``git.push``.

    ``credential_provider(credential_root, target_name, authorized_url)`` must return a
    ``(username, token)`` pair from trusted host-side state. The provider is
    called only after broker policy authorization. It must not expose secrets
    through exceptions or logs. Executable paths may be overridden for tests.
    """

    def __init__(self, credential_provider: CredentialProvider, *,
                 credential_root: str | os.PathLike,
                 temporary_root: str | os.PathLike | None = None,
                 git: str = "/usr/bin/git", bwrap: str = "/usr/bin/bwrap",
                 prlimit: str = "/usr/bin/prlimit", timeout: float = 30):
        if not callable(credential_provider):
            raise TypeError("credential provider must be callable")
        self.credential_provider = credential_provider
        self.credential_root = Path(credential_root)
        if temporary_root is None:
            shared_memory = Path("/dev/shm")
            temporary_root = shared_memory if os.name == "posix" and shared_memory.is_dir() else None
        self.temporary_root = Path(temporary_root) if temporary_root is not None else None
        self.git = git
        self.bwrap = bwrap
        self.prlimit = prlimit
        self.timeout = timeout

    def __call__(self, request: dict, target_url: str,
                 payload: BinaryIO) -> tuple[dict, bytes]:
        operation = request.get("operation")
        ref = request.get("ref")
        if operation not in ("git.fetch", "git.push"):
            raise AccessOperationError("Unsupported Git operation")
        if not isinstance(target_url, str) or not isinstance(ref, str):
            raise AccessOperationError("Invalid authorized operation")

        try:
            username, token = self.credential_provider(
                self.credential_root, request.get("target"), target_url)
            if not isinstance(username, str) or not username or not isinstance(token, str) or not token:
                raise AccessOperationError("Credentials are unavailable")
            with tempfile.TemporaryDirectory(prefix="crowsl-access-request-",
                                             dir=self.temporary_root) as temp:
                root = Path(temp)
                repo = root / "broker.git"
                environment = {
                    "PATH": os.environ.get("PATH", ""),
                    "GIT_CONFIG_NOSYSTEM": "1",
                    "GIT_CONFIG_GLOBAL": os.devnull,
                    "GIT_TERMINAL_PROMPT": "0",
                }
                created = subprocess.run(
                    [self.git, "init", "--bare", "--quiet", str(repo)],
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE, env=environment, timeout=self.timeout,
                    check=False,
                )
                if created.returncode != 0:
                    raise AccessOperationError("Temporary Git repository could not be created")
                os.chmod(repo, 0o700)
                common = {"git": self.git, "bwrap": self.bwrap,
                          "prlimit": self.prlimit, "timeout": self.timeout}
                if operation == "git.push":
                    bundle = root / "request.bundle"
                    with bundle.open("xb") as output:
                        while True:
                            block = payload.read(65536)
                            if not block:
                                break
                            output.write(block)
                    oid = request.get("oid")
                    old_oid = request.get("expected_old_oid")
                    # The temporary repo has no prior ref. Compare-and-swap is
                    # therefore enforced against the remote by push_ref, while
                    # local bundle import requires a fresh destination ref.
                    access_git.import_bundle(
                        bundle, repo, ref, oid, **common)
                    result_oid = access_remote.push_ref(
                        repo, target_url, ref, oid, username, token,
                        expected_old_oid=old_oid, **common)
                    return {"ref": ref, "oid": result_oid}, b""

                result_oid = access_remote.fetch_ref(
                    repo, target_url, ref, username, token, **common)
                outgoing = root / "response.bundle"
                access_git.export_bundle(repo, outgoing, ref, result_oid,
                                         git=self.git, bwrap=self.bwrap,
                                         prlimit=self.prlimit, timeout=self.timeout)
                return {"ref": ref, "oid": result_oid}, outgoing.read_bytes()
        except AccessOperationError:
            raise
        except Exception as exc:
            # The broker also sanitizes exceptions; avoid retaining secret-bearing
            # provider/transport exception text in this layer.
            raise AccessOperationError("Git operation failed") from exc


def make_git_operation_handler(credential_provider: CredentialProvider, **kwargs):
    """Construct the callable handler expected by ``AccessBroker``."""
    return GitOperationHandler(credential_provider, **kwargs)
