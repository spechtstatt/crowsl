"""Host-safe onboarding/start choices, including real terminal prompt interaction."""
import errno
import os
from pathlib import Path
import select
import subprocess
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]


class OnboardingTests(unittest.TestCase):
    def setup_script(self):
        return '''
set -Eeuo pipefail
STATE_DIR="$HOME/.config/crowsl"
source lib/common.sh
source lib/crow.sh
source lib/workspace.sh
source lib/instances.sh
source lib/onboarding.sh
source lib/upgrade.sh
podman() { echo "unexpected podman $*" >&2; return 1; }
show_preview_endpoint() { :; }
policy() { :; }
load_instance() { INSTANCE_VARIANT=${TEST_VARIANT:-pi}; INSTANCE_UI_PORT=${TEST_UI_PORT:-}; }
service_action() { printf '%s\n' "$*" >> "$CALLS"; return "${START_EXIT:-0}"; }
'''

    def run_script(self, body, **variables):
        with tempfile.TemporaryDirectory() as directory:
            calls = Path(directory) / 'calls'
            env = dict(os.environ, HOME=directory, CALLS=str(calls), WSL_DISTRO_NAME="CroWSL's Lab", **variables)
            result = subprocess.run(['bash', '-c', self.setup_script() + body], cwd=ROOT, env=env,
                                    capture_output=True, text=True)
            return result, calls.read_text() if calls.exists() else ''

    def test_summary_contains_only_normal_start_stop_and_shell_commands(self):
        result, calls = self.run_script('init_finish dev no')
        self.assertEqual(result.returncode, 0, result.stderr)
        for expected in ('Setup complete for instance dev.\n\n', 'crowsl start dev',
                         'crowsl stop dev', 'Open the Pi shell: crowsl shell dev'):
            self.assertIn(expected, result.stdout)
        for absent in ('--terminal', 'Registration', 'troubleshooting', 'wsl -d', 'wsl --terminate', 'http://'):
            self.assertNotIn(absent, result.stdout)
        self.assertEqual(calls, '')

    def test_browser_summary_has_no_url_or_special_shell_instructions(self):
        for variant, port in (('pi-web', '8732'), ('paperclip', '3100')):
            with self.subTest(variant=variant):
                result, calls = self.run_script('init_finish web yes', TEST_VARIANT=variant, TEST_UI_PORT=port)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotIn('http://', result.stdout)  # URL belongs to the real start action, stubbed here.
                self.assertIn('crowsl shell web', result.stdout)
                self.assertNotIn('--terminal', result.stdout)
                self.assertNotIn('provider', result.stdout)
                self.assertEqual(calls, 'start web\n')

    def test_no_terminal_and_noninteractive_never_prompt_or_start_by_default(self):
        for variables in ({}, {'NON_INTERACTIVE': 'yes'}, {'ASSUME_YES': 'yes'}):
            with self.subTest(variables=variables):
                result, calls = self.run_script("ask_value() { echo unexpected; exit 99; }; init_finish dev ask", **variables)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(calls, '')
                self.assertNotIn('unexpected', result.stdout)

    def test_explicit_start_in_noninteractive_mode(self):
        result, calls = self.run_script('init_finish dev yes', NON_INTERACTIVE='yes')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, 'start dev\n')

    def test_failed_start_is_not_reported_as_success(self):
        result, _ = self.run_script('init_finish dev yes', START_EXIT='7')
        self.assertEqual(result.returncode, 7)

    def test_invalid_flags_fail_before_runtime_mutation(self):
        for args in ('--start --no-start', '--start --start', '--runtime-only --start'):
            result, calls = self.run_script('id() { echo 1000; }; crowsl_crow ' + args)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(calls, '')

    def test_existing_setup_preserved_and_does_not_start_implicitly(self):
        body = '''
id() { echo 1000; }
function . { ID=ubuntu; }
ps() { echo systemd; }
STATE_DIR="$HOME/state"; INSTANCE_DIR="$STATE_DIR/containers"; KIT_DIR="$PWD"
ensure_state() { mkdir -p "$INSTANCE_DIR"; touch "$INSTANCE_DIR/dev.conf"; }
instance_file() { echo "$INSTANCE_DIR/$1.conf"; }
init_packages() { :; }; init_rootless() { :; }; ca_refresh() { :; }; proxy_setup() { :; }
load_instance() { INSTANCE_VARIANT=pi; INSTANCE_UI_PORT=''; INSTANCE_NETWORK=offline; INSTANCE_WORKSPACE=/workspace; }
ensure_podman_mount() { :; }
write_quadlet() { QUADLET_CHANGED=no; }
systemctl() { echo "unexpected systemctl mutation"; return 99; }
crowsl_crow --instance dev
crowsl_crow --instance dev
upgrade_state banner
'''
        result, calls = self.run_script(body)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('unexpected', result.stdout)
        self.assertIn('CroWSL environment upgrade required', result.stdout)
        self.assertEqual(calls, '')

    def test_new_scripted_setup_defaults_to_not_starting_and_accepts_explicit_start(self):
        body = '''
id() { echo 1000; }
function . { ID=ubuntu; }
ps() { echo systemd; }
STATE_DIR="$HOME/crowsl"; INSTANCE_DIR="$STATE_DIR/containers"; KIT_DIR="$PWD"
policy() { CROWSL_ROOT="$KIT_DIR" XDG_CONFIG_HOME="$HOME" python3 "$KIT_DIR/network/policy.py" "$@"; }
ensure_state() { mkdir -p "$INSTANCE_DIR"; }
instance_file() { echo "$INSTANCE_DIR/$1.conf"; }
init_packages() { :; }; init_rootless() { :; }; ca_refresh() { :; }; proxy_setup() { :; }
init_workspace() { :; }; init_project() { echo "$1"; }
WINDOWS_WORKSPACE='D:/AgentWorkspace'
WORKSPACE_ROOT=/workspace
mountpoint() { return 0; }; mounts_check() { :; }
podman() { [[ "$*" == 'image exists image-tag' ]]; }
resolve_image() { echo image-tag; }
configure_instance() {
  printf 'configure:%s\\n' "$*" >> "$CALLS"
  touch "$INSTANCE_DIR/$2.conf"
  policy initialize --instance "$2" >/dev/null
}
crowsl_crow --instance dev --image pi --profile github-copilot --workspace D:/AgentWorkspace --project project
upgrade_state banner
load_instance() { INSTANCE_NETWORK=offline; INSTANCE_WORKSPACE=/workspace; }
ensure_podman_mount() { :; }
write_quadlet() { QUADLET_CHANGED=no; }
crowsl_crow --instance dev --start
'''
        result, calls = self.run_script(body, NON_INTERACTIVE='yes')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls.count('configure:create dev'), 1)
        self.assertEqual(calls.count('start dev'), 1)
        self.assertIn('Environment up to date.', result.stdout)
        self.assertNotIn('autostart', calls)
        self.assertNotIn('| Instance setup', result.stdout + result.stderr)

    @unittest.skipUnless(os.name == 'posix', 'requires a POSIX terminal')
    def test_instance_setup_heading_separates_runtime_logs_from_input(self):
        body = '''
id() { echo 1000; }
function . { ID=ubuntu; }
ps() { echo systemd; }
STATE_DIR="$HOME/state"; KIT_DIR="$PWD"
ensure_state() { mkdir -p "$STATE_DIR"; }
init_packages() { :; }; init_rootless() { :; }; ca_refresh() { :; }
proxy_setup() { printf 'Created symlink (test)\\n'; }
all_instances() { :; }
crowsl_crow
'''
        status, output, calls = self.run_terminal(body, b"Instance name (e.g. 'dev' or 'myproject'):", b'\x04')
        self.assertNotEqual(status, 0)  # EOF cancels instead of creating an instance.
        version = (ROOT / 'VERSION').read_text().strip()
        expected = ('Created symlink (test)\n\n'
                    f'CroWSL v{version} | Instance setup\n\n'
                    "Instance name (e.g. 'dev' or 'myproject'):")
        self.assertIn(expected, output.replace('\r', ''))
        self.assertEqual(calls, '')

        # Runtime-only setup does not enter the instance-input phase, even on a TTY.
        runtime_body = body.replace('crowsl_crow\n', '''
crowsl_crow --runtime-only
confirm_action 'Test finished?'
''')
        status, output, _ = self.run_terminal(runtime_body, b'Test finished?', b'n\n')
        self.assertNotIn('| Instance setup', output)

    @unittest.skipUnless(os.name == 'posix', 'requires a POSIX terminal')
    def test_instance_name_retry_and_existing_continue_new_exit(self):
        body = '''
INSTANCE_DIR="$HOME/instances"
mkdir -p "$INSTANCE_DIR"
printf preserved > "$INSTANCE_DIR/dev.conf"
name=$(init_choose_name)
printf 'selected:%s\n' "$name" >> "$CALLS"
[[ "$(cat "$INSTANCE_DIR/dev.conf")" == preserved ]]
'''
        for answer, selected in ((b'bad/name\ndev\nc\n', 'dev'),
                                 (b'dev\n?\nn\nnew-dev\n', 'new-dev'),
                                 (b'dev\ne\n', None), (b'dev\n\n', None)):
            with self.subTest(answer=answer):
                status, output, calls = self.run_terminal(body, b"Instance name (e.g. 'dev' or 'myproject'):", answer)
                self.assertEqual(status, 0 if selected else 130, output)
                self.assertIn('already exists', output)
                self.assertIn('(C)ontinue / (N)ew name / (E)xit [c/n/E]:', output)
                self.assertEqual(calls, f'selected:{selected}\n' if selected else '')

    @unittest.skipUnless(os.name == 'posix', 'requires a POSIX terminal')
    def test_workspace_root_retries_before_persisting_and_project_retries_with_spaces(self):
        body = '''
WORKSPACE_ROOT="$HOME/mount"
mkdir -p "$WORKSPACE_ROOT/Project A"
windows_workspace_check() { [[ "$1" == 'C:/My Projects' ]]; }
mounts_setup() { echo "mount:$WINDOWS_WORKSPACE" >> "$CALLS"; log 'PASS Podman workspace mount visible'; }
save_global() { echo "save:$WINDOWS_WORKSPACE" >> "$CALLS"; }
init_workspace ''
project=$(init_project '')
printf 'project:%s\n' "${project#"$WORKSPACE_ROOT"/}" >> "$CALLS"
'''
        status, output, calls = self.run_terminal(
            body, b"Windows workspace root folder (e.g. 'D:\\Projects'):",
            b'relative\nC:\\Missing\nC:\\My Projects\nMissing Project\n../outside\nProject A\n')
        self.assertEqual(status, 0, output)
        self.assertIn('try again', output)
        self.assertIn('Project A\n\n', output.replace('\r', ''))
        self.assertIn('Choose an existing project folder', output)
        self.assertIn("PASS Podman workspace mount visible\n\n"
                      "Enter a project folder inside 'C:/My Projects', or . to share the whole folder.",
                      output.replace('\r', ''))
        self.assertIn("Project folder (e.g. 'Project A') [.]:", output.replace('\r', ''))
        self.assertEqual(calls, 'mount:C:/My Projects\nsave:C:/My Projects\nproject:Project A\n')

    def test_explicit_invalid_paths_fail_without_reprompting(self):
        for action in ('init_workspace relative', "init_project '../outside'"):
            result, calls = self.run_script('''
WORKSPACE_ROOT="$HOME/workspace"; WINDOWS_WORKSPACE='C:/My Projects'
mkdir -p "$WORKSPACE_ROOT"
ask_value() { echo unexpected; return 99; }
mounts_setup() { echo mount >> "$CALLS"; }
save_global() { echo save >> "$CALLS"; }
''' + action, NON_INTERACTIVE='yes')
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn('unexpected', result.stdout)
            self.assertEqual(calls, '')

    @unittest.skipUnless(os.name == 'posix', 'requires a POSIX terminal')
    def test_image_menu_has_all_variants_and_explicit_choices(self):
        for answer, image in ((b'\n', 'pi'), (b'2\n', 'pi-web'), (b'3\n', 'paperclip'),
                              (b'08\n3\n', 'paperclip'), (b'paperclip\n', 'paperclip'),
                              (b'0\n', None), (b'q\n', None)):
            with self.subTest(answer=answer):
                status, output, calls = self.run_terminal(
                    'image=$(choose_image); echo "$image" >> "$CALLS"', b'Choose agent image [1]:', answer)
                self.assertEqual(status, 0 if image else 130, output)
                expected = ('\nSelect agent image\n'
                            '  1) Pi Terminal (pi, terminal only)\n'
                            '  2) Pi WebUI (pi-web)\n'
                            '  3) Paperclip (paperclip, experimental)\n'
                            '  0) Exit\n\nChoose agent image [1]:')
                self.assertTrue(output.replace('\r', '').startswith(expected), output)
                if answer.startswith(b'08'):
                    self.assertIn('Choose a number from 1 to 3', output)
                self.assertEqual(calls, image + '\n' if image else '')

    @unittest.skipUnless(os.name == 'posix', 'requires a POSIX terminal')
    def test_prompt_answers_are_separated_without_changing_returned_values(self):
        for body, prompt, answer, expected in (
            ('value=$(ask_value "Value"); echo "value:$value"; echo next',
             b'Value:', b'Project A\n', 'value:Project A'),
            ('value=$(ask_value "Value" default); echo "value:$value"; echo next',
             b'Value [default]:', b'\n', 'value:default'),
            ('value=$(choose_image); echo "value:$value"; echo next',
             b'Choose agent image [1]:', b'2\n', 'value:pi-web'),
            ('confirm_action "Continue?"; echo confirmed; echo next',
             b'Continue? [y/N]', b'y\n', 'confirmed'),
        ):
            with self.subTest(body=body):
                status, output, _ = self.run_terminal(body, prompt, answer)
                self.assertEqual(status, 0, output)
                self.assertIn('\n\n' + expected + '\nnext', output.replace('\r', ''))

    def test_shared_messages_are_left_aligned_and_keep_their_output_streams(self):
        result, _ = self.run_script('log "Ready"; notice "Check settings"; warn "Still blocked"; fail "Invalid choice"')
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, 'Ready\n')
        self.assertEqual(result.stderr, 'Check settings\nWarning: Still blocked\nError: Invalid choice\n')

    def test_noninteractive_image_choice_is_required(self):
        result, calls = self.run_script('choose_image', NON_INTERACTIVE='yes')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Supply it explicitly', result.stderr)
        self.assertEqual(calls, '')

    @unittest.skipUnless(os.name == 'posix', 'requires a POSIX terminal')
    def test_network_menu_markers_do_not_become_part_of_selected_profile(self):
        status, output, calls = self.run_terminal('''
source lib/proxy.sh
KIT_DIR="$PWD"
selected=$(choose_network)
profile_info describe --preset "$selected" --instance dev
echo "$selected" >> "$CALLS"
''', b'Choose network profile [1]', b'anthropic\n')
        self.assertEqual(status, 0, output)
        self.assertRegex(output, r'(?m)^\s*\d+\) openai\s*$')
        self.assertRegex(output, r'(?m)^\s*\d+\) anthropic \*\s*$')
        self.assertIn('* Experimental:', output)
        self.assertIn('Network profile anthropic * is experimental', output)
        self.assertIn('network/instances/dev.domains', output)
        self.assertEqual(calls, 'anthropic\n')

    @unittest.skipUnless(os.name == 'posix', 'requires a POSIX terminal')
    def test_network_restart_requires_separate_confirmation(self):
        body = '''
source lib/network_changes.sh
policy() { echo 'Policy updated for dev: 1 domains added, 0 removed.'; }
proxy_require() { :; }
network_apply dev running
'''
        for answer, restarts in ((b'\n', False), (b'n\n', False), (b'y\n', True)):
            with self.subTest(answer=answer):
                status, output, calls = self.run_terminal(
                    body, b'Restart running instance dev now? [y/N]', answer)
                self.assertEqual(status, 0 if restarts else 1, output)
                self.assertEqual(calls, 'restart dev\n' if restarts else '')
                self.assertIn('interrupts the agent', output)

    @unittest.skipUnless(os.name == 'posix', 'requires a POSIX terminal')
    def test_omitted_instance_menu_is_shared_by_doctor_and_network_commands(self):
        setup = '''
source lib/doctor_cli.sh
source lib/network_cli.sh
INSTANCE_DIR="$HOME/instances"
mkdir -p "$INSTANCE_DIR"
touch "$INSTANCE_DIR/one.conf" "$INSTANCE_DIR/two.conf"
doctor_health() { echo "health:$1" >> "$CALLS"; }
network_set() { echo "set:$1:$2" >> "$CALLS"; }
'''
        for command, expected in (('doctor_command', 'health:two\n'),
                                  ('network_command set --profile openai', 'set:two:openai\n')):
            with self.subTest(command=command):
                status, output, calls = self.run_terminal(
                    setup + command, b'Choose instance [1]', b'2\n')
                self.assertEqual(status, 0, output)
                self.assertEqual(calls, expected)

    @unittest.skipUnless(os.name == 'posix', 'requires a POSIX terminal')
    def test_omitted_named_profile_prompts_without_selecting_another_instance(self):
        status, output, calls = self.run_terminal('''
source lib/network_cli.sh
source lib/proxy.sh
KIT_DIR="$PWD"
network_set() { echo "$1:$2" >> "$CALLS"; }
network_command set dev
''', b'Choose network profile [1]', b'openai\n')
        self.assertEqual(status, 0, output)
        self.assertEqual(calls, 'dev:openai\n')
        self.assertNotIn('Select instance:', output)

    @unittest.skipUnless(os.name == 'posix', 'requires a POSIX terminal')
    def test_create_offers_missing_image_build_and_resumes_only_when_accepted(self):
        body = '''
source lib/images.sh
DEFAULT_IMAGE=localhost/crowsl-pi:test
INSTANCE_DIR="$HOME/instances"
WORKSPACE_ROOT=/workspace
podman() {
  if [[ "$1 $2" == 'image inspect' ]]; then printf 'sha256:%064d\\n' 0;
  else [[ -f "$HOME/built" ]]; fi
}
image_build() { echo "build:$1" >> "$CALLS"; touch "$HOME/built"; }
resolve_workspace() { echo /workspace; }
profile_info() { :; }
policy() { :; }
access_invalidate_active() { :; }
save_instance() { echo saved >> "$CALLS"; }
write_quadlet() { QUADLET_CHANGED=no; }
configure_instance create dev --image paperclip --workspace . --profile offline
echo continued >> "$CALLS"
'''
        for answer, accepted in ((b'y\n', True), (b'\n', True), (b'n\n', False), (b'\x04', False)):
            with self.subTest(answer=answer):
                status, output, calls = self.run_terminal(
                    body, b'Build the paperclip image now? [Y/n]', answer)
                self.assertEqual(status == 0, accepted, output)
                self.assertEqual(calls, 'build:paperclip\nsaved\ncontinued\n' if accepted else '')

    def run_terminal(self, body, prompt, answer):
        """Run a prompt with a real controlling terminal and capture side effects."""
        import fcntl
        import pty
        import termios
        with tempfile.TemporaryDirectory() as directory:
            master, slave = pty.openpty()
            calls = Path(directory) / 'calls'
            env = dict(os.environ, HOME=directory, CALLS=str(calls), NON_INTERACTIVE='no', TERM='dumb')

            def controlling_terminal():
                os.setsid()
                fcntl.ioctl(0, termios.TIOCSCTTY, 0)

            process = subprocess.Popen(['bash', '-c', self.setup_script() + body],
                                       cwd=ROOT, env=env, stdin=slave, stdout=slave, stderr=slave,
                                       preexec_fn=controlling_terminal)
            os.close(slave)
            output, sent = b'', False
            try:
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    ready, _, _ = select.select([master], [], [], 0.1)
                    if ready:
                        try:
                            data = os.read(master, 65536)
                        except OSError as error:
                            if error.errno == errno.EIO:
                                break
                            raise
                        if not data:
                            break
                        output += data
                        if prompt in output and not sent:
                            os.write(master, answer)
                            sent = True
                    if process.poll() is not None and not ready:
                        break
                self.assertTrue(sent, output.decode(errors='replace'))
                return (process.wait(timeout=1), output.decode(errors='replace'),
                        calls.read_text() if calls.exists() else '')
            finally:
                if process.poll() is None:
                    process.kill()
                process.wait()
                os.close(master)

    @unittest.skipUnless(os.name == 'posix', 'requires a POSIX terminal')
    def test_instance_list_uses_stacked_fields_in_a_narrow_terminal(self):
        status, output, _ = self.run_terminal('''
source lib/images.sh
stty cols 60
WORKSPACE_ROOT=/workspace
all_instances() { printf 'dev\n'; }
load_instance() {
  INSTANCE_IMAGE=sha256:test
  INSTANCE_VARIANT=pi-web
  INSTANCE_UI_PORT=8732
  INSTANCE_WORKSPACE='/workspace/Project A'
  INSTANCE_NETWORK=offline
}
timeout() { printf 'active\n'; }
list_instances
confirm_action 'Test finished?'
''', b'Test finished?', b'y\n')
        self.assertEqual(status, 0, output)
        self.assertIn('Instance dev\n  Agent image: pi-web\n  Service: active\n'
                      '  Network profile: offline\n  Project folder: Project A\n'
                      '  Browser URL: http://127.0.0.1:8732\n', output.replace('\r', ''))

    @unittest.skipUnless(os.name == 'posix', 'requires a POSIX terminal')
    def test_real_terminal_start_question_yes_no_default_and_invalid_answer(self):
        for answer, starts in ((b'y\n', True), (b'n\n', False), (b'\n', True), (b'what\nn\n', False)):
            with self.subTest(answer=answer):
                status, output, calls = self.run_terminal(
                    'init_finish dev ask', b'Start instance dev now?', answer)
                self.assertEqual(status, 0, output)
                self.assertIn('\n\nStart instance dev now? [Y/n]:', output.replace('\r', ''))
                self.assertEqual(calls, 'start dev\n' if starts else '')

    def package_stubs(self):
        return r'''
function dpkg-query {
  if [[ "$3" != podman || -f "$CALLS.installed" ]]; then printf 'install ok installed'; fi
}
sudo() {
  printf '%s\n' "$*" >> "$CALLS"
  if [[ "$1" == env ]]; then touch "$CALLS.installed"; fi
}
'''

    @unittest.skipUnless(os.name == 'posix', 'requires a POSIX terminal')
    def test_package_default_yes_explicit_no_eof_and_repeated_setup(self):
        for answer, installs in ((b'\n', True), (b'YES\n', True), (b'n\n', False),
                                 (b'what\nn\n', False), (b'\x04', False)):
            with self.subTest(answer=answer):
                status, output, calls = self.run_terminal(
                    self.package_stubs() + 'init_packages; init_packages',
                    b'Install missing Ubuntu packages? [Y/n]', answer)
                self.assertEqual(status, 0 if installs else 130 if answer == b'\x04' else 1, output)
                self.assertEqual(calls.count('apt-get update'), 1 if installs else 0)
                self.assertEqual(calls.count('apt-get install'), 1 if installs else 0)
                self.assertEqual(output.count('Install missing Ubuntu packages?'), 2 if answer.startswith(b'what') else 1)

    @unittest.skipUnless(os.name == 'posix', 'requires a POSIX terminal')
    def test_destructive_confirmation_still_defaults_to_no(self):
        status, output, calls = self.run_terminal(
            'confirm_action "Remove instance dev?"; echo removed >> "$CALLS"',
            b'Remove instance dev? [y/N]', b'\n')
        self.assertEqual(status, 1, output)
        self.assertEqual(calls, '')

    def test_noninteractive_package_setup_still_requires_explicit_yes(self):
        for consent in ('no', 'yes'):
            with self.subTest(consent=consent):
                result, calls = self.run_script(
                    self.package_stubs() + 'ASSUME_YES=' + consent + ' init_packages', NON_INTERACTIVE='yes')
                self.assertEqual(result.returncode, 0 if consent == 'yes' else 1, result.stderr)
                self.assertEqual(calls.count('apt-get install'), 1 if consent == 'yes' else 0)
                self.assertNotIn('[Y/n]', result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
