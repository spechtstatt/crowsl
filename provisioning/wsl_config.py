#!/usr/bin/env python3
"""Merge the small CroWSL WSL boundary without rewriting unrelated settings."""
import argparse
import os
from pathlib import Path
import pwd
import re
import tempfile


SETTINGS = {'boot': {'systemd': 'true'},
            'interop': {'enabled': 'false', 'appendwindowspath': 'false'},
            'automount': {'enabled': 'false', 'mountfstab': 'true'}}
SPELLING = {'appendwindowspath': 'appendWindowsPath', 'mountfstab': 'mountFsTab'}


def parse(text):
    sections, keys = {}, {}
    section = None
    for index, line in enumerate(text.splitlines(keepends=True)):
        stripped = line.strip()
        if not stripped or stripped.startswith(('#', ';')):
            continue
        heading = re.fullmatch(r'\[([^\]]+)\]\s*(?:[#;].*)?', stripped)
        if heading:
            section = heading[1].strip().lower()
            if section in sections:
                raise ValueError('duplicate wsl.conf section: ' + section)
            sections[section] = index
            keys[section] = {}
            continue
        setting = re.fullmatch(r'([^=\s]+)\s*=\s*(.*)', stripped)
        if section is None or not setting:
            raise ValueError('ambiguous wsl.conf line: ' + stripped)
        key = setting[1].lower()
        if key in keys[section]:
            raise ValueError('duplicate wsl.conf key: ' + section + '.' + key)
        value = re.split(r'\s*[#;]', setting[2], maxsplit=1)[0].strip()
        keys[section][key] = (index, value)
    return sections, keys


def merge(text, default_user=None):
    sections, keys = parse(text)
    desired = {section: dict(values) for section, values in SETTINGS.items()}
    if default_user:
        desired['user'] = {'default': default_user}
    lines = text.splitlines(keepends=True)
    additions = {}
    for section, values in desired.items():
        for key, value in values.items():
            current = keys.get(section, {}).get(key)
            if current:
                index, old = current
                if old.lower() != value.lower():
                    original = lines[index]
                    comment = re.search(r'\s+[#;].*', original.rstrip('\r\n'))
                    suffix = comment[0] if comment else ''
                    spelling = original.split('=', 1)[0].rstrip()
                    lines[index] = spelling + ' = ' + value + suffix + '\n'
            else:
                additions.setdefault(section, []).append(SPELLING.get(key, key) + '=' + value + '\n')
    # Insert at the end of the section, not after a following section header.
    for section, extra in sorted(additions.items(), key=lambda item: sections.get(item[0], -1), reverse=True):
        if section in sections:
            end = min((index for index in sections.values() if index > sections[section]), default=len(lines))
            if end and not lines[end - 1].endswith('\n'):
                lines[end - 1] += '\n'
            lines[end:end] = extra
        else:
            if lines and not lines[-1].endswith('\n'):
                lines[-1] += '\n'
            lines.extend(['\n[' + section + ']\n', *extra])
    return ''.join(lines)


def atomic_write(path, content, mode=0o644):
    fd, temporary = tempfile.mkstemp(prefix='.crowsl-wsl-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
            os.fchmod(stream.fileno(), mode)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def configure(path, default_user):
    if path.is_symlink():
        raise ValueError('refusing symlink wsl.conf')
    old = path.read_text() if path.exists() else ''
    new = merge(old, default_user)
    if new == old:
        return False
    if path.exists():
        fd, backup = tempfile.mkstemp(prefix='wsl.conf.crowsl-backup-', dir=path.parent)
        os.close(fd)
        atomic_write(Path(backup), old, 0o600)
    atomic_write(path, new)
    return True


def verify(path, proc=Path('/proc'), environ=None):
    """Check settings and runtime signals in a fresh, direct wsl.exe launch.

    This must not run through sudo or an environment-sanitizing shell: WSL's
    per-launch WSL_INTEROP variable is one of the runtime signals being checked.
    """
    environ = os.environ if environ is None else environ
    _, keys = parse(path.read_text())
    for section, values in SETTINGS.items():
        for key, value in values.items():
            if keys.get(section, {}).get(key, (None, None))[1] != value:
                raise ValueError('required setting is not active in wsl.conf: ' + section + '.' + key)
    if (proc / '1/comm').read_text().strip() != 'systemd':
        raise ValueError('PID 1 is not systemd; WSL configuration has not taken effect')
    # WSL2 registers the binfmt handler at VM scope, even for distributions
    # with interop disabled. It is not a per-distribution enablement signal.
    # A direct WSL launch creates an interop server and injects WSL_INTEROP
    # when interop is enabled for that launch.
    if 'WSL_INTEROP' in environ:
        raise ValueError('Windows interop session is still present (WSL_INTEROP); restart the target distribution')
    for entry in environ.get('PATH', '').split(':'):
        if re.match(r'^/mnt/[a-z](?:/|$)', entry, re.I) or '\\' in entry:
            raise ValueError('Windows path remains in PATH: ' + entry)
    for line in (proc / 'mounts').read_text().splitlines():
        fields = line.split()
        if len(fields) >= 4 and re.fullmatch(r'/mnt/[a-z]', fields[1], re.I) and (fields[2] == 'drvfs' or 'aname=drvfs' in fields[3]):
            raise ValueError('broad Windows drive mount remains: ' + fields[1])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('configure', 'verify'))
    parser.add_argument('--path', type=Path, default=Path('/etc/wsl.conf'))
    parser.add_argument('--default-user')
    args = parser.parse_args()
    if args.action == 'configure':
        if not args.default_user or pwd.getpwnam(args.default_user).pw_uid == 0:
            raise ValueError('a valid existing non-root default user is required')
        print('changed' if configure(args.path, args.default_user) else 'unchanged')
    else:
        verify(args.path)
        print('WSL configuration and runtime signals verified')


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError) as error:
        raise SystemExit('CroWSL WSL configuration: ' + str(error))
