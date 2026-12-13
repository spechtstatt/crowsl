"""Profile status is display-only; missing live evidence must never imply checked."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'network'))
import policy
import profile_info


class ProfileInfoTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'app'
        self.user = Path(self.temp.name) / 'user'
        self.patches = patch.multiple(policy, ROOT=self.root, USER=self.user)
        self.patches.start()
        self.addCleanup(self.patches.stop)
        self.write('config/network/validation.json', {'openai': None, 'anthropic': 'fixture validation evidence'})
        self.write('config/project.json', {'repository_url': 'https://example.test/project'})
        for preset in ('openai', 'anthropic', 'custom'):
            target = self.root / 'config/network/presets' / (preset + '.domains')
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text('one.example\n')

    def write(self, relative, value):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value))

    def capture(self, callback, *args):
        output = io.StringIO()
        with redirect_stdout(output):
            result = callback(*args)
        return result, output.getvalue()

    def test_lists_standard_and_custom_profiles(self):
        names, output = self.capture(profile_info.listing)
        self.assertIn('openai\n', output)
        self.assertNotIn('openai *', output)
        self.assertIn('custom *\n', output)
        self.assertIn('anthropic (checked)\n', output)
        self.assertIn('offline\n', output)
        self.assertNotIn('offline *', output)
        self.assertEqual(output.count('* Experimental:'), 1)
        self.assertTrue(all('*' not in name and 'checked' not in name for name in names))
        menu_names, menu = self.capture(profile_info.listing, True)
        self.assertEqual(names, menu_names)
        for index, name in enumerate(names, 1):
            self.assertIn(f'{index}) {profile_info.label(name)}', menu)

    def test_selected_unchecked_profile_has_scoped_repair_and_central_report_url(self):
        _, output = self.capture(profile_info.describe, 'custom', 'dev')
        self.assertIn('Network profile custom * is experimental (no recorded target evidence', output)
        self.assertIn('crowsl doctor network dev --blocked -f', output)
        self.assertIn(str(self.user / 'instances/dev.domains'), output)
        self.assertIn('hostnames (not full URLs)', output)
        self.assertIn('crowsl network reload dev', output)
        self.assertIn('https://example.test/project/issues', output)
        self.assertIn('redact tokens', output)
        self.assertFalse((self.user / 'instances/dev.domains').exists())

    def test_custom_profile_without_evidence_remains_experimental(self):
        _, output = self.capture(profile_info.describe, 'custom')
        self.assertIn('Network profile custom * is experimental', output)

    def test_legacy_user_preset_reports_upgrade_recovery(self):
        legacy = self.user / 'profiles/custom.domains'
        legacy.parent.mkdir(parents=True)
        legacy.write_text('legacy.example\n')
        _, output = self.capture(profile_info.describe, 'custom')
        self.assertIn(str(legacy), output)
        self.assertIn('Run crowsl upgrade', output)
        self.assertIn('presets/', output)

    def test_checked_and_offline_do_not_get_experimental_warning(self):
        _, output = self.capture(profile_info.describe, 'anthropic', 'dev')
        self.assertIn('fixture validation evidence', output)
        self.assertIn('Not a security guarantee', output)
        self.assertNotIn('experimental', output)
        self.assertEqual(self.capture(profile_info.describe, 'offline', 'dev')[1], '')
        self.assertEqual(self.capture(profile_info.describe, 'openai', 'dev')[1], '')

    def test_invalid_evidence_does_not_mark_profile_checked(self):
        for evidence in (True, '', {}, []):
            with self.subTest(evidence=evidence):
                self.write('config/network/validation.json', {'openai': evidence})
                with self.assertRaises(ValueError):
                    profile_info.label('openai')

    def test_metadata_is_not_persisted_in_policy_snapshots(self):
        expected = policy.compose('dev', 'pi', 'openai')
        self.write('config/network/validation.json', {'openai': 'fixture validation evidence'})
        self.assertEqual(profile_info.label('openai'), 'openai')
        self.assertEqual(policy.compose('dev', 'pi', 'openai'), expected)
        self.assertEqual(set(expected), {'version', 'instance', 'image', 'preset', 'domains'})
