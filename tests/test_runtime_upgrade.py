"""Reconciliation tests with temporary state and shell stubs, never a real runtime."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'lib'))
spec = importlib.util.spec_from_file_location('upgrade_state', ROOT / 'lib/upgrade_state.py')
state = importlib.util.module_from_spec(spec)
spec.loader.exec_module(state)


class RuntimeUpgradeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.state = self.home / 'state'
        (self.state / 'containers').mkdir(parents=True)
        for name in ('dev', 'stopped'):
            (self.state / f'containers/{name}.conf').write_text(
                'INSTANCE_IMAGE=sha256:' + 'a' * 64 + '\nINSTANCE_VARIANT=paperclip\n'
                'INSTANCE_NETWORK=offline\nINSTANCE_WORKSPACE=/workspace\n')
        self.env = dict(os.environ, HOME=str(self.home), STATE_DIR=str(self.state),
                        INSTANCE_DIR=str(self.state / 'containers'), KIT_DIR=str(ROOT),
                        FAIL_AT='', CUSTOM='no', ASSUME_YES='yes', NON_INTERACTIVE='yes')

    def run_upgrade(self, **env):
        script = r'''set -euo pipefail
DEFAULT_IMAGE=localhost/crowsl-pi:0.2.0-pi1.5.2
WORKSPACE_ROOT=/workspace
source "$KIT_DIR/lib/common.sh"
source "$KIT_DIR/lib/instances.sh"
source "$KIT_DIR/lib/images.sh"
source "$KIT_DIR/lib/ui.sh"
source "$KIT_DIR/lib/upgrade.sh"
ensure_state() { :; }
image_build() {
  echo "build $1" >> "$HOME/calls"
  [[ "$FAIL_AT" != build ]] || return 19
  local recipe
  recipe=$(image_recipe "$1") || return
  if [[ "$FAIL_AT" == badlabel ]]; then recipe=old; fi
  printf '%s' "$recipe" > "$HOME/$1.recipe"
}
write_quadlet() { echo "quadlet $1" >> "$HOME/calls"; }
systemctl() {
  echo "systemctl $*" >> "$HOME/calls"
  if [[ "$2" == is-active ]]; then [[ "$*" == *crowsl-dev.service ]]; fi
}
timeout() {
  case "$*" in
    *crowsl-dev.service) printf 'active\n' ;;
    *crowsl-stopped.service) printf 'inactive\n'; return 3 ;;
  esac
}
podman() {
  local variant=pi argument
  for argument in "$@"; do
    case "$argument" in
      *crowsl-paperclip:*|*variant=paperclip) variant=paperclip ;;
      *crowsl-pi-web:*|*variant=pi-web) variant=pi-web ;;
    esac
  done
  if [[ "$1" == images ]]; then
    [[ " ${INSTALLED:-paperclip} " != *" $variant "* ]] || echo abc
    return 0
  fi
  if [[ "$1 $2" == 'image exists' ]]; then
    [[ -f "$HOME/$variant.recipe" || " ${INSTALLED:-paperclip} " == *" $variant "* ]]
    return
  fi
  if [[ "$1 $2" == 'image inspect' ]]; then
    if [[ "$*" == *'io.crowsl.recipe'* ]]; then
      if [[ -f "$HOME/$variant.recipe" ]]; then cat "$HOME/$variant.recipe";
      elif [[ "${LABEL_CURRENT:-no}" == yes ]]; then image_recipe "$variant";
      else echo old; fi
    elif [[ "$variant" == paperclip ]]; then printf '%064d\n' "${DESIRED_ID:-1}";
    else printf '%064d\n' 1; fi
    return 0
  fi
  echo "podman $*" >> "$HOME/calls"
  if [[ "$1" == rm && "$FAIL_AT" == rm ]]; then return 19; fi
}
service_action() {
  echo "start $2" >> "$HOME/calls"
  [[ "$FAIL_AT" != readiness ]]
}
crowsl_upgrade
'''
        return subprocess.run(['bash', '-c', script], env=dict(self.env, **env),
                              capture_output=True, text=True)

    def calls(self):
        path = self.home / 'calls'
        return path.read_text() if path.exists() else ''

    def test_all_instances_preserve_data_and_restart_only_running(self):
        result = self.run_upgrade()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('\nSuccessfully upgraded to CroWSL ', result.stdout)
        self.assertNotIn('\n.uccessfully upgraded to CroWSL ', result.stdout)
        summary = result.stdout.split('Successfully upgraded to CroWSL ', 1)[1]
        self.assertIn('\n\nInstances\n', summary)
        self.assertRegex(summary, r'(?m)^dev +paperclip +active +offline +\. +-')
        self.assertRegex(summary, r'(?m)^stopped +paperclip +inactive +offline +\. +-')
        calls = self.calls()
        self.assertEqual(calls.count('build paperclip'), 1)
        self.assertIn('start dev', calls)
        self.assertNotIn('start stopped', calls)
        self.assertNotIn('volume', calls)
        self.assertNotIn('network', calls)
        for name in ('dev', 'stopped'):
            self.assertTrue(state.current(ROOT, self.state, name))
            self.assertIn('INSTANCE_NETWORK=offline', (self.state / f'containers/{name}.conf').read_text())
        self.assertEqual(len(list((self.state / 'upgrades/backups').glob('*/*.conf'))), 2)
        (self.home / 'calls').unlink()
        result = self.run_upgrade()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Successfully upgraded to CroWSL', result.stdout)
        self.assertFalse(self.calls())

    def test_upgrade_preserves_pinned_epsilon_pi_web(self):
        path = self.state / 'containers/dev.conf'
        original = path.read_text().replace('INSTANCE_VARIANT=paperclip', 'INSTANCE_VARIANT=pi-web')
        path.write_text(original)
        result = self.run_upgrade()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('keeps its existing Pi WebUI image', result.stdout)
        self.assertIn('INSTANCE_IMAGE=sha256:' + 'a' * 64 + '\n', path.read_text())
        self.assertTrue(state.current(ROOT, self.state, 'dev'))

    def test_current_recipe_is_reused_without_build(self):
        result = self.run_upgrade(LABEL_CURRENT='yes')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('build paperclip', self.calls())
        self.assertTrue(state.current(ROOT, self.state, 'dev'))

    def test_build_failure_does_not_stop_any_instances(self):
        result = self.run_upgrade(FAIL_AT='build')
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('systemctl', self.calls())
        self.assertFalse(state.current(ROOT, self.state, 'dev'))

    def test_failure_keeps_restart_intent_and_retry_clears_notice(self):
        for failure in ('rm', 'readiness'):
            with self.subTest(failure=failure):
                result = self.run_upgrade(FAIL_AT=failure)
                self.assertNotEqual(result.returncode, 0)
                self.assertTrue((self.state / 'upgrades/running/dev').exists())
                self.assertFalse(state.current(ROOT, self.state, 'dev'))
                result = self.run_upgrade()
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse((self.state / 'upgrades/running/dev').exists())
                self.assertTrue(state.current(ROOT, self.state, 'dev'))
                # Re-arm reconciliation for the next failure case.
                shutil.rmtree(self.state / 'upgrades/instances')

    def test_custom_and_unrestricted_instances_block_before_mutation(self):
        definition = self.state / 'containers/stopped.conf'
        original = definition.read_text()
        for text in (original.replace('INSTANCE_VARIANT=paperclip', 'INSTANCE_VARIANT=custom'),
                     original.replace('INSTANCE_NETWORK=offline', 'INSTANCE_NETWORK=unrestricted')):
            definition.write_text(text)
            result = self.run_upgrade()
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(self.calls())

    def test_noninteractive_needs_explicit_approval(self):
        result = self.run_upgrade(ASSUME_YES='no')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('--yes', result.stderr)
        self.assertFalse(self.calls())

    def test_receipt_tracks_release_and_definition_without_executing_config(self):
        state.record(ROOT, self.state, 'dev')
        self.assertTrue(state.current(ROOT, self.state, 'dev'))
        with (self.state / 'containers/dev.conf').open('a') as stream:
            stream.write('exit 99\n')
        self.assertFalse(state.current(ROOT, self.state, 'dev'))
        self.assertEqual(len(state.identity(ROOT)), 64)

    def test_preserved_application_conflicts_block_upgrade(self):
        tree = self.home / 'source'
        shutil.copytree(ROOT, tree, ignore=shutil.ignore_patterns('.git', 'dist', '__pycache__'))
        (tree / '.crowsl-install.json').write_text(json.dumps(
            {'files': {}, 'conflicts': ['lib/instances.sh']}))
        result = subprocess.run(['python3', str(tree / 'lib/upgrade_state.py'), 'verify',
                                 '--root', str(tree), '--state', str(self.state)], capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('resolve preserved installation conflicts', result.stderr)

    def test_no_instances_still_upgrades_installed_images(self):
        shutil.rmtree(self.state / 'containers')
        result = self.run_upgrade()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('build paperclip', self.calls())
        self.assertNotIn('build pi-web', self.calls())
        self.assertNotIn('systemctl', self.calls())
        self.assertIn('No instances to upgrade.', result.stdout)
        self.assertIn('Successfully upgraded to CroWSL', result.stdout)
        self.assertTrue(state.environment_current(ROOT, self.state))

    def test_empty_environment_records_success_without_building_optional_images(self):
        shutil.rmtree(self.state / 'containers')
        result = self.run_upgrade(INSTALLED='none')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Successfully upgraded', result.stdout)
        self.assertFalse(self.calls())
        self.assertTrue(state.environment_current(ROOT, self.state))

    def test_environment_failure_keeps_previous_completed_version(self):
        path = self.state / 'upgrades/environment.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        previous = {'release': 'old', 'version': '0.2.2'}
        path.write_text(json.dumps(previous))
        result = self.run_upgrade(FAIL_AT='build')
        self.assertNotEqual(result.returncode, 0)
        receipt = json.loads(path.read_text())
        self.assertEqual({key: receipt[key] for key in previous}, previous)
        self.assertFalse(state.environment_current(ROOT, self.state))
        self.assertNotIn('Successfully upgraded', result.stdout)

    def test_future_migration_schema_fails_before_mutation(self):
        receipt = self.state / 'upgrades/instances/dev.json'
        receipt.parent.mkdir(parents=True)
        receipt.write_text(json.dumps({'instance_schema': 99}))
        result = self.run_upgrade()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('cannot be downgraded', result.stderr)
        self.assertFalse(self.calls())

    def test_release_migration_runs_in_upgrade_and_persists_receipt(self):
        tree = self.home / 'migration-source'
        shutil.copytree(ROOT, tree, ignore=shutil.ignore_patterns('.git', 'dist', '__pycache__'))
        (tree / 'VERSION').write_text('0.5.2\n')
        migration = tree / 'migrations/0.5.2/002_environment_state.py'
        migration.parent.mkdir(parents=True, exist_ok=True)
        migration.write_text('''\
SCOPE = 'environment'
DESCRIPTION = 'prepare environment fixture'
def is_satisfied(root, state, instance=None):
    path = state / 'migration-fixture'
    return path.exists() and path.read_text() == 'complete'
def apply(root, state, instance=None):
    (state / 'migration-fixture').write_text('complete')
def validate(root, state, instance=None):
    return (state / 'migration-fixture').read_text() == 'complete'
''')
        manifest = tree / 'install-manifest.txt'
        manifest.write_text(manifest.read_text() + 'migrations/0.5.2/002_environment_state.py\n')
        result = self.run_upgrade(KIT_DIR=str(tree))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('prepare environment fixture', result.stdout)
        self.assertEqual((self.state / 'migration-fixture').read_text(), 'complete')
        receipt = json.loads((self.state / 'upgrades/environment.json').read_text())
        self.assertEqual(receipt['migrations'], ['0.5.2/001_network_user_files',
                                                 '0.5.2/002_environment_state'])
        (self.home / 'calls').unlink()
        result = self.run_upgrade(KIT_DIR=str(tree))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.calls())

    def test_version_only_update_neither_rebuilds_nor_restarts(self):
        tree = self.home / 'source'
        shutil.copytree(ROOT, tree, ignore=shutil.ignore_patterns('.git', 'dist', '__pycache__'))
        (tree / 'VERSION').write_text('98.0.0\n')
        result = self.run_upgrade(KIT_DIR=str(tree))
        self.assertEqual(result.returncode, 0, result.stderr)
        (tree / 'VERSION').write_text('99.0.0\n')
        (self.home / 'calls').unlink()
        self.assertFalse(state.environment_current(tree, self.state))
        result = self.run_upgrade(KIT_DIR=str(tree), ASSUME_YES='no')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.calls())
        self.assertIn('Successfully upgraded to CroWSL 99.0.0', result.stdout)
        self.assertTrue(state.environment_current(tree, self.state))

    def test_global_settings_change_invalidates_environment_receipt(self):
        result = self.run_upgrade()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(state.environment_current(ROOT, self.state))
        (self.state / 'crowsl.conf').write_text('PI_VERSION=changed\n')
        self.assertFalse(state.environment_current(ROOT, self.state))

    def test_rebuild_must_produce_expected_label_before_completion(self):
        result = self.run_upgrade(FAIL_AT='badlabel')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Image recipe verification failed', result.stderr)
        self.assertNotIn('systemctl', self.calls())
        self.assertFalse(state.environment_current(ROOT, self.state))

    def test_new_image_id_recreates_instances_even_when_receipts_are_current(self):
        result = self.run_upgrade()
        self.assertEqual(result.returncode, 0, result.stderr)
        (self.home / 'calls').unlink()
        result = self.run_upgrade(DESIRED_ID='2')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('build ', self.calls())
        self.assertIn('podman rm --ignore -f crowsl-dev', self.calls())
        definition = (self.state / 'containers/dev.conf').read_text()
        self.assertIn('sha256:' + ('0' * 63) + '2', definition)
