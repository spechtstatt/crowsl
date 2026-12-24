import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
IMAGE_ID = 'a' * 64
OTHER_ID = 'b' * 64


class AccessImageTests(unittest.TestCase):
    def shell(self, body, *, exists='no', image_id=IMAGE_ID, env=None):
        state = tempfile.TemporaryDirectory()
        self.addCleanup(state.cleanup)
        script = f'''set -euo pipefail
fail() {{ echo "$*" >&2; return 1; }}
notice() {{ echo "$*"; }}
image_lock() {{ :; }}
podman() {{
  case "$1 ${{2-}}" in
    'image exists') [[ "$TEST_IMAGE_EXISTS" == yes ]] ;;
    'image inspect') printf '%s\\n' "$TEST_IMAGE_ID" ;;
    build*)
      printf 'BUILD'
      printf ' <%s>' "$@"
      printf '\\n'
      TEST_IMAGE_EXISTS=yes
      TEST_IMAGE_ID="$TEST_BUILD_ID"
      ;;
    *) echo "unexpected podman invocation: $*" >&2; return 90 ;;
  esac
}}
STATE_DIR={state.name}
KIT_DIR={ROOT}
TEST_IMAGE_EXISTS={exists}
TEST_IMAGE_ID={image_id}
TEST_BUILD_ID={OTHER_ID}
source "$KIT_DIR/lib/common.sh"
source "$KIT_DIR/lib/access_image.sh"
source "$KIT_DIR/lib/access_cli.sh"
{body}
printf 'STATE_DIR=%s\\n' "$STATE_DIR"
'''
        return subprocess.run(['bash', '-c', script], text=True, capture_output=True,
                              env=dict(os.environ, **(env or {})))

    def test_setup_dependency_check_gives_actionable_package_commands(self):
        result = self.shell('access_worker_check_dependencies "$STATE_DIR/missing-bwrap" "$STATE_DIR/missing-prlimit"')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('bubblewrap (/usr/bin/bwrap): sudo apt-get install bubblewrap', result.stderr)
        self.assertIn('prlimit (/usr/bin/prlimit): sudo apt-get install util-linux', result.stderr)
        self.assertIn('rerun crowsl access setup', result.stderr)

    def test_setup_dependency_check_accepts_executable_dependencies(self):
        result = self.shell('''
mkdir -p "$STATE_DIR/deps"
touch "$STATE_DIR/deps/bwrap" "$STATE_DIR/deps/prlimit"
chmod 700 "$STATE_DIR/deps/bwrap" "$STATE_DIR/deps/prlimit"
access_worker_check_dependencies "$STATE_DIR/deps/bwrap" "$STATE_DIR/deps/prlimit"
echo dependencies-ready
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('dependencies-ready', result.stdout)

    def test_setup_builds_with_managed_ca_and_records_id_privately(self):
        result = self.shell('access_command setup')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('id=host_ca,src=/etc/ssl/certs/ca-certificates.crt', result.stdout)
        self.assertIn('<-t> <localhost/crowsl-access-worker:0.1.0>', result.stdout)
        state_dir = next(line.removeprefix('STATE_DIR=') for line in result.stdout.splitlines()
                         if line.startswith('STATE_DIR='))
        record = Path(state_dir) / 'access-worker-image-id'
        self.assertEqual(record.read_text().strip(), OTHER_ID)
        self.assertEqual(record.stat().st_mode & 0o777, 0o600)
        self.assertIn('Access worker image is ready (' + OTHER_ID + ').', result.stderr)

    def test_unrecorded_existing_tag_is_never_overwritten(self):
        result = self.shell('access_worker_image_setup', exists='yes')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('unrecorded access worker image', result.stderr)
        self.assertNotIn('BUILD', result.stdout)

    def test_runtime_image_id_requires_record_and_matching_tag(self):
        result = self.shell('access_worker_image_id')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('not installed', result.stderr)

        state = tempfile.TemporaryDirectory()
        self.addCleanup(state.cleanup)
        record = Path(state.name) / 'access-worker-image-id'
        record.write_text(IMAGE_ID + '\n')
        record.chmod(0o600)
        script = f'''set -euo pipefail
fail() {{ echo "$*" >&2; return 1; }}
podman() {{ printf '%s\\n' '{IMAGE_ID}'; }}
STATE_DIR={state.name}
KIT_DIR={ROOT}
source "$KIT_DIR/lib/common.sh"
source "$KIT_DIR/lib/access_image.sh"
access_worker_image_id
'''
        result = subprocess.run(['bash', '-c', script], text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), 'sha256:' + IMAGE_ID)

    def test_setup_refuses_tag_replaced_after_provenance_record(self):
        def prepare_and_check():
            state = tempfile.TemporaryDirectory()
            self.addCleanup(state.cleanup)
            record = Path(state.name) / 'access-worker-image-id'
            record.write_text(IMAGE_ID + '\n')
            record.chmod(0o600)
            script = f'''set -euo pipefail
fail() {{ echo "$*" >&2; return 1; }}
notice() {{ :; }}
image_lock() {{ :; }}
podman() {{ case "$1 ${{2-}}" in 'image exists') return 0 ;; 'image inspect') printf '%s\\n' '{OTHER_ID}' ;; build) echo BUILD ;; esac; }}
STATE_DIR={state.name}
KIT_DIR={ROOT}
source "$KIT_DIR/lib/common.sh"
source "$KIT_DIR/lib/access_image.sh"
access_worker_image_setup
'''
            return subprocess.run(['bash', '-c', script], text=True, capture_output=True)

        result = prepare_and_check()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('tag changed outside setup', result.stderr)
        self.assertNotIn('BUILD', result.stdout)

    def test_runtime_rejects_tag_id_mismatch(self):
        state = tempfile.TemporaryDirectory()
        self.addCleanup(state.cleanup)
        record = Path(state.name) / 'access-worker-image-id'
        record.write_text(IMAGE_ID + '\n')
        record.chmod(0o600)
        script = f'''set -euo pipefail
fail() {{ echo "$*" >&2; return 1; }}
podman() {{ printf '%s\\n' '{OTHER_ID}'; }}
STATE_DIR={state.name}
KIT_DIR={ROOT}
source "$KIT_DIR/lib/common.sh"
source "$KIT_DIR/lib/access_image.sh"
access_worker_image_id
'''
        result = subprocess.run(['bash', '-c', script], text=True, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('does not match its setup record', result.stderr)


if __name__ == '__main__':
    unittest.main()
