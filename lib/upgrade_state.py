"""Release/runtime identities and atomic instance/environment upgrade receipts.

Login reads files only: it never sources configuration or probes the runtime.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile

from manifest import read_manifest


def identity(root, runtime=False):
    files = read_manifest(root)
    if runtime:
        # Container wiring/startup changes may require recreation; release numbers do not.
        files = {key: value for key, value in files.items() if key in (
            'lib/instances.sh', 'lib/workspace.sh', 'lib/ui.sh', 'lib/startup.sh',
            'lib/agent_setup.sh', 'config/upgrade.json') or key.startswith('network/')}
    digest = hashlib.sha256()
    for key, (data, mode) in sorted(files.items()):
        digest.update(key.encode() + b'\0' + str(mode).encode() + b'\0' + data + b'\0')
    return digest.hexdigest()


def schema(root):
    value = json.loads((root / 'config/upgrade.json').read_text())['instance_schema']
    if type(value) is not int or value != 1:
        raise ValueError('unsupported instance migration target; upgrade implementation required')
    return value


def read_receipt(path):
    try:
        value = json.loads(path.read_text())
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def atomic_receipt(path, data):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as stream:
            json.dump(data, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def instance_target(root, state, name):
    return {'instance_schema': schema(root), 'runtime': identity(root, runtime=True),
            'definition': hashlib.sha256((state / 'containers' / (name + '.conf')).read_bytes()).hexdigest()}


def current(root, state, name):
    if (state / 'upgrades/running' / name).exists():
        return False
    try:
        return read_receipt(state / 'upgrades/instances' / (name + '.json')) == instance_target(root, state, name)
    except (OSError, ValueError):
        return False


def record(root, state, name):
    atomic_receipt(state / 'upgrades/instances' / (name + '.json'), instance_target(root, state, name))


def settings_identity(state):
    path = state / 'crowsl.conf'
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


def environment_current(root, state):
    saved = read_receipt(state / 'upgrades/environment.json')
    return saved.get('release') == identity(root) and saved.get('settings') == settings_identity(state)


def untracked(state):
    return not (state / 'upgrades/environment.json').exists() and not any(
        (state / 'upgrades/instances').glob('*.json')) and not any(
        (state / 'upgrades/running').glob('*'))


def fresh(state):
    return untracked(state) and not any((state / 'containers').glob('*.conf'))


def complete(root, state, images):
    if any(not current(root, state, p.stem) for p in (state / 'containers').glob('*.conf')):
        raise ValueError('instances remain pending; environment upgrade is incomplete')
    atomic_receipt(state / 'upgrades/environment.json', {
        'release': identity(root), 'version': (root / 'VERSION').read_text().strip(),
        'instance_schema': schema(root), 'settings': settings_identity(state), 'images': images})


def banner(root, state):
    version = (root / 'VERSION').read_text().strip()
    if fresh(state):
        print('CroWSL setup required.\n')
        banner_hints([('crowsl crow', 'Start guided setup'),
                      ('crowsl help', 'Show all commands')])
        return
    pending = not environment_current(root, state) or any(
        not current(root, state, p.stem) for p in (state / 'containers').glob('*.conf'))
    if not pending:
        print('Environment up to date.\n')
    else:
        upgrade_banner(state, version)
    banner_hints([('crowsl list', 'List instances'),
                  ('crowsl start [NAME]', 'Start an instance'),
                  ('crowsl shell [NAME]', 'Open the Pi shell'),
                  ('crowsl stop [NAME]', 'Stop an instance'),
                  ('crowsl help', 'Show all commands')])


def banner_hints(hints):
    for command, description in hints:
        print(f'  {command:<21} {description}')
    print()


def upgrade_banner(state, version):
    receipt = state / 'upgrades/environment.json'
    try:
        receipt.lstat()
    except FileNotFoundError:
        previous = 'never'
    except OSError:
        previous = 'unknown'
    else:
        previous = read_receipt(receipt).get('version')
        # Receipt contents are data, never terminal control sequences or shell code.
        if not isinstance(previous, str) or not re.fullmatch(r'\d+\.\d+\.\d+', previous):
            previous = 'unknown'
    print('CroWSL environment upgrade required')
    print('  Installed version: ' + version)
    print('  Last completed upgrade: ' + previous)
    print('\nFinish the environment upgrade:')
    print('  crowsl upgrade\n')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('target', 'pending', 'record', 'verify', 'complete',
                                           'banner', 'fresh', 'initialize'))
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--state', type=Path)
    parser.add_argument('--instance')
    parser.add_argument('--image', nargs=3, action='append', default=[])
    args = parser.parse_args()
    if args.instance and not re.fullmatch('[a-zA-Z][a-zA-Z0-9_-]*', args.instance):
        raise ValueError('invalid instance name')
    if args.action == 'target':
        print(identity(args.root))
    elif args.action == 'banner':
        banner(args.root, args.state)
    elif args.action == 'fresh':
        return 0 if fresh(args.state) else 1
    elif args.action == 'initialize':
        definitions = {path.stem for path in (args.state / 'containers').glob('*.conf')}
        if untracked(args.state) and definitions == {args.instance}:
            record(args.root, args.state, args.instance)
            complete(args.root, args.state, {})
    elif args.action == 'complete':
        complete(args.root, args.state, {variant: {'id': image, 'recipe': recipe}
                                         for variant, image, recipe in args.image})
    elif args.action == 'verify':
        target_schema = schema(args.root)
        for path in ((args.state / 'upgrades/instances').glob('*.json') if args.state else ()):
            previous_schema = read_receipt(path).get('instance_schema', 0)
            if type(previous_schema) is not int or previous_schema < 0:
                raise ValueError('invalid instance migration receipt: ' + path.stem)
            if previous_schema > target_schema:
                raise ValueError('newer instance schema cannot be downgraded: ' + path.stem)
        # Installer preservation warnings must not become a successful runtime upgrade.
        ownership = args.root / '.crowsl-install.json'
        if ownership.exists():
            files = read_manifest(args.root)
            installed = json.loads(ownership.read_text())
            conflicts = [key for key in installed.get('conflicts', []) if not key.startswith('config/')]
            if conflicts:
                raise ValueError('resolve preserved installation conflicts first: ' + ', '.join(conflicts))
            saved = installed['files']
            for key, (data, _) in files.items():
                if not key.startswith('config/') and hashlib.sha256(data).hexdigest() != saved.get(key):
                    raise ValueError('locally modified installed file requires review: ' + key)
    elif args.action == 'record':
        record(args.root, args.state, args.instance)
    else:
        names = [args.instance] if args.instance else [p.stem for p in
            sorted((args.state / 'containers').glob('*.conf'))]
        pending = any(not current(args.root, args.state, name) for name in names)
        if not args.instance:
            pending = pending or not environment_current(args.root, args.state)
        return 0 if pending else 1
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError) as error:
        print('CroWSL upgrade state: ' + str(error), file=sys.stderr)
        sys.exit(2)
