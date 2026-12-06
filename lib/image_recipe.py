"""Per-variant build identities, including inherited Pi inputs and effective settings."""
import argparse
import hashlib
import json
from pathlib import Path

from manifest import read_manifest

# These are the local build-context inputs used by each bundled Containerfile.
INPUTS = {'pi': ('images/pi/', 'images/development/'),
          'pi-web': ('images/pi-web/',), 'paperclip': ('images/paperclip/',)}


def fingerprint(root, variant, settings):
    files = read_manifest(root)
    inputs = {name: [hashlib.sha256(data).hexdigest(), mode]
              for name, (data, mode) in files.items() if name.startswith(INPUTS[variant])}
    if not inputs:
        raise ValueError('missing recipe inputs for ' + variant)
    data = {'variant': variant, 'inputs': inputs, 'settings': settings}
    if variant != 'pi':
        # Child images share the portable identity of their Pi base recipe.
        data['base_recipe'] = fingerprint(root, 'pi', settings)
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--variant', choices=INPUTS, required=True)
    for name in ('pi-version', 'pi-base', 'uid', 'gid', 'arch'):
        parser.add_argument('--' + name, default='')
    args = parser.parse_args()
    settings = {key: value for key, value in vars(args).items() if key not in ('root', 'variant')}
    print(fingerprint(args.root, args.variant, settings))
