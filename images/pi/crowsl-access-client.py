#!/usr/bin/env python3
"""Experimental Git access client for a per-instance Unix socket.

Its response shape and user experience are experimental. It does
not authenticate the socket peer; the server must enforce trusted caller and
applied policy independently. The local repository path is never sent on wire.
"""

import argparse
import json
import math
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid


SOCKET_PATH = "/run/crowsl-access/access.sock"
PROTOCOL_VERSION = 1
MAX_HEADER_BYTES = 16 * 1024
MAX_PAYLOAD_BYTES = 2 * 1024 * 1024
MAX_GIT_OUTPUT_BYTES = 64 * 1024
DEFAULT_TIMEOUT = 30
_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}\Z", re.ASCII)
_OID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z", re.ASCII)
_REF_FORBIDDEN = re.compile(r"[\x00-\x20\x7f~^:?*\[\\]", re.ASCII)


class AccessClientError(ValueError):
    """A local validation, transport, Git, or broker protocol error."""


def _validate_target(target):
    if not isinstance(target, str) or not _NAME.fullmatch(target):
        raise AccessClientError("Invalid target name")
    return target


def _validate_ref(ref):
    if (not isinstance(ref, str) or not ref.isascii() or not ref.startswith("refs/heads/")
            or len(ref) > 1024 or _REF_FORBIDDEN.search(ref) or ref.endswith(("/", "."))
            or ".." in ref or "@{" in ref or "//" in ref
            or any(not part or part.startswith(".") or part.endswith(".lock") for part in ref.split("/"))):
        raise AccessClientError("Invalid branch ref")
    return ref


def _validate_oid(oid):
    if not isinstance(oid, str) or not _OID.fullmatch(oid):
        raise AccessClientError("Invalid Git object ID")
    return oid


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise AccessClientError("Invalid broker response")
        result[key] = value
    return result


def _read_header(connection, deadline):
    header = bytearray()
    while len(header) < MAX_HEADER_BYTES:
        remaining_time = deadline - time.monotonic()
        if remaining_time <= 0:
            raise AccessClientError("Broker response timed out")
        connection.settimeout(remaining_time)
        chunk = connection.recv(1)
        if not chunk:
            raise AccessClientError("Broker closed before completing the response header")
        header.extend(chunk)
        if chunk == b"\n":
            break
    else:
        raise AccessClientError("Broker response header is too large")
    try:
        raw = bytes(header[:-1])
        if raw.endswith(b"\r"):
            raw = raw[:-1]
        response = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_pairs,
                              parse_constant=lambda _value: (_ for _ in ()).throw(
                                  AccessClientError("Invalid broker response")))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise AccessClientError("Invalid broker response") from exc
    if not isinstance(response, dict):
        raise AccessClientError("Invalid broker response")
    return response


