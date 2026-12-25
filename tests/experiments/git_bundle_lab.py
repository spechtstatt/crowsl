#!/usr/bin/env python3
"""Disposable Linux-only research fixture; this is not a production broker.

Run with python3 tests/experiments/git_bundle_lab.py. Requires git and bubblewrap
with user/network namespaces. All repositories and markers are temporary. This
examines one fixed-ref bundle path, not untrusted Git parser safety or production
authorization, and intentionally never accesses a real remote or credentials.
"""

import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile


REF = "refs/heads/crowsl-task"
MAX_BUNDLE = 2 * 1024 * 1024
BASE_ENV = {"PATH": "/usr/bin:/bin", "LANG": "C", "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_TERMINAL_PROMPT": "0"}


def run(args, *, cwd=None, env=None, ok=True):
    result = subprocess.run(args, cwd=cwd, env=env, text=True, capture_output=True, timeout=30)
    if ok and result.returncode:
        raise RuntimeError(f"{args[0]} failed: {result.stderr[-500:]}")
    return result


def git(*args, cwd=None):
    return run(["/usr/bin/git", *args], cwd=cwd, env=BASE_ENV).stdout.strip()


class Rejected(Exception):
    pass


def snapshot(source, target):
    """Copy a regular file, without following a final-component symlink."""
    try:
        fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as exc:
        raise Rejected("unreadable input") from exc
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BUNDLE:
            raise Rejected("invalid input size or type")
        data = stream.read(MAX_BUNDLE + 1)
        if len(data) > MAX_BUNDLE:
            raise Rejected("input too large")
    target.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def sandbox(broker, incoming, *args, ok=True):
    # This fixture deliberately provides no home, workspace or host network.
    command = ["/usr/bin/bwrap", "--die-with-parent", "--unshare-all",
               "--ro-bind", "/usr", "/usr", "--ro-bind", "/lib", "/lib",
               "--ro-bind", "/lib64", "/lib64", "--proc", "/proc", "--dev", "/dev",
               "--tmpfs", "/tmp", "--bind", str(broker), "/broker",
               "--ro-bind", str(incoming), "/incoming", "--chdir", "/tmp",
               "--setenv", "HOME", "/tmp", "--", "/usr/bin/git",
               "-c", "core.hooksPath=/dev/null", "-c", "credential.helper=",
               *args]
    return run(command, env=BASE_ENV, ok=ok)


def ingest(broker, bundle, selected_ref, expected_oid):
    if selected_ref != REF or not re.fullmatch(r"[0-9a-f]{40}", expected_oid):
        raise Rejected("ref or object id not allowed")
    with tempfile.TemporaryDirectory(prefix="incoming-", dir=broker) as tmp:
        incoming = Path(tmp)
        snapshot(bundle, incoming / "input.bundle")
        result = sandbox(broker, incoming, "bundle", "list-heads", "/incoming/input.bundle", ok=False)
        if result.returncode:
            raise Rejected("invalid bundle")
        if result.stdout.strip().splitlines() != [f"{expected_oid} {REF}"]:
            raise Rejected("unexpected ref or stale object id")
        result = sandbox(broker, incoming, "--git-dir=/broker/repo.git", "bundle", "verify",
                         "/incoming/input.bundle", ok=False)
        if result.returncode:
            raise Rejected("unverifiable bundle")
        result = sandbox(broker, incoming, "--git-dir=/broker/repo.git", "-c", "protocol.file.allow=always",
                         "fetch", "--no-tags", "--no-recurse-submodules", "/incoming/input.bundle",
                         f"{REF}:{REF}", ok=False)
        if result.returncode:
            raise Rejected("fetch rejected")


