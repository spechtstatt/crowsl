"""Read-only network display distinguishes source definitions and applied rules."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'network'))
import inspection
import policy


class InspectionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.root = self.base / 'root'
        self.user = self.base / 'user'
        self.runtime = self.base / 'runtime'
        for context in (patch.multiple(policy, ROOT=self.root, USER=self.user),
                        patch.dict(os.environ, XDG_RUNTIME_DIR=str(self.runtime))):
            context.start()
            self.addCleanup(context.stop)
        self.source = self.root / 'config/network/presets/openai.domains'
        self.source.parent.mkdir(parents=True)
        self.source.write_text('old.example\n')
        self.snapshot = policy.prepare('dev', 'pi', 'openai')
        self.loaded = self.runtime / 'crowsl/policies/dev.json'
        self.loaded.parent.mkdir(parents=True)
        self.loaded.write_text(json.dumps(policy.load('dev')))

    def show(self, active=True):
        output = io.StringIO()
        with redirect_stdout(output):
            inspection.inspect_instance('dev', 'pi', 'openai', active)
        return output.getvalue()

    def test_pending_source_edits_and_removals_are_read_only(self):
        before = (self.user / 'active/dev.json').read_bytes()
        self.source.write_text('new.example\n')
        output = self.show()
        self.assertIn('Applied domains (loaded proxy policy):\n  old.example', output)
        self.assertIn('Added:\n  new.example', output)
        self.assertIn('Removed:\n  old.example', output)
        self.assertIn('crowsl network reload dev', output)
        self.assertIn(str(self.source), output)
        self.assertIn(str(self.user / 'instances/dev.domains'), output)
        self.assertEqual((self.user / 'active/dev.json').read_bytes(), before)

    def test_stopped_proxy_does_not_claim_active_policy(self):
        output = self.show(False)
        self.assertIn('Prepared domains (active policy is unverified)', output)
        self.assertNotIn('Applied domains (loaded', output)
        self.assertIn('Rules are up to date', output)

    def test_prepared_but_not_loaded_changes(self):
        self.source.write_text('new.example\n')
        policy.prepare('dev', 'pi', 'openai', approve=True)
        output = self.show()
        self.assertIn('Prepared policy differs from the loaded policy', output)
        self.assertIn('Pending rule changes', output)
        self.assertEqual(output.count('crowsl network reload dev'), 1)

    def test_missing_prepared_policy_and_repeated_inspection(self):
        (self.user / 'active/dev.json').unlink()
        output = self.show()
        self.assertIn('No prepared policy', output)
        self.assertEqual(output, self.show())
        self.assertFalse((self.user / 'active/dev.json').exists())

    def test_offline_ignores_instance_additions(self):
        additions = self.user / 'instances/dev.domains'
        additions.parent.mkdir(parents=True, exist_ok=True)
        additions.write_text('ignored.example\n')
        policy.prepare('dev', 'pi', 'offline', approve=True)
        output = io.StringIO()
        with redirect_stdout(output):
            inspection.inspect_instance('dev', 'pi', 'offline', False)
        self.assertIn('Instance additions are ignored while offline', output.getvalue())
        self.assertNotIn('ignored.example', output.getvalue())

    def test_profile_only_rules_and_files(self):
        common = self.root / 'config/network/common.domains'
        common.write_text('common.example\n')
        output = io.StringIO()
        with redirect_stdout(output):
            inspection.inspect_profile('openai')
        self.assertIn('old.example', output.getvalue())
        self.assertIn(str(self.source), output.getvalue())
        self.assertNotIn('common.example', output.getvalue())