def _recv_exact(connection, size, deadline):
    chunks = []
    remaining = size
    while remaining:
        remaining_time = deadline - time.monotonic()
        if remaining_time <= 0:
            raise AccessClientError("Broker payload timed out")
        connection.settimeout(remaining_time)
        chunk = connection.recv(min(65536, remaining))
        if not chunk:
            raise AccessClientError("Broker returned a truncated payload")
        if len(chunk) > remaining:
            raise AccessClientError("Broker returned an invalid payload frame")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _exchange(request, payload, *, socket_path, timeout):
    if not hasattr(socket, "AF_UNIX"):
        raise AccessClientError("CroWSL access sockets require Linux")
    header = (json.dumps(request, separators=(",", ":"), ensure_ascii=True) + "\n").encode("ascii")
    if len(header) > MAX_HEADER_BYTES or len(payload) > MAX_PAYLOAD_BYTES:
        raise AccessClientError("Request exceeds protocol size limits")
    deadline = time.monotonic() + timeout
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(timeout)
            connection.connect(socket_path)
            connection.sendall(header)
            if payload:
                connection.sendall(payload)
            response = _read_header(connection, deadline)
            required = {"version", "id", "ok", "payload_bytes", "result"} if response.get("ok") is True else {
                "version", "id", "ok", "payload_bytes", "error"}
            if set(response) != required:
                raise AccessClientError("Invalid broker response shape")
            if (type(response["version"]) is not int or response["version"] != PROTOCOL_VERSION
                    or response["id"] != request["id"] or type(response["ok"]) is not bool):
                raise AccessClientError("Broker response does not match request")
            size = response["payload_bytes"]
            if type(size) is not int or not 0 <= size <= MAX_PAYLOAD_BYTES:
                raise AccessClientError("Invalid broker payload size")
            if not response["ok"]:
                error = response.get("error")
                if (size != 0 or not isinstance(error, dict) or set(error) != {"code", "message"}
                        or not isinstance(error["code"], str) or not _NAME.fullmatch(error["code"])):
                    raise AccessClientError("Invalid broker error response")
                raise AccessClientError(f"Broker rejected request ({error['code']})")
            result = response.get("result")
            if (not isinstance(result, dict) or set(result) != {"ref", "oid"}
                    or result.get("ref") != request["ref"]):
                raise AccessClientError("Broker result does not match the requested ref")
            result_oid = _validate_oid(result.get("oid"))
            response_payload = _recv_exact(connection, size, deadline) if size else b""
            return {"ref": result["ref"], "oid": result_oid}, response_payload
    except socket.timeout as exc:
        raise AccessClientError("Broker request timed out") from exc
    except OSError as exc:
        raise AccessClientError("Cannot access the CroWSL endpoint") from exc


def _drain(stream, limit, chunks, overflow):
    count = 0
    while True:
        block = stream.read(4096)
        if not block:
            return
        remaining = limit - count
        if remaining > 0:
            chunks.append(block[:remaining])
            count += min(remaining, len(block))
        if len(block) > remaining:
            overflow.set()


def _git(repo, *args, timeout=DEFAULT_TIMEOUT):
    if os.name != "posix":
        raise AccessClientError("Git socket client requires Linux")
    if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not math.isfinite(timeout) or timeout <= 0:
        raise AccessClientError("Timeout must be a positive finite number")
    cpu_seconds = max(1, math.ceil(timeout))
    limits = (f"import os,resource,sys; resource.setrlimit(resource.RLIMIT_FSIZE,"
              f"({MAX_PAYLOAD_BYTES},{MAX_PAYLOAD_BYTES})); "
              f"resource.setrlimit(resource.RLIMIT_CPU,({cpu_seconds},{cpu_seconds})); "
              f"resource.setrlimit(resource.RLIMIT_AS,(1073741824,1073741824)); "
              f"os.execvpe(sys.argv[1],sys.argv[1:],os.environ)")
    command = [sys.executable, "-c", limits, "git", "-C", str(repo), "-c", "core.hooksPath=/dev/null",
               "-c", "core.fsmonitor=false", "-c", "credential.helper=",
               "-c", "protocol.file.allow=always", *args]
    env = {"PATH": "/usr/bin:/bin", "HOME": "/tmp", "LANG": "C",
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
           "GIT_TERMINAL_PROMPT": "0", "GIT_PAGER": "cat"}
    stdout_chunks, stderr_chunks = [], []
    overflow = threading.Event()
    process_group = os.name == "posix"
    try:
        process = subprocess.Popen(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   start_new_session=process_group)
    except OSError as exc:
        raise AccessClientError("Local Git is unavailable") from exc
    out_reader = threading.Thread(target=_drain, args=(process.stdout, MAX_GIT_OUTPUT_BYTES,
                                                       stdout_chunks, overflow), daemon=True)
    err_reader = threading.Thread(target=_drain, args=(process.stderr, MAX_GIT_OUTPUT_BYTES,
                                                       stderr_chunks, overflow), daemon=True)
    out_reader.start()
    err_reader.start()
    deadline = time.monotonic() + timeout
    timed_out = False
    try:
        while process.poll() is None:
            if overflow.is_set() or time.monotonic() >= deadline:
                timed_out = not overflow.is_set()
                if process_group:
                    os.killpg(process.pid, signal.SIGKILL)
                else:
                    process.kill()
                break
            time.sleep(0.01)
        returncode = process.wait()
    finally:
        out_reader.join(timeout=2)
        err_reader.join(timeout=2)
        process.stdout.close()
        process.stderr.close()
    if overflow.is_set():
        raise AccessClientError("Local Git output exceeded the limit")
    if timed_out:
        raise AccessClientError("Local Git timed out")
    if returncode:
        raise AccessClientError("Local Git operation failed")
    return b"".join(stdout_chunks).decode("utf-8", "strict").strip()


