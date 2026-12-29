#!/usr/bin/env python3
"""Configuration and inspection CLI for experimental access policy and credentials."""

from __future__ import annotations

import argparse
import getpass
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile

import access_policy
import access_state

NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,62}$")


class CliError(ValueError):
    pass


def _name(value: str) -> str:
    if not isinstance(value, str) or not NAME.fullmatch(value):
        raise CliError("invalid target name")
    return value


def _credential_dir(root: Path, *, create: bool) -> Path:
    if root.is_symlink():
        raise CliError("access state root must not be a symlink")
    if create:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not root.is_dir():
        raise CliError("access state root is not a directory")
    directory = root / "credentials"
    if directory.is_symlink():
        raise CliError("credential directory must not be a symlink")
    if create:
        directory.mkdir(mode=0o700, exist_ok=True)
    if not directory.is_dir():
        raise CliError("credential directory is not a directory")
    _private(directory, directory=True)
    return directory


def _private(path: Path, *, directory: bool = False) -> None:
    info = path.stat(follow_symlinks=False)
    expected = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
    if not expected:
        raise CliError("credential path has an unexpected file type")
    if os.name != "nt" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
        raise CliError("credentials must be owned by this user and private")


def _target_url(value: str) -> str:
    try:
        compiled = access_policy.compile_policy({
            "version": 2, "instance": "credential", "enabled": True,
            "network": "restricted", "targets": {"target": value},
            "operations": {"rest.request": ["target"]},
        }, trusted_network_profile="restricted")
    except access_policy.PolicyError as exc:
        raise CliError(str(exc)) from exc
    return compiled["targets"]["target"]


def _add_grant(root: Path, instance: str, target: str, url: str,
               *, fetch: bool, push: bool, rest: bool = False) -> dict:
    """Merge target-level tool grants under the configured policy lock."""
    target = _name(target)
    if rest and (fetch or push):
        raise CliError("REST access cannot be combined with Git fetch or push")
    if not fetch and not push and not rest:
        raise CliError("grant at least one operation with --fetch or --push, or select REST")
    url = _target_url(url)
    operations = {}
    if fetch:
        operations["git.fetch"] = [target]
    if push:
        operations["git.push"] = [target]
    if rest:
        operations["rest.request"] = [target]
    try:
        addition = access_policy.compile_policy({
            "version": 2, "instance": instance, "enabled": True,
            "network": "restricted", "targets": {target: url},
            "operations": operations,
        }, trusted_network_profile="restricted")
    except access_policy.PolicyError as exc:
        raise CliError(str(exc)) from exc

    state = access_state.AccessState(root)
    with state._instance_lock(instance):
        configured_path = root / "configured" / f"{instance}.json"
        if configured_path.exists() or configured_path.is_symlink():
            configured = state.load_configured(instance)
        else:
            configured = {"version": 2, "instance": instance, "enabled": False,
                          "targets": {}, "operations": {}}
        existing_url = configured["targets"].get(target)
        if existing_url is not None and existing_url != addition["targets"][target]:
            raise CliError(f"target {target} already uses a different URL; use crowsl access configure to replace all grants")

        configured["enabled"] = True
        configured["targets"][target] = addition["targets"][target]
        for operation, targets in addition["operations"].items():
            granted_targets = configured["operations"].setdefault(operation, [])
            if target not in granted_targets:
                granted_targets.append(target)
        try:
            compiled = access_policy.compile_policy({**configured, "network": "restricted"},
                                                    trusted_network_profile="restricted")
        except access_policy.PolicyError as exc:
            raise CliError(str(exc)) from exc
        saved = {key: compiled[key] for key in access_state.CONFIGURED_KEYS}
        state._write("configured", instance, saved)
    return saved


