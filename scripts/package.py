#!/usr/bin/env python3
"""Build a clean, deterministic delivery folder and ZIP from the runtime manifest."""
import argparse
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / 'lib'))
from manifest import directory_path, no_symlinks, read_manifest, regular, safe_relative

HEADER = '# CroWSL generated package checksums\n'
TEST_RECORD = 'TEST-SHA256SUMS'
TEST_MANIFEST = 'tests/package-manifest.txt'
RETAINED_VERSIONS = 5
ARTIFACT_NAME = re.compile(r'crowsl-(\d+\.\d+\.\d+)(-test)?(?:\.zip(?:\.sha256)?)?')


def checksum(data):
    return hashlib.sha256(data).hexdigest()


def read_checksums(path, name, expected):
    record = path / name
    regular(record)
    lines = record.read_text(encoding='utf-8').splitlines(keepends=True)
    if not lines or lines[0] != HEADER:
        raise ValueError('not a generated CroWSL package: ' + str(path))
    for line in lines[1:]:
        digest, relative = line.rstrip('\n').split('  ', 1)
        safe_relative(relative)
        target = path / relative
        regular(target)
        if not re.fullmatch('[a-f0-9]{64}', digest) or checksum(target.read_bytes()) != digest:
            raise ValueError('generated package was modified; review/remove it explicitly: ' + str(target))
        if relative in expected:
            raise ValueError('duplicate generated package checksum: ' + relative)
        expected.add(relative)


def existing_package(path, with_tests=False):
    """Only replace intact generated output; never delete an arbitrary same-named folder."""
    no_symlinks(path)
    if not path.exists():
        return
    directory_path(path)
    expected = {'SHA256SUMS', TEST_RECORD} if with_tests else {'SHA256SUMS'}
    read_checksums(path, 'SHA256SUMS', expected)
    if with_tests:
        read_checksums(path, TEST_RECORD, expected)
    actual = set()
    for entry in path.rglob('*'):
        no_symlinks(entry)
        if entry.is_file():
            actual.add(entry.relative_to(path).as_posix())
        elif not entry.is_dir():
            raise ValueError('unexpected generated package entry: ' + str(entry))
    if actual != expected:
        raise ValueError('unmanaged files in generated package; review/remove it explicitly: ' + str(path))


def checksum_record(files):
    checksums = HEADER + ''.join(checksum(data) + '  ' + relative + '\n'
                                 for relative, (data, _) in sorted(files.items()))
    return checksums.encode('utf-8'), 0o644


def read_test_files(source, shared):
    manifest = source / TEST_MANIFEST
    regular(manifest)
    seen = {name.casefold() for name in (*shared, TEST_RECORD)}
    files = {}
    for line in manifest.read_text(encoding='utf-8').splitlines():
        relative = line.strip()
        if not relative or relative.startswith('#'):
            continue
        safe_relative(relative)
        if relative.casefold() in seen:
            raise ValueError('duplicate test package path: ' + relative)
        seen.add(relative.casefold())
        path = source / relative
        regular(path)
        data = path.read_bytes()
        files[relative] = (data, 0o755 if data.startswith(b'#!') else 0o644)
    for required in (TEST_MANIFEST, 'tests/run.sh'):
        if required not in files:
            raise ValueError('test package manifest is missing required file: ' + required)
    files[TEST_RECORD] = checksum_record(files)
    return files


