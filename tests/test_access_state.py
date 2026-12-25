import json
import multiprocessing
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'network'))
import access_state


def configured(**changes):
    value = {
        'version': 1,
        'instance': 'dev',
        'enabled': True,
        'targets': {'origin': 'https://github.com/acme/widget.git'},
        'operations': {'git.fetch': {'origin': ['refs/heads/main']}},
    }
    value.update(changes)
    return value


def _concurrent_state_worker(root, barrier, index):
    state = access_state.AccessState(root)
    barrier.wait(timeout=15)
    for iteration in range(8):
        ref = 'refs/heads/main' if (index + iteration) % 2 == 0 else 'refs/heads/release/v2'
        if index % 2 == 0:
            state.configure('dev', configured(operations={'git.fetch': {'origin': [ref]}}))
        else:
            state.apply_configured('dev', trusted_network_profile='restricted')


class AccessStateTests(unittest.TestCase):
    def setUp(self):
        if access_state.fcntl is None:
            self.skipTest('POSIX flock is unavailable')
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'access'
        self.state = access_state.AccessState(self.root)

    def test_configure_saves_private_intent_without_creating_active_policy(self):
        result = self.state.configure('dev', configured())
        self.assertEqual(result, configured())
        self.assertEqual(self.state.load_configured('dev'), configured())
        self.assertFalse((self.root / 'active/dev.json').exists())
        if os.name != 'nt':
            self.assertEqual(self.root.stat().st_mode & 0o777, 0o700)
            self.assertEqual((self.root / 'configured').stat().st_mode & 0o777, 0o700)
            self.assertEqual((self.root / 'configured/dev.json').stat().st_mode & 0o777, 0o600)

    def test_invalidate_missing_active_snapshot_does_not_create_state(self):
        state = access_state.AccessState(Path(self.temp.name) / 'new-access')
        state.invalidate_active('dev')
        self.assertFalse(state.root.exists())

    def test_configure_does_not_change_existing_active_snapshot(self):
        self.state.configure('dev', configured())
        active = self.state.apply_configured('dev', trusted_network_profile='restricted')
        path = self.root / 'active/dev.json'
        before = path.read_bytes()
        self.state.configure('dev', configured(operations={
            'git.fetch': {'origin': ['refs/heads/release/v2']},
        }))
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(self.state.load_active('dev', trusted_network_profile='restricted'), active)

    def test_explicit_apply_writes_active_snapshot_from_trusted_profile(self):
        self.state.configure('dev', configured())
        active = self.state.apply_configured('dev', trusted_network_profile='restricted')
        self.assertEqual(active['network'], 'restricted')
        self.assertEqual(active['operations'], configured()['operations'])
        self.assertEqual(self.state.load_active('dev', trusted_network_profile='restricted'), active)

    def test_offline_apply_disables_active_access_but_preserves_configured_grants(self):
        desired = configured()
        self.state.configure('dev', desired)
        active = self.state.apply_configured('dev', trusted_network_profile='offline')
        self.assertEqual(active, {
            'version': 1,
            'instance': 'dev',
            'enabled': False,
            'network': 'offline',
            'targets': {},
            'operations': {},
        })
        self.assertEqual(self.state.load_configured('dev'), desired)
        self.assertEqual(self.state.load_active('dev', trusted_network_profile='offline'), active)
        with self.assertRaises(access_state.AccessStateError):
            self.state.load_active('dev', trusted_network_profile='restricted')

    def test_profile_invalidation_cannot_resurrect_old_active_grants(self):
        desired = configured()
        self.state.configure('dev', desired)
        self.state.apply_configured('dev', trusted_network_profile='restricted')
        revoked = self.state.invalidate_active('dev')
        self.assertEqual(revoked, {
            'version': 1,
            'instance': 'dev',
            'enabled': False,
            'network': 'offline',
            'targets': {},
            'operations': {},
        })
        self.assertEqual(self.state.load_configured('dev'), desired)
        with self.assertRaises(access_state.AccessStateError):
            self.state.load_active('dev', trusted_network_profile='restricted')
        # Neither the current nor former online profile can match the old snapshot.
        with self.assertRaises(access_state.AccessStateError):
            self.state.load_active('dev', trusted_network_profile='openai')
        with self.assertRaises(access_state.AccessStateError):
            self.state.load_active('dev', trusted_network_profile='restricted')
        reapplied = self.state.apply_configured('dev', trusted_network_profile='restricted')
        self.assertEqual(reapplied['operations'], desired['operations'])

    def test_invalid_configuration_does_not_replace_valid_saved_state(self):
        self.state.configure('dev', configured())
        path = self.root / 'configured/dev.json'
        before = path.read_bytes()
        with self.assertRaises(access_state.AccessStateError):
            self.state.configure('dev', configured(operations={'git.fetch': {'origin': ['*']}}))
        self.assertEqual(path.read_bytes(), before)

    def test_corrupt_configured_or_active_state_is_not_silently_overwritten(self):
        self.state.configure('dev', configured())
        config_path = self.root / 'configured/dev.json'
        config_path.write_text('{ malformed')
        with self.assertRaises(access_state.AccessStateError):
            self.state.configure('dev', configured(enabled=False, targets={}, operations={}))
        self.assertEqual(config_path.read_text(), '{ malformed')

        config_path.write_text(json.dumps(configured()))
        self.state.apply_configured('dev', trusted_network_profile='restricted')
        active_path = self.root / 'active/dev.json'
        active_path.write_text('{ malformed')
        with self.assertRaises(access_state.AccessStateError):
            self.state.apply_configured('dev', trusted_network_profile='offline')
        self.assertEqual(active_path.read_text(), '{ malformed')

    def test_active_instance_must_match_requested_name_when_reading_and_reapplying(self):
        self.state.configure('dev', configured())
        self.state.apply_configured('dev', trusted_network_profile='restricted')
        path = self.root / 'active/dev.json'
        active = json.loads(path.read_text())
        active['instance'] = 'other'
        path.write_text(json.dumps(active))
        before = path.read_bytes()
        with self.assertRaisesRegex(access_state.AccessStateError, 'does not match its path'):
            self.state.load_active('dev', trusted_network_profile='restricted')
        with self.assertRaisesRegex(access_state.AccessStateError, 'does not match its path'):
            self.state.apply_configured('dev', trusted_network_profile='offline')
        self.assertEqual(path.read_bytes(), before)

    @unittest.skipIf(os.name == 'nt', 'POSIX directory modes are unavailable on Windows')
    def test_insecure_root_directory_is_rejected(self):
        self.state.configure('dev', configured())
        self.root.chmod(0o755)
        with self.assertRaisesRegex(access_state.AccessStateError, 'permissions must be private'):
            self.state.load_configured('dev')

    def test_concurrent_processes_do_not_corrupt_or_mismatch_snapshots(self):
        if 'fork' not in multiprocessing.get_all_start_methods():
            self.skipTest('fork-based process coordination is unavailable')
        self.state.configure('dev', configured())
        context = multiprocessing.get_context('fork')
        barrier = context.Barrier(4)
        processes = [context.Process(target=_concurrent_state_worker,
                                     args=(str(self.root), barrier, index))
                     for index in range(4)]
        for process in processes:
            process.start()
        for process in processes:
            process.join(20)
        for process in processes:
            if process.is_alive():
                process.terminate()
                process.join()
            self.assertEqual(process.exitcode, 0)
        configured_result = self.state.load_configured('dev')
        active_result = self.state.load_active('dev', trusted_network_profile='restricted')
        allowed_refs = {'refs/heads/main', 'refs/heads/release/v2'}
        self.assertIn(configured_result['operations']['git.fetch']['origin'][0], allowed_refs)
        self.assertIn(active_result['operations']['git.fetch']['origin'][0], allowed_refs)

    def test_duplicate_json_keys_and_oversized_state_are_rejected(self):
        self.state.configure('dev', configured())
        path = self.root / 'configured/dev.json'
        path.write_text('{"version":1,"version":1}')
        with self.assertRaises(access_state.AccessStateError):
            self.state.load_configured('dev')
        path.write_bytes(b' ' * (access_state.MAX_STATE_BYTES + 1))
        with self.assertRaises(access_state.AccessStateError):
            self.state.load_configured('dev')

    def test_instance_names_cannot_escape_state_directory(self):
        with self.assertRaises(access_state.AccessStateError):
            self.state.configure('../outside', configured(instance='../outside'))
        self.assertFalse((Path(self.temp.name) / 'outside.json').exists())

    def test_symlink_state_file_is_rejected(self):
        self.state.configure('dev', configured())
        path = self.root / 'configured/dev.json'
        target = self.root / 'configured/target.json'
        path.unlink()
        target.write_text(json.dumps(configured()))
        try:
            path.symlink_to(target)
        except (OSError, NotImplementedError):
            self.skipTest('symlink creation is unavailable')
        with self.assertRaises(access_state.AccessStateError):
            self.state.load_configured('dev')


class AccessStateLockUnavailableTests(unittest.TestCase):
    def test_mutation_fails_closed_when_flock_is_unavailable(self):
        with tempfile.TemporaryDirectory() as temporary, \
             patch.object(access_state, 'fcntl', None):
            state = access_state.AccessState(Path(temporary) / 'access')
            with self.assertRaisesRegex(access_state.AccessStateError, 'locking is unavailable'):
                state.configure('dev', configured())
            self.assertFalse(state.root.exists())

if __name__ == '__main__':
    unittest.main()
