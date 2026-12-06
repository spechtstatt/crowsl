from pathlib import Path
import os
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class TemplateCleanTests(unittest.TestCase):
    def setup_env(self, directory):
        (directory / "state" / "containers").mkdir(parents=True, exist_ok=True)
        (directory / "state" / "tmp").mkdir(parents=True, exist_ok=True)
        (directory / "crowsl-ca").mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        env.update({
            "TEST_ROOT": str(directory),
            "CALLS": str(directory / "calls"),
            "STATE_DIR": str(directory / "state"),
            "INSTANCE_DIR": str(directory / "state" / "containers"),
        })
        return env

    def bash(self, env, command, success=True):
        script = f'''
source lib/common.sh
source lib/templates.sh
function podman {{
  printf 'podman:%s\\n' "$*" >> "$CALLS"
  case "$1 $2" in
    'ps --format') printf '%s' "${{ACTIVE_CONTAINERS:-}}" ;;
    'volume ls') printf '%s' "${{VOLUMES:-}}" ;;
    *) return 1 ;;
  esac
}}
function sudo {{ printf 'sudo:%s\\n' "$*" >> "$CALLS"; if [[ "$1" == update-ca-certificates && "${{FAIL_UPDATE:-}}" == yes ]]; then return 1; fi; if [[ "$1" == rm ]]; then shift; /bin/rm "$@"; fi; }}
function ca_refresh {{ printf 'ca_refresh\\n' >> "$CALLS"; }}
template_ca_directory() {{ printf '%s\\n' "$TEST_ROOT/crowsl-ca"; }}
mkdir -p "$INSTANCE_DIR" "$STATE_DIR/tmp" "$TEST_ROOT/crowsl-ca"
{command}
'''
        result = subprocess.run(["bash", "-c", script], cwd=ROOT, env=env,
                                text=True, capture_output=True)
        if success:
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        else:
            self.assertNotEqual(result.returncode, 0, result.stderr + result.stdout)
        return result

    def test_default_is_non_destructive_and_repeatable(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            artifact = root / "state/tmp/left-alone.txt"
            env = self.setup_env(root)
            Path(env["INSTANCE_DIR"], "agent.conf").write_text("credentials=true")
            cmd = 'printf keep > "$STATE_DIR/tmp/left-alone.txt"\ncrowsl_template_clean\ncrowsl_template_clean'
            result = self.bash(env, cmd)
            self.assertIn("No CroWSL-owned temporary template artifacts", result.stdout)
            self.assertIn("Warning: The template contains CroWSL instance settings or persistent volumes.", result.stderr)
            self.assertEqual(artifact.read_text(), "keep")
            calls = Path(env["CALLS"]).read_text()
            self.assertEqual(calls.count("podman:ps --format"), 2)
            self.assertNotIn("sudo:", calls)

    def test_dry_run_lists_only_owned_fingerprint_certificates(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            env = self.setup_env(root)
            cert = root / "crowsl-ca" / ("a" * 64 + ".crt")
            other = root / "crowsl-ca" / "host-ca.crt"
            cert.write_text("dummy")
            other.write_text("leave")
            result = self.bash(env, "crowsl_template_clean --dry-run --remove-corporate-trust")
            self.assertIn(str(cert), result.stdout)
            self.assertNotIn(str(other), result.stdout)
            self.assertTrue(cert.exists())
            self.assertTrue(other.exists())
            self.assertNotIn("sudo:", Path(env["CALLS"]).read_text())

    def test_yes_removes_only_owned_certs_and_refreshes(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            env = self.setup_env(root)
            cert = root / "crowsl-ca" / ("b" * 64 + ".crt")
            other = root / "crowsl-ca" / "host-ca.crt"
            cert.touch()
            other.touch()
            self.bash(env, "ASSUME_YES=yes crowsl_template_clean --remove-corporate-trust")
            self.assertFalse(cert.exists())
            self.assertTrue(other.exists())
            calls = Path(env["CALLS"]).read_text()
            self.assertIn("sudo:rm -- " + str(cert), calls)
            self.assertIn("sudo:update-ca-certificates", calls)
            self.assertIn("ca_refresh", calls)

    def test_failed_activation_can_retry_after_certificate_source_was_removed(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            env = self.setup_env(root)
            cert = root / "crowsl-ca" / ("e" * 64 + ".crt")
            cert.touch()
            env['FAIL_UPDATE'] = 'yes'
            self.bash(env, "ASSUME_YES=yes crowsl_template_clean --remove-corporate-trust", success=False)
            self.assertFalse(cert.exists())
            env.pop('FAIL_UPDATE')
            self.bash(env, "ASSUME_YES=yes crowsl_template_clean --remove-corporate-trust")
            calls = Path(env['CALLS']).read_text()
            self.assertEqual(calls.count('sudo:update-ca-certificates'), 2)
            self.assertEqual(calls.count('ca_refresh'), 1)

    def test_active_containers_refuse_mutation(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            env = self.setup_env(root)
            env["ACTIVE_CONTAINERS"] = "crowsl-pi"
            cert = root / "crowsl-ca" / ("c" * 64 + ".crt")
            cert.touch()
            self.bash(env, "ASSUME_YES=yes crowsl_template_clean --remove-corporate-trust", success=False)
            self.assertTrue(cert.exists())
            self.assertNotIn("sudo:", Path(env["CALLS"]).read_text())

    def test_symlink_certificate_is_not_followed_or_removed(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            env = self.setup_env(root)
            target = root / "valuable.crt"
            target.write_text("keep")
            link = root / "crowsl-ca" / ("d" * 64 + ".crt")
            link.symlink_to(target)
            self.bash(env, "ASSUME_YES=yes crowsl_template_clean --remove-corporate-trust")
            self.assertTrue(link.is_symlink())
            self.assertEqual(target.read_text(), "keep")

    def test_unknown_flags_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            self.bash(self.setup_env(Path(td)), "crowsl_template_clean --force", success=False)


if __name__ == "__main__":
    unittest.main()
