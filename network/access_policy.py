#!/usr/bin/env python3
"""Validate and compile an active, instance-scoped tool access policy.

This module is pure: it does not persist or activate policies, contact targets,
resolve DNS, or execute Git. The caller must supply the instance network profile
from trusted CroWSL state and enforce target address and execution boundaries.

Each operation explicitly names the configured targets it may use. Git refs are
validated as request data but branch permissions remain the provider's concern.
"""

from __future__ import annotations

import ipaddress
import re
from urllib.parse import urlsplit


NAME = re.compile(r"^[a-zA-Z][a-zA-Z0-9_-]{0,63}$")
DNS_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$", re.IGNORECASE)
PATH_SEGMENT = re.compile(r"^[A-Za-z0-9._~-]+$")
REF_FORBIDDEN = re.compile(r"[\x00-\x20\x7f~^:?*\\\[]")
OPERATIONS = ("git.fetch", "git.push", "rest.request")


class PolicyError(ValueError):
    """The proposed active access policy is malformed or inconsistent."""


def _fail(message: str) -> None:
    raise PolicyError(message)


def _keys(value: object, required: set[str], context: str) -> dict:
    if not isinstance(value, dict):
        _fail(f"{context} must be an object")
    unknown = set(value) - required
    missing = required - set(value)
    if unknown:
        _fail(f"{context} contains unknown key(s): {', '.join(sorted(map(str, unknown)))}")
    if missing:
        _fail(f"{context} is missing key(s): {', '.join(sorted(missing))}")
    return value


def _name(value: object, context: str) -> str:
    if not isinstance(value, str) or not NAME.fullmatch(value):
        _fail(f"Invalid {context} name")
    return value


def _target_url(value: object, *, allow_base: bool = False) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        _fail("Target URL must be a non-empty HTTPS URL")
    if any(ord(char) < 0x20 or ord(char) == 0x7f for char in value):
        _fail("Target URL contains a control character")
    if "\\" in value or "%" in value:
        _fail("Target URL must not contain backslashes or percent-encoding")
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        _fail("Target URL has an invalid authority or port")
    if parsed.scheme.lower() != "https" or not parsed.netloc:
        _fail("Target URL must use HTTPS")
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        _fail("Target URL must not contain credentials")
    if parsed.query or parsed.fragment:
        _fail("Target URL must not contain a query or fragment")
    if port not in (None, 443):
        _fail("Target URL must use the default HTTPS port")
    host = parsed.hostname
    if not host or host.endswith("."):
        _fail("Target URL must use a DNS hostname")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        _fail("IP-literal target URLs are not supported")
    host = host.lower()
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        _fail("Local target hostnames are not supported")
    if len(host) > 253 or "." not in host or not all(DNS_LABEL.fullmatch(label) for label in host.split(".")):
        _fail("Target URL must use a valid fully qualified DNS hostname")
    path = parsed.path
    if path and path != "/":
        segments = path[1:].split("/")
        if any(not segment or segment in (".", "..") or not PATH_SEGMENT.fullmatch(segment) for segment in segments):
            _fail("Target URL contains an unsafe path")
    if (not path or path == "/") and not allow_base:
        _fail("Git target URL must identify a repository path")
    return f"https://{host}{'' if path == '/' else path}"


def _ref(value: object) -> str:
    if not isinstance(value, str):
        _fail("Git refs must be ASCII exact refs/heads/... names of at most 1024 bytes")
    try:
        encoded = value.encode("ascii")
    except UnicodeEncodeError:
        _fail("Git refs must be ASCII exact refs/heads/... names of at most 1024 bytes")
    if len(encoded) > 1024 or not value.startswith("refs/heads/"):
        _fail("Git refs must be exact refs/heads/... names")
    if REF_FORBIDDEN.search(value) or value.endswith(("/", ".")) or ".." in value or "@{" in value:
        _fail("Invalid Git branch ref")
    if value == "@" or "//" in value:
        _fail("Invalid Git branch ref")
    parts = value.split("/")
    if any(not part or part.startswith(".") or part.endswith(".lock") for part in parts):
        _fail("Invalid Git branch ref")
    if any(part.endswith(".") for part in parts):
        _fail("Invalid Git branch ref")
    return value


