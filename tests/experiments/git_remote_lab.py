#!/usr/bin/env python3
"""Opt-in disposable GitHub test, not a broker or a security test.

Run inside a disposable Linux/WSL environment with network access. The prompt
reads a test token without echo; it is passed only in the Git subprocess
environment and is not saved in Git config. Uses only spechtstatt/tests, creates
one uniquely named branch and attempts to remove that branch afterwards. Other
processes under the same OS user may be able to inspect process environments.
"""

import base64
import getpass
import os
from pathlib import Path
import subprocess
import tempfile
import uuid

from git_bundle_lab import REF, ingest, sandbox


def run(args, cwd, env):
    result = subprocess.run(args, cwd=cwd, env=env, text=True, capture_output=True, timeout=60)
    if result.returncode:
        # Output can include HTTP diagnostics. Never print environment or Git stderr.
        raise RuntimeError(f"{args[0]} {args[1]} failed (exit {result.returncode})")
    return result.stdout.strip()


def remote_git(broker, env, *args):
    # This worker deliberately has network access for the GitHub experiment.
    # Its credentials are in its environment, not argv or repository config.
    command = ["/usr/bin/bwrap", "--die-with-parent", "--unshare-all", "--share-net",
               "--ro-bind", "/usr", "/usr", "--ro-bind", "/lib", "/lib",
               "--ro-bind", "/lib64", "/lib64", "--proc", "/proc", "--dev", "/dev",
               "--tmpfs", "/tmp", "--dir", "/etc", "--ro-bind", "/etc/ssl", "/etc/ssl",
               "--ro-bind", "/etc/resolv.conf", "/etc/resolv.conf",
               "--ro-bind", "/etc/hosts", "/etc/hosts",
               "--ro-bind", "/etc/nsswitch.conf", "/etc/nsswitch.conf",
               "--bind", str(broker), "/broker", "--chdir", "/tmp", "--setenv", "HOME", "/tmp",
               "--", "/usr/bin/git", "-c", "core.hooksPath=/dev/null", "-c", "credential.helper=",
               "--git-dir=/broker/repo.git", *args]
    return run(command, broker, env)


def main():
    token = getpass.getpass("Test repository token: ")
    if not token:
        raise SystemExit("No token supplied")
    env = {"PATH": "/usr/bin:/bin", "LANG": "C", "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_TERMINAL_PROMPT": "0",
           "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
           "GIT_CONFIG_VALUE_0": "Authorization: Basic " + base64.b64encode(
               ("x-access-token:" + token).encode()).decode()}
    del token
    branch = "crowsl-wsl-lab-" + uuid.uuid4().hex[:12]
    remote = "https://github.com/spechtstatt/tests.git"
    pushed = False
    with tempfile.TemporaryDirectory(prefix="crowsl-git-remote-") as temp:
        root = Path(temp)
        broker = root / "broker"
        broker.mkdir()
        agent = root / "agent"
        run(["git", "init", "-q", "--initial-branch=crowsl-task", str(agent)], root, env)
        run(["git", "config", "user.name", "CroWSL lab"], agent, env)
        run(["git", "config", "user.email", "crowsl-test@example.invalid"], agent, env)
        (agent / "crowsl-lab.txt").write_text("Temporary WSL broker transport fixture.\n")
        run(["git", "add", "crowsl-lab.txt"], agent, env)
        run(["git", "commit", "-qm", "Temporary WSL broker fixture"], agent, env)
        oid = run(["git", "rev-parse", "HEAD"], agent, env)
        bundle = root / "input.bundle"
        run(["git", "bundle", "create", str(bundle), REF], agent, env)
        incoming = root / "incoming"
        incoming.mkdir()
        sandbox(broker, incoming, "init", "--bare", "-q", "/broker/repo.git")
        ingest(broker, bundle, REF, oid)
        # Network access and secret-bearing workers are an independent trust boundary.
        try:
            remote_git(broker, env, "ls-remote", remote)
            print("PASS: isolated WSL worker authenticated remote read", flush=True)
            pushed = True
            remote_git(broker, env, "push", "-q", remote, f"{REF}:refs/heads/{branch}")
            print("PASS: isolated worker pushed selected commit to temporary branch", flush=True)
            remote_git(broker, env, "fetch", "-q", "--no-tags", remote,
                       f"refs/heads/{branch}:refs/crowsl/remote")
            fetched = remote_git(broker, env, "rev-parse", "refs/crowsl/remote")
            if fetched != oid:
                raise RuntimeError("remote commit differs")
            print("PASS: WSL fetched the temporary branch with matching commit ID", flush=True)
        finally:
            if pushed:
                try:
                    remote_git(broker, env, "push", "-q", remote, f":refs/heads/{branch}")
                    print("PASS: temporary remote branch removed", flush=True)
                except Exception:
                    print(f"CLEANUP REQUIRED: remove temporary branch {branch}", flush=True)
    print("LIMIT: no CroWSL endpoint, policy or real agent tested; shared-user isolation is unverified", flush=True)


if __name__ == "__main__":
    main()