def _make_request(operation, target, ref, *, payload_bytes, oid=None, expected_old_oid=None):
    request = {"version": PROTOCOL_VERSION, "id": uuid.uuid4().hex,
               "operation": operation, "target": target, "ref": ref,
               "payload_bytes": payload_bytes}
    if operation == "git.push":
        request["oid"] = oid
        if expected_old_oid is not None:
            request["expected_old_oid"] = expected_old_oid
    return request


def _bundle_from_repo(repo, ref, timeout):
    oid = _validate_oid(_git(repo, "rev-parse", "--verify", f"{ref}^{{commit}}", timeout=timeout))
    with tempfile.TemporaryDirectory(prefix="crowsl-access-push-") as temp:
        bundle = Path(temp) / "request.bundle"
        _git(repo, "bundle", "create", str(bundle), ref, timeout=timeout)
        if not bundle.is_file() or bundle.is_symlink():
            raise AccessClientError("Local Git did not create a regular bundle")
        if bundle.stat().st_size > MAX_PAYLOAD_BYTES:
            raise AccessClientError("Git bundle exceeds the 2 MiB protocol limit")
        heads = _git(repo, "bundle", "list-heads", str(bundle), timeout=timeout)
        if heads.splitlines() != [f"{oid} {ref}"]:
            raise AccessClientError("Git bundle does not match the requested ref and object ID")
        data = bundle.read_bytes()
        if len(data) > MAX_PAYLOAD_BYTES:
            raise AccessClientError("Git bundle exceeds the 2 MiB protocol limit")
        return oid, data


def push(target, ref, *, repo=".", expected_old_oid=None,
         socket_path=SOCKET_PATH, timeout=DEFAULT_TIMEOUT):
    """Send one exact local branch bundle to a named target over the socket."""
    target = _validate_target(target)
    ref = _validate_ref(ref)
    if expected_old_oid is not None:
        expected_old_oid = _validate_oid(expected_old_oid)
    oid, bundle = _bundle_from_repo(Path(repo), ref, timeout)
    if expected_old_oid is not None and len(expected_old_oid) != len(oid):
        raise AccessClientError("Expected old object ID uses a different Git object format")
    request = _make_request("git.push", target, ref, payload_bytes=len(bundle),
                            oid=oid, expected_old_oid=expected_old_oid)
    result, response_payload = _exchange(request, bundle, socket_path=socket_path, timeout=timeout)
    if response_payload or result["oid"] != oid:
        raise AccessClientError("Broker push result does not match the sent bundle")
    return result


def _incoming_ref(target, ref):
    return f"refs/crowsl/incoming/{target}/{ref.removeprefix('refs/heads/')}"


