"""Actual-state comparisons and explicit policy application; no live containers/services."""
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'network'))
import container_state
import access_state


def container(socket_directory, online=True, running=True):
    return {'State': {'Running': running}, 'HostConfig': {'NetworkMode': 'none'},
            'Mounts': ([{'Destination': '/run/crowsl-proxy', 'Source': str(socket_directory), 'RW': False}]
                       if online else []),
            'Config': {'Env': ([key + '=http://127.0.0.1:3128'
                               for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy')]
                              if online else [])}}


class NetworkChangeTests(unittest.TestCase):
    def run_change(self, body, *, online=True, running=True, exists=0, yes='no', proxy_exit=0):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            socket = home / 'runtime/crowsl/proxy/dev'
            (home / 'container.json').write_text(json.dumps([container(socket, online, running)]))
            (home / 'matching.json').write_text(json.dumps([container(socket)]))
            env = dict(os.environ, HOME=directory, XDG_CONFIG_HOME=str(home / 'config'),
                       XDG_RUNTIME_DIR=str(home / 'runtime'), KIT_DIR=str(ROOT),
                       ASSUME_YES=yes, NON_INTERACTIVE='yes', EXISTS=str(exists), PROXY_EXIT=str(proxy_exit))
            setup = r'''
set -Eeuo pipefail
for module in common workspace proxy network_changes instances images; do source "$KIT_DIR/lib/$module.sh"; done
STATE_DIR="$HOME/config/crowsl"; INSTANCE_DIR="$STATE_DIR/containers"; QUADLET_DIR="$HOME/quadlets"
WORKSPACE_ROOT="$HOME/workspace"; DEFAULT_IMAGE=localhost/crowsl-pi:test
mkdir -p "$INSTANCE_DIR" "$QUADLET_DIR" "$WORKSPACE_ROOT" "$XDG_RUNTIME_DIR/crowsl/policies"
cat > "$INSTANCE_DIR/dev.conf" <<EOF
INSTANCE_IMAGE=sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
INSTANCE_VARIANT=pi
INSTANCE_POLICY_VERSION=2
INSTANCE_WORKSPACE=$WORKSPACE_ROOT
INSTANCE_NETWORK=github-copilot
EOF
policy prepare --instance dev --image pi --preset github-copilot --approve >/dev/null
cp "$STATE_DIR/network/active/dev.json" "$XDG_RUNTIME_DIR/crowsl/policies/dev.json"
write_quadlet() { QUADLET_CHANGED=no; }
systemctl() { echo "unexpected systemctl" >&2; return 99; }
podman() {
  case "$1 $2" in
    'container exists') return "$EXISTS" ;;
    'inspect crowsl-dev') cat "$HOME/container.json" ;;
    'rm crowsl-dev') echo remove >> "$HOME/calls" ;;
    *) echo "unexpected podman $*" >&2; return 99 ;;
  esac
}
proxy_require() {
  [[ "$PROXY_EXIT" == 0 ]] || return "$PROXY_EXIT"
  cp "$STATE_DIR/network/active/$1.json" "$XDG_RUNTIME_DIR/crowsl/policies/$1.json"
}
service_action() {
  [[ "$1" == restart ]] || return 99
  echo restart >> "$HOME/calls"
  cp "$HOME/matching.json" "$HOME/container.json"
}
'''
            result = subprocess.run(['bash', '-c', setup + body], env=env, capture_output=True, text=True)
            calls = (home / 'calls').read_text().splitlines() if (home / 'calls').exists() else []
            saved = (home / 'config/crowsl/containers/dev.conf').read_text()
            loaded = json.loads((home / 'runtime/crowsl/policies/dev.json').read_text())
            return result, calls, saved, loaded

    def test_online_switch_applies_and_repeats_without_restart_or_approval(self):
        result, calls, saved, loaded = self.run_change('network_set dev openai\nnetwork_set dev openai')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('INSTANCE_NETWORK=openai', saved)
        self.assertEqual(loaded['preset'], 'openai')
        self.assertIn('Policy updated for dev:', result.stdout)
        self.assertIn('Policy unchanged for dev: 0 domains added, 0 removed.', result.stdout)
        self.assertEqual(calls, [])
        self.assertNotIn('crowsl restart', result.stdout + result.stderr)

    def test_pending_running_container_is_detected_on_retry_even_after_settings_saved(self):
        result, calls, saved, loaded = self.run_change(r'''
if network_set dev openai; then exit 99; fi
ASSUME_YES=yes
network_set dev openai
network_set dev openai
''', online=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('The container still needs to be replaced.', result.stderr)
        self.assertIn('crowsl restart dev', result.stderr)
        self.assertEqual(calls, ['restart'])
        self.assertEqual(loaded['preset'], 'openai')

    def test_stopped_and_missing_containers_never_start_an_agent(self):
        for kwargs, expected in ((dict(online=False, running=False), ['remove']),
                                 (dict(exists=1), [])):
            with self.subTest(kwargs=kwargs):
                result, calls, _, _ = self.run_change('network_set dev openai', **kwargs)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(calls, expected)

    def test_inspection_failure_does_not_change_saved_profile(self):
        result, calls, saved, loaded = self.run_change('network_set dev openai', exists=125)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('INSTANCE_NETWORK=github-copilot', saved)
        self.assertEqual(loaded['preset'], 'github-copilot')
        self.assertEqual(calls, [])

    def test_failed_activation_is_not_reported_as_success(self):
        result, calls, _, loaded = self.run_change('network_set dev openai', proxy_exit=7)
        self.assertEqual(result.returncode, 7)
        self.assertNotIn('Network settings active', result.stdout)
        self.assertNotIn('Policy updated', result.stdout)
        self.assertEqual(loaded['preset'], 'github-copilot')
        self.assertEqual(calls, [])

    def test_failed_configuration_write_is_not_reported_as_applied(self):
        for failing in ('save_instance', 'write_quadlet'):
            with self.subTest(failing=failing):
                result, calls, _, loaded = self.run_change(
                    failing + '() { return 9; }; network_set dev openai')
                self.assertEqual(result.returncode, 9, result.stderr)
                self.assertNotIn('Network settings active', result.stdout)
                self.assertEqual(loaded['preset'], 'github-copilot')
                self.assertEqual(calls, [])

    def test_reload_deliberately_applies_custom_domains_without_extra_approval(self):
        result, calls, _, loaded = self.run_change(r'''
mkdir -p "$STATE_DIR/network/instances"
echo additional.example > "$STATE_DIR/network/instances/dev.domains"
network_reload dev
network_reload dev
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('additional.example', loaded['domains'])
        self.assertIn('1 domain added, 0 removed', result.stdout)
        self.assertIn('0 domains added, 0 removed', result.stdout)
        self.assertEqual(calls, [])

    @unittest.skipIf(access_state.fcntl is None, 'POSIX flock is unavailable')
    def test_profile_change_helper_invalidates_active_without_removing_configured_grants(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            state = access_state.AccessState(home / 'config/crowsl/access')
            configured = {
                'version': 1, 'instance': 'dev', 'enabled': True,
                'targets': {'origin': 'https://github.com/acme/widget.git'},
                'operations': {'git.fetch': {'origin': ['refs/heads/main']}},
            }
            state.configure('dev', configured)
            active = state.apply_configured('dev', trusted_network_profile='restricted')
            env = dict(os.environ, KIT_DIR=str(ROOT), STATE_DIR=str(home / 'config/crowsl'))
            script = r'''
set -Eeuo pipefail
source "$KIT_DIR/lib/common.sh"
source "$KIT_DIR/lib/network_changes.sh"
access_invalidate_profile_change dev restricted restricted
access_invalidate_profile_change dev restricted offline
'''
            result = subprocess.run(['bash', '-c', script], env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            revoked = state.load_active('dev', trusted_network_profile='offline')
            self.assertFalse(revoked['enabled'])
            self.assertEqual(revoked['operations'], {})
            self.assertEqual(state.load_configured('dev'), configured)
            self.assertNotEqual(revoked, active)

    def test_actual_container_comparison_catches_mount_mode_and_environment_changes(self):
        desired = '/run/user/1000/crowsl/proxy/dev'
        matching = container(desired)
        self.assertEqual(container_state.state(matching, 'openai', desired), 'compatible')
        self.assertEqual(container_state.state(matching, 'offline', desired), 'running')
        self.assertEqual(container_state.state(container(desired, False), 'offline', desired), 'compatible')
        for edit in ('source', 'rw', 'mode', 'env'):
            actual = copy.deepcopy(matching)
            if edit == 'source': actual['Mounts'][0]['Source'] = '/legacy/github-copilot'
            elif edit == 'rw': actual['Mounts'][0]['RW'] = True
            elif edit == 'mode': actual['HostConfig']['NetworkMode'] = 'bridge'
            else: actual['Config']['Env'] = []
            self.assertEqual(container_state.state(actual, 'openai', desired), 'running')
