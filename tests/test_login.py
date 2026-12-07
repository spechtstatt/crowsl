"""Login header stays read-only and quiet outside interactive Bash terminals."""
import errno
import os
from pathlib import Path
import pty
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class LoginTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        # Exercise symlink resolution and installation paths containing spaces.
        self.prefix = self.root / 'CroWSL install'
        (self.prefix / 'provisioning').mkdir(parents=True)
        shutil.copyfile(ROOT / 'provisioning/login.sh', self.prefix / 'provisioning/login.sh')
        (self.prefix / 'VERSION').write_text('0.2.7\n')
        self.hook = self.root / 'crowsl.sh'
        self.hook.symlink_to(self.prefix / 'provisioning/login.sh')
        self.env = dict(os.environ, HOME=str(self.root), XDG_CONFIG_HOME=str(self.root / '.config'),
                        CROWSL_DIR='/nonexistent')
        # Login must not execute application/user configuration.
        config = self.root / '.config/crowsl'
        config.mkdir(parents=True)
        (config / 'crowsl.conf').write_text('echo unexpected-config; exit 99\n')

    def run_hook(self, interactive=True, terminal=True, shell='bash'):
        command = [shell]
        if shell == 'bash':
            command += ['--noprofile', '--norc']
        if interactive:
            command += ['-i']
        command += ['-c', '. "$1"; test -z "${crowsl_root+x}${crowsl_version+x}"',
                    'test', str(self.hook)]
        if not terminal:
            return subprocess.run(command, env=self.env, capture_output=True, text=True)
        master, slave = pty.openpty()
        try:
            result = subprocess.run(command, env=self.env, stdout=slave, stderr=subprocess.PIPE,
                                    text=True, timeout=10)
            os.close(slave)
            slave = None
            output = b''
            while True:
                try:
                    chunk = os.read(master, 4096)
                except OSError as error:
                    if error.errno == errno.EIO:
                        break
                    raise
                if not chunk:
                    break
                output += chunk
            result.stdout = output.decode().replace('\r\n', '\n')
            return result
        finally:
            if slave is not None:
                os.close(slave)
            os.close(master)

    def test_interactive_terminal_header_and_live_version(self):
        self.prepare_upgrade_tracking()
        (self.root / '.config/crowsl/containers').mkdir()
        (self.root / '.config/crowsl/containers/dev.conf').write_text('fixture\n')
        for version in ('0.2.7', '0.2.8'):
            (self.prefix / 'VERSION').write_text(version + '\n')
            result = self.run_hook()
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn('.XXXX.', result.stdout)
            self.assertIn('\nCroWSL ' + version + '\n\n', result.stdout)
            hints = [
                ('crowsl list', 'List instances'),
                ('crowsl start [NAME]', 'Start an instance'),
                ('crowsl shell [NAME]', 'Open the Pi shell'),
                ('crowsl stop [NAME]', 'Stop an instance'),
                ('crowsl help', 'Show all commands'),
            ]
            self.assertTrue(result.stdout.endswith(
                ''.join(f'  {command:<21} {description}\n' for command, description in hints) + '\n'))
            self.assertNotIn('unexpected-config', result.stdout)
            self.assertNotIn('crowsl crow', result.stdout)

    def prepare_upgrade_tracking(self):
        shutil.copytree(ROOT / 'lib', self.prefix / 'lib')
        (self.prefix / 'config').mkdir()
        shutil.copyfile(ROOT / 'config/upgrade.json', self.prefix / 'config/upgrade.json')
        (self.prefix / 'install-manifest.txt').write_text('VERSION\ncrowsl\ninstall-manifest.txt\nconfig/upgrade.json\n')
        (self.prefix / 'crowsl').write_text('# fixture\n')
        return self.root / '.config/crowsl'

    def test_upgrade_notice_persists_until_successful_receipt(self):
        state = self.prepare_upgrade_tracking()
        (state / 'containers').mkdir()
        definition = state / 'containers/dev.conf'
        definition.write_text('exit 99 # must never execute during login\n')
        for _ in range(2):
            result = self.run_hook()
            self.assertIn('CroWSL environment upgrade required', result.stdout)
            self.assertIn('Last completed upgrade: never', result.stdout)
            self.assertIn('\n\nFinish the environment upgrade:\n  crowsl upgrade\n\n', result.stdout)
            self.assertNotIn('==================================================', result.stdout)
        subprocess.run(['python3', str(self.prefix / 'lib/upgrade_state.py'), 'record',
                        '--root', str(self.prefix), '--state', str(state), '--instance', 'dev'], check=True)
        subprocess.run(['python3', str(self.prefix / 'lib/upgrade_state.py'), 'complete',
                        '--root', str(self.prefix), '--state', str(state)], check=True)
        self.assertNotIn('CroWSL environment upgrade required', self.run_hook().stdout)
        self.assertIn('Environment up to date.', self.run_hook().stdout)
        (self.prefix / 'VERSION').write_text('0.2.8\n')
        self.assertIn('CroWSL environment upgrade required', self.run_hook().stdout)
        self.assertIn('Last completed upgrade: 0.2.7', self.run_hook().stdout)
        self.assertEqual(self.run_hook(terminal=False).stdout, '')

    def test_unreadable_upgrade_version_remains_unknown(self):
        state = self.prepare_upgrade_tracking()
        receipt = state / 'upgrades/environment.json'
        receipt.parent.mkdir()
        receipt.write_text('{"version": "invalid"}')
        self.assertIn('Last completed upgrade: unknown', self.run_hook().stdout)

    def test_fresh_environment_prompts_for_setup_then_tracked_empty_environment_can_need_upgrade(self):
        state = self.prepare_upgrade_tracking()
        for _ in range(2):
            result = self.run_hook()
            self.assertIn('CroWSL setup required.', result.stdout)
            self.assertIn('crowsl crow           Start guided setup', result.stdout)
            self.assertIn('crowsl help           Show all commands', result.stdout)
            self.assertNotIn('crowsl start', result.stdout)
            self.assertNotIn('crowsl stop', result.stdout)
            self.assertNotIn('upgrade required', result.stdout)
        subprocess.run(['python3', str(self.prefix / 'lib/upgrade_state.py'), 'complete',
                        '--root', str(self.prefix), '--state', str(state)], check=True)
        result = self.run_hook()
        self.assertNotIn('upgrade required', result.stdout)
        self.assertIn('Environment up to date.', result.stdout)
        self.assertIn('crowsl start [NAME]', result.stdout)
        self.assertNotIn('crowsl crow', result.stdout)
        (self.prefix / 'VERSION').write_text('0.2.8\n')
        self.assertIn('CroWSL environment upgrade required', self.run_hook().stdout)

    def test_maintenance_adapter_runs_after_header_only_in_terminal(self):
        adapter = self.prefix / 'provisioning/distributions/ubuntu.py'
        adapter.parent.mkdir()
        adapter.write_text("print('Ubuntu maintenance: fixture notice')\n")
        result = self.run_hook()
        self.assertIn('Ubuntu maintenance: fixture notice', result.stdout)
        self.assertLess(result.stdout.index('crowsl help'), result.stdout.index('Ubuntu maintenance:'))
        self.assertEqual(self.run_hook(terminal=False).stdout, '')
        self.assertEqual(self.run_hook(interactive=False).stdout, '')

    def test_noninteractive_and_redirected_shells_stay_quiet(self):
        for interactive, terminal in ((False, True), (False, False), (True, False)):
            with self.subTest(interactive=interactive, terminal=terminal):
                result = self.run_hook(interactive, terminal)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, '')

    def test_non_bash_shell_safely_skips_header(self):
        result = self.run_hook(shell='dash')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, '')


if __name__ == '__main__':
    unittest.main()
