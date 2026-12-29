#!/usr/bin/env python3
"""Per-instance WSL-side access service entry point.

This process binds the instance socket and validates against CroWSL's saved
profile on every request. Git operations use a clean temporary Git directory
and the instance's trusted workspace, without a Podman worker per subprocess.
"""

from __future__ import annotations

import argparse
import re
import shlex
import signal
import sys
import threading
from pathlib import Path

import access_broker
import access_cli
import access_handler
import access_rest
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


def trusted_workspace(instance_dir: Path, workspace_root: Path, instance: str) -> Path:
    """Resolve the instance's workspace from CroWSL state and confine it to its root."""
    if not _NAME.fullmatch(instance):
        raise ValueError("invalid instance name")
    path = instance_dir / f"{instance}.conf"
    if path.is_symlink() or not path.is_file():
        raise ValueError("instance definition is unavailable")
    workspaces = []
    for line in path.read_text(encoding="utf-8").splitlines():
        match = re.fullmatch(r"\s*INSTANCE_WORKSPACE\s*=\s*(.*?)\s*", line)
        if match:
            try:
                values = shlex.split(match.group(1), comments=True, posix=True)
            except ValueError as exc:
                raise ValueError("instance workspace is malformed") from exc
            if len(values) != 1 or not Path(values[0]).is_absolute():
                raise ValueError("instance workspace is invalid")
            workspaces.append(values[0])
    if len(workspaces) != 1:
        raise ValueError("instance has no valid workspace")
    root = workspace_root.resolve(strict=True)
    workspace = Path(workspaces[0]).resolve(strict=True)
    try:
        workspace.relative_to(root)
    except ValueError as exc:
        raise ValueError("instance workspace escapes the configured workspace root") from exc
    if not workspace.is_dir():
        raise ValueError("instance workspace is unavailable")
    return workspace


def run_host(state_root: Path, instance_dir: Path, workspace_root: Path,
             runtime_dir: Path) -> int:
    """Serve every currently enabled instance from one shared WSL process."""
    state = access_state.AccessState(state_root)
    names = sorted(path.stem for path in instance_dir.glob("*.conf")
                   if _NAME.fullmatch(path.stem) and check_enabled(state_root, instance_dir, path.stem))
    if not names:
        return 0
    operation_lock = threading.Lock()
    git_handler = access_handler.GitOperationHandler(
        access_cli.read_credential, credential_root=state_root,
        workspace_for_instance=lambda name: trusted_workspace(instance_dir, workspace_root, name),
        workspace_root=workspace_root)
    rest_handler = access_rest.RestOperationHandler(access_cli.read_credential)

    def serialized_handler(request, target_url, payload):
        with operation_lock:
            if request.get("operation") == "rest.request":
                return rest_handler(request, target_url, payload)
            return git_handler(request, target_url, payload)

    brokers = []
    threads = []
    try:
        for name in names:
            broker = access_broker.AccessBroker(
                runtime_dir, name, state,
                lambda instance: trusted_profile(instance_dir, instance), serialized_handler)
            broker.start()
            brokers.append(broker)
        stopping = threading.Event()

        def stop(_signum, _frame):
            stopping.set()
            for broker in brokers:
                broker.close()

        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)
        for broker in brokers:
            thread = threading.Thread(target=broker.serve_forever, daemon=True)
            thread.start()
            threads.append(thread)
        stopping.wait()
        return 0
    finally:
        for broker in brokers:
            broker.close()
        for thread in threads:
            thread.join(timeout=2)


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
    parser.add_argument("--workspace-root", type=Path)
    parser.add_argument("--runtime", required=True, type=Path)
    parser.add_argument("--instance")
    parser.add_argument("--all-enabled", action="store_true")
    parser.add_argument("--check-enabled", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.check_enabled:
            return 0 if check_enabled(args.root, args.instance_dir, args.instance) else 1
        if args.workspace_root is None:
            parser.error("--workspace-root is required when starting the access service")
        if not args.all_enabled or args.instance is not None:
            parser.error("the shared access service requires --all-enabled and no --instance")
        return run_host(args.root, args.instance_dir, args.workspace_root, args.runtime)
    except Exception as exc:
        print(f"crowsl access service: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
