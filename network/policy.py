#!/usr/bin/env python3
"""Validated layered policies and explicitly approved per-instance snapshots."""
import argparse
import ipaddress
import json
import os
from pathlib import Path
import re
import sys
import tempfile

ROOT = Path(os.environ.get('CROWSL_ROOT', '/opt/crowsl'))
USER = Path(os.environ.get('XDG_CONFIG_HOME', Path.home() / '.config')) / 'crowsl/network'
NAME = re.compile(r'^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$')
LABEL = re.compile(r'^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$')
PROVIDERS = ('github-copilot', 'openai', 'anthropic', 'google', 'cursor', 'openrouter')


class ApprovalRequired(ValueError):
    """A proposed policy would expand an existing instance's access."""


def name(value):
    if not isinstance(value, str) or not NAME.fullmatch(value):
        raise ValueError('Invalid policy identifier')
    return value


def domain(value):
    if not isinstance(value, str):
        raise ValueError('Invalid domain')
    value = value.strip().lower().rstrip('.')
    base = value[2:] if value.startswith('*.') else value
    if len(base) > 253 or '.' not in base or not all(LABEL.fullmatch(label) for label in base.split('.')):
        raise ValueError('Invalid domain rule')
    try:
        ipaddress.ip_address(base)
    except ValueError:
        return value
    raise ValueError('IP literals are forbidden')


def domains(path):
    if not path.exists():
        return []
    return [domain(line.split('#', 1)[0]) for line in path.read_text().splitlines() if line.split('#', 1)[0].strip()]


def allowed(host, rules):
    return any(host.endswith('.' + rule[2:]) if rule.startswith('*.') else host == rule for rule in rules)


def presets():
    return sorted({'offline', 'common-agents'} | {p.stem for base in (ROOT / 'config/networks', ROOT / 'config/network/presets', USER / 'presets', USER / 'profiles') for p in base.glob('*.domains') if p.stem != 'common'})


def profile_paths(preset):
    name(preset)
    paths = []
    old_managed = ROOT / 'config/networks' / f'{preset}.domains'
    if old_managed.exists() or old_managed.is_symlink():
        paths.append(old_managed)
    paths.append(ROOT / 'config/network/presets' / f'{preset}.domains')
    legacy = legacy_profile_path(preset)
    if legacy is not None:
        paths.append(legacy)
    paths.append(USER / 'presets' / f'{preset}.domains')
    return paths


def legacy_profile_path(preset):
    name(preset)
    path = USER / 'profiles' / f'{preset}.domains'
    return path if path.exists() or path.is_symlink() else None


def _create_empty(path):
    """Create an editable file without replacing an existing file or symlink."""
    if path.exists() or path.is_symlink():
        return
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        if path.is_symlink() or not path.is_file():
            raise
        return
    os.close(fd)


def initialize_user_files(instance=None, preset=None, user_dir=None):
    """Create empty user-editable network layers; never copy managed defaults."""
    user = Path(user_dir) if user_dir is not None else USER
    directories = (user, user / 'instances', user / 'images', user / 'presets')
    for directory in directories:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    for filename in ('global.domains', 'common.domains'):
        _create_empty(user / filename)
    for image in ('pi', 'pi-web', 'paperclip'):
        _create_empty(user / 'images' / f'{image}.domains')
    for selected in (*PROVIDERS, 'common-agents'):
        _create_empty(user / 'presets' / f'{selected}.domains')
    if instance is not None:
        _create_empty(user / 'instances' / f'{name(instance)}.domains')
    if preset and preset not in ('offline', 'unrestricted', 'common-agents', *PROVIDERS):
        _create_empty(user / 'presets' / f'{name(preset)}.domains')


def rule_paths(instance, image, preset):
    for item in (instance, image, preset):
        name(item)
    if preset == 'offline':
        return []
    paths = [ROOT / 'config/network/common.domains',
             USER / 'global.domains', USER / 'common.domains',
             ROOT / 'config/network/images' / f'{image}.domains', USER / 'images' / f'{image}.domains',
             USER / 'instances' / f'{instance}.domains']
    old_common = ROOT / 'config/networks/common.domains'
    if old_common.exists() or old_common.is_symlink():
        paths.append(old_common)
    for selected in (*PROVIDERS, preset) if preset == 'common-agents' else (preset,):
        paths.extend(profile_paths(selected))
    return paths


def profile_rules(preset):
    return [rule for path in profile_paths(preset) for rule in domains(path)]


def compose(instance, image, preset):
    for item in (instance, image, preset):
        name(item)
    if preset not in presets():
        raise ValueError('Unknown network preset')
    rules = [rule for path in rule_paths(instance, image, preset) for rule in domains(path)]
    return {'version': 1, 'instance': instance, 'image': image, 'preset': preset, 'domains': sorted(set(rules))}


