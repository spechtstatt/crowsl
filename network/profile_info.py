#!/usr/bin/env python3
"""Display centrally recorded profile validation without changing policy permissions."""
import argparse
import json
import sys

import policy


# Preset maturity is independent of recorded provider-validation evidence.
STANDARD_PRESETS = frozenset({'openai'})


def validation(preset):
    """Null/missing evidence means unchecked, including user-defined presets."""
    policy.name(preset)
    records = json.loads((policy.ROOT / 'config/network/validation.json').read_text())
    if not isinstance(records, dict):
        raise ValueError('Profile validation records must be an object')
    evidence = records.get(preset)
    if evidence is not None and (not isinstance(evidence, str) or not evidence.strip()):
        raise ValueError('Profile validation must be null or a nonempty evidence reference')
    return evidence


def label(preset):
    if preset == 'offline':
        return 'offline'
    evidence = validation(preset)
    if preset in STANDARD_PRESETS:
        return preset
    if evidence:
        return preset + ' (checked)'
    return preset + ' *'


def listing(menu=False):
    names = ['offline', *(preset for preset in policy.presets() if preset != 'offline')]
    labels = [label(preset) for preset in names]
    legend = '* Experimental: no recorded target evidence for provider login and model requests.'
    has_experimental = any(item.endswith(' *') for item in labels)
    if menu and has_experimental:
        print(legend + '\n')
    for index, item in enumerate(labels, 1):
        print(('  %d) ' % index if menu else '') + item)
    if not menu and has_experimental:
        print('\n' + legend)
    return names


def describe(preset, instance=None):
    if preset == 'offline':
        return
    legacy = policy.legacy_profile_path(preset)
    if legacy is not None:
        print(f'Warning: Legacy preset file is still active: {legacy}')
        print('Run crowsl upgrade to back it up and migrate it to presets/.')
    evidence = validation(preset)
    if preset in STANDARD_PRESETS:
        return
    if evidence:
        print(f'Network profile {preset}: checked ({evidence}). Not a security guarantee.')
        return
    print(f'Network profile {preset} * is experimental '
          '(no recorded target evidence for provider login and model requests).')
    if instance:
        policy.name(instance)
        print(f'\nInspect denied domains:\n  crowsl doctor network {instance} --blocked -f')
        print('\nAdd intended hostnames (not full URLs) to the instance rule file:')
        print(f'  {policy.USER / "instances" / (instance + ".domains")}')
        print(f'\nApply the rules:\n  crowsl network reload {instance}')
    else:
        print('For connection issues, use crowsl doctor network --blocked to inspect denied domains.')
    project = json.loads((policy.ROOT / 'config/project.json').read_text())
    print(f'\nReport reproducible issues: {project["repository_url"].rstrip("/")}/issues')
    print('Include CroWSL version, profile and errors; redact tokens and private information.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('list', 'menu', 'describe'))
    parser.add_argument('--preset')
    parser.add_argument('--instance')
    args = parser.parse_args()
    try:
        if args.command == 'describe':
            if not args.preset:
                parser.error('describe requires --preset')
            describe(args.preset, args.instance)
        else:
            listing(args.command == 'menu')
    except (OSError, ValueError, KeyError, TypeError) as error:
        print('Profile information: ' + str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
