#!/usr/bin/env python3
"""Read-only, human-readable network rules and pending reload inspection."""
import argparse
import sys

import policy


def print_domains(rules):
    for rule in rules:
        print(f'  {rule}')
    if not rules:
        print('  (none)')


def files(paths):
    print('\nDomain rule files (missing files are optional):')
    if not paths:
        print('  (none)')
    for path in paths:
        print(f'  {path}' + ('' if path.exists() else ' (not present)'))
        if path.parent == policy.USER / 'profiles' and (path.exists() or path.is_symlink()):
            print('Legacy preset file is still active; run crowsl upgrade to migrate it safely.')


def inspect_profile(preset):
    if preset not in policy.presets():
        raise ValueError('Unknown network profile')
    selected = (*policy.PROVIDERS, preset) if preset == 'common-agents' else (preset,)
    paths = [] if preset == 'offline' else [p for name in selected for p in policy.profile_paths(name)]
    print(f'Network profile: {preset}')
    print('\nProfile domains')
    print('  Preview of profile rules. Common, image, and instance rules are additional.')
    print_domains(sorted({rule for path in paths for rule in policy.domains(path)}))
    files(paths)


def inspect_instance(instance, image, preset, active):
    configured = policy.compose(instance, image, preset)
    print(f'Instance: {instance}\nNetwork profile: {preset}')
    try:
        state = policy.show(instance)
    except FileNotFoundError:
        state = None
    loaded = state['loaded'] if state and active else None
    applied = loaded or state
    if preset == 'offline':
        print('Configured offline: no outbound proxy. Container isolation is checked by doctor.')
    if loaded:
        print(f"Loaded network profile: {loaded['preset']}")
        print('\nApplied domains (loaded proxy policy):')
    else:
        print('\nPrepared domains (active policy is unverified):')
    print_domains(applied['domains'] if applied else [])
    files(policy.rule_paths(instance, image, preset))
    print(f'\nInstance additions:\n  {policy.USER / "instances" / (instance + ".domains")}')
    if preset == 'offline':
        print('Instance additions are ignored while offline.')
    if applied is None:
        print(f'\nNo prepared policy. Apply this network profile:\n  crowsl network reload {instance}')
        return
    added = sorted(set(configured['domains']) - set(applied['domains']))
    removed = sorted(set(applied['domains']) - set(configured['domains']))
    definitions_changed = added or removed or any(configured[key] != applied[key] for key in ('image', 'preset'))
    if definitions_changed:
        print('\nPending rule changes')
        for label, rules in (('Added', added), ('Removed', removed)):
            print(f'{label}:')
            print_domains(rules)
    else:
        print('\nRules are up to date with current definitions.')
    if loaded and state['pending']:
        print('Prepared policy differs from the loaded policy.')
    if definitions_changed or (loaded and state['pending']):
        print(f'\nApply the changes:\n  crowsl network reload {instance}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('profile', 'instance'))
    parser.add_argument('--preset', required=True)
    parser.add_argument('--instance')
    parser.add_argument('--image')
    parser.add_argument('--active', choices=('yes', 'no'), default='no')
    args = parser.parse_args()
    try:
        if args.command == 'profile':
            inspect_profile(args.preset)
        else:
            if not args.instance or not args.image:
                parser.error('instance requires --instance and --image')
            inspect_instance(args.instance, args.image, args.preset, args.active == 'yes')
    except (OSError, ValueError, TypeError) as error:
        print(f'Network inspection: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
