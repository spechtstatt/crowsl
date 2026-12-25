"""Host-safe instance deletion orchestration; no real Podman/systemd operations."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class DeleteTests(unittest.TestCase):
    def run_delete(self, failure='', confirmed=True, command='delete'):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            config = home / 'config'
            state = config / 'crowsl'
            owned = [state / 'containers/dev.conf', state / 'network/active/dev.json',
                     state / 'network/instances/dev.domains',
                     state / 'backups/unversioned/dev.conf',
                     config / 'containers/systemd/crowsl-dev.container',
                     config / 'systemd/user/crowsl-ui-dev.service',
                     home / 'runtime/crowsl/policies/dev.json',
                     home / 'runtime/crowsl/ui/dev/socket',
                     home / 'runtime/crowsl/proxy/dev/socket']
            preserved = [state / 'containers/other.conf', state / 'network/global.domains',
                         home / 'workspace/project', home / 'custom/data',
                         home / 'runtime/crowsl/ui/other/socket']
            for path in owned + preserved:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('INSTANCE_IMAGE=test\nINSTANCE_NETWORK=offline\n')
            commands = home / 'bin'
            commands.mkdir()
            scripts = {
                'id': 'echo 1000',
                'systemctl': '''echo "systemctl $*" >> "$HOME/calls"
if [ "$FAILURE" = stop ] && [ "$2" = stop ]; then exit 1; fi''',
                'podman': '''echo "podman $*" >> "$HOME/calls"
if [ "$1" = info ]; then echo true; fi
if [ "$FAILURE" = missing-volume ] && [ "$1" = volume ] && [ "$2" = rm ]; then exit 1; fi
if [ "$FAILURE" = missing-volume ] && [ "$1" = volume ] && [ "$2" = ls ]; then exit 0; fi
if [ "$FAILURE" = 'volume rm -- crowsl-dev-paperclip' ] && [ "$1" = volume ] && [ "$2" = ls ]; then echo crowsl-dev-paperclip; fi
if [ -n "$FAILURE" ] && [ "$*" = "$FAILURE" ]; then exit 1; fi''',
            }
            for name, script in scripts.items():
                path = commands / name
                path.write_text('#!/bin/sh\n' + script + '\n')
                path.chmod(0o755)
            env = dict(os.environ, HOME=tmp, XDG_CONFIG_HOME=str(config),
                       XDG_RUNTIME_DIR=str(home / 'runtime'), FAILURE=failure,
                       PATH=str(commands) + ':' + os.environ['PATH'])
            env.pop('CROWSL_DIR', None)
            args = ['--non-interactive', command, 'dev']
            if confirmed:
                args.append('--yes')
            result = subprocess.run(['bash', str(ROOT / 'crowsl'), *args], env=env,
                                    capture_output=True, text=True)
            calls = (home / 'calls').read_text() if (home / 'calls').exists() else ''
            for path in preserved:
                self.assertTrue(path.exists(), str(path))
            return result, calls, [p.exists() for p in owned]

    def test_deletes_only_owned_resources(self):
        result, calls, remaining = self.run_delete()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(any(remaining))
        self.assertIn('Deleted instance dev and its saved data', result.stdout)
        expected = ['podman rm --ignore -f crowsl-dev'] + [
            f'podman volume rm -- crowsl-dev-{suffix}'
            for suffix in ('pi', 'paperclip', 'dev')]
        mutations = [line for line in calls.splitlines() if line.startswith(('podman rm', 'podman volume'))]
        self.assertEqual(mutations, expected)

    def test_failures_keep_definition_for_retry_and_never_report_success(self):
        for failure in ('stop', 'rm --ignore -f crowsl-dev',
                        'volume rm -- crowsl-dev-paperclip'):
            with self.subTest(failure=failure):
                result, calls, remaining = self.run_delete(failure=failure)
                self.assertNotEqual(result.returncode, 0)
                self.assertTrue(all(remaining))
                self.assertNotIn('Deleted instance', result.stdout)
                if failure.startswith('volume '):
                    self.assertIn('Could not remove Podman volume crowsl-dev-paperclip.', result.stderr)
                self.assertNotIn('volume rm -- crowsl-dev-dev', calls)
                if failure.startswith('rm '):
                    self.assertNotIn('podman volume', calls)

    def test_missing_volume_is_accepted_after_inventory_check(self):
        result, calls, remaining = self.run_delete(failure='missing-volume')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(any(remaining))
        self.assertIn("podman volume ls --format {{.Name}}", calls)
        self.assertNotIn('no such volume', result.stderr.lower())

    def test_requires_explicit_confirmation(self):
        result, calls, remaining = self.run_delete(confirmed=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Deleting instance dev permanently removes its credentials, sessions, SDKs,\n'
                      'and application data. Workspace files and images are kept.', result.stderr)
        self.assertTrue(all(remaining))
        self.assertNotIn('podman rm', calls)
        self.assertNotIn('systemctl', calls)

    def test_remove_is_not_a_destructive_alias(self):
        result, calls, remaining = self.run_delete(command='remove')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Unknown command: remove', result.stderr)
        self.assertTrue(all(remaining))
        self.assertFalse(calls)