def read_credential(root: str | os.PathLike, target: str, expected_url: str) -> tuple[str, str]:
    """Return a validated credential record for trusted broker code."""
    target = _name(target)
    expected_url = _target_url(expected_url)
    path = _credential_dir(Path(root), create=False) / f"{target}.json"
    if path.is_symlink():
        raise CliError("credential file must not be a symlink")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(path, flags)
        with os.fdopen(descriptor, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or (os.name != "nt" and
                    (info.st_uid != os.getuid() or info.st_mode & 0o077)):
                raise CliError("credentials must be owned by this user and private")
            raw = stream.read(65537)
    except CliError:
        raise
    except OSError as exc:
        raise CliError("credential is missing or unreadable") from exc
    if len(raw) > 65536:
        raise CliError("credential file is too large")
    try:
        value = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CliError("credential file is malformed") from exc
    if (not isinstance(value, dict) or set(value) != {"username", "token", "url"} or
            value.get("url") != expected_url or
            not all(isinstance(value[k], str) and value[k] for k in value)):
        raise CliError("credential file is malformed")
    return value["username"], value["token"]


def _write_credential(root: Path, target: str, url: str, username: str, token: str) -> None:
    target = _name(target)
    url = _target_url(url)
    if not username or "\n" in username or "\r" in username or not token or "\n" in token or "\r" in token:
        raise CliError("username and token must be non-empty single-line values")
    directory = _credential_dir(root, create=True)
    path = directory / f"{target}.json"
    if path.is_symlink():
        raise CliError("credential file must not be a symlink")
    if path.exists():
        _private(path)
    descriptor, temporary = tempfile.mkstemp(prefix=".credential-", dir=directory)
    try:
        if os.name != "nt":
            os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump({"username": username, "token": token, "url": url}, stream, ensure_ascii=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except BaseException:
        try:
            os.close(descriptor)
        except OSError:
            pass
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def _print_snapshot(label: str, value: dict | None) -> None:
    print(f"{label}: {'not configured' if value is None else json.dumps(value, indent=2, sort_keys=True)}")


def _show_active_snapshot(state: access_state.AccessState, instance: str,
                          current_profile: str) -> tuple[str, dict]:
    """Display an offline invalidation sentinel without authorizing it."""
    snapshot = state._read("active", instance)
    if snapshot.get("instance") != instance:
        raise CliError("active policy instance does not match its path")
    saved_profile = snapshot.get("network")
    if saved_profile == "offline" and current_profile != "offline":
        try:
            validated = access_policy.compile_policy(snapshot,
                                                     trusted_network_profile="offline")
        except access_policy.PolicyError as exc:
            raise CliError(str(exc)) from exc
        return (f"Saved active policy (not active for current profile {current_profile})",
                validated)
    return "Active policy", state.load_active(instance,
                                              trusted_network_profile=current_profile)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path, help="private access state directory")
    sub = parser.add_subparsers(dest="command", required=True)
    show = sub.add_parser("show", help="inspect configured and active policy")
    show.add_argument("instance")
    configure = sub.add_parser("configure", help="save policy intent without applying it")
    configure.add_argument("instance")
    configure.add_argument("--file", required=True, type=Path)
    grant = sub.add_parser("grant", help="add target tool access without replacing other grants")
    grant.add_argument("instance")
    grant.add_argument("--target", required=True)
    grant.add_argument("--url", required=True, help="exact HTTPS repository URL")
    grant.add_argument("--fetch", action="store_true")
    grant.add_argument("--push", action="store_true")
    grant.add_argument("--rest", action="store_true")
    apply = sub.add_parser("apply", help="apply saved policy for a trusted network profile")
    apply.add_argument("instance")
    credential = sub.add_parser("credential", help="manage private target credentials")
    credential_sub = credential.add_subparsers(dest="action", required=True)
    credential_sub.add_parser("list", help="list target names only")
    set_parser = credential_sub.add_parser("set", help="save a target username and token")
    set_parser.add_argument("target")
    set_parser.add_argument("--url", required=True, help="exact configured HTTPS target URL")
    set_parser.add_argument("--username", required=True)
    remove = credential_sub.add_parser("remove", help="remove a target credential")
    remove.add_argument("target")
    args = parser.parse_args(argv)
    try:
        if args.command == "configure":
            try:
                document = json.loads(args.file.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise CliError("cannot read policy JSON file") from exc
            result = access_state.AccessState(args.root).configure(args.instance, document)
            print(f"Configured access policy for {result['instance']}; active policy was not changed.")
        elif args.command == "grant":
            result = _add_grant(args.root, args.instance, args.target, args.url,
                                fetch=args.fetch, push=args.push, rest=args.rest)
            print(f"Added grant to configured access policy for {result['instance']}; active policy was not changed.")
        elif args.command == "show":
            if not NAME.fullmatch(args.instance):
                raise CliError("invalid instance name")
            state = access_state.AccessState(args.root)
            configured = active = None
            active_label = "Active policy"
            config_path = args.root / "configured" / f"{args.instance}.json"
            if config_path.exists() or config_path.is_symlink():
                configured = state.load_configured(args.instance)
            active_path = args.root / "active" / f"{args.instance}.json"
            if active_path.exists() or active_path.is_symlink():
                profile = os.environ.get("CROWSL_TRUSTED_NETWORK_PROFILE", "")
                if not NAME.fullmatch(profile):
                    raise CliError("trusted instance network profile is missing")
                active_label, active = _show_active_snapshot(state, args.instance, profile)
            _print_snapshot("Configured policy", configured)
            _print_snapshot(active_label, active)
        elif args.command == "apply":
            profile = os.environ.get("CROWSL_TRUSTED_NETWORK_PROFILE", "")
            if not NAME.fullmatch(profile) or profile == "unrestricted":
                raise CliError("trusted instance network profile is missing")
            result = access_state.AccessState(args.root).apply_configured(
                args.instance, trusted_network_profile=profile)
            print(f"Applied access policy for {result['instance']} ({result['network']}).")
        elif args.action == "list":
            if not args.root.exists():
                print("")
                return 0
            directory = _credential_dir(args.root, create=False)
            names = sorted(path.stem for path in directory.glob("*.json") if NAME.fullmatch(path.stem))
            print("\n".join(names))
        elif args.action == "set":
            token = getpass.getpass("Token: ")
            _write_credential(args.root, args.target, args.url, args.username, token)
            print(f"Saved credential for target {args.target}.")
        elif args.action == "remove":
            target = _name(args.target)
            path = _credential_dir(args.root, create=False) / f"{target}.json"
            if path.is_symlink():
                raise CliError("credential file must not be a symlink")
            if not path.exists():
                raise CliError("credential is missing")
            _private(path)
            path.unlink()
            print(f"Removed credential for target {target}.")
    except (CliError, access_state.AccessStateError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
