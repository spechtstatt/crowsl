"""Workspace preflight tests use command stubs, never real mounts or sudo."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class WorkspaceValidationTests(unittest.TestCase):
    def run_shell(self, body, **variables):
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run(['bash', '-c', '''
set -Eeuo pipefail
STATE_DIR="$HOME/.config/crowsl"
source lib/common.sh
source lib/workspace.sh
source lib/instances.sh
source lib/onboarding.sh
''' + body], cwd=ROOT, env=dict(os.environ, HOME=directory, **variables),
                                    capture_output=True, text=True)
            return result, list(Path(directory).glob('probe.*'))

    def test_root_preflight_is_readonly_scoped_and_cleans_up_on_failure(self):
        for failure in ('none', 'mount', 'umount'):
            with self.subTest(failure=failure):
                result, leftovers = self.run_shell('''
mktemp() { command mktemp -d "$HOME/probe.XXXXXXXX"; }
sudo() {
  if [[ "$1" == mount ]]; then
    [[ $# == 8 && "$5" == ro,nosuid,nodev,noexec && "$7" == 'C:/My Projects' ]] || return 99
    [[ "$FAILURE" != mount ]] || return 32
  elif [[ "$1" == umount ]]; then
    if [[ "$FAILURE" == umount && ! -f "$HOME/retried" ]]; then
      touch "$HOME/retried"
      return 1
    fi
  else
    echo unexpected >&2
    return 99
  fi
}
windows_workspace_check 'C:/My Projects'
''', FAILURE=failure)
                self.assertEqual(result.returncode, 0 if failure == 'none' else 32 if failure == 'mount' else 1,
                                 result.stderr)
                self.assertNotIn('unexpected', result.stderr)
                self.assertEqual(leftovers, [])

    def test_repeated_workspace_setup_preserves_existing_mount_and_config(self):
        result, _ = self.run_shell('''
WINDOWS_WORKSPACE='C:/My Projects'; WORKSPACE_ROOT="$HOME/workspace"
mountpoint() { return 0; }; mounts_check() { :; }
windows_workspace_check() { echo unexpected; return 99; }
mounts_setup() { echo unexpected; return 99; }
save_global() { echo unexpected; return 99; }
init_workspace ''
init_workspace ''
[[ "$WINDOWS_WORKSPACE" == 'C:/My Projects' ]]
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('unexpected', result.stdout)

    def test_alias_names_are_flat_unambiguous_and_filename_safe(self):
        result, _ = self.run_shell('''
WINDOWS_WORKSPACE='C:/Projects'; WORKSPACE_ROOT="$HOME/workspace"
STATE_DIR="$HOME/state"; workspace_root_id "$WINDOWS_WORKSPACE" >/dev/null
mkdir -p "$WORKSPACE_ROOT"
for project in . ScriptRig ClientA/ScriptRig ClientA-ScriptRig 'ClientA~ScriptRig' \
    'ClientA+7EScriptRig' 'My Project #1' 'A%20B'; do
  mkdir -p -- "$WORKSPACE_ROOT/$project"
  workspace_alias_path "$(resolve_workspace "$project")"
done
segment=$(printf '%0255d' 0)
mkdir -p -- "$WORKSPACE_ROOT/$segment/$segment"
workspace_alias_path "$(resolve_workspace "$segment/$segment")"
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        paths = [Path(path) for path in result.stdout.splitlines()]
        self.assertEqual([path.name for path in paths[:-1]], [
            '+root', 'ScriptRig', 'ClientA~ScriptRig', 'ClientA-ScriptRig',
            'ClientA+7EScriptRig', 'ClientA+2B7EScriptRig', 'My+20Project+20+231', 'A+2520B',
        ])
        self.assertRegex(paths[-1].name, r'^\+long-[a-f0-9]{64}$')
        self.assertEqual(len({path.parent for path in paths}), 1)
        self.assertEqual(paths[0].parent.as_posix(), '/pi/0')

    def test_workspace_root_ids_are_stable_reused_and_keep_aliases_shares_identity(self):
        result, _ = self.run_shell('''
STATE_DIR="$HOME/state"; WINDOWS_WORKSPACE='C:/Projects'
first=$(workspace_root_id "$WINDOWS_WORKSPACE")
same=$(workspace_root_id 'c:\\projects')
dot_segments=$(workspace_root_id 'C://Temp/../Projects/')
second=$(workspace_root_id 'D:/Projects')
returned=$(workspace_root_id 'C:/Projects')
move=$(workspace_root_id 'E:/Moved' yes)
[[ "$first" == 0 && "$same" == 0 && "$dot_segments" == 0 && "$second" == 1 && "$returned" == 0 && "$move" == 0 ]]
python3 - "$STATE_DIR/workspace-roots.json" <<'PY'
import json, sys
with open(sys.argv[1], encoding='utf-8') as stream: data = json.load(stream)
assert data == {'version': 1, 'next_id': 2, 'roots': {
    'c:/projects': 0, 'd:/projects': 1, 'e:/moved': 0}}
PY
''')
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_malformed_workspace_root_registry_is_preserved_and_rejected(self):
        result, _ = self.run_shell('''
STATE_DIR="$HOME/state"; mkdir -p "$STATE_DIR"
printf '{broken' > "$STATE_DIR/workspace-roots.json"
if workspace_root_id 'C:/Projects'; then exit 9; fi
[[ "$(cat "$STATE_DIR/workspace-roots.json")" == '{broken' ]]
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Workspace root registry is malformed', result.stderr)

    def test_missing_initialized_registry_is_rejected_without_reset(self):
        result, _ = self.run_shell('''
STATE_DIR="$HOME/state"; mkdir -p "$STATE_DIR"
touch "$STATE_DIR/workspace-roots.initialized"
if workspace_root_id 'C:/Projects'; then exit 9; fi
[[ ! -e "$STATE_DIR/workspace-roots.json" ]]
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('refusing to reset aliases', result.stderr)

    def test_keep_aliases_rejects_roots_with_distinct_registered_ids(self):
        result, _ = self.run_shell('''
STATE_DIR="$HOME/state"; WINDOWS_WORKSPACE='C:/Projects'
workspace_root_id 'C:/Projects' >/dev/null
workspace_root_id 'D:/Projects' no ensure 'C:/Projects' >/dev/null
if workspace_root_id 'D:/Projects' yes ensure 'C:/Projects'; then exit 9; fi
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('conflicts with the registered identity', result.stderr)

    def test_failed_mount_does_not_register_the_selected_target_root(self):
        result, _ = self.run_shell('''
STATE_DIR="$HOME/state"; WINDOWS_WORKSPACE='C:/Projects'; WORKSPACE_ROOT="$HOME/workspace"
workspace_root_id "$WINDOWS_WORKSPACE" >/dev/null
windows_workspace_check() { :; }; workspace_require_instances_stopped() { :; }
mounts_setup() { return 1; }; mountpoint() { return 1; }
if init_workspace 'D:/Projects'; then exit 9; fi
[[ "$WINDOWS_WORKSPACE" == 'C:/Projects' ]]
python3 - "$STATE_DIR/workspace-roots.json" <<'PY'
import json, sys
with open(sys.argv[1], encoding='utf-8') as stream: data = json.load(stream)
assert data['roots'] == {'c:/projects': 0} and data['next_id'] == 1
PY
''')
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_moving_same_projects_preserves_namespace_only_when_requested(self):
        result, _ = self.run_shell('''
WINDOWS_WORKSPACE='C:/Projects'; WORKSPACE_ROOT="$HOME/workspace"
STATE_DIR="$HOME/state" INSTANCE_DIR="$HOME/instances" QUADLET_DIR="$HOME/quadlets"
mkdir -p "$WORKSPACE_ROOT/ScriptRig"
mountpoint() { return 0; }; mounts_check() { :; }; mounts_setup() { :; }
windows_workspace_check() { :; }
workspace_root_id "$WINDOWS_WORKSPACE" >/dev/null
project="$WORKSPACE_ROOT/ScriptRig"
old=$(workspace_alias_path "$project")
workspace_set --path 'D:/Projects' --keep-aliases
unset WORKSPACE_ALIAS_NAMESPACE
source "$STATE_DIR/crowsl.conf"
[[ "$WINDOWS_WORKSPACE" == 'D:/Projects' ]]
[[ "$(workspace_alias_path "$project")" == "$old" ]]
workspace_set --path 'C:/Projects'
new=$(workspace_alias_path "$project")
[[ "$new" == "$old" ]]
workspace_set --path 'E:/Other'
other=$(workspace_alias_path "$project")
[[ "$other" != "$old" ]]
workspace_set --path 'C:/Projects'
[[ "$(workspace_alias_path "$project")" == "$old" ]]
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('registered alias identity', result.stderr)

    def test_global_root_change_requires_instances_to_be_stopped(self):
        result, _ = self.run_shell('''
WINDOWS_WORKSPACE='C:/Projects'; INSTANCE_DIR="$HOME/instances"
mkdir -p "$INSTANCE_DIR"
touch "$INSTANCE_DIR/dev.conf"
windows_workspace_check() { :; }
systemctl() { [[ "$*" == *crowsl-dev.service ]] && echo activating; }
mounts_setup() { echo 'unexpected remount'; }
workspace_set --path 'D:/Projects' --keep-aliases
''')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('crowsl stop --all', result.stderr)
        self.assertNotIn('unexpected remount', result.stdout)

    def test_project_cannot_escape_via_parent_path_or_symlink(self):
        for path in ('../outside', 'link', 'file'):
            with self.subTest(path=path):
                result, _ = self.run_shell('''
WORKSPACE_ROOT="$HOME/workspace"
mkdir -p "$WORKSPACE_ROOT" "$HOME/outside"
ln -s "$HOME/outside" "$WORKSPACE_ROOT/link"
touch "$WORKSPACE_ROOT/file"
init_project "$PROJECT"
''', PROJECT=path)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('Workspace escapes configured root', result.stderr)
