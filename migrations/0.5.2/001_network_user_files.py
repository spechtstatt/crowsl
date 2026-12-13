"""Create editable network layers and migrate legacy user preset files."""
from pathlib import Path
import importlib.util
import os
import shlex
import shutil
import stat
import sys
import tempfile

SCOPE = 'environment'
DESCRIPTION = 'Create editable network allowlist files and migrate profiles/ to presets/.'


def _policy(root):
    path = Path(root) / 'network/policy.py'
    spec = importlib.util.spec_from_file_location('crowsl_network_policy_migration', path)
    if spec is None or spec.loader is None:
        raise ValueError(f'Cannot load network policy helpers from {path}')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _user_dir(state):
    return Path(state) / 'network'


def _instances(state, policy):
    directory = Path(state) / 'containers'
    if not directory.is_dir():
        return []
    return sorted(policy.name(path.stem) for path in directory.glob('*.conf') if path.is_file())


def _selected_presets(state, policy):
    presets = set()
    directory = Path(state) / 'containers'
    if not directory.is_dir():
        return presets
    for path in directory.glob('*.conf'):
        if not path.is_file():
            continue
        for line in path.read_text(encoding='utf-8').splitlines():
            if line.startswith('INSTANCE_NETWORK='):
                values = shlex.split(line.partition('=')[2])
                if len(values) == 1 and values[0] not in ('offline', 'unrestricted'):
                    preset = policy.name(values[0])
                    if preset not in (*policy.PROVIDERS, 'common-agents'):
                        presets.add(preset)
                break
    return presets


def _required_files(user, policy, instances, custom_presets):
    files = [user / 'global.domains', user / 'common.domains']
    files.extend(user / 'images' / f'{image}.domains' for image in ('pi', 'pi-web', 'paperclip'))
    files.extend(user / 'presets' / f'{preset}.domains' for preset in (*policy.PROVIDERS, 'common-agents'))
    files.extend(user / 'presets' / f'{preset}.domains' for preset in sorted(custom_presets))
    files.extend(user / 'instances' / f'{instance}.domains' for instance in instances)
    return files


def _legacy_domains(user):
    directory = user / 'profiles'
    if not directory.exists() and not directory.is_symlink():
        return []
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError(f'Cannot safely migrate legacy network profiles path: {directory}')
    return sorted(directory.glob('*.domains'))


def is_satisfied(root, state, instance=None):
    policy = _policy(root)
    user = _user_dir(state)
    try:
        if any(not path.is_file() or path.is_symlink()
               for path in _required_files(user, policy, _instances(state, policy),
                                           _selected_presets(state, policy))):
            return False
        return not _legacy_domains(user)
    except (OSError, ValueError):
        return False


def _backup(source, user, state):
    backup_root = Path(state) / 'upgrades/backups/migrations/0.5.2/001_network_user_files'
    relative = source.relative_to(user)
    backup = backup_root / relative
    backup.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if backup.is_symlink() or (backup.exists() and not backup.is_file()):
        raise ValueError(f'Cannot safely write migration backup: {backup}')
    if not backup.exists():
        fd, temporary = tempfile.mkstemp(prefix='.migration-backup-', dir=backup.parent)
        os.close(fd)
        try:
            shutil.copy2(source, temporary)
            os.replace(temporary, backup)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)


def _rule_keys(path, policy):
    keys = set()
    for number, line in enumerate(path.read_text(encoding='utf-8').splitlines(), 1):
        value = line.split('#', 1)[0].strip()
        if value:
            try:
                keys.add(policy.domain(value))
            except ValueError as exc:
                raise ValueError(f'Cannot safely merge {path}:{number}: {exc}') from exc
    return keys


