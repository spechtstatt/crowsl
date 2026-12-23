#!/usr/bin/env python3
"""Opt-in socket fixture for a stopped, disposable CroWSL Pi instance only.

Adds a temporary Quadlet drop-in and starts the instance with a synthetic
endpoint. It restores the prior stopped state and removes its own drop-in.
It is not a production broker, policy, credential or agent integration test.
"""

import argparse
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import tempfile
import threading


CLIENT = r'''
import json, socket
def ask(operation, target):
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(3)
        s.connect('/run/crowsl-access/access.sock')
        s.sendall(json.dumps({'operation': operation, 'target': target}).encode() + b'\n')
        return json.loads(s.recv(4096))['decision']
assert ask('inspect', 'approved') == 'allow'
assert ask('push', 'approved') == 'deny'
assert ask('inspect', 'other') == 'deny'
try:
    socket.create_connection(('1.1.1.1', 443), timeout=2)
except OSError:
    pass
else:
    raise AssertionError('unexpected direct external connection')
print('PASS: actual CroWSL Pi container reached its fixture endpoint and denials worked')
'''


def command(*args, check=True):
    result = subprocess.run(args, text=True, capture_output=True, timeout=120)
    if check and result.returncode:
        raise RuntimeError(f"{args[0]} failed: {result.stderr[-600:]}")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--instance", required=True)
    parser.add_argument("--allow-disposable-instance", action="store_true", required=True)
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z][a-z0-9-]*", args.instance):
        raise SystemExit("Unsupported instance name")
    service = f"crowsl-{args.instance}.service"
    container = f"crowsl-{args.instance}"
    unit_dir = Path.home() / ".config/containers/systemd"
    quadlet = unit_dir / f"crowsl-{args.instance}.container"
    if not quadlet.is_file():
        raise SystemExit("CroWSL Quadlet not found")
    if command("systemctl", "--user", "is-active", "--quiet", service, check=False).returncode == 0:
        raise SystemExit("Refusing to disturb a running instance")
    drop_dir = unit_dir / (quadlet.name + ".d")
    drop_in = drop_dir / "99-crowsl-access-experiment.conf"
    if drop_in.exists():
        raise SystemExit("Experiment drop-in already exists; preserve and inspect it")
    runtime = Path(os.environ["XDG_RUNTIME_DIR"])
    ready = threading.Event()
    with tempfile.TemporaryDirectory(prefix="crowsl-access-experiment-", dir=runtime) as temp:
        endpoint = Path(temp) / "access.sock"

        def serve():
            with socket.socket(socket.AF_UNIX) as server:
                server.bind(str(endpoint))
                os.chmod(endpoint, 0o600)
                server.listen(4)
                server.settimeout(60)
                ready.set()
                for _ in range(3):
                    conn, _ = server.accept()
                    with conn:
                        conn.settimeout(5)
                        request = json.loads(conn.recv(4096))
                        allowed = request == {"operation": "inspect", "target": "approved"}
                        conn.sendall(json.dumps({"decision": "allow" if allowed else "deny"}).encode())

        worker = threading.Thread(target=serve, daemon=True)
        worker.start()
        if not ready.wait(5):
            raise RuntimeError("Synthetic server failed to start")
        made_dir = not drop_dir.exists()
        drop_dir.mkdir(mode=0o700, exist_ok=True)
        started = False
        try:
            drop_in.write_text(f"[Container]\nVolume={temp}:/run/crowsl-access:ro\n")
            command("systemctl", "--user", "daemon-reload")
            started = True
            command("systemctl", "--user", "start", service)
            result = command("podman", "exec", container, "python3", "-c", CLIENT)
            print(result.stdout.strip(), flush=True)
            network = command("podman", "inspect", "-f", "{{.HostConfig.NetworkMode}}", container).stdout.strip()
            if network != "none":
                raise RuntimeError(f"Unexpected network mode: {network}")
            worker.join(timeout=5)
            if worker.is_alive():
                raise RuntimeError("Synthetic server did not finish")
            print("PASS: CroWSL container retained Network=none", flush=True)
        finally:
            if started:
                command("systemctl", "--user", "stop", service, check=False)
            drop_in.unlink(missing_ok=True)
            if made_dir:
                drop_dir.rmdir()
            command("systemctl", "--user", "daemon-reload", check=False)
    print("LIMIT: test-only override and stub; no production broker, Git, credentials or offline policy tested")


if __name__ == "__main__":
    main()
