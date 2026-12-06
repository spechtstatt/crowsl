"""Shared strict runtime-manifest validation for installation and release packaging."""
from pathlib import Path


def safe_relative(value):
    if (not isinstance(value, str) or not value or '\\' in value or ':' in value
            or any(ord(c) < 32 for c in value) or value.startswith('/')
            or any(part in ('', '.', '..') for part in value.split('/'))):
        raise ValueError('unsafe manifest path: ' + repr(value))
    if value.startswith('.crowsl-install'):
        raise ValueError('reserved installer path: ' + value)
    return value


def no_symlinks(path):
    for part in reversed([path, *path.parents]):
        if part.is_symlink():
            raise ValueError('symlink path is not allowed: ' + str(part))


def directory_path(path):
    no_symlinks(path)
    for part in (path, *path.parents):
        if part.exists() and not part.is_dir():
            raise ValueError('directory path is not a directory: ' + str(part))


def regular(path):
    no_symlinks(path)
    if not path.is_file():
        raise ValueError('expected a regular file: ' + str(path))


def read_manifest(source):
    source = Path(source)
    directory_path(source)
    manifest = source / 'install-manifest.txt'
    regular(manifest)
    files, folded = {}, set()
    for line in manifest.read_text(encoding='utf-8').splitlines():
        relative = line.strip()
        if not relative or relative.startswith('#'):
            continue
        safe_relative(relative)
        if relative.casefold() in folded:
            raise ValueError('duplicate manifest path (including Windows case collisions): ' + relative)
        path = source / relative
        regular(path)
        data = path.read_bytes()
        files[relative] = (data, 0o755 if data.startswith(b'#!') else 0o644)
        folded.add(relative.casefold())
    for required in ('VERSION', 'crowsl', 'install-manifest.txt'):
        if required not in files:
            raise ValueError('manifest is missing required file: ' + required)
    return files
