#!/usr/bin/env python3
"""Private configured and explicitly applied access-policy snapshots.

Configured policy stores intent without a network profile. Active policy is
compiled only by :meth:`AccessState.apply_configured`, using a profile supplied
by trusted CroWSL instance state. The CLI applies grants explicitly; the service
loads the active snapshot for each request.
Configure and apply serialize with a private per-instance POSIX flock; mutating
calls fail closed where flock is unavailable. Reads may observe either complete
file version around an atomic replacement.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import stat
import sys
import tempfile

import access_policy

try:
    import fcntl
except ImportError:  # Windows has no POSIX flock; mutating calls fail closed there.
    fcntl = None


CONFIGURED_KEYS = {"version", "instance", "enabled", "targets", "operations"}
MAX_STATE_BYTES = 1_048_576


class AccessStateError(ValueError):
    """Configured or active access state is unsafe or invalid."""


def _unique_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise AccessStateError("access state contains a duplicate JSON key")
        value[key] = item
    return value


def _reject_constant(_value):
    raise AccessStateError("access state contains a non-standard JSON number")


def _valid_instance(instance: str) -> str:
    # Reuse the policy compiler's strict instance-name check without accepting
    # any path component from the caller as a filesystem path.
    try:
        access_policy.compile_policy({
            "version": 1,
            "instance": instance,
            "enabled": False,
            "network": "restricted",
            "targets": {},
            "operations": {},
        }, trusted_network_profile="restricted")
    except access_policy.PolicyError as exc:
        raise AccessStateError("invalid instance name") from exc
    return instance


def _configured_policy(instance: str, document: object) -> dict:
    if not isinstance(document, dict):
        raise AccessStateError("configured policy must be an object")
    unknown = set(document) - CONFIGURED_KEYS
    missing = CONFIGURED_KEYS - set(document)
    if unknown:
        raise AccessStateError("configured policy contains unknown keys")
    if missing:
        raise AccessStateError("configured policy is missing required keys")
    if document["instance"] != instance:
        raise AccessStateError("configured policy instance does not match its path")
    # The configured layer has no authority over network state. The online
    # placeholder is used only for structural validation and is never persisted.
    try:
        compiled = access_policy.compile_policy({**document, "network": "restricted"},
                                                trusted_network_profile="restricted")
    except access_policy.PolicyError as exc:
        raise AccessStateError(str(exc)) from exc
    return {key: compiled[key] for key in CONFIGURED_KEYS}


class AccessState:
    """Manage private per-instance config and active JSON snapshots."""

    def __init__(self, root: str | os.PathLike):
        self.root = Path(root)

    def _directory(self, layer: str, *, create: bool) -> Path:
        if layer not in ("configured", "active", "locks"):
            raise AccessStateError("invalid access state layer")
        root = self.root
        if root.is_symlink():
            raise AccessStateError("access state root must not be a symlink")
        if create:
            root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not root.is_dir():
            raise AccessStateError("access state root is not a directory")
        self._check_private(root, is_directory=True)
        directory = root / layer
        if directory.is_symlink():
            raise AccessStateError("access state directory must not be a symlink")
        if create:
            directory.mkdir(mode=0o700, exist_ok=True)
        if not directory.is_dir():
            raise AccessStateError("access state directory is not a directory")
        self._check_private(directory, is_directory=True)
        return directory

    @staticmethod
    def _check_private_info(info: os.stat_result, *, is_directory: bool) -> None:
        expected = stat.S_ISDIR(info.st_mode) if is_directory else stat.S_ISREG(info.st_mode)
        if not expected:
            raise AccessStateError("access state path has an unexpected file type")
        if os.name != "nt":
            if info.st_uid != os.getuid():
                raise AccessStateError("access state is not owned by the current user")
            if info.st_mode & 0o077:
                raise AccessStateError("access state permissions must be private to the current user")

    @classmethod
    def _check_private(cls, path: Path, *, is_directory: bool) -> None:
        cls._check_private_info(path.stat(follow_symlinks=False), is_directory=is_directory)

    def _path(self, layer: str, instance: str, *, create: bool) -> Path:
        instance = _valid_instance(instance)
        return self._directory(layer, create=create) / f"{instance}.json"

    @contextmanager
    def _instance_lock(self, instance: str):
        """Hold an inter-process lock or fail closed if POSIX flock is absent."""
        instance = _valid_instance(instance)
        if fcntl is None:
            raise AccessStateError("cross-process access-state locking is unavailable")
        directory = self._directory("locks", create=True)
        path = directory / f"{instance}.lock"
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
        try:
            descriptor = os.open(path, flags, 0o600)
        except OSError as exc:
            raise AccessStateError("cannot open private access-state lock") from exc
        try:
            self._check_private_info(os.fstat(descriptor), is_directory=False)
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX)
            except OSError as exc:
                raise AccessStateError("cannot acquire access-state lock") from exc
            try:
                yield
            finally:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
        finally:
            os.close(descriptor)

    def _read(self, layer: str, instance: str) -> dict:
        path = self._path(layer, instance, create=False)
        if path.is_symlink():
            raise AccessStateError("access state file must not be a symlink")
        try:
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
            descriptor = os.open(path, flags)
            with os.fdopen(descriptor, "rb") as stream:
                self._check_private_info(os.fstat(stream.fileno()), is_directory=False)
                raw = stream.read(MAX_STATE_BYTES + 1)
            if len(raw) > MAX_STATE_BYTES:
                raise AccessStateError("access state file exceeds the maximum size")
            value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object,
                               parse_constant=_reject_constant)
        except AccessStateError:
            raise
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
            raise AccessStateError("access state file is unreadable or malformed") from exc
        if not isinstance(value, dict):
            raise AccessStateError("access state file must contain a JSON object")
        return value

    def _write(self, layer: str, instance: str, document: dict) -> None:
        directory = self._directory(layer, create=True)
        path = directory / f"{_valid_instance(instance)}.json"
        if path.is_symlink():
            raise AccessStateError("access state file must not be a symlink")
        if path.exists():
            self._check_private(path, is_directory=False)
        encoded = (json.dumps(document, sort_keys=True, indent=2, ensure_ascii=True,
                              allow_nan=False) + "\n").encode("ascii")
        descriptor, temporary_name = tempfile.mkstemp(prefix=".access-state-", dir=directory)
        temporary = Path(temporary_name)
        try:
            if os.name != "nt":
                os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(encoded)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
            if os.name != "nt":
                directory_fd = os.open(directory, os.O_RDONLY)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
        except BaseException:
            try:
                os.close(descriptor)
            except OSError:
                pass
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass
            raise

    def load_configured(self, instance: str) -> dict:
        instance = _valid_instance(instance)
        return _configured_policy(instance, self._read("configured", instance))

    def configure(self, instance: str, document: object) -> dict:
        """Validate and save configured intent without changing active access."""
        instance = _valid_instance(instance)
        configured = _configured_policy(instance, document)
        with self._instance_lock(instance):
            path = self._directory("configured", create=True) / f"{instance}.json"
            if path.exists() or path.is_symlink():
                self.load_configured(instance)
            self._write("configured", instance, configured)
            return configured

    def apply_configured(self, instance: str, *, trusted_network_profile: str) -> dict:
        """Explicitly compile configured intent into the active snapshot.

        For an offline instance, write a disabled empty active policy and leave
        configured grants intact. This method does not run during ordinary start.
        """
        instance = _valid_instance(instance)
        with self._instance_lock(instance):
            configured = self.load_configured(instance)
            active_path = self._directory("active", create=True) / f"{instance}.json"
            if active_path.exists() or active_path.is_symlink():
                prior_active = self._read("active", instance)
                if prior_active.get("instance") != instance:
                    raise AccessStateError("active policy instance does not match its path")
                try:
                    # The prior snapshot may name a previous trusted profile, so
                    # validate its internal shape before replacing it separately.
                    access_policy.compile_policy(prior_active,
                                                 trusted_network_profile=prior_active.get("network"))
                except access_policy.PolicyError as exc:
                    raise AccessStateError(str(exc)) from exc
            if trusted_network_profile == "offline":
                source = {"version": 1, "instance": instance, "enabled": False,
                          "network": "offline", "targets": {}, "operations": {}}
            else:
                source = {**configured, "network": trusted_network_profile}
            try:
                active = access_policy.compile_policy(source,
                                                      trusted_network_profile=trusted_network_profile)
            except access_policy.PolicyError as exc:
                raise AccessStateError(str(exc)) from exc
            self._write("active", instance, active)
            return active

    def invalidate_active(self, instance: str) -> dict:
        """Revoke the current snapshot before a saved instance profile changes.

        The offline sentinel cannot become valid again if the instance later
        returns to its former online profile. Configured grants are left intact
        and require a separate explicit apply to become active again.
        """
        instance = _valid_instance(instance)
        disabled = {"version": 1, "instance": instance, "enabled": False,
                    "network": "offline", "targets": {}, "operations": {}}
        active_path = self.root / "active" / f"{instance}.json"
        try:
            root_info = self.root.lstat()
        except FileNotFoundError:
            return disabled
        if stat.S_ISLNK(root_info.st_mode) or not stat.S_ISDIR(root_info.st_mode):
            raise AccessStateError("access state root is not a safe directory")
        try:
            active_dir_info = active_path.parent.lstat()
        except FileNotFoundError:
            return disabled
        if stat.S_ISLNK(active_dir_info.st_mode) or not stat.S_ISDIR(active_dir_info.st_mode):
            raise AccessStateError("active access directory is not a safe directory")
        try:
            active_path.lstat()
        except FileNotFoundError:
            return disabled
        with self._instance_lock(instance):
            self._write("active", instance, disabled)
        return disabled

    def load_active(self, instance: str, *, trusted_network_profile: str) -> dict:
        instance = _valid_instance(instance)
        active = self._read("active", instance)
        if active.get("instance") != instance:
            raise AccessStateError("active policy instance does not match its path")
        try:
            return access_policy.compile_policy(active,
                                                trusted_network_profile=trusted_network_profile)
        except access_policy.PolicyError as exc:
            raise AccessStateError(str(exc)) from exc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path, help="access state root")
    subparsers = parser.add_subparsers(dest="command", required=True)
    invalidate = subparsers.add_parser("invalidate-active")
    invalidate.add_argument("instance")
    args = parser.parse_args(argv)
    try:
        AccessState(args.root).invalidate_active(args.instance)
        return 0
    except (AccessStateError, OSError) as exc:
        print(f"crowsl access state: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
