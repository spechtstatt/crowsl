"""Safe tests for package/certificate setup helpers; no host state is changed."""
from pathlib import Path
import os
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class RuntimeSetupTests(unittest.TestCase):
    def run_bash(self, script, env):
        return subprocess.run(["bash", "-c", script], cwd=ROOT, env=env,
                              text=True, capture_output=True, check=True)

    def test_sourcing_modules_has_no_side_effects(self):
        with tempfile.TemporaryDirectory() as td:
            env = os.environ.copy()
            env["CALLS"] = str(Path(td) / "calls")
            script = '''
source lib/common.sh
source lib/crow.sh
source lib/onboarding.sh
source lib/certificates.sh
[[ ! -e "$CALLS" ]]
'''
            self.run_bash(script, env)

    def test_installed_packages_are_idempotent(self):
        with tempfile.TemporaryDirectory() as td:
            env = os.environ.copy()
            env["CALLS"] = str(Path(td) / "calls")
            script = '''
source lib/common.sh; source lib/crow.sh
function dpkg-query { printf 'dpkg:%s\\n' "$2" >> "$CALLS"; printf 'install ok installed'; }
function sudo { printf 'sudo:%s\\n' "$*" >> "$CALLS"; }
ASSUME_YES=yes init_packages
ASSUME_YES=yes init_packages
! grep -q '^sudo:' "$CALLS"
[[ $(grep -c '^dpkg:' "$CALLS") -eq 22 ]]
'''
            self.run_bash(script, env)

    def test_only_missing_packages_are_installed_after_yes(self):
        with tempfile.TemporaryDirectory() as td:
            env = os.environ.copy()
            env["CALLS"] = str(Path(td) / "calls")
            script = '''
source lib/common.sh; source lib/crow.sh
function dpkg-query {
  printf 'dpkg:%s\\n' "$2" >> "$CALLS"
  if [[ "$3" == podman ]]; then printf 'missing'; else printf 'install ok installed'; fi
}
function sudo { printf 'sudo:%s\\n' "$*" >> "$CALLS"; }
ASSUME_YES=yes init_packages
[[ $(grep -c '^sudo:' "$CALLS") -eq 2 ]]
grep -Fx 'sudo:apt-get update' "$CALLS"
grep -Fx 'sudo:env DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends podman' "$CALLS"
'''
            result = self.run_bash(script, env)
            self.assertIn("podman", result.stdout)

    def test_generated_write_failure_is_not_mistaken_for_unchanged(self):
        for failing in ('chmod', 'mv'):
            with self.subTest(failing=failing), tempfile.TemporaryDirectory() as directory:
                env = dict(os.environ, HOME=directory, FAILING=failing)
                self.run_bash('''
source lib/common.sh
printf 'VALUE=new\n' > "$HOME/input"
printf 'VALUE=old\n' > "$HOME/target"
if [[ "$FAILING" == chmod ]]; then chmod() { return 7; }; else mv() { return 7; }; fi
if merge_settings "$HOME/input" "$HOME/target"; then exit 99; else status=$?; fi
[[ "$status" == 2 ]]
grep -Fx 'VALUE=old' "$HOME/target"
''', env)

    def test_unchanged_ca_bundle_does_not_call_sudo(self):
        with tempfile.TemporaryDirectory() as td:
            source = Path("/etc/ssl/certs/ca-certificates.crt")
            if not source.is_file():
                self.skipTest("system CA bundle unavailable")
            destination = Path(td) / "managed"
            destination.mkdir()
            (destination / "ca-certificates.crt").write_bytes(source.read_bytes())
            env = os.environ.copy()
            env["CALLS"] = str(Path(td) / "calls")
            env["CA_DEST"] = str(destination)
            script = '''
source lib/common.sh; source lib/certificates.sh
ca_directory() { printf '%s\\n' "$CA_DEST"; }
function sudo { printf 'sudo:%s\\n' "$*" >> "$CALLS"; }
ca_refresh
[[ ! -e "$CALLS" ]]
'''
            self.run_bash(script, env)


if __name__ == "__main__":
    unittest.main()