def validate_snapshot(value, instance=None):
    if not isinstance(value, dict) or set(value) != {'version', 'instance', 'image', 'preset', 'domains'} or value['version'] != 1:
        raise ValueError('Invalid active snapshot schema')
    for key in ('instance', 'image', 'preset'):
        name(value[key])
    if instance is not None and value['instance'] != instance:
        raise ValueError('Active snapshot instance mismatch')
    if not isinstance(value['domains'], list) or value['domains'] != sorted(set(domain(rule) for rule in value['domains'])):
        raise ValueError('Active snapshot domains must be normalized and unique')
    return value


def load(instance):
    return validate_snapshot(json.loads((USER / 'active' / f'{name(instance)}.json').read_text()), instance)


def prepare(instance, image, preset, approve=False):
    for item in (instance, image, preset):
        name(item)
    initialize_user_files(instance, preset)
    snapshot = compose(instance, image, preset)
    directory = USER / 'active'
    target = directory / f'{instance}.json'
    previous = None
    if target.exists():
        previous = load(instance)
        if previous == snapshot:
            return dict(snapshot, changed=False)
        additions = [rule for rule in snapshot['domains'] if not allowed(rule, previous['domains'])]
        if additions and not approve:
            raise ApprovalRequired(
                'Explicit network reload required for added domains. Existing policy was not changed.\n'
                f"Review preset domains: 'crowsl network profiles show --profile {preset}'.\n"
                f"To apply: 'crowsl network reload {instance}'."
            )
    directory.mkdir(parents=True, mode=0o700, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix='.' + instance + '-', dir=directory)
    try:
        with os.fdopen(fd, 'w') as stream:
            json.dump(snapshot, stream, sort_keys=True)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return dict(snapshot, changed=previous != snapshot)


def show(instance):
    prepared = load(instance)
    runtime = os.environ.get('XDG_RUNTIME_DIR')
    loaded = None
    if runtime:
        path = Path(runtime) / 'crowsl/policies' / f'{name(instance)}.json'
        if path.exists():
            loaded = validate_snapshot(json.loads(path.read_text()), instance)
    return dict(prepared, loaded=loaded, pending=loaded != prepared)


def changes(instance):
    value = show(instance)
    previous = set((value['loaded'] or {}).get('domains', []))
    current = set(value['domains'])
    return {'added': sorted(current - previous), 'removed': sorted(previous - current)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    prep = sub.add_parser('prepare')
    prep.add_argument('--instance', required=True)
    prep.add_argument('--image', required=True)
    prep.add_argument('--preset', required=True)
    prep.add_argument('--approve', action='store_true')
    sub.add_parser('show').add_argument('--instance', required=True)
    diff = sub.add_parser('changes')
    diff.add_argument('--instance', required=True)
    diff.add_argument('--summary', action='store_true')
    preview = sub.add_parser('preview', help='Read-only configured policy preview; not running enforcement')
    preview.add_argument('--preset', required=True)
    preview.add_argument('--image', default='pi')
    preview.add_argument('--instance', default='preview')
    sub.add_parser('list')
    sub.add_parser('validate')
    initialize = sub.add_parser('initialize', help='Create missing editable user network files')
    initialize.add_argument('--instance')
    initialize.add_argument('--preset')
    args = parser.parse_args()
    try:
        if args.command == 'prepare':
            result = prepare(args.instance, args.image, args.preset, args.approve)
        elif args.command == 'preview':
            result = compose(args.instance, args.image, args.preset)
        elif args.command == 'show':
            result = show(args.instance)
        elif args.command == 'changes':
            result = changes(args.instance)
            if args.summary:
                added, removed = len(result['added']), len(result['removed'])
                action = 'updated' if added or removed else 'unchanged'
                noun = 'domain' if added == 1 else 'domains'
                print(f'Policy {action} for {args.instance}: {added} {noun} added, {removed} removed.')
                return 0
        elif args.command == 'list':
            result = presets()
        elif args.command == 'initialize':
            if args.instance is not None:
                name(args.instance)
            if args.preset is not None:
                name(args.preset)
            initialize_user_files(args.instance, args.preset)
            result = {'initialized': True}
        else:
            for base in (ROOT / 'config/network', ROOT / 'config/networks', USER):
                for path in base.rglob('*.domains'):
                    domains(path)
            for path in (USER / 'active').glob('*.json'):
                validate_snapshot(json.loads(path.read_text()), path.stem)
            result = {'valid': True}
        print(json.dumps(result, sort_keys=True))
    except ApprovalRequired as exc:
        print(str(exc), file=sys.stderr)
        return 3
    except (ValueError, OSError, TypeError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
