"""Local setup inspection, startup UX, and Paperclip bootstrap contract tests."""
import fcntl
import os
import pty
import select
import termios
import time
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'network'))
import agent_setup


class AgentSetupTests(unittest.TestCase):
    def shell(self, body):
        script = f'''set -Eeuo pipefail
KIT_DIR={ROOT}
source "$KIT_DIR/lib/common.sh"
source "$KIT_DIR/lib/agent_setup.sh"
source "$KIT_DIR/lib/startup.sh"
INSTANCE_VARIANT=paperclip
INSTANCE_IMAGE=test
instance_app_label() {{ echo Paperclip; }}
show_ui_endpoint() {{ echo URL; }}
show_preview_endpoint() {{ :; }}
wait_instance_ready() {{ echo WAIT; }}
prepare_paperclip() {{ echo PREPARE; }}
''' + body
        return subprocess.run(['bash', '-c', script], capture_output=True, text=True)

    def test_credentials_then_readiness_then_bootstrap_then_url(self):
        result = self.shell('check_agent_setup() { return 0; }; finish_instance_start dev')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('provider access not verified', result.stdout)
        self.assertLess(result.stdout.index('credentials available'), result.stdout.index('WAIT'))
        self.assertLess(result.stdout.index('WAIT'), result.stdout.index('PREPARE'))
        self.assertLess(result.stdout.index('PREPARE'), result.stdout.index('URL'))

    def test_setup_failure_never_prints_ready_or_url_or_provisions(self):
        for code, message in [(3, 'No agent provider credentials'), (4, 'no Pi provider/model'),
                              (2, 'status is unknown')]:
            with self.subTest(code=code):
                result = self.shell(f'check_agent_setup() {{ return {code}; }}; finish_instance_start dev')
                self.assertEqual(result.returncode, code)
                self.assertIn(message, result.stdout)
                self.assertIn('instance remains running', result.stdout)
                self.assertIn('crowsl shell dev', result.stdout)
                self.assertIn('crowsl doctor dev', result.stdout)
                for forbidden in ('WAIT', 'PREPARE', 'URL', 'is ready.'):
                    self.assertNotIn(forbidden, result.stdout)

    def test_login_returns_rechecks_before_waiting(self):
        result = self.shell('''
check_agent_setup() { if [[ "${LOGGED_IN:-no}" == yes ]]; then return 0; else return 3; fi; }
offer_pi_shell() { echo LOGIN; LOGGED_IN=yes; }
finish_instance_start dev
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertLess(result.stdout.index('LOGIN'), result.stdout.index('Checking agent'))
        self.assertLess(result.stdout.index('Checking agent'), result.stdout.index('WAIT'))

    def test_failed_login_is_rechecked_and_remains_incomplete(self):
        result = self.shell('''
check_agent_setup() { return 3; }
offer_pi_shell() { echo LOGIN; return 0; }
finish_instance_start dev
''')
        self.assertEqual(result.returncode, 3)
        self.assertIn('Checking agent', result.stdout)
        self.assertNotIn('WAIT', result.stdout)

    def test_shell_escape_hatch_does_not_check_or_wait(self):
        result = self.shell('check_agent_setup() { echo CHECK; }; CROWSL_OPENING_SHELL=yes finish_instance_start dev')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, '')

    def test_noninteractive_and_yes_do_not_attach(self):
        for options in ('NON_INTERACTIVE=yes', 'ASSUME_YES=yes', 'NON_INTERACTIVE=yes; ASSUME_YES=yes'):
            result = self.shell(options + '; podman() { echo ATTACHED; }; offer_pi_shell dev')
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, '')

    def test_real_terminal_offer_default_decline_and_noninteractive(self):
        for options, answer, attached in [('', b'\n', True), ('', b'n\n', False),
                                           ('ASSUME_YES=yes;', None, False),
                                           ('NON_INTERACTIVE=yes;', None, False)]:
            with self.subTest(options=options, answer=answer):
                master, slave = pty.openpty()
                def terminal():
                    os.setsid()
                    fcntl.ioctl(0, termios.TIOCSCTTY, 0)
                command = (f'source "{ROOT}/lib/common.sh"; source "{ROOT}/lib/agent_setup.sh"; ' + options
                           + 'check_agent_setup() { return 3; }; podman() { echo ATTACHED; }; '
                           + 'echo "Starting instance dev. This may take a while to warm up..."; ensure_agent_setup dev')
                process = subprocess.Popen(['bash', '-c', command], stdin=slave,
                                           stdout=slave, stderr=slave, preexec_fn=terminal)
                os.close(slave)
                output = b''
                deadline = time.monotonic() + 5
                try:
                    while time.monotonic() < deadline:
                        if select.select([master], [], [], 0.1)[0]:
                            try:
                                data = os.read(master, 4096)
                            except OSError:
                                break
                            if not data:
                                break
                            output += data
                            if answer is not None and b'[Y/n]' in output:
                                os.write(master, answer)
                                answer = None
                        elif process.poll() is not None:
                            break
                    process.wait(timeout=1)
                    self.assertEqual(b'ATTACHED' in output, attached, output)
                    status = (b'Starting instance dev. This may take a while to warm up...\r\n\r\n'
                              b'No agent provider credentials found.\r\n')
                    guidance = (b'\r\nIn the Pi shell, use /login to sign in and /model to select a model.\r\n'
                                b'Exit the Pi shell when finished.\r\n\r\nOpen the Pi shell now? [Y/n]: ')
                    self.assertTrue(output.startswith(status if options else status + guidance), output)
                    if options:
                        self.assertNotIn(b'/login', output)
                        self.assertNotIn(b'[Y/n]', output)
                finally:
                    if process.poll() is None:
                        process.kill()
                        process.wait()
                    os.close(master)

    def test_timeout_does_not_prepare(self):
        result = self.shell('check_agent_setup() { return 0; }; wait_instance_ready() { return 1; }; finish_instance_start dev')
        self.assertEqual(result.returncode, 1)
        self.assertIn('not ready after 120 seconds', result.stdout)
        self.assertNotIn('PREPARE', result.stdout)

    def test_preparation_failure_has_no_url(self):
        result = self.shell('check_agent_setup() { return 0; }; prepare_paperclip() { return 2; }; finish_instance_start dev')
        self.assertEqual(result.returncode, 2)
        self.assertIn('agent preparation is incomplete', result.stdout)
        self.assertNotIn('URL', result.stdout)

    def test_probe_transport_is_bounded_and_suppresses_errors(self):
        for result in (Mock(returncode=1, stdout='secret', stderr='secret'),
                       Mock(returncode=0, stdout='not json'),
                       Mock(returncode=0, stdout='[]'),
                       Mock(returncode=0, stdout='{"status":"ready"}'),
                       Mock(returncode=0, stdout='{"status":"invalid"}')):
            with patch.object(agent_setup, 'container_script', return_value=result):
                self.assertEqual(agent_setup.inspect('dev'), {'status': 'unknown'})
        with patch.object(agent_setup.subprocess, 'run', return_value=Mock()) as run:
            agent_setup.container_script('dev', 'pi_state.mjs')
            args, kwargs = run.call_args
            self.assertEqual(kwargs['timeout'], 15)
            self.assertIn('crowsl-dev', args[0])
            self.assertIn('-i', args[0])
            self.assertNotIn('-t', args[0])
        with patch.object(agent_setup.subprocess, 'run', return_value=Mock()) as run:
            agent_setup.container_script('dev', 'paperclip_setup.mjs', 'dev', 'provider/model', lock=True)
            self.assertIn('flock', run.call_args.args[0])

    def test_prepare_requires_valid_pi_setup_and_uses_lock(self):
        for status in ('credentials_missing', 'model_missing', 'unknown'):
            with patch.object(sys, 'argv', ['agent_setup.py', 'prepare-paperclip', '--instance', 'dev']), \
                    patch.object(agent_setup, 'inspect', return_value={'status': status}), \
                    patch.object(agent_setup, 'container_script') as script:
                self.assertEqual(agent_setup.main(), agent_setup.CODES[status])
                script.assert_not_called()
        with patch.object(sys, 'argv', ['agent_setup.py', 'prepare-paperclip', '--instance', 'dev']), \
                patch.object(agent_setup, 'inspect', return_value={'status': 'ready', 'model': 'copilot/model'}), \
                patch.object(agent_setup, 'container_script', return_value=Mock(returncode=0, stdout='Prepared')) as script, \
                patch('builtins.print'):
            self.assertEqual(agent_setup.main(), 0)
            script.assert_called_once_with('dev', 'paperclip_setup.mjs', 'dev', 'copilot/model', lock=True)

    @unittest.skipUnless(shutil.which('node'), 'Node optional SDK/bootstrap contract tests')
    def test_node_contracts(self):
        result = subprocess.run(['node', '--test', str(ROOT / 'tests/agent_setup.test.mjs')],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