def fetch(target, ref, *, repo=".", socket_path=SOCKET_PATH, timeout=DEFAULT_TIMEOUT):
    """Fetch one approved branch bundle into a separate incoming ref only."""
    target = _validate_target(target)
    ref = _validate_ref(ref)
    request = _make_request("git.fetch", target, ref, payload_bytes=0)
    result, bundle = _exchange(request, b"", socket_path=socket_path, timeout=timeout)
    if result["oid"] == "" or not bundle:
        raise AccessClientError("Broker fetch returned an empty bundle")
    if len(bundle) > MAX_PAYLOAD_BYTES:
        raise AccessClientError("Broker bundle exceeds the 2 MiB protocol limit")

    repo = Path(repo)
    incoming_ref = _incoming_ref(target, ref)
    with tempfile.TemporaryDirectory(prefix="crowsl-access-fetch-") as temp:
        bundle_path = Path(temp) / "response.bundle"
        fd = os.open(bundle_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(bundle)
            stream.flush()
            os.fsync(stream.fileno())
        heads = _git(repo, "bundle", "list-heads", str(bundle_path), timeout=timeout)
        if heads.splitlines() != [f"{result['oid']} {ref}"]:
            raise AccessClientError("Broker bundle does not match the requested ref and object ID")
        _git(repo, "bundle", "verify", str(bundle_path), timeout=timeout)

        current = _git(repo, "for-each-ref", "--format=%(refname) %(objectname)",
                       incoming_ref, timeout=timeout)
        fields = [line.split(" ", 1) for line in current.splitlines()]
        if any(len(item) != 2 or item[0] != incoming_ref for item in fields):
            raise AccessClientError("Incoming ref namespace is already occupied")
        if len(fields) > 1:
            raise AccessClientError("Incoming ref lookup was ambiguous")
        old_oid = fields[0][1] if fields else None
        if old_oid == result["oid"]:
            return {**result, "incoming_ref": incoming_ref}
        stage_ref = f"refs/crowsl/staging/{uuid.uuid4().hex}"
        try:
            _git(repo, "fetch", "--no-tags", "--no-recurse-submodules", str(bundle_path),
                 f"+{ref}:{stage_ref}", timeout=timeout)
            staged = _git(repo, "for-each-ref", "--format=%(refname) %(objectname)",
                          stage_ref, timeout=timeout)
            if staged.splitlines() != [f"{stage_ref} {result['oid']}"]:
                raise AccessClientError("Imported bundle object did not match broker result")
            _git(repo, "cat-file", "-e", f"{result['oid']}^{{commit}}", timeout=timeout)
            if old_oid is not None:
                try:
                    _git(repo, "merge-base", "--is-ancestor", old_oid, result["oid"], timeout=timeout)
                except AccessClientError as exc:
                    raise AccessClientError("Non-fast-forward incoming updates are not accepted") from exc
            expected_old = old_oid or ("0" * len(result["oid"]))
            _git(repo, "update-ref", incoming_ref, result["oid"], expected_old, timeout=timeout)
            return {**result, "incoming_ref": incoming_ref}
        finally:
            try:
                _git(repo, "update-ref", "-d", stage_ref, timeout=timeout)
            except AccessClientError:
                pass


def main(argv=None):
    parser = argparse.ArgumentParser(description="Experimental CroWSL Git access socket client")
    subparsers = parser.add_subparsers(dest="operation", required=True)
    for operation in ("fetch", "push"):
        sub = subparsers.add_parser(operation)
        sub.add_argument("target")
        sub.add_argument("ref")
        sub.add_argument("--repo", default=".", help="local repository path; never sent to the broker")
        sub.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT)
        if operation == "push":
            sub.add_argument("--expected-old", help="expected remote object ID; never guessed")
    args = parser.parse_args(argv)
    try:
        if not math.isfinite(args.timeout) or args.timeout <= 0:
            raise AccessClientError("Timeout must be positive")
        if args.operation == "push":
            result = push(args.target, args.ref, repo=args.repo,
                          expected_old_oid=args.expected_old, timeout=args.timeout)
        else:
            result = fetch(args.target, args.ref, repo=args.repo, timeout=args.timeout)
    except AccessClientError as exc:
        print(f"Access client error: {exc}", file=sys.stderr)
        return 1
    if args.operation == "fetch":
        print(f"Fetched {result['ref']} at {result['oid']} into {result['incoming_ref']}")
    else:
        print(f"Pushed {result['ref']} at {result['oid']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
