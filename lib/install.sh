#!/usr/bin/env bash
# File installation only: never source application/user configuration here.
crowsl_install() (
  local source_root
  source_root="${CROWSL_SOURCE_DIR:-$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)}" || exit
  command -v python3 >/dev/null || { printf 'crowsl install: python3 is required\n' >&2; exit 1; }
  python3 - "$source_root" "$@" <<'PY'
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import uuid


def fail(message):
    raise ValueError(message)


# Import code from the running installer, not the user-selected source package.
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(sys.argv[1]) / 'lib'))
from manifest import directory_path, no_symlinks, read_manifest, regular, safe_relative


def digest(data):
    return hashlib.sha256(data).hexdigest()


def version(value):
    if not isinstance(value, str) or not re.fullmatch(r'\d+\.\d+\.\d+', value):
        fail('invalid application version: ' + repr(value))
    return tuple(map(int, value.split('.')))


def owned_directory(path):
    if path.exists():
        return
    owned_directory(path.parent)
    path.mkdir(mode=0o755)
    path.chmod(0o755)  # Application directories must remain traversable under umask 077.


def atomic_file(path, data, mode):
    if path.is_file() and path.read_bytes() == data and stat.S_IMODE(path.stat().st_mode) == mode:
        return
    owned_directory(path.parent)
    fd, temporary = tempfile.mkstemp(prefix='.crowsl-install-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            os.fchmod(stream.fileno(), mode)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def warn(message):
    print('crowsl install: warning: ' + message, file=sys.stderr)


def install(args):
    source = Path(os.path.abspath(args.source))
    prefix = Path(os.path.abspath(args.prefix))
    bin_dir = Path(os.path.abspath(args.bin_dir))
    directory_path(source)
    directory_path(prefix)
    directory_path(bin_dir)
    if source == prefix or source in prefix.parents or prefix in source.parents:
        fail('source and installation prefix must be separate, non-overlapping directories')
    if prefix == bin_dir or prefix in bin_dir.parents:
        fail('bin directory must be outside the installation prefix')
    files = read_manifest(source)
    incoming_version = files['VERSION'][0].decode().strip()
    version(incoming_version)
    links = {'crowsl': 'crowsl',
             'crowsl-base-status': 'bin/crowsl-base-status'}
    links = {name: str(prefix / target) for name, target in links.items() if target in files}
    links = {bin_dir / name: target for name, target in links.items()}
    if 'provisioning/login.sh' in files:
        profile_dir = Path(os.path.abspath(args.profile_dir))
        directory_path(profile_dir)
        if profile_dir == prefix or prefix in profile_dir.parents:
            fail('profile directory must be outside the installation prefix')
        links[profile_dir / 'crowsl.sh'] = str(prefix / 'provisioning/login.sh')
        ubuntu_hook = 'provisioning/distributions/ubuntu.sh'
        if ubuntu_hook in files:
            links[profile_dir / 'crowsl-ubuntu.sh'] = str(prefix / ubuntu_hook)
    record = prefix / '.crowsl-install.json'

    def validate_target():
        directory_path(prefix)
        directory_path(bin_dir)
        old = {'files': {}, 'version': '0.0.0'}
        if record.exists() or record.is_symlink():
            regular(record)
            old = json.loads(record.read_text())
            if not isinstance(old, dict) or not isinstance(old.get('files'), dict):
                fail('invalid installation ownership record')
            version(old.get('version'))
            for relative, checksum in old['files'].items():
                safe_relative(relative)
                if not isinstance(checksum, str) or not re.fullmatch('[a-f0-9]{64}', checksum):
                    fail('invalid ownership checksum: ' + relative)
        elif (prefix / 'VERSION').exists():
            regular(prefix / 'VERSION')
            old['version'] = (prefix / 'VERSION').read_text().strip()
        if version(old['version']) > version(incoming_version) and not args.allow_downgrade:
            fail('refusing downgrade from ' + old['version'] + ' to ' + incoming_version)
        for relative in set(files) | set(old['files']):
            target = prefix / relative
            no_symlinks(target)
            if target.exists() and not target.is_file():
                fail('target is not a regular file: ' + str(target))
            for parent in target.parents:
                if parent.exists() and not parent.is_dir():
                    fail('target parent is not a directory: ' + str(parent))
        for link, target in links.items():
            directory_path(link.parent)
            if link.is_symlink():
                if os.readlink(link) != target:
                    fail('refusing to replace unrelated symlink: ' + str(link))
            elif link.exists():
                fail('refusing to replace non-symlink command: ' + str(link))
        if bin_dir.exists() and not bin_dir.is_dir():
            fail('bin path is not a directory')
        return old

    validate_target()  # Validate every manifest/target before making any writes.
    owned_directory(prefix)
    lock = prefix / '.crowsl-install.lock'
    fd = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'a') as lock_stream:
        if not stat.S_ISREG(os.fstat(lock_stream.fileno()).st_mode):
            fail('installation lock is not a regular file')
        fcntl.flock(lock_stream, fcntl.LOCK_EX)
        old = validate_target()  # Another installer may have finished while waiting.
        owned = {}
        preserved = 0
        conflicts = []
        policy_definitions_changed = False
        for relative, (data, mode) in files.items():
            target = prefix / relative
            baseline = old['files'].get(relative)
            # Preserve modified tracked files and pre-ownership local configuration.
            preserve = (target.exists() and target.read_bytes() != data and
                        ((baseline is not None and digest(target.read_bytes()) != baseline)
                         or (baseline is None and relative.startswith('config/')
                             and target.read_bytes() != data)))
            if preserve:
                preserved += 1
                conflicts.append(relative)
                warn('preserving locally modified ' + str(target))
                owned[relative] = baseline or digest(data)
                continue
            if (old['version'] != '0.0.0' and relative.endswith('.domains') and
                    relative.startswith(('config/network/', 'config/networks/')) and
                    (not target.exists() or target.read_bytes() != data)):
                policy_definitions_changed = True
            atomic_file(target, data, mode)
            owned[relative] = digest(data)
        for relative, checksum in old['files'].items():
            if relative in files:
                continue
            target = prefix / relative
            if target.exists():
                if digest(target.read_bytes()) == checksum:
                    target.unlink()
                    if relative.endswith('.domains') and relative.startswith(('config/network/', 'config/networks/')):
                        policy_definitions_changed = True
                else:
                    warn('preserving modified obsolete file ' + str(target))
        owned_directory(bin_dir)
        for link, target in links.items():
            owned_directory(link.parent)
            if link.is_symlink():
                continue
            # Unique name, then atomic publication; validation rejects unrelated links.
            temporary = link.parent / ('.crowsl-install-' + uuid.uuid4().hex)
            try:
                temporary.symlink_to(target)
                os.replace(temporary, link)
            finally:
                if temporary.is_symlink():
                    temporary.unlink()
        atomic_file(record, (json.dumps({'version': incoming_version, 'files': owned, 'conflicts': conflicts},
                                       indent=2, sort_keys=True) + '\n').encode(), 0o644)
    print('CroWSL ' + incoming_version + ' installed in ' + str(prefix))
    if old['version'] not in ('0.0.0', incoming_version):
        print('Application updated from ' + old['version'] + ' to ' + incoming_version + '.')
    if policy_definitions_changed:
        print('Network profile definitions changed. Existing instance policies were not reloaded.')
        print('To apply updated definitions, run: crowsl network reload NAME')
    if preserved:
        warn(str(preserved) + ' local file(s) retained; installation may contain older code/defaults')


parser = argparse.ArgumentParser(prog='crowsl install', description='Install application files only; no runtime or package setup.')
parser.add_argument('--source', default=sys.argv[1], help='source tree (default: installer source tree)')
parser.add_argument('--prefix', default='/opt/crowsl')
parser.add_argument('--bin-dir', default='/usr/local/bin')
parser.add_argument('--profile-dir', default='/etc/profile.d', help='Bash login hook directory')
parser.add_argument('--allow-downgrade', action='store_true')
try:
    install(parser.parse_args(sys.argv[2:]))
except (OSError, ValueError, UnicodeError) as error:
    print('crowsl install: ' + str(error), file=sys.stderr)
    sys.exit(1)
PY
)
