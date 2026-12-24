#!/usr/bin/env python3
"""Opt-in, disposable Podman/socket research fixture, not a CroWSL broker.

Run only in a dedicated Linux/WSL test environment after pulling
docker.io/library/python:3.13-alpine. Exercises an in-memory fixed-policy stub;
does not install CroWSL, persist policy, use credentials or contact GitHub.
"""

import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import threading


IMAGE = "docker.io/library/python:3.13-alpine"
CLIENT = r'''
import json, os, socket
path = "/run/access/access.sock"
assert not os.path.exists("/run/other/access.sock")
assert not os.path.exists("/host-private/secret")
def request(value):
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(3)
        s.connect(path)
        s.sendall(json.dumps(value).encode() + b"\n")
        return json.loads(s.recv(4096))
assert request({"operation":"inspect", "target":"approved"}) == {"decision":"allow"}
assert request({"operation":"push", "target":"approved"}) == {"decision":"deny"}
assert request({"operation":"inspect", "target":"other"}) == {"decision":"deny"}
try:
    socket.create_connection(("1.1.1.1", 443), timeout=2)
except OSError:
    pass
else:
    raise AssertionError("unexpected direct external connection")
print("PASS: own socket grants only fixture operation; direct external network unavailable")
'''


def run_container(*args):
    command = ["podman", "run", "--rm", "--pull=never", "--network=none", "--cap-drop=ALL",
               "--security-opt=no-new-privileges", "--userns=keep-id", "--user",
               f"{os.getuid()}:{os.getgid()}", *args]
    result = subprocess.run(command, text=True, capture_output=True, timeout=90)
    if result.returncode:
        raise RuntimeError(f"container failed ({result.returncode}): {result.stderr[-1000:]}")
    return result.stdout.strip()


def serve(endpoint, ready):
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(str(endpoint))
        os.chmod(endpoint, 0o600)
        server.listen(4)
        server.settimeout(45)
        ready.set()
        for _ in range(3):
            conn, _ = server.accept()
            with conn:
                conn.settimeout(5)
                request = json.loads(conn.recv(4096))
                allowed = request == {"operation": "inspect", "target": "approved"}
                conn.sendall(json.dumps({"decision": "allow" if allowed else "deny"}).encode())


def main():
    with tempfile.TemporaryDirectory(prefix="crowsl-endpoint-poc-") as temp:
        root = Path(temp)
        own = root / "own"
        other = root / "other"
        own.mkdir(mode=0o700)
        other.mkdir(mode=0o700)
        (root / "secret").write_text("synthetic fixture only\n")
        ready = threading.Event()
        thread = threading.Thread(target=serve, args=(own / "access.sock", ready), daemon=True)
        thread.start()
        if not ready.wait(5):
            raise RuntimeError("stub endpoint did not start")
        print(run_container("-v", f"{own}:/run/access:ro", IMAGE, "python3", "-c", CLIENT), flush=True)
        thread.join(timeout=5)
        if thread.is_alive():
            raise RuntimeError("stub endpoint did not complete")
        offline = "import os; assert not os.path.exists('/run/access/access.sock'); print('PASS: offline fixture has no access endpoint')"
        print(run_container(IMAGE, "python3", "-c", offline), flush=True)
        print("LIMIT: synthetic stub only; no CroWSL instance, real grants, Git or credentials tested")


if __name__ == "__main__":
    main()