def stage_package(stage, targets, files):
    folder, archive, sidecar = targets
    for relative, (data, mode) in sorted(files.items()):
        target = stage / folder.name / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        target.chmod(mode)
    zipped = stage / archive.name
    with zipfile.ZipFile(zipped, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=9) as bundle:
        for relative, (data, mode) in sorted(files.items()):
            info = zipfile.ZipInfo(relative, date_time=(1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = (stat.S_IFREG | mode) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            bundle.writestr(info, data)
    (stage / sidecar.name).write_text(checksum(zipped.read_bytes()) + '  ' + archive.name + '\n',
                                     encoding='utf-8')


def publish_package(stage, targets):
    folder, archive, sidecar = targets
    # Keep the old valid tree until the complete replacement has been built.
    backup = stage / ('previous-' + folder.name)
    if folder.exists():
        folder.rename(backup)
    try:
        (stage / folder.name).rename(folder)
    except OSError:
        if backup.exists():
            backup.rename(folder)
        raise
    os.replace(stage / archive.name, archive)
    os.replace(stage / sidecar.name, sidecar)


def package_paths(output, name):
    return output / name, output / (name + '.zip'), output / (name + '.zip.sha256')


def validate_targets(targets, with_tests):
    folder, archive, sidecar = targets
    existing_package(folder, with_tests)
    for target in (archive, sidecar):
        no_symlinks(target)
        if target.exists():
            regular(target)


def rotation_targets(output, name, with_tests):
    targets = package_paths(output, name)
    resolved_output = output.resolve()
    if any(path.resolve() != resolved_output / path.name for path in targets):
        raise ValueError('package artifact redirects to a different path: ' + name)
    validate_targets(targets, with_tests)
    _, archive, sidecar = targets
    if archive.exists() or sidecar.exists():
        regular(archive)
        regular(sidecar)
        expected = checksum(archive.read_bytes()) + '  ' + archive.name
        if sidecar.read_text(encoding='utf-8').rstrip('\n') != expected:
            raise ValueError('package archive checksum does not match: ' + str(archive))
    return targets


def rotate_packages(output, current_version):
    editions = {}
    for path in output.iterdir():
        match = ARTIFACT_NAME.fullmatch(path.name)
        if match and match[1] != current_version:
            editions.setdefault(match[1], set()).add(match[2] or '')

    kept = 1  # The version just published always occupies one slot.
    for version in sorted(editions, key=lambda value: tuple(map(int, value.split('.'))), reverse=True):
        try:
            candidates = [rotation_targets(output, 'crowsl-' + version + suffix, bool(suffix))
                          for suffix in sorted(editions[version])]
        except (OSError, ValueError) as error:
            print(f'CroWSL packaging: keeping {version} during rotation ({error})', file=sys.stderr)
            continue
        if kept < RETAINED_VERSIONS:
            kept += 1
            continue
        for folder, archive, sidecar in candidates:
            if folder.exists():
                shutil.rmtree(folder)
            archive.unlink(missing_ok=True)
            sidecar.unlink(missing_ok=True)


def package(source, output, with_tests=False):
    source, output = Path(os.path.abspath(source)), Path(os.path.abspath(output))
    directory_path(source)
    directory_path(output)
    if output == source or output in source.parents:
        raise ValueError('output must not be the source directory or one of its parents')
    # Validate and read everything before writing any release artifact.
    files = read_manifest(source)
    version = files['VERSION'][0].decode('utf-8').strip()
    if not re.fullmatch(r'\d+\.\d+\.\d+', version):
        raise ValueError('invalid release VERSION')
    # Windows provisioning is the package bootstrap, not a Linux-installed runtime file.
    installer = source / 'Install-CroWSL.ps1'
    regular(installer)
    files['Install-CroWSL.ps1'] = (installer.read_bytes(), 0o644)
    if any(path.startswith(('tests/', 'scripts/', '.git/', '.vscode/', 'dist/',
                            'agent/', 'docs/development/'))
           or path in ('AGENTS.md', 'CONTRIBUTING.md') for path in files):
        raise ValueError('development-only files must not appear in the runtime manifest')
    files['SHA256SUMS'] = checksum_record(files)
    name = 'crowsl-' + version
    standard = package_paths(output, name)
    editions = [(standard, files, False)]
    if with_tests:
        test = package_paths(output, name + '-test')
        editions.append((test, {**files, **read_test_files(source, files)}, True))
    for targets, _, test_edition in editions:
        validate_targets(targets, test_edition)
    output.mkdir(parents=True, exist_ok=True)
    # A portable exclusive lock avoids concurrent builders deleting/publishing each other's output.
    lock = output / '.package.lock'
    try:
        descriptor = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        raise ValueError('package build already running (or stale lock; review before removing): ' + str(lock))
    os.close(descriptor)
    try:
        with tempfile.TemporaryDirectory(prefix='.package-', dir=output) as temporary:
            stage = Path(temporary)
            for targets, payload, test_edition in editions:
                validate_targets(targets, test_edition)  # Recheck with the lock.
                stage_package(stage, targets, payload)
            if with_tests:
                with zipfile.ZipFile(stage / standard[1].name) as standard_zip, \
                     zipfile.ZipFile(stage / test[1].name) as test_zip:
                    for relative in standard_zip.namelist():
                        if standard_zip.read(relative) != test_zip.read(relative):
                            raise ValueError('test edition changed shared file: ' + relative)
            for targets, _, _ in editions:
                publish_package(stage, targets)
        rotate_packages(output, version)
    finally:
        lock.unlink()
    return tuple(path for targets, _, _ in editions for path in targets)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=ROOT, help='release source tree (default: repository root)')
    parser.add_argument('--output-dir', type=Path, default=ROOT / 'dist', help='generated output directory (default: dist/)')
    editions = parser.add_mutually_exclusive_group()
    editions.add_argument('--with-tests', dest='with_tests', action='store_true',
                          help='build both standard and test editions (default)')
    editions.add_argument('--standard-only', dest='with_tests', action='store_false',
                          help='build only the standard edition')
    parser.set_defaults(with_tests=True)
    args = parser.parse_args()
    try:
        for target in package(args.source, args.output_dir, with_tests=args.with_tests):
            print(target)
    except (OSError, ValueError, UnicodeError) as error:
        print('CroWSL packaging: ' + str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
