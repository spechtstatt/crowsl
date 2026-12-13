import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'network'))
import policy

MIGRATION_PATH = ROOT / 'migrations/0.5.2/001_network_user_files.py'
spec = importlib.util.spec_from_file_location('network_user_files_migration', MIGRATION_PATH)
migration = importlib.util.module_from_spec(spec)
spec.loader.exec_module(migration)


class NetworkUserFileTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / 'app'
        self.config = Path(self.temporary.name) / 'config'
        self.state = self.config / 'crowsl'
        self.user = self.state / 'network'
        (self.root / 'network').mkdir(parents=True)
        shutil.copy2(ROOT / 'network/policy.py', self.root / 'network/policy.py')
        self.patch = patch.multiple(policy, ROOT=self.root, USER=self.user)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.env = patch.dict(os.environ, {'XDG_CONFIG_HOME': str(self.config)})
        self.env.start()
        self.addCleanup(self.env.stop)

    def write(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')

    def load_policy(self):
        module = migration._policy(self.root)
        module.ROOT = self.root
        module.USER = self.user
        return module

    def test_prepare_creates_editable_empty_files_without_copying_defaults(self):
        self.write(self.root / 'config/network/presets/openai.domains', 'managed.example\n')
        result = policy.prepare('dev', 'pi-web', 'openai')
        self.assertIn('managed.example', result['domains'])
        expected = [
            self.user / 'global.domains', self.user / 'common.domains',
            self.user / 'images/pi.domains', self.user / 'images/pi-web.domains',
            self.user / 'images/paperclip.domains', self.user / 'presets/openai.domains',
            self.user / 'presets/common-agents.domains', self.user / 'instances/dev.domains',
        ]
        for path in expected:
            with self.subTest(path=path):
                self.assertEqual(path.read_bytes(), b'')
                if os.name != 'nt':
                    self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertFalse((self.user / 'presets/offline.domains').exists())
        self.assertTrue(migration.is_satisfied(self.root, self.state))

    def test_migration_merges_profiles_deduplicates_and_preserves_comments_and_snapshot(self):
        instance = self.state / 'containers/dev.conf'
        self.write(instance, 'INSTANCE_IMAGE=pi\n')
        active = self.state / 'network/active/dev.json'
        self.write(active, '{"unchanged":true}\n')
        profiles = self.user / 'profiles'
        self.write(profiles / 'openai.domains',
                   '# old rules\nAPI.example. # duplicate source comment\nNew.example\n'
                   'existing.example # another duplicate\n')
        self.write(self.user / 'presets/openai.domains',
                   '# current rules\napi.example # current comment\n'
                   'api.example # duplicate current comment\nexisting.example\n'
                   'existing.example # duplicate existing comment\n')
        self.write(profiles / 'custom.domains', 'Custom.example\n')
        self.write(profiles / 'empty.domains', '')
        self.write(profiles / 'notes.txt', 'keep me')
        self.write(profiles / 'unexpected/file', 'keep directory')

        policy_module = self.load_policy()
        with patch.multiple(policy_module, ROOT=self.root, USER=self.user):
            self.assertFalse(migration.is_satisfied(self.root, self.state))
            with contextlib.redirect_stderr(io.StringIO()) as warning:
                migration.apply(self.root, self.state)
                self.assertIn('Preserved unexpected', warning.getvalue())
            self.assertTrue(migration.validate(self.root, self.state))

        parsed = policy.domains(self.user / 'presets/openai.domains')
        self.assertEqual(parsed, ['api.example', 'existing.example', 'new.example'])
        merged = (self.user / 'presets/openai.domains').read_text(encoding='utf-8')
        self.assertIn('# current comment', merged)
        self.assertIn('# duplicate current comment', merged)
        self.assertIn('# duplicate source comment', merged)
        self.assertTrue((self.user / 'presets/custom.domains').exists())
        self.assertTrue((self.user / 'presets/empty.domains').exists())
        self.assertFalse((self.user / 'profiles/empty.domains').exists())
        self.assertEqual((self.user / 'profiles/notes.txt').read_text(), 'keep me')
        self.assertEqual((self.user / 'profiles/unexpected/file').read_text(), 'keep directory')
        self.assertEqual(active.read_text(), '{"unchanged":true}\n')
        backup = self.state / 'upgrades/backups/migrations/0.5.2/001_network_user_files/profiles/openai.domains'
        self.assertTrue(backup.exists())
        self.assertTrue((self.state / 'upgrades/backups/migrations/0.5.2/001_network_user_files/presets/openai.domains').exists())
        self.assertTrue(migration.is_satisfied(self.root, self.state))

    def test_retry_after_destination_merge_keeps_backup_and_removes_duplicate_source(self):
        self.write(self.user / 'profiles/openai.domains', '# legacy header\none.example # one note\ntwo.example\n')
        self.write(self.user / 'presets/openai.domains', 'one.example\n')
        policy_module = self.load_policy()
        with patch.multiple(policy_module, ROOT=self.root, USER=self.user):
            migration.apply(self.root, self.state)
            source = self.state / 'upgrades/backups/migrations/0.5.2/001_network_user_files/profiles/openai.domains'
            source.parent.mkdir(parents=True, exist_ok=True)
            (self.user / 'profiles').mkdir(parents=True, exist_ok=True)
            (self.user / 'profiles/openai.domains').write_bytes(source.read_bytes())
            migration.apply(self.root, self.state)
        self.assertEqual(policy.domains(self.user / 'presets/openai.domains'), ['one.example', 'two.example'])
        self.assertFalse((self.user / 'profiles/openai.domains').exists())
        merged = (self.user / 'presets/openai.domains').read_text(encoding='utf-8')
        self.assertEqual(merged.count('# legacy header'), 1)
        self.assertEqual(merged.count('# one note'), 1)

    def test_invalid_merge_is_reported_without_moving_legacy_file(self):
        self.write(self.user / 'profiles/openai.domains', 'bad rule\n')
        self.write(self.user / 'presets/openai.domains', 'valid.example\n')
        policy_module = self.load_policy()
        with patch.multiple(policy_module, ROOT=self.root, USER=self.user):
            with self.assertRaisesRegex(ValueError, 'Cannot safely merge'):
                migration.apply(self.root, self.state)
        self.assertTrue((self.user / 'profiles/openai.domains').exists())
        self.assertEqual((self.user / 'presets/openai.domains').read_text(), 'valid.example\n')

    def test_existing_editable_files_are_never_truncated(self):
        self.write(self.user / 'global.domains', 'user.example\n')
        self.write(self.user / 'images/pi.domains', 'image.example\n')
        self.write(self.state / 'containers/dev.conf', 'INSTANCE_NETWORK=my-provider\n')
        policy_module = self.load_policy()
        with patch.multiple(policy_module, ROOT=self.root, USER=self.user):
            migration.apply(self.root, self.state)
        self.assertEqual((self.user / 'global.domains').read_text(), 'user.example\n')
        self.assertEqual((self.user / 'images/pi.domains').read_text(), 'image.example\n')
        self.assertTrue((self.user / 'instances/dev.domains').is_file())
        self.assertTrue((self.user / 'presets/my-provider.domains').is_file())


if __name__ == '__main__':
    unittest.main()
