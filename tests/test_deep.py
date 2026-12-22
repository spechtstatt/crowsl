"""Host-safe tests only: no real Podman, systemd or Windows operations."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'diagnostics'))
import deep


class DeepTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.env = patch.dict(os.environ, HOME=str(self.home), XDG_CONFIG_HOME=str(self.home / 'config'),
                              XDG_RUNTIME_DIR=str(self.home / 'runtime'))
        self.env.start()
        self.addCleanup(self.env.stop)
        self.args = SimpleNamespace(root=ROOT, workspace_root=self.home, image=None, json=True,
                                    images={'pi': 'local-pi', 'pi-web': 'local-web', 'paperclip': 'local-paperclip'})
        self.check = deep.DeepCheck(self.args)

    @staticmethod
    def result(code=0, output=''):
        return subprocess.CompletedProcess([], code, output, '')

    def test_command_timeout_is_failure_not_pass(self):
        with patch.object(deep.subprocess, 'run', side_effect=subprocess.TimeoutExpired('podman', 1)):
            with self.assertRaises(deep.ProbeError):
                deep.command(['podman'])

    def test_root_preflight_never_mutates(self):
        with patch.object(deep.os, 'geteuid', return_value=0), patch.object(deep, 'command') as run:
            with self.assertRaisesRegex(deep.ProbeError, 'not root'):
                self.check.preflight()
        run.assert_not_called()

    def test_json_report_and_exit_status(self):
        with patch.object(self.check, 'preflight'), patch.object(self.check, 'image') as image:
            output = io.StringIO()
            with redirect_stdout(output):
                code = self.check.run()
        self.assertEqual(code, 0)
        self.assertEqual(image.call_count, 3)
        report = json.loads(output.getvalue())
        self.assertEqual(report['metadata']['result'], 'PASS (offline scope only)')
        self.assertEqual(report['metadata']['scope'], 'offline application smoke')
        self.assertIn('NOT TESTED', [item['status'] for item in report['checks']])

    def test_required_unknown_and_fail_return_nonzero(self):
        for status in ('FAIL', 'UNKNOWN'):
            check = deep.DeepCheck(self.args)
            with patch.object(check, 'preflight'), patch.object(check, 'image',
                    side_effect=lambda *args: check.report(status, 'required probe')):
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(check.run(), 1)

    def test_selected_image_only(self):
        self.args.image = 'pi-web'
        with patch.object(self.check, 'preflight'), patch.object(self.check, 'image') as image:
            with redirect_stdout(io.StringIO()):
                self.check.run()
        image.assert_called_once_with('pi-web', 'local-web')

    def test_missing_image_never_creates_resources(self):
        with patch.object(deep, 'checked', side_effect=deep.ProbeError('missing image')), \
                patch.object(deep.tempfile, 'mkdtemp') as create, patch.object(self.check, 'cleanup') as cleanup:
            self.check.image('pi', 'missing')
        create.assert_not_called()
        cleanup.assert_not_called()
        self.assertEqual(self.check.results[0]['status'], 'FAIL')

    def test_collision_never_deleted(self):
        with patch.object(deep, 'checked', return_value='[{"Id":"sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}]'), \
                patch.object(deep, 'command', return_value=self.result()), \
                patch.object(deep.tempfile, 'mkdtemp') as create, patch.object(self.check, 'cleanup') as cleanup:
            self.check.image('pi', 'local-pi')
        create.assert_not_called()
        cleanup.assert_not_called()
        self.assertIn('collision', self.check.results[0]['detail'])

    def exercise_image(self, failure=None):
        def checked(argv, **kwargs):
            if argv[:3] == ['podman', 'image', 'inspect']:
                return '[{"Id":"sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", "Labels":{"version":"test"}}]'
            return ''
        return (patch.object(deep, 'checked', side_effect=checked),
                patch.object(deep, 'command', return_value=self.result(1, 'not-found')),
                patch.object(self.check, 'prepare', side_effect=failure))

    def test_timeout_and_interrupt_both_cleanup(self):
        for failure in (deep.ProbeError('start timed out'), KeyboardInterrupt()):
            with self.subTest(failure=failure):
                patches = self.exercise_image(failure)
                with patches[0], patches[1], patches[2], patch.object(self.check, 'cleanup') as cleanup:
                    try:
                        self.check.image('pi', 'local-pi')
                    except KeyboardInterrupt:
                        self.assertIsInstance(failure, KeyboardInterrupt)
                cleanup.assert_called_once()
                # Mock cleanup leaves these synthetic paths; remove only our test temp files.
                _, _, workspace, private = cleanup.call_args.args
                self.assertEqual(workspace.parent, self.home)
                import shutil
                shutil.rmtree(workspace)
                shutil.rmtree(private)

    def test_cleanup_failure_lists_scoped_resources(self):
        patches = self.exercise_image(deep.ProbeError('start failed'))
        with patches[0], patches[1], patches[2], patch.object(self.check, 'cleanup',
                side_effect=deep.ProbeError('manager unavailable')) as cleanup:
            self.check.image('pi', 'local-pi')
        result = next(item for item in self.check.results if item['check'] == 'pi: cleanup')
        self.assertEqual(result['status'], 'FAIL')
        self.assertIn('do not prune globally', result['detail'])
        self.assertIn(self.check.run_id, result['detail'])
        import shutil
        for path in cleanup.call_args.args[-2:]:
            shutil.rmtree(path)

    def test_cleanup_retains_all_data_if_service_state_unknown(self):
        workspace = self.home / 'workspace'
        workspace.mkdir()
        private = self.home / 'private'
        private.mkdir()
        with patch.object(deep, 'command', return_value=self.result(1)), patch.object(deep, 'checked') as checked:
            with self.assertRaisesRegex(deep.ProbeError, 'stopped service'):
                self.check.cleanup('deep-owned', [], workspace, private)
        checked.assert_not_called()
        self.assertTrue(workspace.exists())
        self.assertTrue(private.exists())

    def test_successful_cleanup_removes_only_exact_resources(self):
        name = 'deep-' + 'a' * 32 + '-pi'
        workspace = self.home / 'workspace'; workspace.mkdir()
        private = self.home / 'private'; private.mkdir()
        self.check.quadlets.mkdir(parents=True)
        target = self.check.quadlets / f'crowsl-{name}.container'; target.touch()
        other = self.check.quadlets / 'crowsl-user.container'; other.touch()
        def run(argv, **kwargs):
            return self.result(output='inactive') if 'show' in argv else self.result()
        with patch.object(deep, 'command', side_effect=run), patch.object(deep, 'checked') as checked:
            self.check.cleanup(name, [f'crowsl-{name}-pi'], workspace, private)
        commands = [call.args[0] for call in checked.call_args_list]
        self.assertIn(['podman', 'volume', 'rm', f'crowsl-{name}-pi'], commands)
        self.assertFalse(workspace.exists())
        self.assertFalse(target.exists())
        self.assertTrue(other.exists())
        self.assertFalse(any('prune' in cmd for cmd in commands))

    def test_prepare_uses_real_quadlet_writer_and_private_instance_config(self):
        name = 'deep-' + 'a' * 32 + '-pi'
        private = self.home / 'private'
        self.check.quadlets.mkdir(parents=True)
        # The production CA directory is not available on the test host. Supply
        # only that fixture; all instance/Quadlet generation remains real.
        ca = self.home / 'ca'; ca.mkdir(); (ca / 'ca-certificates.crt').write_text('fixture')
        script = '''set -Eeuo pipefail
KIT_DIR=$1; WORKSPACE_ROOT=$2; QUADLET_DIR=$3
for module in common workspace instances certificates ui doctor_deep; do source "$KIT_DIR/lib/$module.sh"; done
ca_directory() { printf '%s\\n' "$TEST_CA"; }
deep_prepare "$4" sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa pi "$2" '' "$5"
'''
        result = subprocess.run(['bash', '-c', script, 'test', str(ROOT), str(self.home),
                                 str(self.check.quadlets), name, str(private)],
                                env=dict(os.environ, TEST_CA=str(ca)), capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        quadlet = (self.check.quadlets / f'crowsl-{name}.container').read_text()
        for expected in ('Network=none', 'NoNewPrivileges=true', 'DropCapability=all', 'Pull=never', 'UserNS=keep-id'):
            self.assertIn(expected, quadlet)
        self.assertNotIn('/run/crowsl-proxy', quadlet)
        self.assertTrue((private / 'containers' / f'{name}.conf').exists())
        self.assertFalse((self.home / 'config/crowsl/containers').exists())

    def test_pi_web_uses_actual_workspace_and_session_contract(self):
        values = [{'workspaces': [{'id': 'ws', 'path': '/workspace'}]},
                  {'session': {'id': 'session'}}, {'session': {'id': 'session'}}]
        with patch.object(deep, 'prepare_workspace') as prepare, patch.object(deep, 'stream_probe') as stream, \
                patch.object(deep, 'api', side_effect=values) as api:
            self.check.browser_probe('example', 'pi-web', 12345)
        prepare.assert_called_once()
        stream.assert_called_once_with(12345, '/api/sessions/session/events')
        self.assertEqual(api.call_args_list[1].args, (12345, 'POST', '/api/workspaces/ws/sessions'))
        self.assertEqual(self.check.results[-1]['status'], 'PASS')

    def test_agegr_pi_web_only_uses_read_only_get_probes(self):
        providers = {'providers': [], 'oauthProviders': [], 'apiKeyProviders': [], 'providerNames': {}}
        sessions = {'sessions': [], 'runningSessionIds': [], 'awaitingInputSessionIds': []}
        with patch.object(deep, 'prepare_workspace') as prepare, \
                patch.object(deep, 'api', side_effect=[providers, sessions]) as api:
            self.check.browser_probe('example', 'pi-web', 12345, agegr=True)
        prepare.assert_not_called()
        self.assertEqual([(call.args[1], call.args[2]) for call in api.call_args_list], [
            ('GET', '/api/auth/providers'), ('GET', '/api/sessions')])
        self.assertTrue(all(call.args[1] == 'GET' for call in api.call_args_list))
        self.assertEqual(self.check.results[-2]['status'], 'PASS')
        self.assertEqual(self.check.results[-1]['status'], 'NOT TESTED')

    def test_paperclip_bootstrap_does_not_claim_task_execution(self):
        self.check.metadata['images']['paperclip'] = {}
        companies = [{'id': 'one', 'description': 'CroWSL managed Pi workspace: example'}]
        with patch.object(deep, 'checked') as execute, patch.object(deep, 'api', side_effect=[
                companies, [{'adapterType': 'pi_local'}]]):
            self.check.browser_probe('example', 'paperclip', 12345)
        self.assertIn('crowsl-deep-no-request', execute.call_args.args[0][-1])
        self.assertEqual(self.check.results[-1]['status'], 'NOT TESTED')

    def test_successful_image_uses_immutable_id_and_always_cleans_up(self):
        digest = 'b' * 64  # Podman can return bare IDs.
        def checked(argv, **kwargs):
            if argv[:3] == ['podman', 'image', 'inspect']:
                return json.dumps([{'Id': digest}])
            return ''
        with patch.object(deep, 'checked', side_effect=checked), \
                patch.object(deep, 'command', return_value=self.result(1, 'not-found')), \
                patch.object(self.check, 'prepare') as prepare, \
                patch.object(deep, 'wait_ready', return_value=0), \
                patch.object(self.check, 'pi_probe') as probe, \
                patch.object(self.check, 'security_probe') as security, \
                patch.object(self.check, 'cleanup') as cleanup:
            self.check.image('pi', 'local-pi')
        self.assertEqual(prepare.call_args.args[1], 'sha256:' + digest)
        probe.assert_called_once()
        security.assert_called_once()
        self.assertEqual(security.call_args.args[-1], prepare.call_args.args[-1])
        cleanup.assert_called_once()
        self.assertFalse(any(item['status'] == 'FAIL' for item in self.check.results))
        import shutil
        for path in cleanup.call_args.args[-2:]:
            shutil.rmtree(path)

    def test_security_probe_checks_private_shared_directory(self):
        private = self.home / 'private'
        with patch.object(deep, 'Assessment') as assessment:
            assessment.return_value.results = []
            self.check.security_probe('deep-test', 'pi', self.home, 0, private)
        self.assertEqual(assessment.call_args.kwargs['shared_directory'], private / 'shared')

    def test_readiness_failure_cleans_up_without_running_later_probes(self):
        patches = self.exercise_image()
        with patches[0], patches[1], patches[2], patch.object(deep, 'wait_ready', return_value=1), \
                patch.object(self.check, 'pi_probe') as probe, patch.object(self.check, 'cleanup') as cleanup:
            self.check.image('pi', 'local-pi')
        probe.assert_not_called()
        cleanup.assert_called_once()
        self.assertIn('120 seconds', self.check.results[0]['detail'])
        import shutil
        for path in cleanup.call_args.args[-2:]:
            shutil.rmtree(path)

    def test_sse_requires_a_real_heartbeat_and_closes_connection(self):
        for status, content_type, lines, valid in (
                (200, 'text/event-stream', [b'id: 1\n', b'event: heartbeat\n'], True),
                (200, 'text/event-stream', [b''], False),
                (200, 'text/html', [], False),
                (403, 'text/event-stream', [], False)):
            from unittest.mock import MagicMock
            connection = MagicMock()
            response = connection.getresponse.return_value
            response.status = status
            response.getheader.return_value = content_type
            response.readline.side_effect = lines
            with patch.object(deep.http.client, 'HTTPConnection', return_value=connection):
                if valid:
                    deep.stream_probe(12345, '/api/sessions/test/events')
                else:
                    with self.assertRaises(deep.ProbeError):
                        deep.stream_probe(12345, '/api/sessions/test/events')
            connection.close.assert_called_once()

    def test_cli_rejects_invalid_options_before_runtime(self):
        for args in (['--image', 'wrong'], ['--image'], ['--provider'], ['extra']):
            result = subprocess.run(['bash', str(ROOT / 'crowsl'), 'doctor', 'deep', *args],
                                    capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('error:', result.stderr)


if __name__ == '__main__':
    unittest.main()
