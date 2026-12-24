#!/usr/bin/env python3
"""Per-instance access broker service entry point.

This process binds the instance socket and validates against CroWSL's saved
profile on every request. Git operations use a separately isolated worker.
"""

from __future__ import annotations

import argparse
import os
import re
import shlex
import signal
import stat
import sys
import threading
from pathlib import Path

import access_broker
import access_cli
import access_handler
import access_state

_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,62}$")


def trusted_profile(instance_dir: Path, instance: str) -> str:
    """Read only the persisted network value; never accept it from a request."""
    if not _NAME.fullmatch(instance):
        raise ValueError("invalid instance name")
    path = instance_dir / f"{instance}.conf"
    if path.is_symlink() or not path.is_file():
        raise ValueError("instance definition is unavailable")
    profiles = []
    for line in path.read_text(encoding="utf-8").splitlines():
        match = re.fullmatch(r"\s*INSTANCE_NETWORK\s*=\s*(.*?)\s*", line)
        if match:
            try:
                values = shlex.split(match.group(1), comments=True, posix=True)
            except ValueError as exc:
                raise ValueError("instance network profile is malformed") from exc
            if len(values) != 1 or not _NAME.fullmatch(values[0]):
                raise ValueError("instance network profile is invalid")
            profiles.append(values[0])
    if len(profiles) != 1:
        raise ValueError("instance has no valid network profile")
    if profiles[0] in ("offline", "unrestricted"):
        raise ValueError("access broker requires a restricted network profile")
    return profiles[0]


def active_access_enabled(state: access_state.AccessState, instance: str,
                          profile: str) -> bool:
    """Return true only for an explicitly applied, enabled, online snapshot."""
    if profile in ("offline", "unrestricted"):
        return False
    snapshot = state.load_active(instance, trusted_network_profile=profile)
    return snapshot["enabled"] is True and bool(snapshot["operations"])


def worker_image_id(state_root: Path) -> str:
    """Read the private image identity created by explicit access setup."""
    path = state_root.parent / "access-worker-image-id"
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_mode & 0o077):
                raise ValueError("access worker identity is not private")
            value = stream.read(80).decode("ascii").strip()
    except (OSError, UnicodeError) as exc:
        raise ValueError("access worker is not set up; run crowsl access setup") from exc
    if not re.fullmatch(r"[0-9a-f]{64}", value):
        raise ValueError("access worker identity is malformed")
    return "sha256:" + value


def run(state_root: Path, instance_dir: Path, runtime_dir: Path, instance: str) -> int:
    if not _NAME.fullmatch(instance):
        raise ValueError("invalid instance name")
    state = access_state.AccessState(state_root)
    profile_callback = lambda name: trusted_profile(instance_dir, name)
    # Refuse startup if applied permission is absent, malformed, or offline.
    profile = profile_callback(instance)
    if not active_access_enabled(state, instance, profile):
        return 0
    os.environ["CROWSL_ACCESS_WORKER_IMAGE_ID"] = worker_image_id(state_root)
    handler = access_handler.GitOperationHandler(access_cli.read_credential,
                                                 credential_root=state_root)
    broker = access_broker.AccessBroker(runtime_dir, instance, state,
                                        profile_callback, handler)
    broker.start()
    stopping = threading.Event()

    def stop(_signum, _frame):
        stopping.set()
        broker.close()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        broker.serve_forever()
    finally:
        broker.close()
    return 0


def check_enabled(state_root: Path, instance_dir: Path, instance: str) -> bool:
    try:
        profile = trusted_profile(instance_dir, instance)
        return active_access_enabled(access_state.AccessState(state_root), instance, profile)
    except (OSError, ValueError):
        # Absence and malformed state both mean no endpoint mount.
        return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path, help="access state root")
    parser.add_argument("--instance-dir", required=True, type=Path)
    parser.add_argument("--runtime", required=True, type=Path)
    parser.add_argument("--instance", required=True)
    parser.add_argument("--check-enabled", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.check_enabled:
            return 0 if check_enabled(args.root, args.instance_dir, args.instance) else 1
        return run(args.root, args.instance_dir, args.runtime, args.instance)
    except Exception as exc:
        print(f"crowsl access service: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
