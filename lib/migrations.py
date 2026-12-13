"""Ordered, retryable release migrations for persisted CroWSL state."""
import importlib.util
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import sys


RELEASE = re.compile(r'^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$')
STEP = re.compile(r'^[0-9]{3}_[a-z][a-z0-9_]*$')
SCOPES = ('environment', 'instance')


def installed_version(root):
    value = (root / 'VERSION').read_text(encoding='utf-8').strip()
    match = RELEASE.fullmatch(value)
    if not match:
        raise ValueError('invalid installed release version for migrations: ' + value)
    return tuple(int(part) for part in match.groups())


def migrations(root):
    """Load every well-formed migration through the installed release, in release order."""
    target = installed_version(root)
    directory = root / 'migrations'
    if not directory.exists():
        return []
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError('migration directory must be a regular directory')
    found = []
    identifiers = set()
    for release_dir in sorted(directory.iterdir(), key=lambda p: p.name):
        if release_dir.is_symlink():
            raise ValueError('migration release directory must not be a symlink: ' + release_dir.name)
        if not release_dir.is_dir():
            continue
        release_match = RELEASE.fullmatch(release_dir.name)
        if not release_match:
            raise ValueError('invalid migration release directory: ' + release_dir.name)
        release = tuple(int(part) for part in release_match.groups())
        if release > target:
            continue
        for path in sorted(release_dir.iterdir(), key=lambda p: p.name):
            if path.suffix != '.py' or path.name == '__init__.py':
                continue
            if path.is_symlink() or not path.is_file() or not STEP.fullmatch(path.stem):
                raise ValueError('invalid migration step file: ' + path.name)
            identifier = release_dir.name + '/' + path.stem
            if identifier in identifiers:
                raise ValueError('duplicate migration identifier: ' + identifier)
            identifiers.add(identifier)
            spec = importlib.util.spec_from_file_location(
                '_crowsl_migration_' + str(len(found)), path)
            if spec is None or spec.loader is None:
                raise ValueError('cannot load migration: ' + identifier)
            module = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = module
            try:
                spec.loader.exec_module(module)
            except Exception as error:
                raise ValueError('cannot load migration ' + identifier + ': ' + str(error)) from error
            finally:
                sys.modules.pop(spec.name, None)
            if getattr(module, 'SCOPE', None) not in SCOPES:
                raise ValueError('invalid migration scope: ' + identifier)
            if not isinstance(getattr(module, 'DESCRIPTION', None), str) or not module.DESCRIPTION.strip():
                raise ValueError('migration needs a user-facing DESCRIPTION: ' + identifier)
            for name in ('is_satisfied', 'apply', 'validate'):
                if not callable(getattr(module, name, None)):
                    raise ValueError('migration needs ' + name + '(): ' + identifier)
            found.append((release, path.stem, identifier, module))
    return sorted(found, key=lambda item: (item[0], item[1]))


def identifiers(root, scope):
    return [identifier for _, _, identifier, module in migrations(root)
            if module.SCOPE == scope]


def _backup_paths(module, root, state, instance):
    paths = getattr(module, 'BACKUP_PATHS', ())
    if callable(paths):
        paths = paths(root, state, instance)
    if not isinstance(paths, (tuple, list)):
        raise ValueError('BACKUP_PATHS must be a list or tuple')
    return paths


def _copy_backup(source, destination):
    if source.is_symlink():
        raise ValueError('refusing to back up a symlink: ' + str(source))
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if source.is_dir():
        if destination.exists():
            return
        destination.mkdir(mode=0o700)
        for child in sorted(source.iterdir(), key=lambda p: p.name):
            _copy_backup(child, destination / child.name)
    elif source.is_file():
        if not destination.exists():
            shutil.copy2(source, destination)
    else:
        raise ValueError('migration backup path is not a regular file or directory: ' + str(source))


def backup(module, root, state, instance, identifier):
    paths = _backup_paths(module, root, state, instance)
    if not paths:
        return
    base = state.resolve()
    label = identifier.replace('/', '_')
    destination = state / 'upgrades/backups/migrations' / label
    if instance is not None:
        destination /= instance
    for value in paths:
        if not isinstance(value, str):
            raise ValueError('migration backup paths must be strings')
        relative = PurePosixPath(value)
        if relative.is_absolute() or not relative.parts or any(part in ('', '.', '..') for part in relative.parts):
            raise ValueError('unsafe migration backup path: ' + value)
        source = state.joinpath(*relative.parts)
        if not source.exists() and not source.is_symlink():
            continue
        try:
            resolved = source.resolve(strict=True)
            resolved.relative_to(base)
        except (OSError, ValueError):
            raise ValueError('migration backup path is missing or outside state: ' + value)
        current = state
        for part in relative.parts:
            current = current / part
            if current.is_symlink():
                raise ValueError('refusing to back up a symlink: ' + str(current))
        _copy_backup(source, destination.joinpath(*relative.parts))


def run(root, state, scope, instance, completed, mark, *, only_satisfied=False):
    """Run or establish one scope's steps, persisting each successful step immediately."""
    if scope not in SCOPES or (scope == 'instance') != (instance is not None):
        raise ValueError('migration scope and instance do not match')
    done = set(completed(scope, instance))
    steps = [item for item in migrations(root) if item[3].SCOPE == scope]
    known = {item[2] for item in steps}
    unknown = done - known
    if unknown:
        raise ValueError('recorded migration is missing from this release: ' + ', '.join(sorted(unknown)))
    applied = []
    for _, _, identifier, module in steps:
        if identifier in done:
            continue
        try:
            satisfied = bool(module.is_satisfied(root, state, instance))
            if only_satisfied and not satisfied:
                break
            if not satisfied:
                backup(module, root, state, instance, identifier)
                module.apply(root, state, instance)
            if not bool(module.validate(root, state, instance)):
                raise ValueError('validation returned false')
            mark(scope, instance, identifier)
            done.add(identifier)
            applied.append(identifier)
        except Exception as error:
            raise ValueError('migration ' + identifier + ' failed; rerun crowsl upgrade to retry: ' + str(error)) from error
    return applied


def pending(root, state, scope, instance, completed):
    done = set(completed(scope, instance))
    steps = [item for item in migrations(root) if item[3].SCOPE == scope]
    unknown = done - {item[2] for item in steps}
    if unknown:
        raise ValueError('recorded migration is missing from this release: ' + ', '.join(sorted(unknown)))
    result = []
    for _, _, identifier, module in steps:
        if identifier not in done:
            try:
                satisfied = bool(module.is_satisfied(root, state, instance))
            except Exception as error:
                raise ValueError('migration ' + identifier + ' could not inspect persisted state: ' + str(error)) from error
            status = 'already satisfied' if satisfied else 'required'
            result.append((identifier, module.DESCRIPTION, status))
    return result