def compile_policy(document: object, *, trusted_network_profile: str) -> dict:
    """Return a validated active snapshot; never writes or applies it.

    ``trusted_network_profile`` must come from CroWSL's saved instance state,
    not from an agent request. The document's profile must match it exactly.
    Offline active snapshots can contain no targets or grants. Configured grants
    that should survive offline mode belong in a separate, unapplied config layer.
    """
    policy = _keys(document, {"version", "instance", "enabled", "network", "targets", "operations"}, "Policy")
    if type(policy["version"]) is not int or policy["version"] != 2:
        _fail("Unsupported access policy version")
    instance = _name(policy["instance"], "instance")
    if type(policy["enabled"]) is not bool:
        _fail("Policy enabled must be a boolean")
    profile = _name(policy["network"], "network profile")
    if not isinstance(trusted_network_profile, str) or not NAME.fullmatch(trusted_network_profile):
        _fail("Invalid trusted instance network profile")
    if profile != trusted_network_profile:
        _fail("Policy network profile does not match trusted instance state")
    targets_raw = policy["targets"]
    if not isinstance(targets_raw, dict):
        _fail("Policy targets must be an object")
    targets: dict[str, str] = {}
    operations_raw = policy["operations"]
    if not isinstance(operations_raw, dict):
        _fail("Policy operations must be an object")
    for raw_name, raw_url in targets_raw.items():
        target_name = _name(raw_name, "target")
        rest_targets = operations_raw.get("rest.request", [])
        allow_base = isinstance(rest_targets, list) and target_name in rest_targets
        targets[target_name] = _target_url(raw_url, allow_base=allow_base)
    unknown_operations = set(operations_raw) - set(OPERATIONS)
    if unknown_operations:
        _fail(f"Unsupported operation(s): {', '.join(sorted(map(str, unknown_operations)))}")
    operations: dict[str, list[str]] = {}
    used_targets: set[str] = set()
    for operation, target_names in operations_raw.items():
        if operation not in OPERATIONS:
            _fail(f"Unsupported operation: {operation}")
        if not isinstance(target_names, list) or not target_names:
            _fail(f"Grant {operation} must name at least one target")
        if any(not isinstance(item, str) for item in target_names):
            _fail(f"Grant {operation} targets must be strings")
        if len(set(target_names)) != len(target_names):
            _fail(f"Grant {operation} contains duplicate targets")
        for target_name in target_names:
            _name(target_name, "target")
            if target_name not in targets:
                _fail(f"Grant {operation} names an undefined target")
        operations[operation] = list(target_names)
        used_targets.update(target_names)
    if set(targets) != used_targets:
        _fail("Every target must be referenced by an explicit operation grant")
    if profile == "offline" and (policy["enabled"] or targets or operations):
        _fail("Offline instances cannot have an enabled active access policy or grants")
    if policy["enabled"] and not operations:
        _fail("An enabled active access policy must contain an explicit operation grant")
    if not policy["enabled"] and (targets or operations):
        _fail("A disabled active access policy must contain no targets or grants")
    return {
        "version": 2,
        "instance": instance,
        "enabled": policy["enabled"],
        "network": profile,
        "targets": targets,
        "operations": operations,
    }


def authorize(snapshot: object, *, trusted_instance: str,
              trusted_network_profile: str, operation: str,
              target: str, ref: str | None = None) -> str:
    """Authorize one exact operation/target against trusted active state.

    The instance name and network profile must come from CroWSL-controlled
    instance state, never from an agent request. Returns the configured target
    URL on success. Raises :class:`PolicyError` for stale, mismatched, disabled
    or ungranted snapshots. This performs no network or Git operation.
    """
    trusted_instance = _name(trusted_instance, "trusted instance")
    compiled = compile_policy(snapshot, trusted_network_profile=trusted_network_profile)
    if compiled["instance"] != trusted_instance:
        _fail("Access policy instance does not match trusted caller")
    if trusted_network_profile == "offline":
        _fail("Offline instances cannot use external access capabilities")
    if not compiled["enabled"]:
        _fail("Access policy is disabled")
    if not isinstance(operation, str) or operation not in OPERATIONS:
        _fail("Operation is not granted")
    if not isinstance(target, str):
        _fail("Target must be a string")
    if operation.startswith("git."):
        if not isinstance(ref, str):
            _fail("Git operations require a branch ref")
        _ref(ref)
    grants = compiled["operations"].get(operation, {})
    if target not in grants:
        _fail("Operation and target are not granted")
    return compiled["targets"][target]
