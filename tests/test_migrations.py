"""Release migration ordering, durable progress and retry behavior."""
import importlib.util
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('crowsl_migrations', ROOT / 'lib/migrations.py')
migrations = importlib.util.module_from_spec(spec)
spec.loader.exec_module(migrations)


class MigrationFrameworkTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / 'app'
        self.state = Path(self.tmp.name) / 'state'
        (self.root / 'migrations').mkdir(parents=True)
        self.state.mkdir()
        (self.root / 'VERSION').write_text('0.5.4\n')
        self.done = {'environment': [], 'instance': {}}

    def add_step(self, release, filename, *, scope='environment', code=None, backup=False):
        directory = self.root / 'migrations' / release
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / (filename + '.py')
        backup_paths = "BACKUP_PATHS = ('legacy.txt',)\n" if backup else ''
        path.write_text(code or f'''\
SCOPE = {scope!r}
DESCRIPTION = 'test migration'
{backup_paths}def target(state, instance):
    return state / ('new-' + {filename!r} + '-' + str(instance)) if instance else state / ('new-' + {filename!r})
def is_satisfied(root, state, instance=None):
    return target(state, instance).exists()
def apply(root, state, instance=None):
    target(state, instance).write_text({filename!r})
def validate(root, state, instance=None):
    return target(state, instance).exists() and target(state, instance).read_text() == {filename!r}
''')
        return path

    def progress(self, scope, instance=None):
        return self.done['environment'] if scope == 'environment' else self.done['instance'].get(instance, [])

    def mark(self, scope, instance, identifier):
        values = self.done['environment'] if scope == 'environment' else self.done['instance'].setdefault(instance, [])
        if identifier not in values:
            values.append(identifier)

    def run_steps(self, scope='environment', instance=None, **options):
        return migrations.run(self.root, self.state, scope, instance, self.progress, self.mark, **options)

    def test_skipped_releases_run_in_order_and_repeats_are_noops(self):
        first = self.add_step('0.5.2', '001_first')
        second = self.add_step('0.5.4', '001_second')
        # A newer release is not eligible until VERSION reaches it.
        future = self.add_step('0.6.0', '001_future')
        self.assertEqual(self.run_steps(), ['0.5.2/001_first', '0.5.4/001_second'])
        self.assertEqual(self.progress('environment'), ['0.5.2/001_first', '0.5.4/001_second'])
        self.assertEqual(self.run_steps(), [])
        self.assertTrue(first.exists() and second.exists() and future.exists())

    def test_fresh_layout_records_satisfied_steps_without_applying(self):
        self.add_step('0.5.2', '001_layout')
        (self.state / 'new-001_layout').write_text('001_layout')
        self.assertEqual(self.run_steps(only_satisfied=True), ['0.5.2/001_layout'])
        self.assertEqual((self.state / 'new-001_layout').read_text(), '001_layout')
        self.assertEqual(self.run_steps(), [])

    def test_fresh_layout_does_not_skip_unsatisfied_steps(self):
        self.add_step('0.5.2', '001_layout')
        self.assertEqual(self.run_steps(only_satisfied=True), [])
        self.assertEqual(self.progress('environment'), [])
        self.assertFalse((self.state / 'new-001_layout').exists())

    def test_fresh_layout_does_not_record_a_later_step_ahead_of_an_unsatisfied_one(self):
        self.add_step('0.5.2', '001_first')
        self.add_step('0.5.4', '001_second')
        (self.state / 'new-001_second').write_text('001_second')
        self.assertEqual(self.run_steps(only_satisfied=True), [])
        self.assertEqual(self.progress('environment'), [])

    def test_existing_untracked_state_is_migrated_and_backed_up(self):
        self.add_step('0.5.2', '001_layout', backup=True)
        (self.state / 'legacy.txt').write_text('keep')
        self.assertEqual(self.run_steps(), ['0.5.2/001_layout'])
        self.assertEqual((self.state / 'new-001_layout').read_text(), '001_layout')
        backup = self.state / 'upgrades/backups/migrations/0.5.2_001_layout/legacy.txt'
        self.assertEqual(backup.read_text(), 'keep')

    def test_failed_validation_is_retryable_and_not_recorded(self):
        code = '''\
SCOPE = 'environment'
DESCRIPTION = 'partial migration test'
def is_satisfied(root, state, instance=None):
    return (state / 'new-layout').exists()
def apply(root, state, instance=None):
    (state / 'new-layout').write_text('migrated')
def validate(root, state, instance=None):
    return not (state / 'fail-validation').exists() and (state / 'new-layout').read_text() == 'migrated'
'''
        self.add_step('0.5.2', '001_partial', code=code)
        (self.state / 'fail-validation').touch()
        with self.assertRaisesRegex(ValueError, 'rerun crowsl upgrade to retry'):
            self.run_steps()
        self.assertEqual(self.progress('environment'), [])
        (self.state / 'fail-validation').unlink()
        self.assertEqual(self.run_steps(), ['0.5.2/001_partial'])
        self.assertEqual(self.run_steps(), [])

    def test_instance_progress_is_independent(self):
        self.add_step('0.5.2', '001_instance', scope='instance')
        self.assertEqual(self.run_steps('instance', 'dev'), ['0.5.2/001_instance'])
        self.assertEqual(self.run_steps('instance', 'other'), ['0.5.2/001_instance'])
        self.assertEqual(self.progress('instance', 'dev'), ['0.5.2/001_instance'])
        self.assertEqual(self.progress('instance', 'other'), ['0.5.2/001_instance'])


if __name__ == '__main__':
    unittest.main()
