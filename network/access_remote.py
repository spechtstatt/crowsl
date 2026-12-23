#!/usr/bin/env python3
"""Experimental Git HTTPS remote operations for a broker-owned bare repo.

Only configured HTTPS repository URLs and exact branch refs accepted by
``access_policy`` are used. The caller must pass a broker-owned bare repository
that is never agent-writable, plus credentials obtained by a trusted caller.
Credentials are written to a short-lived private file and mounted read-only in
the worker; they are not placed in worker argv, environment, output, or errors.

The worker shares the host network namespace. This module does not pin DNS,
filter private resolved addresses, or enforce total disk quotas. It is an
experimental primitive, not production-ready or a complete broker.
"""

from __future__ import annotations

import json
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

import access_policy


MAX_OUTPUT_BYTES = 16 * 1024
MAX_CREDENTIAL_BYTES = 16 * 1024
WORKER_CPU_SECONDS = 30
WORKER_ADDRESS_SPACE_BYTES = 1024 * 1024 * 1024
WORKER_FILE_SIZE_BYTES = 64 * 1024 * 1024
_OID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z", re.ASCII)


class RemoteGitError(ValueError):
    """The configured Git remote operation could not be completed safely."""


_HELPER = '''#!/usr/bin/python3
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


def _worker_command(repo, credential_dir, git, bwrap, prlimit, args):
    if any(not os.path.isabs(path) for path in (git, bwrap, prlimit)):
        raise RemoteGitError("Worker executable paths must be absolute")
    if any(not Path(path).is_file() or not os.access(path, os.X_OK)
           for path in (git, bwrap, prlimit)):
        raise RemoteGitError("Constrained Git worker is unavailable")
    command = [prlimit, f"--cpu={WORKER_CPU_SECONDS}",
               f"--as={WORKER_ADDRESS_SPACE_BYTES}", f"--fsize={WORKER_FILE_SIZE_BYTES}", "--",
               bwrap, "--die-with-parent", "--unshare-all", "--share-net",
               "--ro-bind", "/usr", "/usr", "--ro-bind", "/lib", "/lib",
               "--ro-bind", "/lib64", "/lib64", "--proc", "/proc", "--dev", "/dev",
               "--tmpfs", "/tmp", "--dir", "/etc", "--ro-bind", "/etc/ssl", "/etc/ssl",
               "--ro-bind", "/etc/resolv.conf", "/etc/resolv.conf",
               "--ro-bind", "/etc/hosts", "/etc/hosts",
               "--ro-bind", "/etc/nsswitch.conf", "/etc/nsswitch.conf",
               "--bind", str(repo), "/broker-repo",
               "--ro-bind", str(credential_dir), "/credential",
               "--chdir", "/tmp", "--clearenv", "--setenv", "PATH", "/usr/bin:/bin",
               "--setenv", "HOME", "/tmp", "--setenv", "LANG", "C",
               "--setenv", "GIT_CONFIG_NOSYSTEM", "1",
               "--setenv", "GIT_CONFIG_GLOBAL", "/dev/null",
               "--setenv", "GIT_TERMINAL_PROMPT", "0",
               "--setenv", "GIT_CONFIG_COUNT", "0", "--", git,
               "-c", "core.hooksPath=/dev/null", "-c", "credential.helper=",
               "-c", "credential.helper=/credential/helper",
               "-c", "credential.useHttpPath=true", "-c", "http.followRedirects=false",
               "-c", "http.sslVerify=true", "-c", "http.extraHeader=",
               "-c", "protocol.allow=never", "-c", "protocol.https.allow=always",
               "--git-dir=/broker-repo", *args]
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


def _run(repo, credential_dir, git, bwrap, prlimit, args, *, timeout=30, capture=False,
         allow_returncodes=()):
    if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not 0 < timeout <= 120:
        raise RemoteGitError("Invalid worker timeout")
    command = _worker_command(repo, credential_dir, git, bwrap, prlimit, args)
    stdout = []
    overflow = threading.Event()
    try:
        process = subprocess.Popen(command, env={"PATH": os.environ.get("PATH", "")},
                                   stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, start_new_session=(os.name == "posix"))
    except OSError as exc:
        raise RemoteGitError("Constrained Git operation could not start") from exc
    reader = None
    if capture:
        reader = threading.Thread(target=_drain, args=(process.stdout, MAX_OUTPUT_BYTES, stdout, overflow),
                                  daemon=True)
        reader.start()
    deadline = time.monotonic() + timeout
    timed_out = False
    try:
        while process.poll() is None:
            if overflow.is_set() or time.monotonic() >= deadline:
                timed_out = not overflow.is_set()
                if os.name == "posix":
                    os.killpg(process.pid, signal.SIGKILL)
                else:
                    process.kill()
                break
            time.sleep(0.01)
        status = process.wait()
    finally:
        if reader is not None:
            reader.join(timeout=2)
            process.stdout.close()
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


def _verify_bare_repo(repo, credential_dir, git, bwrap, prlimit, timeout):
    result = _run(repo, credential_dir, git, bwrap, prlimit,
                  ["rev-parse", "--is-bare-repository"], timeout=timeout, capture=True)
    if result != "true":
        raise RemoteGitError("Broker repository is not bare")


def _current_ref(repo, credential_dir, git, bwrap, prlimit, ref, timeout):
    records = _run(repo, credential_dir, git, bwrap, prlimit,
                   ["for-each-ref", "--format=%(refname) %(objectname)", ref],
                   timeout=timeout, capture=True)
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
              expected_oid=None, expected_old_oid=None, git="/usr/bin/git",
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
            _verify_bare_repo(repo, credentials, git, bwrap, prlimit, timeout)
            current = _current_ref(repo, credentials, git, bwrap, prlimit, approved_ref, timeout)
            if expected_old_oid is None and current and current != expected_oid:
                raise RemoteGitError("Broker branch already exists")
            if expected_old_oid is not None and current != expected_old_oid:
                raise RemoteGitError("Broker branch changed since authorization")
            stage = f"refs/crowsl/remote-staging/{uuid.uuid4().hex}"
            try:
                _run(repo, credentials, git, bwrap, prlimit,
                     ["fetch", "--no-tags", "--no-recurse-submodules", "--no-write-fetch-head",
                      target_url, f"{approved_ref}:{stage}"], timeout=timeout)
                fetched = _current_ref(repo, credentials, git, bwrap, prlimit, stage, timeout)
                if not fetched or (expected_oid is not None and fetched != expected_oid):
                    raise RemoteGitError("Fetched branch did not match the expected object ID")
                if expected_old_oid is not None and len(expected_old_oid) != len(fetched):
                    raise RemoteGitError("Expected old and new object IDs use different formats")
                if fetched == current:
                    return fetched
                _run(repo, credentials, git, bwrap, prlimit,
                     ["cat-file", "-e", f"{fetched}^{{commit}}"], timeout=timeout)
                if expected_old_oid is not None:
                    _run(repo, credentials, git, bwrap, prlimit,
                         ["merge-base", "--is-ancestor", expected_old_oid, fetched], timeout=timeout)
                old = expected_old_oid or current or ("0" * len(fetched))
                _run(repo, credentials, git, bwrap, prlimit,
                     ["update-ref", approved_ref, fetched, old], timeout=timeout)
                return fetched
            finally:
                try:
                    _run(repo, credentials, git, bwrap, prlimit,
                         ["update-ref", "-d", stage], timeout=timeout)
                except RemoteGitError:
                    pass
    except RemoteGitError:
        raise
    except OSError as exc:
        raise RemoteGitError("Git remote operation failed") from exc


def push_ref(broker_repo, target_url, approved_ref, expected_oid, username, token, *,
             expected_old_oid=None, git="/usr/bin/git", bwrap="/usr/bin/bwrap",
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
            _verify_bare_repo(repo, credentials, git, bwrap, prlimit, timeout)
            local = _current_ref(repo, credentials, git, bwrap, prlimit, approved_ref, timeout)
            if local != expected_oid:
                raise RemoteGitError("Broker branch does not match the expected object ID")
            remote = _run(repo, credentials, git, bwrap, prlimit,
                          ["ls-remote", "--heads", target_url, approved_ref],
                          timeout=timeout, capture=True)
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
                  f"{approved_ref}:{approved_ref}"], timeout=timeout)
            return expected_oid
    except RemoteGitError:
        raise
    except OSError as exc:
        raise RemoteGitError("Git remote operation failed") from exc
