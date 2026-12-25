#!/usr/bin/env python3
"""Experimental Git HTTPS remote operations for a broker-owned bare repo.

Only configured HTTPS repository URLs and exact branch refs accepted by
``access_policy`` are used. The caller must pass a broker-owned bare repository
that is never agent-writable, plus credentials obtained by a trusted caller.
Credentials are written to a short-lived private file and mounted read-only in
the worker; they are not placed in worker argv, environment, output, or errors.

Git runs in a fixed, locally installed Podman worker with no network. A
per-operation Unix socket relay provides HTTPS CONNECT only to the configured
host after public-address filtering.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import threading
import time
import uuid
from urllib.parse import urlsplit

import access_relay

import access_policy


MAX_OUTPUT_BYTES = 16 * 1024
MAX_CREDENTIAL_BYTES = 16 * 1024
WORKER_CPU_SECONDS = 30
WORKER_ADDRESS_SPACE_BYTES = 1024 * 1024 * 1024
WORKER_FILE_SIZE_BYTES = 64 * 1024 * 1024
WORKER_MEMORY_BYTES = 1024 * 1024 * 1024
WORKER_PIDS = 64
_OID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z", re.ASCII)


class RemoteGitError(ValueError):
    """The configured Git remote operation could not be completed safely."""


_HELPER = '''#!/usr/local/bin/python3
import json
import sys

try:
    with open('/credential/credentials.json', encoding='utf-8') as stream:
        credentials = json.load(stream)
    operation = sys.argv[1] if len(sys.argv) == 2 else ''
    fields = {}
    for line in sys.stdin:
        line = line.rstrip('\\n')
        if not line:
            break
        key, separator, value = line.partition('=')
        if separator:
            fields[key] = value
    if (operation == 'get' and fields.get('protocol') == 'https'
            and fields.get('host') == credentials['host']
            and fields.get('path') == credentials['path']):
        print('username=' + credentials['username'])
        print('password=' + credentials['token'])
        print()
except Exception:
    pass
'''


def _oid(value, *, optional=False):
    if optional and value is None:
        return None
    if not isinstance(value, str) or not _OID.fullmatch(value):
        raise RemoteGitError("Invalid Git object ID")
    return value


def _policy_target(target_url, ref, operation):
    name = "remote"
    try:
        compiled = access_policy.compile_policy({
            "version": 1,
            "instance": "broker",
            "enabled": True,
            "network": "restricted",
            "targets": {name: target_url},
            "operations": {operation: {name: [ref]}},
        }, trusted_network_profile="restricted")
    except access_policy.PolicyError as exc:
        raise RemoteGitError("Configured target or branch is invalid") from exc
    return compiled["targets"][name], compiled["operations"][operation][name][0]


def _credentials(username, token, target_url):
    if not isinstance(username, str) or not isinstance(token, str) or not username or not token:
        raise RemoteGitError("Credentials are missing")
    if any(ord(char) < 0x20 or ord(char) == 0x7f for char in username + token):
        raise RemoteGitError("Credentials contain unsupported characters")
    encoded = json.dumps({
        "host": target_url.split("/", 3)[2],
        "path": target_url.split("/", 3)[3],
        "username": username,
        "token": token,
    }, ensure_ascii=True, separators=(",", ":")).encode("ascii")
    if len(encoded) > MAX_CREDENTIAL_BYTES:
        raise RemoteGitError("Credentials exceed the supported size")
    return encoded


def _private_credential_dir(parent, username, token, target_url):
    directory = Path(tempfile.mkdtemp(prefix="crowsl-remote-credential-", dir=parent))
    os.chmod(directory, 0o700)
    data = _credentials(username, token, target_url)
    credential_file = directory / "credentials.json"
    with credential_file.open("xb") as stream:
        os.chmod(credential_file, 0o600)
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    helper = directory / "helper"
    with helper.open("x", encoding="utf-8") as stream:
        os.chmod(helper, 0o500)
        stream.write(_HELPER)
        stream.flush()
        os.fsync(stream.fileno())
    return directory


def _validate_repo(repo):
    path = access_repo_path(repo)
    info = path.stat(follow_symlinks=False)
    if os.name == "posix" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
        raise RemoteGitError("Broker repository must be private to the current user")
    return path


def access_repo_path(repo):
    """Validate path components without accepting a path from an agent."""
    path = Path(os.path.abspath(os.fspath(repo)))
    current = Path(path.anchor)
    for index, part in enumerate(path.parts[1:]):
        current = current / part
        try:
            info = current.lstat()
        except OSError as exc:
            raise RemoteGitError("Broker repository is unavailable") from exc
        if stat.S_ISLNK(info.st_mode):
            raise RemoteGitError("Broker repository path contains a symlink")
        if index < len(path.parts[1:]) - 1 and not stat.S_ISDIR(info.st_mode):
            raise RemoteGitError("Broker repository path is not a directory")
    if not stat.S_ISDIR(info.st_mode):
        raise RemoteGitError("Broker repository must be a directory")
    return path


def _worker_command(repo, credential_dir, podman, relay_socket, args, *,
                    name=None, image=None, ca_bundle="/var/lib/crowsl/ca/ca-certificates.crt"):
    if not os.path.isabs(podman) or not Path(podman).is_file() or not os.access(podman, os.X_OK):
        raise RemoteGitError("Rootless Podman worker is unavailable")
    if image is None:
        image = os.environ.get("CROWSL_ACCESS_WORKER_IMAGE_ID", "")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", image, re.ASCII):
        raise RemoteGitError("Trusted access worker image identity is unavailable")
    try:
        ca_path = Path(ca_bundle)
        ca_info = ca_path.lstat()
    except OSError as exc:
        raise RemoteGitError("Managed public CA bundle is unavailable") from exc
    if not stat.S_ISREG(ca_info.st_mode):
        raise RemoteGitError("Managed public CA bundle is invalid")
    command = [podman, "run", "-i", "--rm", "--pull=never", "--network=none",
               "--userns=keep-id", "--user", f"{os.getuid()}:{os.getgid()}",
               "--read-only", "--cap-drop=ALL",
               "--security-opt=no-new-privileges", "--pids-limit", str(WORKER_PIDS),
               "--memory", str(WORKER_MEMORY_BYTES), "--cpus", "1",
               "--ulimit", f"cpu={WORKER_CPU_SECONDS}:{WORKER_CPU_SECONDS}",
               "--ulimit", f"fsize={WORKER_FILE_SIZE_BYTES}:{WORKER_FILE_SIZE_BYTES}",
               "--tmpfs", "/tmp:rw,noexec,nosuid,size=64m",
               "--tmpfs", "/run:rw,noexec,nosuid,size=1m",
               "--volume", f"{repo}:/broker-repo:rw",
               "--volume", f"{credential_dir}:/credential:ro"]
    if name is not None:
        if not re.fullmatch(r"crowsl-access-[a-f0-9]{32}", name):
            raise RemoteGitError("Invalid worker container name")
        command += ["--name", name]
    if relay_socket is not None:
        command += ["--volume", f"{relay_socket}:/run/crowsl/relay.sock:ro"]
    command += ["--volume", f"{ca_path}:/run/crowsl/ca.crt:ro"]
    command += ["--env", "GIT_CONFIG_NOSYSTEM=1", "--env", "GIT_CONFIG_GLOBAL=/dev/null",
                "--env", "GIT_TERMINAL_PROMPT=0", "--env", "SSL_CERT_FILE=/run/crowsl/ca.crt",
                "--env", "GIT_SSL_CAINFO=/run/crowsl/ca.crt", image]
    return command


def _drain(stream, limit, saved, overflow):
    size = 0
    while True:
        chunk = stream.read(4096)
        if not chunk:
            return
        keep = max(0, limit - size)
        if keep:
            saved.append(chunk[:keep])
            size += min(len(chunk), keep)
        if len(chunk) > keep:
            overflow.set()


def _run(repo, credential_dir, git="/usr/bin/git", bwrap=None, prlimit=None, args=None, *,
         podman="/usr/bin/podman", timeout=30, capture=False, allow_returncodes=(),
         ca_bundle="/var/lib/crowsl/ca/ca-certificates.crt"):
    if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not 0 < timeout <= 120:
        raise RemoteGitError("Invalid worker timeout")
    # ``bwrap`` and ``prlimit`` remain accepted for the current handler API;
    # neither is invoked. Worker argv is supplied on stdin, never the process argv.
    if args is None:
        args = []
    if not isinstance(args, (list, tuple)) or any(not isinstance(item, str) for item in args):
        raise RemoteGitError("Invalid worker operation")
    remote_url = next((item for item in args if item.startswith("https://")), None)
    # Validate the executable's runtime before allocating any relay resources.
    runtime_dir = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    if not os.path.isabs(runtime_dir):
        raise RemoteGitError("Rootless Podman runtime directory is unavailable")
    # Validate the executable and fixed image before opening a relay endpoint.
    _worker_command(repo, credential_dir, podman, None, args, ca_bundle=ca_bundle)
    relay = None
    temp_relay = None
    try:
        if remote_url is not None:
            host = urlsplit(remote_url).hostname
            if not host:
                raise RemoteGitError("Invalid configured HTTPS target")
            temp_relay = tempfile.TemporaryDirectory(prefix="crowsl-relay-")
            relay_path = Path(temp_relay.name) / "relay.sock"
            relay = access_relay.FilteredRelay(relay_path, host)
            relay.start()
        container_name = f"crowsl-access-{uuid.uuid4().hex}"
        command = _worker_command(repo, credential_dir, podman, relay.socket_path if relay else None,
                                  args, name=container_name, ca_bundle=ca_bundle)
    except BaseException:
        if relay is not None:
            relay.close()
        if temp_relay is not None:
            temp_relay.cleanup()
        raise
    # Podman is a rootless client. Keep its process environment small while
    # pointing it at the caller's user and runtime directory explicitly.
    podman_env = {"PATH": os.environ.get("PATH", os.defpath),
                  "HOME": os.path.expanduser("~"), "XDG_RUNTIME_DIR": runtime_dir}
    stdout = []
    overflow = threading.Event()
    try:
        process = subprocess.Popen(command, env=podman_env,
                                   stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, start_new_session=(os.name == "posix"))
    except OSError as exc:
        if relay is not None:
            relay.close()
        if temp_relay is not None:
            temp_relay.cleanup()
        raise RemoteGitError("Constrained Git operation could not start") from exc
    reader = None
    timed_out = False
    status = 1
    start_failed = False
    cleanup_failed = False
    try:
        try:
            process.stdin.write(json.dumps({"args": list(args)}).encode("utf-8"))
            process.stdin.close()
        except OSError:
            start_failed = True
            process.kill()
        if not start_failed:
            if capture:
                reader = threading.Thread(target=_drain, args=(process.stdout, MAX_OUTPUT_BYTES, stdout, overflow),
                                          daemon=True)
                reader.start()
            deadline = time.monotonic() + timeout
            while process.poll() is None:
                if overflow.is_set() or time.monotonic() >= deadline:
                    timed_out = not overflow.is_set()
                    process.kill()
                    break
                time.sleep(0.01)
            status = process.wait()
    finally:
        if reader is not None:
            reader.join(timeout=2)
            process.stdout.close()
        try:
            removed = subprocess.run([podman, "rm", "--ignore", "-f", container_name], env=podman_env,
                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, timeout=5, check=False)
            cleanup_failed = removed.returncode != 0
        except (OSError, subprocess.TimeoutExpired):
            cleanup_failed = True
        if relay is not None:
            relay.close()
        if temp_relay is not None:
            temp_relay.cleanup()
    if cleanup_failed:
        raise RemoteGitError("Constrained Git worker container could not be removed")
    if start_failed:
        raise RemoteGitError("Constrained Git operation could not start")
    if timed_out:
        raise RemoteGitError("Constrained Git operation timed out")
    if overflow.is_set():
        raise RemoteGitError("Constrained Git output exceeded the limit")
    if status and status not in allow_returncodes:
        raise RemoteGitError("Constrained Git operation failed")
    if not capture:
        return ""
    try:
        return b"".join(stdout).decode("ascii", "strict").strip()
    except UnicodeDecodeError as exc:
        raise RemoteGitError("Constrained Git output was invalid") from exc


def _verify_bare_repo(repo, credential_dir, git, bwrap, prlimit, timeout, podman):
    result = _run(repo, credential_dir, git, bwrap, prlimit,
                  ["rev-parse", "--is-bare-repository"], timeout=timeout, capture=True, podman=podman)
    if result != "true":
        raise RemoteGitError("Broker repository is not bare")


def _current_ref(repo, credential_dir, git, bwrap, prlimit, ref, timeout, podman):
    records = _run(repo, credential_dir, git, bwrap, prlimit,
                   ["for-each-ref", "--format=%(refname) %(objectname)", ref],
                   timeout=timeout, capture=True, podman=podman)
    lines = records.splitlines()
    if not lines:
        return ""
    if len(lines) != 1:
        raise RemoteGitError("Broker branch namespace is occupied")
    fields = lines[0].split(" ", 1)
    if len(fields) != 2 or fields[0] != ref or not _OID.fullmatch(fields[1]):
        raise RemoteGitError("Broker branch lookup was ambiguous")
    return fields[1]


def fetch_ref(broker_repo, target_url, approved_ref, username, token, *,
              expected_oid=None, expected_old_oid=None, git="/usr/bin/git", podman="/usr/bin/podman",
              bwrap="/usr/bin/bwrap", prlimit="/usr/bin/prlimit", timeout=30):
    """Fetch one configured remote branch into the broker bare repo.

    ``expected_old_oid=None`` requires the broker ref not to exist. An explicit
    old OID is compare-and-swap checked before promotion. Remote state may move
    during a fetch; the bundle/remote result is accepted only when its optional
    expected OID matches.
    """
    target_url, approved_ref = _policy_target(target_url, approved_ref, "git.fetch")
    expected_oid = _oid(expected_oid, optional=True)
    expected_old_oid = _oid(expected_old_oid, optional=True)
    if expected_old_oid is not None and expected_oid is not None and len(expected_old_oid) != len(expected_oid):
        raise RemoteGitError("Expected old and new object IDs use different formats")
    repo = _validate_repo(broker_repo)
    try:
        with tempfile.TemporaryDirectory(prefix="crowsl-remote-") as temp:
            credentials = _private_credential_dir(temp, username, token, target_url)
            _verify_bare_repo(repo, credentials, git, bwrap, prlimit, timeout, podman)
            current = _current_ref(repo, credentials, git, bwrap, prlimit, approved_ref, timeout, podman)
            if expected_old_oid is None and current and current != expected_oid:
                raise RemoteGitError("Broker branch already exists")
            if expected_old_oid is not None and current != expected_old_oid:
                raise RemoteGitError("Broker branch changed since authorization")
            stage = f"refs/crowsl/remote-staging/{uuid.uuid4().hex}"
            try:
                _run(repo, credentials, git, bwrap, prlimit,
                     ["fetch", "--no-tags", "--no-recurse-submodules", "--no-write-fetch-head",
                      target_url, f"{approved_ref}:{stage}"], timeout=timeout, podman=podman)
                fetched = _current_ref(repo, credentials, git, bwrap, prlimit, stage, timeout, podman)
                if not fetched or (expected_oid is not None and fetched != expected_oid):
                    raise RemoteGitError("Fetched branch did not match the expected object ID")
                if expected_old_oid is not None and len(expected_old_oid) != len(fetched):
                    raise RemoteGitError("Expected old and new object IDs use different formats")
                if fetched == current:
                    return fetched
                _run(repo, credentials, git, bwrap, prlimit,
                     ["cat-file", "-e", f"{fetched}^{{commit}}"], timeout=timeout, podman=podman)
                if expected_old_oid is not None:
                    _run(repo, credentials, git, bwrap, prlimit,
                         ["merge-base", "--is-ancestor", expected_old_oid, fetched], timeout=timeout, podman=podman)
                old = expected_old_oid or current or ("0" * len(fetched))
                _run(repo, credentials, git, bwrap, prlimit,
                     ["update-ref", approved_ref, fetched, old], timeout=timeout, podman=podman)
                return fetched
            finally:
                try:
                    _run(repo, credentials, git, bwrap, prlimit,
                         ["update-ref", "-d", stage], timeout=timeout, podman=podman)
                except RemoteGitError:
                    pass
    except RemoteGitError:
        raise
    except OSError as exc:
        raise RemoteGitError("Git remote operation failed") from exc


def push_ref(broker_repo, target_url, approved_ref, expected_oid, username, token, *,
             expected_old_oid=None, git="/usr/bin/git", podman="/usr/bin/podman", bwrap="/usr/bin/bwrap",
             prlimit="/usr/bin/prlimit", timeout=30):
    """Non-force push one exact broker ref to its configured HTTPS target.

    The ref must point at ``expected_oid``. If supplied, ``expected_old_oid`` is
    checked against a bounded exact ``ls-remote`` result before the non-force
    push. This preflight is not an atomic remote compare-and-swap; Git's normal
    non-fast-forward rejection remains the server-side safety check.
    """
    target_url, approved_ref = _policy_target(target_url, approved_ref, "git.push")
    expected_oid = _oid(expected_oid)
    expected_old_oid = _oid(expected_old_oid, optional=True)
    if expected_old_oid is not None and len(expected_old_oid) != len(expected_oid):
        raise RemoteGitError("Expected old and new object IDs use different formats")
    repo = _validate_repo(broker_repo)
    try:
        with tempfile.TemporaryDirectory(prefix="crowsl-remote-") as temp:
            credentials = _private_credential_dir(temp, username, token, target_url)
            _verify_bare_repo(repo, credentials, git, bwrap, prlimit, timeout, podman)
            local = _current_ref(repo, credentials, git, bwrap, prlimit, approved_ref, timeout, podman)
            if local != expected_oid:
                raise RemoteGitError("Broker branch does not match the expected object ID")
            remote = _run(repo, credentials, git, bwrap, prlimit,
                          ["ls-remote", "--heads", target_url, approved_ref],
                          timeout=timeout, capture=True, podman=podman)
            rows = remote.splitlines()
            if len(rows) > 1:
                raise RemoteGitError("Remote branch lookup was ambiguous")
            actual_old = ""
            if rows:
                fields = rows[0].split("\t")
                if len(fields) != 2 or fields[1] != approved_ref or not _OID.fullmatch(fields[0]):
                    raise RemoteGitError("Remote branch lookup was invalid")
                actual_old = fields[0]
            if expected_old_oid is None:
                if actual_old:
                    raise RemoteGitError("Remote branch already exists")
            elif actual_old != expected_old_oid:
                raise RemoteGitError("Remote branch changed since authorization")
            _run(repo, credentials, git, bwrap, prlimit,
                 ["push", "--no-verify", "--porcelain", target_url,
                  f"{approved_ref}:{approved_ref}"], timeout=timeout, podman=podman)
            return expected_oid
    except RemoteGitError:
        raise
    except OSError as exc:
        raise RemoteGitError("Git remote operation failed") from exc