def main():
    if not shutil.which("bwrap"):
        raise SystemExit("SKIP: bubblewrap missing")
    with tempfile.TemporaryDirectory(prefix="crowsl-git-poc-") as temp:
        root = Path(temp)
        agent = root / "agent"
        broker = root / "broker"
        agent.mkdir()
        broker.mkdir()
        git("init", "-q", "--initial-branch=crowsl-task", str(agent))
        git("config", "user.name", "Fixture", cwd=agent)
        git("config", "user.email", "fixture@example.invalid", cwd=agent)
        (agent / "tracked.txt").write_text("initial\n")
        git("add", "tracked.txt", cwd=agent)
        git("commit", "-qm", "initial", cwd=agent)
        expected = git("rev-parse", "HEAD", cwd=agent)
        receiver = root / "receiver"
        git("clone", "-q", "--no-hardlinks", str(agent), str(receiver))
        (receiver / "tracked.txt").write_text("uncommitted change\n")
        (receiver / "untracked.txt").write_text("preserve\n")

        (agent / "tracked.txt").write_text("next commit\n")
        git("commit", "-qam", "next", cwd=agent)
        selected = git("rev-parse", "HEAD", cwd=agent)
        bundle = root / "selected.bundle"
        git("bundle", "create", str(bundle), REF, cwd=agent)
        git("branch", "extra", cwd=agent)
        extra = root / "extra.bundle"
        git("bundle", "create", str(extra), REF, "refs/heads/extra", cwd=agent)

        # A broker must never execute commands from this agent-controlled config/hook.
        marker = root / "agent-config-executed"
        hooks = agent / "bad-hooks"
        hooks.mkdir()
        hook = hooks / "reference-transaction"
        hook.write_text(f"#!/bin/sh\ntouch '{marker}'\n")
        hook.chmod(0o755)
        git("config", "core.hooksPath", str(hooks), cwd=agent)
        git("config", "credential.helper", f"!touch '{marker}'", cwd=agent)
        git("config", "core.fsmonitor", f"touch '{marker}'", cwd=agent)

        incoming = root / "empty"
        incoming.mkdir()
        sandbox(broker, incoming, "init", "--bare", "-q", "/broker/repo.git")
        ingest(broker, bundle, REF, selected)
        actual = sandbox(broker, incoming, "--git-dir=/broker/repo.git", "rev-parse", REF).stdout.strip()
        assert actual == selected and not marker.exists()
        print("PASS: isolated worker imported only the selected commit; agent config/hook marker absent")

        bad_inputs = [(extra, REF, selected), (bundle, REF, expected),
                      (bundle, "refs/heads/*", selected), (bundle, "--upload-pack=bad", selected)]
        link = root / "link.bundle"
        link.symlink_to(bundle)
        bad_inputs.append((link, REF, selected))
        truncated = root / "truncated.bundle"
        truncated.write_bytes(b"not a git bundle\n")
        bad_inputs.append((truncated, REF, selected))
        oversized = root / "oversized.bundle"
        oversized.write_bytes(b"x" * (MAX_BUNDLE + 1))
        bad_inputs.append((oversized, REF, selected))
        for path, ref, oid in bad_inputs:
            try:
                ingest(broker, path, ref, oid)
            except Rejected:
                continue
            raise AssertionError(f"unexpectedly accepted {path.name} {ref}")
        assert sandbox(broker, incoming, "--git-dir=/broker/repo.git", "rev-parse", REF).stdout.strip() == selected
        assert not marker.exists()
        print(f"PASS: {len(bad_inputs)} invalid, stale, unexpected, symlink or oversized requests rejected")

        sandbox(broker, incoming, "--git-dir=/broker/repo.git", "bundle", "create", "/broker/return.bundle", REF)
        git("fetch", "-q", "--no-tags", str(broker / "return.bundle"), f"{REF}:refs/crowsl/incoming", cwd=receiver)
        assert git("rev-parse", "refs/crowsl/incoming", cwd=receiver) == selected
        assert git("rev-parse", "HEAD", cwd=receiver) == expected
        assert (receiver / "tracked.txt").read_text() == "uncommitted change\n"
        assert (receiver / "untracked.txt").read_text() == "preserve\n"
        print("PASS: return bundle updated an explicit incoming ref; dirty working tree preserved")

        # /host-only is not mounted into this worker; no shared host filesystem by design.
        check = run(["/usr/bin/bwrap", "--unshare-all", "--ro-bind", "/usr", "/usr",
                     "--ro-bind", "/lib", "/lib", "--ro-bind", "/lib64", "/lib64",
                     "--proc", "/proc", "--dev", "/dev", "--", "/usr/bin/test", "!", "-e", temp],
                    env=BASE_ENV, ok=False)
        assert check.returncode == 0
        print("PASS: worker cannot see the fixture's host path")
        print("LIMIT: research fixture only; no live remote, real credential, endpoint or CroWSL container")


if __name__ == "__main__":
    main()
