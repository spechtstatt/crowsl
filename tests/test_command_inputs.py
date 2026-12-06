"""Routing/omitted-input rules with all operational commands stubbed."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class CommandInputTests(unittest.TestCase):
    def run_command(self, body, names='', interactive=False):
        with tempfile.TemporaryDirectory() as directory:
            env = dict(os.environ, HOME=directory, KIT_DIR=str(ROOT), NAMES=names,
                       NON_INTERACTIVE='no' if interactive else 'yes')
            return subprocess.run(['bash', '-c', '''
set -Eeuo pipefail
for module in common network_cli doctor_cli workspace images onboarding; do source "$KIT_DIR/lib/$module.sh"; done
all_instances() { [[ -z "$NAMES" ]] || printf '%s\\n' "$NAMES"; }
load_instance() { printf '%s\\n' "$NAMES" | grep -Fx -- "$1" >/dev/null || fail "Unknown instance: $1"; }
doctor_health() { printf 'HEALTH:%s\\n' "$1"; }
security_check() { load_instance "$1"; printf 'SECURITY:%s\\n' "$1"; }
python3() { printf 'LOGS:%s\\n' "$*"; }
network_set() { load_instance "$1"; printf 'SET:%s:%s\\n' "$1" "$2"; }
choose_network() { fail 'Profile required in scripts'; }
''' + body], cwd=ROOT, env=env, capture_output=True, text=True)

    def test_doctor_checks_host_without_instances_or_selects_single_instance(self):
        result = self.run_command('doctor_command')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, 'HEALTH:\n')
        result = self.run_command('doctor_command', names='dev')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Selected instance: dev', result.stderr)
        self.assertEqual(result.stdout, 'HEALTH:dev\n')

    def test_multiple_instances_require_explicit_choice_in_scripts(self):
        for body in ('doctor_command', 'doctor_command security', 'doctor_command network --blocked',
                     'network_command set --profile openai'):
            with self.subTest(body=body):
                result = self.run_command(body, names='one\ntwo')
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('Supply it explicitly', result.stderr)
                self.assertEqual(result.stdout, '')
        result = self.run_command('doctor_command two', names='one\ntwo')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, 'HEALTH:two\n')

    def test_doctor_network_scopes_logs_and_accepts_flags_in_any_order(self):
        result = self.run_command('doctor_command network --blocked --limit 5 dev --follow --json', names='dev')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('--instance dev --decision DENY --limit 5 --follow --json', result.stdout)
        result = self.run_command('doctor_command network --allowed', names='dev')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('--instance dev --decision ALLOW', result.stdout)

    def test_invalid_log_options_fail_before_reading_logs(self):
        for args in ('--limit', '--limit 0', '--limit nope', '--limit 10001',
                     '--blocked --allowed', '--unknown', 'dev other'):
            with self.subTest(args=args):
                result = self.run_command('doctor_command network ' + args, names='dev')
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn('LOGS:', result.stdout)

    def test_network_set_uses_named_profile_and_consistent_instance_selection(self):
        for args in ('dev --profile openai', '--profile openai dev', '--profile openai'):
            with self.subTest(args=args):
                result = self.run_command('network_command set ' + args, names='dev')
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, 'SET:dev:openai\n')
        for args in ('dev openai', 'dev --profile', 'dev --profile --other', 'dev --profile openai --profile github-copilot'):
            with self.subTest(args=args):
                result = self.run_command('network_command set ' + args, names='dev')
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn('SET:', result.stdout)

    def test_missing_required_profile_is_not_guessed_in_scripts(self):
        result = self.run_command('network_command set dev', names='dev')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Profile required', result.stderr)
        self.assertEqual(result.stdout, '')

    def test_named_workspace_and_image_arguments_and_missing_script_choices(self):
        result = self.run_command(r'''
init_workspace() { echo "WORKSPACE:$1"; }
mounts_show() { :; }
image_build() { echo "BUILD:$1"; }
workspace_set --path 'D:\My Projects'
image_build_command --image pi
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(r'WORKSPACE:D:\My Projects', result.stdout)
        self.assertIn('BUILD:pi', result.stdout)
        for command in ('workspace_set', 'workspace_set --path', 'image_build_command',
                        'image_build_command --image', 'workspace_set positional', 'image_build_command pi'):
            with self.subTest(command=command):
                result = self.run_command(command)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, '')

    def test_removed_diagnostic_and_init_spellings_are_not_aliases(self):
        result = self.run_command('doctor_command check')
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('HEALTH:', result.stdout)
        result = self.run_command('network_command log')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('crowsl doctor network', result.stderr)