def _merge(source, destination, policy):
    _rule_keys(destination, policy)
    _rule_keys(source, policy)
    original = destination.read_text(encoding='utf-8')
    lines = []
    additions = []
    seen = set()
    seen_comments = set()
    last_blank = False
    for line in original.splitlines(keepends=True):
        value = line.split('#', 1)[0].strip()
        if value:
            key = policy.domain(value)
            if key in seen:
                comment = line.partition('#')[2]
                if comment:
                    note = '#' + comment
                    if note.strip() not in seen_comments:
                        lines.append(note + ('\n' if line.endswith('\n') else ''))
                        seen_comments.add(note.strip())
                continue
            seen.add(key)
        elif line.lstrip().startswith('#'):
            note = line.rstrip('\r\n').strip()
            if note in seen_comments:
                continue
            seen_comments.add(note)
        elif not line.strip():
            if last_blank:
                continue
            last_blank = True
        if line.strip():
            last_blank = False
        lines.append(line)
    seen = set(seen)
    for line in source.read_text(encoding='utf-8').splitlines(keepends=True):
        value = line.split('#', 1)[0].strip()
        if value:
            key = policy.domain(value)
            if key in seen:
                comment = line.partition('#')[2]
                if comment:
                    note = '#' + comment
                    if note.strip() not in seen_comments:
                        additions.append(note + ('\n' if line.endswith('\n') else ''))
                        seen_comments.add(note.strip())
                continue
            seen.add(key)
        elif line.lstrip().startswith('#'):
            note = line.rstrip('\r\n').strip()
            if note in seen_comments:
                continue
            seen_comments.add(note)
        elif not line.strip():
            if last_blank:
                continue
            last_blank = True
        if line.strip():
            last_blank = False
        additions.append(line)
    existing = ''.join(lines)
    if not additions and existing == original:
        return
    if existing and not existing.endswith('\n'):
        existing += '\n'
    content = existing + ''.join(additions)
    mode = stat.S_IMODE(destination.stat().st_mode)
    fd, temporary = tempfile.mkstemp(prefix='.network-merge-', dir=destination.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='') as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, destination)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def apply(root, state, instance=None):
    root = Path(root)
    state = Path(state)
    user = _user_dir(state)
    policy = _policy(root)
    instances = _instances(state, policy)
    policy.initialize_user_files(user_dir=user)
    for name in instances:
        policy.initialize_user_files(name, user_dir=user)
    for preset in _selected_presets(state, policy):
        policy.initialize_user_files(preset=preset, user_dir=user)

    profiles = user / 'profiles'
    legacy = _legacy_domains(user)
    for unexpected in sorted(profiles.iterdir()) if profiles.exists() else []:
        if unexpected.suffix != '.domains':
            print(f'Warning: Preserved unexpected legacy network profile content: {unexpected}', file=sys.stderr)

    for source in legacy:
        if source.is_symlink() or not source.is_file():
            raise ValueError(f'Cannot safely migrate legacy network profile: {source}')
        preset = policy.name(source.stem)
        destination = user / 'presets' / f'{preset}.domains'
        if destination.is_symlink() or (destination.exists() and not destination.is_file()):
            raise ValueError(f'Cannot safely merge into network preset file: {destination}')
        if source.stat().st_size == 0:
            _backup(source, user, state)
            if not destination.exists() and not destination.is_symlink():
                policy._create_empty(destination)
            source.unlink()
            continue
        _rule_keys(source, policy)
        if destination.exists():
            _rule_keys(destination, policy)
        _backup(source, user, state)
        if destination.exists():
            _backup(destination, user, state)
            _merge(source, destination, policy)
            source.unlink()
        else:
            destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.replace(source, destination)

    if profiles.exists() and not profiles.is_symlink():
        try:
            profiles.rmdir()
        except OSError:
            pass
    validate(root, state, instance)


def validate(root, state, instance=None):
    policy = _policy(root)
    user = _user_dir(state)
    missing = [str(path) for path in _required_files(
        user, policy, _instances(state, policy), _selected_presets(state, policy))
        if not path.is_file() or path.is_symlink()]
    if missing:
        raise ValueError('Missing editable network files: ' + ', '.join(missing))
    legacy = _legacy_domains(user)
    if legacy:
        raise ValueError('Legacy network profile files remain: ' + ', '.join(map(str, legacy)))
    return True
