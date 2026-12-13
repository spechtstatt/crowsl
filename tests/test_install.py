"""Unprivileged installer regressions: no packages, services, or host links."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.source = self.root / 'source'
        self.prefix = self.root / 'installed'
        self.bin = self.root / 'bin'
        self.profile = self.root / 'profile.d'
        self.source.mkdir()
        self.write('VERSION', '0.2.0\n')
        self.write('crowsl', '#!/bin/bash\necho hello\n')
        self.write('config/local.conf', 'setting=default\n')
        self.write('plain.txt', 'plain\n')
        self.paths = ['VERSION', 'crowsl', 'config/local.conf', 'plain.txt', 'install-manifest.txt']
        self.manifest()

    def write(self, path, data):
        path = self.source / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data)

    def manifest(self):
        self.write('install-manifest.txt', '# runtime\n\n' + '\n'.join(self.paths) + '\n')

    def install(self, success=True, *extra):
        result = subprocess.run(['bash', '-c', 'source "$1"; shift; crowsl_install "$@"',
                                 'test', str(ROOT / 'lib/install.sh'), '--source', str(self.source),
                                 '--prefix', str(self.prefix), '--bin-dir', str(self.bin),
                                 '--profile-dir', str(self.profile), *extra],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode == 0, success, result.stdout + result.stderr)
        return result

    def add_login_hook(self):
        self.write('provisioning/login.sh', (ROOT / 'provisioning/login.sh').read_text())
        self.paths.append('provisioning/login.sh')
        for name in ('ubuntu.sh', 'ubuntu.py'):
            relative = 'provisioning/distributions/' + name
            self.write(relative, (ROOT / relative).read_text())
            self.paths.append(relative)
        self.manifest()

    def test_login_hook_install_and_repeat_upgrade(self):
        self.add_login_hook()
        self.install()
        hook = self.profile / 'crowsl.sh'
        self.assertEqual(hook.resolve(), self.prefix / 'provisioning/login.sh')
        self.install()
        self.write('VERSION', '0.2.1\n')
        self.install()
        self.assertEqual(hook.resolve(), self.prefix / 'provisioning/login.sh')
        self.assertEqual((hook.resolve().parents[1] / 'VERSION').read_text(), '0.2.1\n')
        self.assertEqual((self.profile / 'crowsl-ubuntu.sh').resolve(),
                         self.prefix / 'provisioning/distributions/ubuntu.sh')

    def test_login_hook_conflict_writes_nothing(self):
        self.add_login_hook()
        self.profile.mkdir()
        hook = self.profile / 'crowsl-ubuntu.sh'
        for target in ('file', 'symlink'):
            with self.subTest(target=target):
                if target == 'file':
                    hook.write_text('local profile\n')
                else:
                    hook.symlink_to('/unrelated')
                self.install(False)
                self.assertFalse(self.prefix.exists())
                self.assertFalse(self.bin.exists())
                hook.unlink()

    def test_login_profile_directory_validation(self):
        self.add_login_hook()
        for directory in (self.prefix / 'profile.d', self.root / 'linked'):
            with self.subTest(directory=directory):
                if directory.name == 'linked':
                    directory.symlink_to(self.root, target_is_directory=True)
                self.install(False, '--profile-dir', str(directory))
                self.assertFalse(self.prefix.exists())

    def test_repeat_install_and_permissions(self):
        self.install()
        first = (self.prefix / '.crowsl-install.json').read_bytes()
        self.install()
        self.assertEqual(first, (self.prefix / '.crowsl-install.json').read_bytes())
        self.assertEqual((self.prefix / 'crowsl').stat().st_mode & 0o777, 0o755)
        self.assertEqual((self.prefix / 'plain.txt').stat().st_mode & 0o777, 0o644)
        self.assertEqual(os.readlink(self.bin / 'crowsl'), str(self.prefix / 'crowsl'))

    def test_updated_network_definitions_are_reported_without_runtime_activation(self):
        self.paths.append('config/network/presets/openai.domains')
        self.write('config/network/presets/openai.domains', 'one.example\n')
        self.manifest()
        self.assertNotIn('Network profile definitions changed', self.install().stdout)
        self.write('VERSION', '0.2.1\n')
        self.write('config/network/presets/openai.domains', 'one.example\ntwo.example\n')
        output = self.install().stdout
        self.assertIn('Application updated from 0.2.0 to 0.2.1', output)
        self.assertIn('Network profile definitions changed', output)
        self.assertIn('Existing instance policies were not reloaded', output)
        self.assertIn('crowsl network reload NAME', output)
        self.assertNotIn('Network profile definitions changed', self.install().stdout)
        self.paths.remove('config/network/presets/openai.domains')
        self.manifest()
        self.assertIn('Network profile definitions changed', self.install().stdout)

    def test_preset_defaults_relocate_and_unmodified_legacy_file_is_removed(self):
        old = 'config/networks/openai.domains'
        new = 'config/network/presets/openai.domains'
        self.paths.append(old)
        self.write(old, 'managed.example\n')
        self.manifest()
        self.install()

        self.paths.remove(old)
        (self.source / old).unlink()
        self.paths.append(new)
        self.write(new, 'managed.example\n')
        self.manifest()
        result = self.install()

        self.assertFalse((self.prefix / old).exists())
        self.assertEqual((self.prefix / new).read_text(), 'managed.example\n')
        self.assertIn('Network profile definitions changed', result.stdout)

    def test_preset_relocation_preserves_modified_legacy_file(self):
        old = 'config/networks/openai.domains'
        new = 'config/network/presets/openai.domains'
        self.paths.append(old)
        self.write(old, 'managed.example\n')
        self.manifest()
        self.install()
        (self.prefix / old).write_text('local.example\n')

        self.paths.remove(old)
        (self.source / old).unlink()
        self.paths.append(new)
        self.write(new, 'managed.example\n')
        self.manifest()
        result = self.install()

        self.assertEqual((self.prefix / old).read_text(), 'local.example\n')
        self.assertEqual((self.prefix / new).read_text(), 'managed.example\n')
        self.assertIn('preserving modified obsolete file', result.stderr)

    def test_recover_interrupted_upgrade_adopts_already_updated_files(self):
        self.install()
        self.write('VERSION', '0.2.1\n')
        self.write('crowsl', '#!/bin/bash\necho newer\n')
        # Model atomic file publication followed by interruption before ownership commit.
        (self.prefix / 'crowsl').write_bytes((self.source / 'crowsl').read_bytes())
        self.install()
        self.write('VERSION', '0.2.2\n')
        self.write('crowsl', '#!/bin/bash\necho newest\n')
        self.install()
        self.assertEqual((self.prefix / 'crowsl').read_bytes(), (self.source / 'crowsl').read_bytes())

    def test_restrictive_umask_keeps_application_directories_readable(self):
        previous = os.umask(0o077)
        try:
            self.install()
        finally:
            os.umask(previous)
        self.assertEqual(self.prefix.stat().st_mode & 0o777, 0o755)
        self.assertEqual((self.prefix / 'config').stat().st_mode & 0o777, 0o755)
        self.assertEqual(self.bin.stat().st_mode & 0o777, 0o755)

    def test_unsafe_manifests_write_nothing(self):
        for path in ['../escape', '/absolute', 'config/../escape', 'bad\\name', './crowsl',
                     '.crowsl-install.json', 'missing', 'crowsl', 'config//local.conf']:
            with self.subTest(path=path):
                self.manifest()
                with (self.source / 'install-manifest.txt').open('a') as stream:
                    stream.write(path + '\n')
                self.install(False)
                self.assertFalse(self.prefix.exists())
                self.assertFalse(self.bin.exists())

    def test_source_symlink_rejected(self):
        (self.source / 'plain.txt').unlink()
        (self.source / 'plain.txt').symlink_to('/etc/hostname')
        self.install(False)
        self.assertFalse(self.prefix.exists())

    def test_target_symlink_rejected_before_writes(self):
        self.prefix.mkdir()
        (self.prefix / 'config').symlink_to(self.root)
        self.install(False)
        self.assertFalse((self.prefix / 'VERSION').exists())

    def test_local_configuration_and_modified_code_survive(self):
        self.install()
        (self.prefix / 'config/local.conf').write_text('local=yes\n')
        (self.prefix / 'crowsl').write_text('#!/bin/bash\n# local code\n')
        self.write('config/local.conf', 'new=default\n')
        self.write('crowsl', '#!/bin/bash\n# new code\n')
        result = self.install()
        self.assertIn('preserving locally modified', result.stderr)
        self.install()
        self.assertEqual((self.prefix / 'config/local.conf').read_text(), 'local=yes\n')
        self.assertIn('local code', (self.prefix / 'crowsl').read_text())

    def test_legacy_config_and_unknown_files_survive(self):
        (self.prefix / 'config').mkdir(parents=True)
        (self.prefix / 'config/local.conf').write_text('legacy=yes\n')
        (self.prefix / 'unknown').write_text('do not delete')
        self.install()
        self.assertEqual((self.prefix / 'config/local.conf').read_text(), 'legacy=yes\n')
        self.assertTrue((self.prefix / 'unknown').exists())

    def test_obsolete_only_removed_if_unmodified(self):
        self.write('modified.txt', 'original\n')
        self.paths.append('modified.txt')
        self.manifest()
        self.install()
        (self.prefix / 'modified.txt').write_text('local change')
        self.paths.remove('plain.txt')
        self.paths.remove('modified.txt')
        self.manifest()
        self.install()
        self.assertFalse((self.prefix / 'plain.txt').exists())
        self.assertTrue((self.prefix / 'modified.txt').exists())
        self.install()
        self.assertTrue((self.prefix / 'modified.txt').exists())

    def test_downgrade_guard(self):
        self.install()
        self.write('VERSION', '0.2.1\n')
        self.install()
        self.write('VERSION', '0.2.0\n')
        self.install(False)
        self.assertEqual((self.prefix / 'VERSION').read_text(), '0.2.1\n')
        self.install(True, '--allow-downgrade')
        self.assertEqual((self.prefix / 'VERSION').read_text(), '0.2.0\n')

    def test_link_conflict_writes_nothing(self):
        self.bin.mkdir()
        (self.bin / 'crowsl').symlink_to('/unrelated')
        self.install(False)
        self.assertFalse(self.prefix.exists())

    def test_source_target_overlap_rejected(self):
        self.prefix = self.source / 'target'
        self.install(False)
        self.assertFalse(self.prefix.exists())

    def test_invalid_bin_parent_writes_nothing(self):
        parent = self.root / 'not-a-directory'
        parent.write_text('occupied')
        self.bin = parent / 'commands'
        self.install(False)
        self.assertFalse(self.prefix.exists())

    def test_help_does_not_create_directories(self):
        result = self.install(True, '--help')
        self.assertIn('--prefix', result.stdout)
        self.assertFalse(self.prefix.exists())

    def test_invalid_version_writes_nothing(self):
        self.write('VERSION', 'garbage\n')
        self.install(False)
        self.assertFalse(self.prefix.exists())

    def test_corrupt_ownership_rejected(self):
        self.install()
        record = self.prefix / '.crowsl-install.json'
        record.write_text(json.dumps({'version': '0.2.0', 'files': {'../outside': 'a' * 64}}))
        self.install(False)


if __name__ == '__main__':
    unittest.main()
