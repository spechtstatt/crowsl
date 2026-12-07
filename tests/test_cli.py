"""Host-safe CLI and module regression tests (no Podman or systemd needed)."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class CliTests(unittest.TestCase):
    def run_cli(self, *args):
        with tempfile.TemporaryDirectory() as home:
            env = dict(os.environ, HOME=home, XDG_CONFIG_HOME=home + '/config')
            env.pop('CROWSL_DIR', None)
            return subprocess.run(['bash', str(ROOT / 'crowsl'), *args], env=env,
                                  capture_output=True, text=True)

    def test_overview_is_text_only(self):
        for args in ((), ('overview',)):
            with self.subTest(args=args):
                result = self.run_cli(*args)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn('CroWSL ' + (ROOT / 'VERSION').read_text().strip(), result.stdout)
                self.assertIn('\n\nWSL distribution:', result.stdout)
                self.assertNotIn('.XXXX.', result.stdout)
                self.assertIn('Instances: none', result.stdout)

    def test_version_from_checkout(self):
        result = self.run_cli('version')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), (ROOT / 'VERSION').read_text().strip())

    def test_help_and_unknown_command(self):
        self.assertIn('Usage: crowsl', self.run_cli('--help').stdout)
        result = self.run_cli('does-not-exist')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Unknown command', result.stderr)

    def test_recreate_is_removed_without_an_alias(self):
        self.assertNotIn('recreate', self.run_cli('help').stdout)
        result = self.run_cli('recreate', 'dev')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Unknown command', result.stderr)

    def test_help_keeps_descriptions_aligned_and_wraps_long_signatures(self):
        result = self.run_cli('help')
        self.assertEqual(result.returncode, 0, result.stderr)
        for signature, description in (
            ('workspace set [--path WINDOWS_PATH] [--keep-aliases]', 'Configure and mount the Windows workspace root folder'),
            ('shell [NAME] [-t|--terminal]', 'Open the Pi shell (Bash shell with --terminal)'),
            ('network set [NAME] [--profile PROFILE]', "Select and apply an instance's network profile"),
            ('network profiles show [--profile PROFILE]', 'Inspect network profiles and their rule files'),
            ('doctor repair podman-namespace', 'Explicitly repair the mount namespace'),
        ):
            with self.subTest(signature=signature):
                self.assertIn('  ' + signature + '\n' + ' ' * 29 + description, result.stdout)
        for signature, description in (
            ('install --source DIR', 'Install/upgrade application files from a local directory'),
            ('crow', 'Guided first-time sandbox setup (safe to rerun)'),
            ('start [NAME|--all]', 'Start one or all instances'),
            ('version', 'Print installed CroWSL version'),
        ):
            with self.subTest(signature=signature):
                self.assertIn(f'  {signature:<27}{description}', result.stdout.splitlines())
        self.assertIn('  -h, --help                 Show help\n\nGlobal options', result.stdout)
        self.assertTrue(result.stdout.endswith('scripts must supply the missing values.\n\n'))

    def test_help_places_images_immediately_after_instances(self):
        output = self.run_cli('help').stdout
        headings = [line for line in output.splitlines() if line.endswith(':')]
        instances = headings.index('Instances:')
        self.assertEqual(headings[instances + 1], 'Images:')

    def test_help_marks_crow_options_individually_optional(self):
        output = self.run_cli('help').stdout
        self.assertIn(
            '    [--instance NAME] [--image VARIANT] [--profile PROFILE]\n'
            '    [--workspace WINDOWS_PATH] [--project PATH]\n'
            '    [--runtime-only] [--no-image-build] [--start|--no-start]\n', output)
        self.assertLess(output.index('Other:'), output.index('Global options'))

    def test_create_start_flags_and_completion_spacing(self):
        script = f'''
source {str(ROOT / 'lib/common.sh')!r}
source {str(ROOT / 'lib/cli.sh')!r}
require_rootless() {{ :; }}
configure_instance() {{
  INSTANCE_CREATE_START=ask
  while (($#)); do
    case "$1" in --start) INSTANCE_CREATE_START=yes;; --no-start) INSTANCE_CREATE_START=no;; esac
    shift
  done
  printf 'Created instance: demo\\n  Startup: manual\\n'
}}
service_action() {{ printf 'START:%s\\n' "$*"; }}
'''
        result = subprocess.run(
            ['bash', '-c', script + 'main create demo --start'],
            env=dict(os.environ, HOME=tempfile.gettempdir(), NON_INTERACTIVE='yes'), capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.endswith('Startup: manual\n\nSTART:start demo\n\n'))
        result = subprocess.run(
            ['bash', '-c', script + 'main create demo --no-start'],
            env=dict(os.environ, HOME=tempfile.gettempdir(), NON_INTERACTIVE='yes', ASSUME_YES='yes'), capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, 'Created instance: demo\n  Startup: manual\n\n')
        result = subprocess.run(
            ['bash', '-c', script + 'main create demo'],
            env=dict(os.environ, HOME=tempfile.gettempdir(), NON_INTERACTIVE='yes', ASSUME_YES='yes'), capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, 'Created instance: demo\n  Startup: manual\n\n')

    def test_help_groups_advanced_installation_and_diagnostics_without_old_aliases(self):
        output = self.run_cli('help').stdout
        advanced = output.index('Advanced:')
        diagnostics = output.index('Diagnostics:')
        self.assertGreater(output.index('install --source DIR'), advanced)
        self.assertGreater(output.index('template clean'), advanced)
        self.assertGreater(output.index('doctor [NAME]'), diagnostics)
        self.assertIn('doctor network [NAME]', output)
        self.assertNotIn('\n  doctor check ', output)
        self.assertNotIn('network log', output)
        self.assertNotIn('init|crow', output)
        self.assertIn('Guided first-time sandbox setup', output)
        result = self.run_cli('init')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Unknown command: init', result.stderr)

    def test_global_options_work_before_or_after_command_and_are_documented_once(self):
        for args in (('--yes', '--non-interactive', 'version'),
                     ('version', '--yes', '--non-interactive')):
            result = self.run_cli(*args)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), (ROOT / 'VERSION').read_text().strip())
        help_text = self.run_cli('help').stdout
        self.assertIn('Global options', help_text)
        self.assertNotIn('--approve', help_text)
        self.assertNotIn('--dry-run|--yes', help_text)
        self.assertNotIn('[--yes]', help_text)

    def test_global_yes_reaches_confirmation_but_does_not_guess_missing_inputs(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            commands = home / 'bin'
            commands.mkdir()
            for name, script in {
                'id': 'echo 1000',
                'systemctl': ':',
                'podman': 'if [ "$1" = info ]; then echo true; fi',
            }.items():
                path = commands / name
                path.write_text('#!/bin/sh\n' + script + '\n')
                path.chmod(0o755)
            instances = home / 'config/crowsl/containers'
            instances.mkdir(parents=True)
            target = instances / 'dev.conf'
            target.write_text('INSTANCE_IMAGE=test\nINSTANCE_NETWORK=offline\n')
            runtime = home / 'runtime'
            socket_dir = runtime / 'crowsl/ui/dev'
            socket_dir.mkdir(parents=True)
            env = dict(os.environ, HOME=directory, XDG_CONFIG_HOME=str(home / 'config'),
                       XDG_RUNTIME_DIR=str(runtime),
                       PATH=str(commands) + ':' + os.environ['PATH'])
            env.pop('CROWSL_DIR', None)
            result = subprocess.run(['bash', str(ROOT / 'crowsl'), '--yes', '--non-interactive',
                                     'delete', 'dev'], env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(target.exists())
            self.assertFalse(socket_dir.exists())
            result = subprocess.run(['bash', str(ROOT / 'crowsl'), '--yes', '--non-interactive',
                                     'create'], env=env, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('Missing Instance name. Supply it explicitly with the first argument.', result.stderr)

    def test_aggregate_preset_preview_is_read_only_and_available(self):
        result = self.run_cli('network', 'profiles', 'show', '--profile', 'common-agents')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Preview of profile rules.', result.stdout)
        self.assertIn('api.githubcopilot.com', result.stdout)
        self.assertIn('api.openai.com', result.stdout)

    def test_openai_preview_has_no_validation_warning(self):
        preview = self.run_cli('network', 'profiles', 'show', '--profile', 'openai')
        self.assertEqual(preview.returncode, 0, preview.stderr)
        self.assertNotIn('unchecked', preview.stderr)
        self.assertNotIn('experimental', preview.stderr)
        self.assertNotIn('Network profile openai:', preview.stderr)

    def test_instance_network_show_selects_instance_and_reports_files(self):
        with tempfile.TemporaryDirectory() as home:
            config = Path(home) / 'config'
            containers = config / 'crowsl/containers'
            containers.mkdir(parents=True)
            (containers / 'dev.conf').write_text(
                'INSTANCE_IMAGE=localhost/crowsl-pi:latest\n'
                'INSTANCE_VARIANT=pi\nINSTANCE_NETWORK=openai\nINSTANCE_POLICY_VERSION=2\n')
            commands = Path(home) / 'bin'
            commands.mkdir()
            systemctl = commands / 'systemctl'
            systemctl.write_text('#!/bin/sh\nexit 1\n')
            systemctl.chmod(0o755)
            result = subprocess.run(['bash', str(ROOT / 'crowsl'), 'network', 'show'],
                                    env=dict(os.environ, HOME=home, XDG_CONFIG_HOME=str(config),
                                             PATH=str(commands) + ':' + os.environ['PATH']),
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('Instance: dev', result.stdout)
            self.assertIn('Prepared domains (active policy is unverified)', result.stdout)
            self.assertIn(str(config / 'crowsl/network/instances/dev.domains'), result.stdout)
            self.assertFalse((config / 'crowsl/network/active').exists())

    def test_removed_network_commands_are_rejected(self):
        for args in (('list',), ('profiles', 'list'), ('show', 'effective', 'dev'),
                     ('show', 'changes', 'dev'), ('show', '--profile', 'openai')):
            with self.subTest(args=args):
                self.assertNotEqual(self.run_cli('network', *args).returncode, 0)
        self.assertIn('Usage:', self.run_cli('network').stdout)

    def test_rootful_operations_rejected_before_podman_execution(self):
        result = subprocess.run(['bash', '-c',
                                 'source "$1/lib/common.sh"; id() { echo 0; }; '
                                 'podman() { echo unexpected; }; require_rootless', 'test', str(ROOT)],
                                capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, '')
        self.assertIn('normal Linux user', result.stderr)

    def test_modules_only_define_functions(self):
        with tempfile.TemporaryDirectory() as home:
            script = '\n'.join(f'source "{path}"' for path in sorted((ROOT / 'lib').glob('*.sh')))
            result = subprocess.run(['bash', '-eu', '-c', script], cwd=home,
                                    env=dict(os.environ, HOME=home), capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, '')
            self.assertEqual(result.stderr, '')
            self.assertEqual(list(Path(home).iterdir()), [])

    def test_shell_opens_pi_unless_terminal_requested(self):
        for variant, flags, expected in (
                (variant, flags, 'bash' if flags else 'pi')
                for variant in ('pi', 'pi-web', 'paperclip', 'custom')
                for flags in ([], ['--terminal'], ['-t'])):
            with self.subTest(variant=variant, flags=flags), tempfile.TemporaryDirectory() as directory:
                binary = Path(directory) / 'podman'
                binary.write_text('#!/bin/sh\nprintf "%s\\n" "$*"\n')
                binary.chmod(0o755)
                script = '''
source "$1/lib/cli.sh"
require_rootless() { :; }
service_action() { [[ "$*" == 'start dev' ]]; }
load_instance() { INSTANCE_VARIANT=$TEST_VARIANT; }
shift
main shell dev "$@"
'''
                result = subprocess.run(['bash', '-c', script, 'test', str(ROOT), *flags],
                                        env=dict(os.environ, TEST_VARIANT=variant, PATH=directory+':'+os.environ['PATH']),
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.strip(), 'exec -it -w /workspace crowsl-dev ' + expected)

    def test_doctor_provides_extra_shell_and_wsl_guidance(self):
        result = subprocess.run(['bash', '-c',
                                 'source "$1/lib/diagnostics.sh"; doctor_guidance dev', 'test', str(ROOT)],
                                env=dict(os.environ, WSL_DISTRO_NAME="CroWSL's Lab"),
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('crowsl shell dev --terminal', result.stdout)
        self.assertIn('crowsl doctor security dev', result.stdout)
        self.assertIn("wsl -d 'CroWSL''s Lab'", result.stdout)
        self.assertIn("wsl --terminate 'CroWSL''s Lab'", result.stdout)
        lines = result.stdout.splitlines()
        commands = {
            'troubleshooting': ('crowsl shell dev --terminal', 'crowsl doctor security dev'),
            'windows': ("wsl -d 'CroWSL''s Lab'", "wsl --terminate 'CroWSL''s Lab'"),
        }
        for heading, pair in commands.items():
            with self.subTest(block=heading):
                columns = [next(line.index(command) for line in lines if command in line)
                           for command in pair]
                self.assertEqual(*columns)

    def test_noninteractive_selection_without_instances(self):
        result = self.run_cli('--non-interactive', 'status')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('No instances', result.stderr)


if __name__ == '__main__':
    unittest.main()
