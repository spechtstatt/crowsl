#!/usr/bin/env python3
"""Opt-in socket fixture for a stopped, disposable CroWSL Pi instance only.

Adds a temporary Quadlet drop-in and starts the instance with a synthetic
endpoint. It restores the prior stopped state and removes its own drop-in.
It is not a production broker, policy, credential or agent integration test.
"""

import argparse
import base64
import getpass
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import threading
import uuid

from git_bundle_lab import REF, ingest, sandbox
from git_remote_lab import remote_git


CLIENT = r'''
import base64, json, os, pathlib, socket, subprocess, tempfile
assert os.listdir('/run/crowsl-access') == ['access.sock']
def ask(operation, target):
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(3)
        s.connect('/run/crowsl-access/access.sock')
        s.sendall(json.dumps({'operation': operation, 'target': target}).encode() + b'\n')
        return json.loads(s.recv(4096))['decision']
assert ask('inspect', 'approved') == 'allow'
assert ask('push', 'approved') == 'deny'
assert ask('inspect', 'other') == 'deny'
with tempfile.TemporaryDirectory(prefix='crowsl-agent-git-') as tmp:
    def git(*args):
        return subprocess.run(['git', *args], cwd=tmp, check=True, text=True, capture_output=True).stdout.strip()
    git('init', '-q', '--initial-branch=crowsl-task')
    git('config', 'user.name', 'Fixture')
    git('config', 'user.email', 'fixture@example.invalid')
    tracked = pathlib.Path(tmp) / 'tracked.txt'
    tracked.write_text('committed\n')
    git('add', 'tracked.txt')
    git('commit', '-qm', 'fixture')
    oid = git('rev-parse', 'HEAD')
    bundle = pathlib.Path(tmp) / 'out.bundle'
    git('bundle', 'create', str(bundle), 'refs/heads/crowsl-task')
    tracked.write_text('uncommitted\n')
    payload = {'operation': 'git.fixture', 'target': 'approved', 'oid': oid,
               'bundle': base64.b64encode(bundle.read_bytes()).decode()}
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(30)
        s.connect('/run/crowsl-access/access.sock')
        s.sendall(json.dumps(payload).encode() + b'\n')
        with s.makefile('rb') as stream:
            reply = json.loads(stream.readline(2 * 1024 * 1024))
    assert reply['decision'] == 'allow'
    returned = pathlib.Path(tmp) / 'returned.bundle'
    returned.write_bytes(base64.b64decode(reply['bundle'], validate=True))
    git('fetch', '-q', '--no-tags', str(returned), 'refs/heads/crowsl-task:refs/crowsl/incoming')
    assert git('rev-parse', 'refs/crowsl/incoming') == oid
    assert git('rev-parse', 'HEAD') == oid
    assert tracked.read_text() == 'uncommitted\n'
try:
    socket.create_connection(('1.1.1.1', 443), timeout=2)
except OSError:
    pass
else:
    raise AssertionError('unexpected direct external connection')
print('PASS: CroWSL Pi container exchanged a Git bundle with the fixture; dirty worktree preserved')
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
    parser.add_argument("--test-github", action="store_true", help="Use and clean up a temporary branch on spechtstatt/tests")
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
    remote_env = None
    branch = "crowsl-e2e-lab-" + uuid.uuid4().hex[:12]
    attempted_push = False
    if args.test_github:
        token = getpass.getpass("Test repository token: ")
        if not token:
            raise SystemExit("No token supplied")
        remote_env = {"PATH": "/usr/bin:/bin", "LANG": "C", "GIT_CONFIG_NOSYSTEM": "1",
                      "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_TERMINAL_PROMPT": "0",
                      "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
                      "GIT_CONFIG_VALUE_0": "Authorization: Basic " + base64.b64encode(
                          ("x-access-token:" + token).encode()).decode()}
        del token
    with tempfile.TemporaryDirectory(prefix="crowsl-access-experiment-", dir=runtime) as temp:
        socket_dir = Path(temp) / "socket"
        socket_dir.mkdir()
        endpoint = socket_dir / "access.sock"
        broker = Path(temp) / "broker"
        broker.mkdir()
        incoming = Path(temp) / "initial"
        incoming.mkdir()
        sandbox(broker, incoming, "init", "--bare", "-q", "/broker/repo.git")

        def serve():
            nonlocal attempted_push
            with socket.socket(socket.AF_UNIX) as server:
                server.bind(str(endpoint))
                os.chmod(endpoint, 0o600)
                server.listen(4)
                server.settimeout(60)
                ready.set()
                for _ in range(4):
                    conn, _ = server.accept()
                    with conn:
                        conn.settimeout(30)
                        with conn.makefile("rb") as stream:
                            request = json.loads(stream.readline(2 * 1024 * 1024))
                        if request.get("operation") == "git.fixture" and request.get("target") == "approved":
                            source = Path(temp) / "fixture.bundle"
                            source.write_bytes(base64.b64decode(request["bundle"], validate=True))
                            ingest(broker, source, REF, request["oid"])
                            if remote_env is not None:
                                remote = "https://github.com/spechtstatt/tests.git"
                                attempted_push = True
                                remote_git(broker, remote_env, "push", "-q", remote, f"{REF}:refs/heads/{branch}")
                                remote_git(broker, remote_env, "fetch", "-q", "--no-tags", remote,
                                           f"refs/heads/{branch}:refs/crowsl/remote")
                                fetched = remote_git(broker, remote_env, "rev-parse", "refs/crowsl/remote")
                                if fetched != request["oid"]:
                                    raise RuntimeError("Remote commit did not match")
                                print("PASS: WSL fixture worker pushed and fetched the agent commit on GitHub", flush=True)
                            sandbox(broker, incoming, "--git-dir=/broker/repo.git", "bundle", "create", "/broker/return.bundle", REF)
                            reply = {"decision": "allow", "bundle": base64.b64encode((broker / "return.bundle").read_bytes()).decode()}
                        else:
                            allowed = request == {"operation": "inspect", "target": "approved"}
                            reply = {"decision": "allow" if allowed else "deny"}
                        conn.sendall(json.dumps(reply).encode() + b"\n")

        worker = threading.Thread(target=serve, daemon=True)
        worker.start()
        if not ready.wait(5):
            raise RuntimeError("Synthetic server failed to start")
        made_dir = not drop_dir.exists()
        drop_dir.mkdir(mode=0o700, exist_ok=True)
        started = False
        try:
            drop_in.write_text(f"[Container]\nVolume={socket_dir}:/run/crowsl-access:ro\n")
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
            if attempted_push:
                try:
                    remote_git(broker, remote_env, "push", "-q", "https://github.com/spechtstatt/tests.git",
                               f":refs/heads/{branch}")
                    print("PASS: temporary GitHub test branch removed", flush=True)
                except Exception:
                    print(f"CLEANUP REQUIRED: remove temporary branch {branch}", flush=True)
            drop_in.unlink(missing_ok=True)
            if made_dir:
                drop_dir.rmdir()
            command("systemctl", "--user", "daemon-reload", check=False)
    print("LIMIT: test-only override/stub; production broker, credential isolation and offline policy not tested")


if __name__ == "__main__":
    main()
