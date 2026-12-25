"""Test generated security boundaries and compatibility with host commands stubbed."""
import os
import shlex
import socket
import sys
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class InstanceTests(unittest.TestCase):
    def run_shell(self, body, files=None):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            for name, text in (files or {}).items():
                path = home / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)
            setup = f'''
set -Eeuo pipefail
KIT_DIR={ROOT}
STATE_DIR="$HOME/config/crowsl"
INSTANCE_DIR="$STATE_DIR/containers"
QUADLET_DIR="$HOME/quadlets"
WORKSPACE_ROOT="$HOME/workspace"
DEFAULT_IMAGE=localhost/crowsl-pi:test
mkdir -p "$INSTANCE_DIR" "$QUADLET_DIR" "$WORKSPACE_ROOT" "$HOME/ca"
printf trust > "$HOME/ca/ca-certificates.crt"
for module in common workspace proxy network_changes access_service instances images certificates ui startup; do source "$KIT_DIR/lib/$module.sh"; done
image_supports_preview() {{ return 0; }}
podman() {{ echo unexpected-podman >&2; return 1; }}
ca_directory() {{ echo "$HOME/ca"; }}
resolve_workspace() {{ echo "$WORKSPACE_ROOT"; }}
systemctl() {{
  if [[ "$*" == *'is-active'* ]]; then
    [[ "$*" == *'--quiet'* ]] || echo "${{SERVICE_STATE:-active}}"
  fi
  return 0
}}
wait_instance_ready() {{ return 0; }}
ensure_agent_setup() {{ return 0; }}
prepare_paperclip() {{ return 0; }}
'''
            return subprocess.run(['bash', '-c', setup + body], capture_output=True, text=True,
                                  env=dict(os.environ, HOME=directory, XDG_CONFIG_HOME=directory+'/config',
                                           XDG_RUNTIME_DIR=directory+'/runtime'))

    def test_shared_configuration_preserves_user_files_and_rejects_directory_symlinks(self):
        result = self.run_shell('''
initialize_shared_agent_config
[[ -s "$STATE_DIR/shared/AGENTS.md" ]]
: > "$STATE_DIR/shared/AGENTS.md"
initialize_shared_agent_config
[[ ! -s "$STATE_DIR/shared/AGENTS.md" ]]
rm -rf "$STATE_DIR/shared"
ln -s "$HOME" "$STATE_DIR/shared"
(initialize_shared_agent_config) && exit 1
[[ ! -e "$HOME/AGENTS.md" ]]
''')
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_list_shortens_unknown_digest_and_shows_url_column(self):
        image = 'sha256:' + 'a' * 64
        result = self.run_shell("""
all_instances() { printf 'dev\\n'; }
load_instance() {
  INSTANCE_IMAGE=IMAGE_ID
  INSTANCE_WORKSPACE="$WORKSPACE_ROOT/Project A"
  INSTANCE_NETWORK=codex
}
timeout() { printf 'active\\n'; }
list_instances
""".replace('IMAGE_ID', shlex.quote(image)))
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.splitlines()
        self.assertEqual(lines[0].split(), ['NAME', 'IMAGE', 'STATUS', 'NETWORK', 'WORKSPACE', 'BUNDLED', 'UI', 'URL', 'PREVIEW', 'URL'])
        self.assertIn('Project A', lines[1])
        self.assertTrue(lines[1].endswith(' -'))
        self.assertTrue(result.stdout.endswith('\n\n'))

    def test_list_uses_saved_variant_and_configured_host_url(self):
        result = self.run_shell("""
all_instances() { printf 'dev\\n'; }
load_instance() {
  INSTANCE_IMAGE=sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
  INSTANCE_VARIANT=pi-web
  INSTANCE_UI_PORT=9876
  INSTANCE_WORKSPACE="$WORKSPACE_ROOT/Project A"
  INSTANCE_NETWORK=codex
}
timeout() { printf 'inactive\\n'; }
list_instances
""")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('pi-web', result.stdout)
        self.assertIn('inactive', result.stdout)
        self.assertIn('http://127.0.0.1:9876', result.stdout)
        self.assertNotIn('sha256:', result.stdout)

    def test_only_pi_web_forwarder_prepares_default_workspace(self):
        for variant in ('pi-web', 'paperclip', 'pi'):
            with self.subTest(variant=variant):
                result = self.run_shell(f"""
INSTANCE_VARIANT={variant}
write_ui_unit dev 9876
cat "$HOME/config/systemd/user/crowsl-ui-dev.service"
""")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual('--prepare-pi-web' in result.stdout, variant == 'pi-web')

    def test_agegr_quadlet_launches_with_the_mounted_workspace_url(self):
        result = self.run_shell("""
podman() {
  [[ "$1 $2" == 'image inspect' && "$*" == *io.crowsl.pi-web* ]]
  printf 'agegr\\n'
}
INSTANCE_NAME=web INSTANCE_IMAGE=sha256:456 INSTANCE_WORKSPACE="$WORKSPACE_ROOT"
INSTANCE_PORTS='' INSTANCE_VOLUMES='' INSTANCE_AUTOSTART=no INSTANCE_NETWORK=offline
INSTANCE_VARIANT=pi-web INSTANCE_POLICY_VERSION=2 INSTANCE_UI_PORT=18732
save_instance
write_quadlet web
cat "$QUADLET_DIR/crowsl-web.container" "$HOME/config/systemd/user/crowsl-ui-web.service"
show_ui_endpoint web
""")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('/usr/local/bin/pi-web --hostname 127.0.0.1 --port 8732 --no-open', result.stdout)
        self.assertIn('[Quadlet]\nDefaultDependencies=false', result.stdout)
        self.assertIn('http://127.0.0.1:18732/?cwd=%2Fworkspace', result.stdout)
        self.assertNotIn('--prepare-pi-web', result.stdout)

    def test_pi_web_url_uses_applied_alias_until_project_change_is_restarted(self):
        result = self.run_shell('''
WINDOWS_WORKSPACE='C:/Projects'
podman() {
  case "$1 $2 $*" in
    'image inspect '*io.crowsl.pi-web*) echo agegr ;;
    'image inspect '*io.crowsl.workspace-alias*) echo 2 ;;
    'container inspect '*crowsl-web) printf 'CROWSL_WORKSPACE_ALIAS=%s\\n' "$applied_alias" ;;
    *) return 1 ;;
  esac
}
resolve_workspace() { printf '%s\\n' "$1"; }
INSTANCE_NAME=web INSTANCE_IMAGE=sha256:456 INSTANCE_WORKSPACE="$WORKSPACE_ROOT/ClientA/Script Rig"
INSTANCE_PORTS='' INSTANCE_VOLUMES='' INSTANCE_NETWORK=offline
INSTANCE_VARIANT=pi-web INSTANCE_POLICY_VERSION=2 INSTANCE_UI_PORT=18732
save_instance
write_quadlet web
cat "$QUADLET_DIR/crowsl-web.container"
applied_alias=$(workspace_alias_path "$INSTANCE_WORKSPACE")
INSTANCE_WORKSPACE="$WORKSPACE_ROOT/ClientB/Script Rig"
save_instance
timeout() { shift; "$@"; }
show_ui_endpoint web
instance_ui_url web inactive
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Environment=CROWSL_WORKSPACE_ALIAS=/pi/0/ClientA~Script+20Rig', result.stdout)
        self.assertIn('/workspace:rw', result.stdout)
        old = '18732/?cwd=%2Fpi%2F0%2FClientA~Script%2B20Rig'
        self.assertIn(old + ' (available while running)', result.stdout)
        self.assertTrue(result.stdout.endswith(old.replace('ClientA', 'ClientB')))

    def test_doctor_and_list_use_the_configured_alias_for_inactive_pi_web(self):
        result = self.run_shell('''
WINDOWS_WORKSPACE='C:/Projects'
SERVICE_STATE=inactive
WORKSPACE_ALIAS_NAMESPACE=0
resolve_workspace() { printf '%s\\n' "$1"; }
podman() {
  case "$1 $2 $*" in
    'image inspect '*io.crowsl.pi-web*) echo agegr ;;
    'image inspect '*io.crowsl.workspace-alias*) echo 2 ;;
    *) return 1 ;;
  esac
}
INSTANCE_NAME=web INSTANCE_IMAGE=sha256:456 INSTANCE_WORKSPACE="$WORKSPACE_ROOT/ClientA/Script Rig"
INSTANCE_PORTS='' INSTANCE_VOLUMES='' INSTANCE_NETWORK=offline
INSTANCE_VARIANT=pi-web INSTANCE_POLICY_VERSION=2 INSTANCE_UI_PORT=18732
save_instance
write_quadlet web
timeout() { shift; "$@"; }
show_ui_endpoint web
SERVICE_STATE=failed
show_ui_endpoint web
all_instances() { printf 'web\\n'; }
timeout() { echo inactive; }
list_instances
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        expected = 'http://127.0.0.1:18732/?cwd=%2Fpi%2F0%2FClientA~Script%2B20Rig'
        self.assertEqual(result.stdout.count(expected), 3, result.stdout)
        self.assertIn('(inactive)', result.stdout)
        self.assertIn('(failed)', result.stdout)

    def test_unknown_state_and_unavailable_active_inspection_fall_back_to_workspace(self):
        result = self.run_shell('''
WINDOWS_WORKSPACE='C:/Projects'
podman() {
  case "$1 $2 $*" in
    'image inspect '*io.crowsl.pi-web*) echo agegr ;;
    'image inspect '*io.crowsl.workspace-alias*) echo 2 ;;
    *) return 1 ;;
  esac
}
INSTANCE_NAME=web INSTANCE_IMAGE=sha256:456 INSTANCE_WORKSPACE="$WORKSPACE_ROOT/ClientA/Script Rig"
INSTANCE_PORTS='' INSTANCE_VOLUMES='' INSTANCE_NETWORK=offline
INSTANCE_VARIANT=pi-web INSTANCE_POLICY_VERSION=2 INSTANCE_UI_PORT=18732
save_instance
timeout() { shift; "$@"; }
instance_ui_url web unknown
SERVICE_STATE=active
show_ui_endpoint web
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.count('http://127.0.0.1:18732/?cwd=%2Fworkspace'), 2)
        self.assertIn('(available while running)', result.stdout)

    def test_image_pinning_accepts_full_bare_and_prefixed_ids(self):
        digest = '64c50c749b954cef1fdef96622010521a3df4c097234afa8e5e7394dc6e5cd64'
        for image_id in (digest, 'sha256:' + digest):
            with self.subTest(image_id=image_id):
                result = self.run_shell("""
podman() {
  if [[ "$1 $2" == 'image inspect' ]]; then printf '%s\\n' IMAGE_ID; fi
}
policy() { :; }
write_quadlet() { :; }
configure_instance create alpha --image pi --workspace . --profile offline
load_instance alpha
[[ "$INSTANCE_IMAGE" == sha256:DIGEST ]]
[[ "$INSTANCE_VARIANT" == pi ]]
configure_instance configure alpha --workspace .
load_instance alpha
[[ "$INSTANCE_IMAGE" == sha256:DIGEST ]]
""".replace('IMAGE_ID', shlex.quote(image_id)).replace('DIGEST', digest))
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_create_start_flags_are_create_only_and_exclusive(self):
        base = f'''
podman() {{ printf '%s\\n' {'a' * 64}; }}
policy() {{ :; }}
write_quadlet() {{ :; }}
configure_instance create alpha --image pi --workspace . --profile offline FLAG
[[ "$INSTANCE_CREATE_START" == EXPECTED ]]
'''
        for flag, expected in (('--start', 'yes'), ('--no-start', 'no')):
            with self.subTest(flag=flag):
                result = self.run_shell(base.replace('FLAG', flag).replace('EXPECTED', expected))
                self.assertEqual(result.returncode, 0, result.stderr)
        for args in ('--start --no-start', '--start --start'):
            with self.subTest(args=args):
                result = self.run_shell(base.replace('FLAG', args))
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('Supply only one of --start / --no-start', result.stderr)
        result = self.run_shell(base.replace('FLAG', '--start').replace('EXPECTED', 'yes') +
                                'configure_instance configure alpha --start\n')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('--start is only valid with create', result.stderr)

    def test_browser_creation_automatically_assigns_distinct_ports(self):
        for variant, preferred in (('pi-web', 8732), ('paperclip', 3100)):
            with self.subTest(variant=variant):
                result = self.run_shell(f'''
podman() {{ printf '%s\\n' {'a' * 64}; }}
policy() {{ :; }}
write_quadlet() {{ :; }}
configure_instance create alpha --image {variant} --workspace . --profile offline
load_instance alpha
first=$INSTANCE_UI_PORT
(( first >= {preferred} ))
configure_instance create beta --image {variant} --workspace . --profile offline
load_instance beta
[[ "$INSTANCE_UI_PORT" != "$first" ]]
[[ -n "$INSTANCE_PREVIEW_PORT" ]]
# Reconfiguration preserves the saved URL without running allocation again.
select_ui_port() {{ echo unexpected-selection >&2; return 1; }}
configure_instance configure beta --workspace .
''')
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotIn('unexpected-selection', result.stderr)

    def test_automatic_ui_port_skips_saved_and_live_ports(self):
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            listener.listen()
            port = listener.getsockname()[1]
            result = self.run_shell(f'select_ui_port alpha {port}', {
                'config/crowsl/containers/stopped.conf':
                    f'INSTANCE_UI_PORT={port + 1}\n'})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertGreaterEqual(int(result.stdout), port + 2)

    def test_preview_port_skips_existing_assignments_and_listener(self):
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            listener.listen()
            port = listener.getsockname()[1]
            result = self.run_shell(f'select_preview_port alpha {port}', {
                'config/crowsl/containers/stopped.conf':
                    f'INSTANCE_PREVIEW_PORT={port + 1}\nINSTANCE_UI_PORT={port + 2}\n'})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(int(result.stdout), {port, port + 1, port + 2})

    def test_active_preview_reports_running_port_and_pending_configured_port(self):
        script = ROOT / 'network' / 'ui.py'
        process = subprocess.Popen([sys.executable, str(script),
                                    '--instance', 'alpha', '--port', '0', '--preview'])
        try:
            result = self.run_shell(f'''
systemctl() {{
  if [[ "$*" == *show* ]]; then printf '%s\\n' {process.pid}; return 0; fi
  if [[ "$*" == *is-active* ]]; then return 0; fi
  return 0
}}
podman() {{ printf 'sha256:%s\\n' {'a' * 64}; }}
image_supports_preview() {{ [[ "$1" == sha256:{'a' * 64} ]]; }}
INSTANCE_IMAGE=sha256:{'b' * 64}
INSTANCE_PREVIEW_PORT=4174
show_preview_endpoint alpha
''', {'config/crowsl/containers/alpha.conf':
      f'INSTANCE_IMAGE=sha256:{"b" * 64}\nINSTANCE_PREVIEW_PORT=4174\n'})
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('Preview URL: http://127.0.0.1:0 (current listener; configured http://127.0.0.1:4174 pending restart)', result.stdout)
        finally:
            process.terminate()
            process.wait(timeout=3)

    def test_inactive_preview_reports_configured_url_as_not_yet_available(self):
        result = self.run_shell('''
systemctl() { return 1; }
INSTANCE_IMAGE=sha256:123
INSTANCE_PREVIEW_PORT=4174
show_preview_endpoint alpha
''', {'config/crowsl/containers/alpha.conf':
      f'INSTANCE_IMAGE=sha256:{"a" * 64}\nINSTANCE_PREVIEW_PORT=4174\n'})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Preview URL: http://127.0.0.1:4174 (available when the instance runs)', result.stdout)

    def test_active_instance_does_not_claim_missing_preview_listener_is_available(self):
        result = self.run_shell('''
systemctl() { [[ "$*" == *crowsl-alpha.service ]]; }
INSTANCE_IMAGE=sha256:123
INSTANCE_PREVIEW_PORT=4174
show_preview_endpoint alpha
''', {'config/crowsl/containers/alpha.conf':
      'INSTANCE_IMAGE=sha256:123\nINSTANCE_PREVIEW_PORT=4174\n'})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Preview URL: http://127.0.0.1:4174 (preview listener is not active)', result.stdout)

    def test_fast_overview_does_not_probe_preview_services(self):
        result = self.run_shell('''
systemctl() { echo unexpected-systemctl >&2; return 1; }
podman() { echo unexpected-podman >&2; return 1; }
CROWSL_FAST_OVERVIEW=1
INSTANCE_PREVIEW_PORT=4174
show_preview_endpoint alpha
''', {'config/crowsl/containers/alpha.conf':
      'INSTANCE_IMAGE=sha256:123\nINSTANCE_PREVIEW_PORT=4174\n'})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('unexpected-', result.stderr)
        self.assertIn('Preview URL: http://127.0.0.1:4174 (not checked)', result.stdout)

    def test_explicit_preview_port_rejects_live_listener(self):
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            listener.listen()
            port = listener.getsockname()[1]
            result = self.run_shell(f'''
podman() {{ printf '%s\\n' {'a' * 64}; }}
policy() {{ :; }}
write_quadlet() {{ :; }}
configure_instance create alpha --image pi --workspace . --profile offline --preview-port {port}
''')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Preview port is currently in use', result.stderr)

    def test_explicit_ui_port_rejects_other_instance_preview_port(self):
        result = self.run_shell(f'''
podman() {{ printf '%s\\n' {'a' * 64}; }}
policy() {{ :; }}
write_quadlet() {{ :; }}
configure_instance create alpha --image pi-web --workspace . --profile offline --ui-port 18732 --preview-port 4174
''', {
            'config/crowsl/containers/other.conf': 'INSTANCE_PREVIEW_PORT=18732\n'})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('UI port is assigned as a preview port for other', result.stderr)

    def test_configuring_legacy_instance_does_not_add_preview_implicitly(self):
        result = self.run_shell('''
podman() { :; }
policy() { :; }
write_quadlet() { QUADLET_CHANGED=no; }
configure_instance configure old --workspace .
load_instance old
[[ -z "$INSTANCE_PREVIEW_PORT" ]]
''', {'config/crowsl/containers/old.conf':
      'INSTANCE_IMAGE=sha256:' + 'a' * 64 + '\nINSTANCE_VARIANT=pi\n'
      'INSTANCE_POLICY_VERSION=2\nINSTANCE_WORKSPACE=/workspace\nINSTANCE_NETWORK=offline\n'})
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_automatic_ui_port_prefers_default_and_reports_exhaustion(self):
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            port = probe.getsockname()[1]
        result = self.run_shell(f'select_ui_port alpha {port}')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(int(result.stdout), port)
        result = self.run_shell('select_ui_port alpha 65535', {
            'config/crowsl/containers/stopped.conf': 'INSTANCE_UI_PORT=65535\n'})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('No available UI port', result.stderr)

    def test_explicit_ui_port_is_kept_and_duplicate_rejected(self):
        body = f'''
podman() {{ printf '%s\\n' {'a' * 64}; }}
policy() {{ :; }}
write_quadlet() {{ :; }}
select_ui_port() {{ echo unexpected-selection >&2; return 1; }}
configure_instance create alpha --image pi-web --workspace . --profile offline --ui-port 18732
load_instance alpha
[[ "$INSTANCE_UI_PORT" == 18732 ]]
'''
        result = self.run_shell(body)
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.run_shell(body + '''
configure_instance create beta --image pi-web --workspace . --profile offline --ui-port 18732
''')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('UI port already assigned to alpha', result.stderr)
        self.assertNotIn('unexpected-selection', result.stderr)

    def test_invalid_image_ids_fail_before_policy_or_instance_writes(self):
        for image_id in ('', 'sha256:', 'sha256:123', 'a' * 63, 'a' * 65,
                         'g' * 64, 'sha512:' + 'a' * 64, 'a' * 64 + '\n' + 'b' * 64):
            with self.subTest(image_id=image_id):
                result = self.run_shell("""
podman() {
  if [[ "$1 $2" == 'image inspect' ]]; then printf '%s\\n' IMAGE_ID; fi
}
policy() { echo unexpected-policy; }
save_instance() { echo unexpected-save; }
write_quadlet() { echo unexpected-quadlet; }
configure_instance create alpha --image pi --workspace . --profile offline
""".replace('IMAGE_ID', shlex.quote(image_id)))
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('invalid image ID', result.stderr)
                self.assertNotIn('unexpected-', result.stdout)

    def test_explicit_profile_selection_authorizes_policy_preparation(self):
        fixture = {'config/crowsl/containers/alpha.conf':
                   'INSTANCE_IMAGE=sha256:' + 'a' * 64 + '\n'
                   'INSTANCE_VARIANT=pi\nINSTANCE_POLICY_VERSION=2\n'
                   'INSTANCE_WORKSPACE=/workspace\nINSTANCE_NETWORK=offline\n'}
        result = self.run_shell("""
resolve_workspace() { echo /workspace; }
policy_names() { echo openai; }
policy() { printf 'POLICY:%s\\n' "$*" >&2; }
save_instance() { :; }
write_quadlet() { QUADLET_CHANGED=no; }
configure_instance configure alpha --profile openai
""", fixture)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('POLICY:prepare --instance alpha --image pi --preset openai --approve', result.stderr)
        self.assertNotIn('crowsl restart', result.stdout)

    def test_invalid_policy_does_not_offer_approval(self):
        fixture = {'config/crowsl/containers/alpha.conf':
                   'INSTANCE_IMAGE=sha256:' + 'a' * 64 + '\n'
                   'INSTANCE_VARIANT=pi\nINSTANCE_POLICY_VERSION=2\n'
                   'INSTANCE_WORKSPACE=/workspace\nINSTANCE_NETWORK=offline\n'}
        result = self.run_shell("""
network_container_state() { echo missing; }
policy() { echo 'Invalid domain rule' >&2; return 2; }
network_reload alpha
""", fixture)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertNotIn('To approve:', result.stderr)

    def test_restricted_quadlet_only_mounts_own_socket_and_ca_directory(self):
        result = self.run_shell('''
INSTANCE_NAME=alpha INSTANCE_IMAGE=sha256:123 INSTANCE_WORKSPACE="$WORKSPACE_ROOT"
INSTANCE_PORTS='' INSTANCE_VOLUMES='' INSTANCE_AUTOSTART=no INSTANCE_NETWORK=github-copilot
INSTANCE_VARIANT=pi INSTANCE_POLICY_VERSION=2 INSTANCE_UI_PORT=''
save_instance
write_quadlet alpha
cat "$QUADLET_DIR/crowsl-alpha.container"
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Network=none', result.stdout)
        self.assertIn('/crowsl/proxy/alpha:/run/crowsl-proxy:ro', result.stdout)
        self.assertNotIn('/crowsl/proxy:/', result.stdout)
        self.assertIn(':/run/crowsl-ca:ro', result.stdout)
        self.assertIn(':/run/crowsl-shared:ro', result.stdout)
        self.assertNotIn('/run/crowsl-shared:rw', result.stdout)
        self.assertIn('NoNewPrivileges=true', result.stdout)
        self.assertIn('DropCapability=all', result.stdout)
        self.assertNotIn('PublishPort=', result.stdout)

    def test_quadlet_mounts_access_endpoint_only_for_applied_enabled_online_policy(self):
        policy = ('{"version":1,"instance":"alpha","enabled":true,'
                  '"network":"github-copilot",'
                  '"targets":{"origin":"https://github.com/acme/widget.git"},'
                  '"operations":{"git.fetch":{"origin":["refs/heads/main"]}}}')
        fixture = {
            'config/crowsl/containers/alpha.conf':
                'INSTANCE_IMAGE=sha256:123\nINSTANCE_VARIANT=pi\n'
                'INSTANCE_POLICY_VERSION=2\nINSTANCE_WORKSPACE=/workspace\n'
                'INSTANCE_NETWORK=github-copilot\n',
            'config/crowsl/access/active/alpha.json': policy,
        }
        result = self.run_shell('''
access_service_unit alpha
chmod 600 "$STATE_DIR/access/active/alpha.json"
chmod 700 "$STATE_DIR/access" "$STATE_DIR/access/active"
load_instance alpha
write_quadlet alpha
cat "$QUADLET_DIR/crowsl-alpha.container"
cat "$HOME/config/systemd/user/crowsl-access-alpha.service"
        ''', fixture)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Wants=crowsl-access-alpha.service', result.stdout)
        self.assertIn('/crowsl-access/alpha:/run/crowsl-access:ro', result.stdout)
        self.assertIn('PartOf=crowsl-alpha.service', result.stdout)

        offline = dict(fixture)
        offline['config/crowsl/containers/alpha.conf'] = (
            fixture['config/crowsl/containers/alpha.conf'].replace(
                'INSTANCE_NETWORK=github-copilot', 'INSTANCE_NETWORK=offline'))
        result = self.run_shell('''
write_quadlet alpha
cat "$QUADLET_DIR/crowsl-alpha.container"
''', offline)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('crowsl-access-alpha.service', result.stdout)
        self.assertNotIn('/run/crowsl-access', result.stdout)

    def test_active_access_and_preview_keep_separate_private_mounts_and_dependencies(self):
        policy = ('{"version":1,"instance":"alpha","enabled":true,'
                  '"network":"github-copilot",'
                  '"targets":{"origin":"https://github.com/acme/widget.git"},'
                  '"operations":{"git.fetch":{"origin":["refs/heads/main"]}}}')
        fixture = {
            'config/crowsl/containers/alpha.conf':
                'INSTANCE_IMAGE=sha256:123\nINSTANCE_VARIANT=pi\n'
                'INSTANCE_POLICY_VERSION=2\nINSTANCE_WORKSPACE=/workspace\n'
                'INSTANCE_NETWORK=github-copilot\nINSTANCE_PREVIEW_PORT=4173\n',
            'config/crowsl/access/active/alpha.json': policy,
        }
        result = self.run_shell('''
chmod 600 "$STATE_DIR/access/active/alpha.json"
chmod 700 "$STATE_DIR/access" "$STATE_DIR/access/active"
load_instance alpha
write_quadlet alpha
cat "$QUADLET_DIR/crowsl-alpha.container"
rm "$STATE_DIR/access/active/alpha.json"
write_quadlet alpha
printf '\n---DISABLED---\n'
cat "$QUADLET_DIR/crowsl-alpha.container"
''', fixture)
        self.assertEqual(result.returncode, 0, result.stderr)
        first, second = result.stdout.split('---DISABLED---', 1)
        self.assertIn('Wants=crowsl-access-alpha.service', first)
        self.assertIn('Wants=crowsl-preview-alpha.service', first)
        self.assertIn('/run/crowsl-access:ro', result.stdout)
        self.assertIn('/run/crowsl-preview:rw', result.stdout)
        self.assertIn('Network=none', result.stdout)
        self.assertNotIn('/crowsl/proxy:/', result.stdout)
        self.assertIn('Wants=crowsl-preview-alpha.service', second)
        self.assertNotIn('Wants=crowsl-access-alpha.service', second)
        self.assertNotIn('/run/crowsl-access:ro', second)
        self.assertIn('/run/crowsl-preview:rw', second)

    def test_access_endpoint_wait_fails_closed_when_socket_does_not_appear(self):
        result = self.run_shell('''
systemctl() { return 0; }
fail() { echo "$*" >&2; return 1; }
access_service_wait alpha
''')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('did not become ready', result.stderr)

    def test_restart_waits_for_broker_after_stopping_old_container(self):
        result = self.run_shell('''
systemctl() { echo "systemctl $*" >> "$HOME/order"; return 0; }
podman() { echo "podman $*" >> "$HOME/order"; return 0; }
access_service_enabled() { return 0; }
access_service_wait() { echo "broker ready" >> "$HOME/order"; }
proxy_require() { return 0; }
ensure_podman_mount() { return 0; }
workspace_check_writable() { return 0; }
write_quadlet() { return 0; }
finish_instance_start() { return 0; }
service_action restart alpha
cat "$HOME/order"
''', {'config/crowsl/containers/alpha.conf':
      'INSTANCE_IMAGE=sha256:123\nINSTANCE_WORKSPACE=/workspace\n'
      'INSTANCE_NETWORK=github-copilot\n'})
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.splitlines()
        stop = lines.index('systemctl --user stop crowsl-alpha.service')
        remove = next(i for i, line in enumerate(lines) if line.startswith('podman rm '))
        broker = lines.index('systemctl --user start crowsl-access-alpha.service')
        ready = lines.index('broker ready')
        start = lines.index('systemctl --user start crowsl-alpha.service')
        self.assertLess(stop, remove)
        self.assertLess(remove, broker)
        self.assertLess(broker, ready)
        self.assertLess(ready, start)

    def test_create_invalidates_stale_active_access_before_saving_instance(self):
        result = self.run_shell('''
python3 - "$STATE_DIR/access" "$KIT_DIR/network" <<'PY'
import sys
sys.path.insert(0, sys.argv[2])
import access_state
state = access_state.AccessState(sys.argv[1])
state.configure("alpha", {"version": 1, "instance": "alpha", "enabled": True,
    "targets": {"origin": "https://github.com/acme/widget.git"},
    "operations": {"git.fetch": {"origin": ["refs/heads/main"]}}})
state.apply_configured("alpha", trusted_network_profile="restricted")
PY
mkdir -p "$STATE_DIR/access/credentials"
printf 'shared target credential\n' > "$STATE_DIR/access/credentials/origin.json"
chmod 600 "$STATE_DIR/access/credentials/origin.json"
prepare_image() { :; }
resolve_image() { printf 'localhost/crowsl-pi:test\n'; }
validate_image() { :; }
image_variant() { printf 'pi\n'; }
policy_names() { printf 'restricted\n'; }
profile_info() { :; }
policy() { :; }
podman() { printf '%s\n' 'sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb'; }
write_quadlet() { QUADLET_CHANGED=no; }
[[ ! -e "$(instance_file alpha)" ]]
configure_instance create alpha --image pi --workspace "$WORKSPACE_ROOT" --profile restricted --no-start
[[ -f "$(instance_file alpha)" ]]
[[ -f "$STATE_DIR/access/configured/alpha.json" ]]
[[ -f "$STATE_DIR/access/credentials/origin.json" ]]
! access_service_enabled alpha
python3 - "$STATE_DIR/access" "$KIT_DIR/network" <<'PY'
import sys
sys.path.insert(0, sys.argv[2])
import access_state
active = access_state.AccessState(sys.argv[1]).load_active("alpha", trusted_network_profile="offline")
assert active["enabled"] is False and active["operations"] == {}
PY
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Created instance: alpha', result.stdout)

    def test_profile_round_trip_does_not_restore_old_access_grants(self):
        result = self.run_shell('''
python3 - "$STATE_DIR/access" "$KIT_DIR/network" <<'PY'
import sys
sys.path.insert(0, sys.argv[2])
import access_state
state = access_state.AccessState(sys.argv[1])
state.configure("alpha", {"version": 1, "instance": "alpha", "enabled": True,
    "targets": {"origin": "https://github.com/acme/widget.git"},
    "operations": {"git.fetch": {"origin": ["refs/heads/main"]}}})
state.apply_configured("alpha", trusted_network_profile="restricted")
PY
policy_names() { printf 'restricted\n'; }
profile_info() { :; }
policy() { :; }
resolve_image() { printf '%s\n' "$1"; }
validate_image() { :; }
image_variant() { printf 'pi\n'; }
write_quadlet() { QUADLET_CHANGED=no; }
load_instance alpha
access_service_enabled alpha
configure_instance configure alpha --profile offline
configure_instance configure alpha --profile restricted
load_instance alpha
! access_service_enabled alpha
python3 - "$STATE_DIR/access" "$KIT_DIR/network" <<'PY'
import sys
sys.path.insert(0, sys.argv[2])
import access_state
state = access_state.AccessState(sys.argv[1])
configured = state.load_configured("alpha")
active = state.load_active("alpha", trusted_network_profile="offline")
assert configured["enabled"] is True
assert configured["operations"]["git.fetch"]["origin"] == ["refs/heads/main"]
assert active["enabled"] is False and active["operations"] == {}
PY
''', {'config/crowsl/containers/alpha.conf':
      'INSTANCE_IMAGE=sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\n'
      'INSTANCE_POLICY_VERSION=2\nINSTANCE_VARIANT=pi\nINSTANCE_WORKSPACE=/workspace\n'
      'INSTANCE_NETWORK=restricted\n'})
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)

    def test_delete_removes_instance_access_snapshots_but_preserves_shared_credentials(self):
        result = self.run_shell('''
python3 - "$STATE_DIR/access" "$KIT_DIR/network" <<'PY'
import sys
sys.path.insert(0, sys.argv[2])
import access_state
state = access_state.AccessState(sys.argv[1])
state.configure("alpha", {"version": 1, "instance": "alpha", "enabled": True,
    "targets": {"origin": "https://github.com/acme/widget.git"},
    "operations": {"git.fetch": {"origin": ["refs/heads/main"]}}})
state.apply_configured("alpha", trusted_network_profile="restricted")
PY
mkdir -p "$STATE_DIR/access/credentials"
printf 'shared target credential\n' > "$STATE_DIR/access/credentials/origin.json"
chmod 600 "$STATE_DIR/access/credentials/origin.json"
load_instance alpha
access_service_enabled alpha
confirm_action() { return 0; }
systemctl() { return 0; }
podman() { return 0; }
logger() { :; }
delete_instance alpha
[[ ! -e "$STATE_DIR/access/configured/alpha.json" ]]
[[ ! -e "$STATE_DIR/access/active/alpha.json" ]]
[[ -f "$STATE_DIR/access/credentials/origin.json" ]]
cat > "$(instance_file alpha)" <<'CONF'
INSTANCE_IMAGE=sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
INSTANCE_POLICY_VERSION=2
INSTANCE_VARIANT=pi
INSTANCE_WORKSPACE=/workspace
INSTANCE_NETWORK=restricted
CONF
if access_service_enabled alpha; then
  echo 'recreated instance inherited deleted access grants' >&2
  exit 1
fi
''', {'config/crowsl/containers/alpha.conf':
      'INSTANCE_IMAGE=sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\n'
      'INSTANCE_POLICY_VERSION=2\nINSTANCE_VARIANT=pi\nINSTANCE_WORKSPACE=/workspace\n'
      'INSTANCE_NETWORK=restricted\n'})
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn('Deleted instance alpha', result.stdout)

    def test_missing_legacy_network_field_stays_unrestricted_and_cannot_regenerate(self):
        result = self.run_shell('load_instance old; echo "$INSTANCE_NETWORK"; write_quadlet old',
                                {'config/crowsl/containers/old.conf':
                                 "INSTANCE_IMAGE=localhost/crowsl-pi:base\nINSTANCE_WORKSPACE=/workspace\n"})
        self.assertEqual(result.stdout.strip(), 'unrestricted')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('explicitly select', result.stderr)

    def test_running_legacy_instance_not_stopped_or_rewritten(self):
        result = self.run_shell('''
write_quadlet() { echo 'unexpected mutation'; return 1; }
service_action start old
''', {'config/crowsl/containers/old.conf':
      'INSTANCE_IMAGE=localhost/crowsl-pi:base\nINSTANCE_WORKSPACE=/workspace\n'})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Instance old is already running.', result.stdout)
        self.assertIn('Pi Terminal is ready.', result.stdout)
        self.assertIn('NONCOMPLIANT', result.stderr)

    def test_browser_quadlets_keep_state_and_transport_isolated(self):
        for variant, app_port, host_port, volume, command in (
            ('pi-web', 8732, 18732, 'pi:/home/node/.pi',
             'pi-web --host 127.0.0.1 --port 8732'),
            ('paperclip', 3100, 13100, 'paperclip:/paperclip',
             'node /app/server/dist-runtime/index.mjs'),
        ):
            for network in ('offline', 'github-copilot'):
                with self.subTest(variant=variant, network=network):
                    result = self.run_shell(f'''
INSTANCE_NAME=web INSTANCE_IMAGE=sha256:456 INSTANCE_WORKSPACE="$WORKSPACE_ROOT"
INSTANCE_PORTS='' INSTANCE_VOLUMES='' INSTANCE_AUTOSTART=no INSTANCE_NETWORK={network}
INSTANCE_VARIANT={variant} INSTANCE_POLICY_VERSION=2 INSTANCE_UI_PORT={host_port}
save_instance
write_quadlet web
cat "$QUADLET_DIR/crowsl-web.container" "$HOME/config/systemd/user/crowsl-ui-web.service"
''')
                    self.assertEqual(result.returncode, 0, result.stderr)
                    unit = result.stdout
                    self.assertIn('Network=none', unit)
                    self.assertIn('UserNS=keep-id', unit)
                    self.assertIn(f'User={os.getuid()}:{os.getgid()}', unit)
                    self.assertIn('NoNewPrivileges=true', unit)
                    self.assertIn('DropCapability=all', unit)
                    self.assertIn(f'Volume=crowsl-web-{volume}:U', unit)
                    self.assertIn(':/run/crowsl-ca:ro', unit)
                    self.assertIn('/crowsl/ui/web:/run/crowsl-ui:rw', unit)
                    self.assertIn('PartOf=crowsl-web.service', unit)
                    self.assertIn(f'--instance web --port {host_port}', unit)
                    self.assertIn(f'Environment=CROWSL_UI_PORT={app_port}', unit)
                    self.assertIn(f'Exec=/usr/local/bin/crowsl-proxy-entrypoint web -- {command}', unit)
                    self.assertNotIn('PublishPort=', unit)
                    self.assertNotIn('[Install]', unit)
                    if network == 'offline':
                        self.assertIn('Environment=CROWSL_PROXY_ENABLED=0', unit)
                        self.assertNotIn('/run/crowsl-proxy', unit)
                        self.assertNotIn('Environment=HTTPS_PROXY=', unit)
                    else:
                        self.assertIn('/crowsl/proxy/web:/run/crowsl-proxy:ro', unit)
                        self.assertNotIn('/crowsl/proxy:/', unit)
                        self.assertIn('Environment=HTTPS_PROXY=http://127.0.0.1:3128', unit)
                    if variant == 'paperclip':
                        self.assertIn('Environment=HOME=/paperclip', unit)
                        self.assertIn('Environment=PAPERCLIP_HOME=/paperclip', unit)
                        self.assertNotIn('/home/node/.pi', unit)
                        self.assertIn('TimeoutStartSec=600', unit)
                        self.assertNotIn('TimeoutStartSec=180', unit)
                    else:
                        self.assertIn('TimeoutStartSec=180', unit)
                        self.assertNotIn('TimeoutStartSec=600', unit)

    def test_preview_quadlet_uses_only_own_socket_and_fixed_loopback_upstream(self):
        result = self.run_shell('''
INSTANCE_NAME=alpha INSTANCE_IMAGE=sha256:456 INSTANCE_WORKSPACE="$WORKSPACE_ROOT"
INSTANCE_PORTS='' INSTANCE_VOLUMES='' INSTANCE_AUTOSTART=no INSTANCE_NETWORK=offline
INSTANCE_VARIANT=pi INSTANCE_POLICY_VERSION=2 INSTANCE_UI_PORT='' INSTANCE_PREVIEW_PORT=4173
save_instance
write_quadlet alpha
cat "$QUADLET_DIR/crowsl-alpha.container" "$HOME/config/systemd/user/crowsl-preview-alpha.service"
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('/crowsl/preview/alpha:/run/crowsl-preview:rw', result.stdout)
        self.assertIn('CROWSL_PREVIEW_ENABLED=1', result.stdout)
        self.assertIn('PartOf=crowsl-alpha.service', result.stdout)
        self.assertIn('crowsl-preview-alpha.service', result.stdout)
        self.assertIn('Network=none', result.stdout)
        self.assertNotIn('PublishPort=', result.stdout)
        self.assertIn('--preview', result.stdout)

    def test_sdk_volume_is_instance_scoped_and_jvm_proxy_is_online_only(self):
        for variant in ('pi', 'pi-web', 'paperclip'):
            for network in ('offline', 'openai'):
                with self.subTest(variant=variant, network=network):
                    result = self.run_shell('''
write_quadlet dev
[[ "$QUADLET_CHANGED" == yes ]]
write_quadlet dev
[[ "$QUADLET_CHANGED" == no ]]
cat "$QUADLET_DIR/crowsl-dev.container"
''', {'config/crowsl/containers/dev.conf':
                        f'INSTANCE_IMAGE=sha256:123\nINSTANCE_VARIANT={variant}\n'
                        f'INSTANCE_NETWORK={network}\nINSTANCE_POLICY_VERSION=2\n'
                        'INSTANCE_WORKSPACE=/workspace\n'})
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout.count('Volume=crowsl-dev-dev:/opt/crowsl-dev:U'), 1)
                    self.assertIn('Network=none', result.stdout)
                    self.assertIn('NoNewPrivileges=true', result.stdout)
                    self.assertIn('DropCapability=all', result.stdout)
                    self.assertEqual('JDK_JAVA_OPTIONS=' in result.stdout, network != 'offline')
                    if network != 'offline':
                        self.assertIn('Environment="JDK_JAVA_OPTIONS=', result.stdout)
                    if variant == 'paperclip':
                        self.assertIn('Volume=crowsl-dev-paperclip:/paperclip:U', result.stdout)
                    else:
                        self.assertIn('Volume=crowsl-dev-pi:/home/node/.pi:U', result.stdout)

    def test_pending_detects_prepared_but_not_loaded_narrowing(self):
        result = self.run_shell('''
mkdir -p "$STATE_DIR/network/active" "$XDG_RUNTIME_DIR/crowsl/policies"
printf '{"domains":["one.example"]}\\n' > "$STATE_DIR/network/active/alpha.json"
printf '{"domains":["one.example","two.example"]}\\n' > "$XDG_RUNTIME_DIR/crowsl/policies/alpha.json"
proxy_policy_pending alpha
cp "$STATE_DIR/network/active/alpha.json" "$XDG_RUNTIME_DIR/crowsl/policies/alpha.json"
if proxy_policy_pending alpha; then exit 1; fi
''')
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_save_preserves_custom_settings_and_legacy_backup(self):
        result = self.run_shell('''
load_instance old
INSTANCE_NETWORK=offline INSTANCE_POLICY_VERSION=2
save_instance
save_instance
cat "$(instance_file old)"
test -f "$STATE_DIR/backups/unversioned/old.conf"
''', {'config/crowsl/containers/old.conf':
      'INSTANCE_IMAGE=localhost/crowsl-pi:base\nINSTANCE_WORKSPACE=/workspace\nMY_CUSTOM_FLAG=yes\n'})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.count('MY_CUSTOM_FLAG=yes'), 1)
        self.assertEqual(result.stdout.count('INSTANCE_NETWORK='), 1)

    def test_old_autostart_flag_is_reset_and_quadlet_has_no_boot_target(self):
        result = self.run_shell('''
load_instance alpha
[[ "$INSTANCE_AUTOSTART" == no ]]
save_instance
write_quadlet alpha
[[ "$QUADLET_CHANGED" == yes ]]
write_quadlet alpha
[[ "$QUADLET_CHANGED" == no ]]
cat "$QUADLET_DIR/crowsl-alpha.container"
cat "$(instance_file alpha)"
''', {'config/crowsl/containers/alpha.conf':
      'INSTANCE_IMAGE=sha256:123\nINSTANCE_WORKSPACE=/workspace\nINSTANCE_NETWORK=offline\n'
      'INSTANCE_POLICY_VERSION=2\nINSTANCE_VARIANT=pi\nINSTANCE_AUTOSTART=yes\n',
      'quadlets/crowsl-alpha.container': '[Install]\nWantedBy=default.target\n'})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('[Install]', result.stdout)
        self.assertNotIn('WantedBy=', result.stdout)
        self.assertIn('INSTANCE_AUTOSTART=no', result.stdout)

    def test_single_instance_selection_is_optional_in_noninteractive_mode(self):
        result = self.run_shell('NON_INTERACTIVE=yes; choose_instance start',
                                {'config/crowsl/containers/alpha.conf': 'INSTANCE_IMAGE=sha256:123\n'})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), 'alpha')

    def test_multiple_instances_require_explicit_noninteractive_selection(self):
        result = self.run_shell('NON_INTERACTIVE=yes; choose_instance start',
                                {'config/crowsl/containers/alpha.conf': 'INSTANCE_IMAGE=sha256:123\n',
                                 'config/crowsl/containers/beta.conf': 'INSTANCE_IMAGE=sha256:456\n'})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Supply it explicitly', result.stderr)
        self.assertEqual(result.stdout, '')

    def test_restart_replaces_container_before_start_and_checks_readiness(self):
        fixture = {'config/crowsl/containers/dev.conf':
                   'INSTANCE_IMAGE=sha256:123\nINSTANCE_VARIANT=pi\n'
                   'INSTANCE_NETWORK=offline\nINSTANCE_POLICY_VERSION=2\n'
                   'INSTANCE_WORKSPACE=/workspace\n'}
        for failure in ('none', 'stop', 'remove', 'start'):
            with self.subTest(failure=failure):
                result = self.run_shell('''
ensure_podman_mount() { :; }
workspace_check_writable() { :; }
write_quadlet() { echo definition >> "$HOME/calls"; }
systemctl() {
  echo "systemctl $*" >> "$HOME/calls"
  [[ "$*" != "--user FAILURE crowsl-dev.service" ]]
}
podman() {
  echo "podman $*" >> "$HOME/calls"
  [[ "$*" == 'rm --ignore -f crowsl-dev' ]] || return 99
  [[ FAILURE != remove ]]
}
finish_instance_start() { echo readiness >> "$HOME/calls"; }
status=0
service_action restart dev || status=$?
cat "$HOME/calls"
exit "$status"
'''.replace('FAILURE', failure), fixture)
                expected = ['definition', 'systemctl --user daemon-reload',
                            'systemctl --user stop crowsl-dev.service']
                if failure != 'stop':
                    expected.append('podman rm --ignore -f crowsl-dev')
                    if failure != 'remove':
                        expected.append('systemctl --user start crowsl-dev.service')
                        if failure != 'start':
                            expected.append('readiness')
                calls = [line for line in result.stdout.splitlines()
                         if not line.startswith('Starting instance')]
                self.assertEqual(calls, expected)
                self.assertEqual(result.returncode == 0, failure == 'none', result.stderr)

    def test_workspace_write_probe_cleans_up_and_blocks_start_on_failure(self):
        result = self.run_shell('''
mkdir -p "$WORKSPACE_ROOT/project"
workspace_check_writable "$WORKSPACE_ROOT/project"
[[ -z "$(ls -A "$WORKSPACE_ROOT/project")" ]]
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.run_shell('''
ensure_podman_mount() { :; }
mktemp() { return 1; }
systemctl() { [[ "$*" == *is-active* ]] && return 3; echo unexpected; }
service_action start dev
''', {'config/crowsl/containers/dev.conf':
      'INSTANCE_IMAGE=sha256:123\nINSTANCE_WORKSPACE=/workspace\nINSTANCE_NETWORK=offline\n'
      'INSTANCE_POLICY_VERSION=2\nINSTANCE_VARIANT=pi\n'})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Cannot write to instance workspace', result.stderr)
        self.assertNotIn('unexpected', result.stdout)

    def test_workspace_write_probe_reports_cleanup_failure(self):
        result = self.run_shell('''
rm() { return 1; }
workspace_check_writable "$WORKSPACE_ROOT"
''')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Cannot remove workspace check file', result.stderr)

    def test_browser_start_prints_url_without_enabling_generated_unit(self):
        result = self.run_shell('''
systemctl() {
  if [[ "$*" == '--user is-active --quiet crowsl-web.service' ]]; then return 3; fi
  printf '%s\\n' "$*" >> "$HOME/calls"
}
ensure_podman_mount() { :; }
workspace_check_writable() { :; }
service_action start web
cat "$HOME/calls"
''', {'config/crowsl/containers/web.conf':
      'INSTANCE_IMAGE=sha256:123\nINSTANCE_WORKSPACE=/workspace\nINSTANCE_NETWORK=offline\n'
      'INSTANCE_POLICY_VERSION=2\nINSTANCE_VARIANT=pi-web\nINSTANCE_UI_PORT=8732\nINSTANCE_PREVIEW_PORT=4174\n'})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Pi WebUI URL: http://127.0.0.1:8732', result.stdout)
        self.assertIn('Preview URL: http://127.0.0.1:4174', result.stdout)
        self.assertIn('--user start crowsl-web.service', result.stdout)
        self.assertNotIn('--user enable', result.stdout)

    def test_preview_url_is_printed_when_agent_setup_needs_sign_in(self):
        result = self.run_shell('''
ensure_agent_setup() { return 1; }
finish_instance_start dev
''', {'config/crowsl/containers/dev.conf':
      'INSTANCE_IMAGE=sha256:123\nINSTANCE_VARIANT=pi\nINSTANCE_WORKSPACE=/workspace\n'
      'INSTANCE_NETWORK=offline\nINSTANCE_POLICY_VERSION=2\nINSTANCE_PREVIEW_PORT=4174\n'})
        self.assertEqual(result.returncode, 1)
        self.assertIn('Preview URL: http://127.0.0.1:4174', result.stdout)
        self.assertNotIn('Pi Terminal is ready.', result.stdout)

    def test_start_feedback_for_each_image_and_repeated_start(self):
        for variant, label, port in (('pi', 'Pi Terminal', ''), ('pi-web', 'Pi WebUI', '8732'),
                                     ('paperclip', 'Paperclip', '3100')):
            with self.subTest(variant=variant):
                result = self.run_shell('''
systemctl() {
  if [[ "$*" == *is-active* && ! -f "$HOME/started" ]]; then return 3; fi
  if [[ "$*" == '--user start crowsl-dev.service' ]]; then touch "$HOME/started"; fi
}
ensure_podman_mount() { :; }
workspace_check_writable() { :; }
service_action start dev
service_action start dev
''', {'config/crowsl/containers/dev.conf':
                       f'INSTANCE_IMAGE=sha256:123\nINSTANCE_VARIANT={variant}\n'
                       f'INSTANCE_UI_PORT={port}\nINSTANCE_PREVIEW_PORT=4174\nINSTANCE_NETWORK=offline\n'
                       'INSTANCE_POLICY_VERSION=2\nINSTANCE_WORKSPACE=/workspace\n'})
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stderr.count('Starting instance dev. This may take some time...'), 1)
                self.assertIn('Instance dev is already running.', result.stdout)
                self.assertEqual(result.stderr.count(f'Waiting for {label}.'), 2)
                self.assertEqual(result.stdout.count(f'{label} is ready.'), 2)
                self.assertEqual(any(f'{label} URL: ' in result.stdout for label in ('Pi WebUI', 'Paperclip')),
                                 bool(port))
                self.assertEqual(result.stdout.count('Preview URL: http://127.0.0.1:4174'), 2)
                self.assertNotIn('doctor', result.stdout)

    def test_timeout_failure_and_interrupted_feedback(self):
        for code in (1, 2, 130):
            with self.subTest(code=code):
                result = self.run_shell(f'''
load_instance dev
wait_instance_ready() {{ return {code}; }}
finish_instance_start dev
''', {'config/crowsl/containers/dev.conf':
                       'INSTANCE_IMAGE=sha256:123\nINSTANCE_VARIANT=paperclip\n'
                       'INSTANCE_UI_PORT=3100\nINSTANCE_NETWORK=offline\n'})
                self.assertEqual(result.returncode, code, result.stderr)
                self.assertNotIn('Paperclip is ready.', result.stdout)
                if code == 130:
                    self.assertNotIn(' URL: ', result.stdout)
                    continue
                self.assertIn('(available once ready)', result.stdout)
                self.assertIn('Run crowsl doctor dev to investigate.', result.stdout)
                if code == 1:
                    self.assertIn('Paperclip was not ready after 120 seconds. '
                                  'The instance remains running.', result.stdout)
                else:
                    self.assertIn('stopped or failed', result.stdout)
                    self.assertNotIn('remains running', result.stdout)

    def test_policy_names_decode_json(self):
        result = self.run_shell('policy() { echo \'["github-copilot", "offline"]\'; }; policy_names')
        self.assertEqual(result.stdout.splitlines(), ['github-copilot', 'offline'])


if __name__ == '__main__':
    unittest.main()
