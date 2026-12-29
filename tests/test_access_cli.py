"""Focused tests for the experimental access configuration CLI."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "network"))
import access_cli


def configured(name="dev"):
    return {
        "version": 2,
        "instance": name,
        "enabled": True,
        "targets": {"origin": "https://github.com/acme/widget.git"},
        "operations": {"git.fetch": ["origin"]},
    }


class AccessCliTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "access"

    def run_cli(self, *args, **env):
        variables = dict(os.environ, **env)
        return subprocess.run([sys.executable, str(ROOT / "network/access_cli.py"),
                               "--root", str(self.root), *args], env=variables,
                              capture_output=True, text=True)

    def test_configure_is_validated_and_does_not_apply(self):
        if access_cli.access_state.fcntl is None:
            self.skipTest("POSIX flock is unavailable")
        source = Path(self.temp.name) / "policy.json"
        source.write_text(json.dumps(configured()))
        result = self.run_cli("configure", "dev", "--file", str(source))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.root / "configured/dev.json").exists())
        self.assertFalse((self.root / "active/dev.json").exists())
        self.assertIn("active policy was not changed", result.stdout)

    def test_apply_requires_trusted_profile_and_records_that_profile(self):
        if access_cli.access_state.fcntl is None:
            self.skipTest("POSIX flock is unavailable")
        state = access_cli.access_state.AccessState(self.root)
        state.configure("dev", configured())
        missing = self.run_cli("apply", "dev")
        self.assertNotEqual(missing.returncode, 0)
        applied = self.run_cli("apply", "dev", CROWSL_TRUSTED_NETWORK_PROFILE="restricted")
        self.assertEqual(applied.returncode, 0, applied.stderr)
        self.assertEqual(state.load_active("dev", trusted_network_profile="restricted")["network"], "restricted")

    def test_show_displays_offline_sentinel_as_inactive_after_profile_change(self):
        state = access_cli.access_state.AccessState(self.root)
        state.configure("dev", configured())
        state.apply_configured("dev", trusted_network_profile="restricted")
        state._write("active", "dev", {
            "version": 2, "instance": "dev", "enabled": False,
            "network": "offline", "targets": {}, "operations": {},
        })
        result = self.run_cli("show", "dev", CROWSL_TRUSTED_NETWORK_PROFILE="restricted")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Saved active policy (not active for current profile restricted)", result.stdout)
        self.assertIn('"network": "offline"', result.stdout)
        self.assertIn('"enabled": false', result.stdout)

    def test_show_rejects_malformed_saved_active_snapshot(self):
        state = access_cli.access_state.AccessState(self.root)
        state._write("active", "dev", {
            "version": 2, "instance": "dev", "enabled": True,
            "network": "offline", "targets": {}, "operations": {},
        })
        result = self.run_cli("show", "dev", CROWSL_TRUSTED_NETWORK_PROFILE="restricted")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Offline instances cannot have an enabled active access policy", result.stderr)

    def test_show_does_not_display_stale_online_snapshot_for_another_profile(self):
        state = access_cli.access_state.AccessState(self.root)
        state.configure("dev", configured())
        state.apply_configured("dev", trusted_network_profile="restricted")
        result = self.run_cli("show", "dev", CROWSL_TRUSTED_NETWORK_PROFILE="another-profile")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Policy network profile does not match trusted instance state", result.stderr)

    def test_grant_adds_operations_and_preserves_existing_grants_without_applying(self):
        if access_cli.access_state.fcntl is None:
            self.skipTest("POSIX flock is unavailable")
        state = access_cli.access_state.AccessState(self.root)
        state.configure("dev", configured())
        result = self.run_cli("grant", "dev", "--target", "origin",
                              "--url", "https://github.com/acme/widget.git",
                              "--fetch", "--push")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("active policy was not changed", result.stdout)
        saved = state.load_configured("dev")
        self.assertEqual(saved["targets"], {"origin": "https://github.com/acme/widget.git"})
        self.assertEqual(saved["operations"]["git.fetch"], ["origin"])
        self.assertEqual(saved["operations"]["git.push"], ["origin"])
        self.assertFalse((self.root / "active/dev.json").exists())

    def test_concurrent_grants_do_not_lose_each_other(self):
        if access_cli.access_state.fcntl is None:
            self.skipTest("POSIX flock is unavailable")
        command = [sys.executable, str(ROOT / "network/access_cli.py"), "--root", str(self.root),
                   "grant", "dev", "--target", "origin",
                   "--url", "https://github.com/acme/widget.git"]
        first = subprocess.Popen(command + ["--fetch"],
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        second = subprocess.Popen(command + ["--push"],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        first_out, first_err = first.communicate(timeout=10)
        second_out, second_err = second.communicate(timeout=10)
        self.assertEqual(first.returncode, 0, first_err or first_out)
        self.assertEqual(second.returncode, 0, second_err or second_out)
        saved = access_cli.access_state.AccessState(self.root).load_configured("dev")
        self.assertEqual(saved["operations"],
                         {"git.fetch": ["origin"], "git.push": ["origin"]})

    def test_grant_rejects_conflicting_exact_target_url_without_mutating_policy(self):
        if access_cli.access_state.fcntl is None:
            self.skipTest("POSIX flock is unavailable")
        state = access_cli.access_state.AccessState(self.root)
        state.configure("dev", configured())
        before = state.load_configured("dev")
        result = self.run_cli("grant", "dev", "--target", "origin",
                              "--url", "https://github.com/acme/other.git",
                              "--fetch")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("already uses a different URL", result.stderr)
        self.assertEqual(state.load_configured("dev"), before)

    def test_rest_grant_accepts_api_base_and_keeps_provider_permissions_authoritative(self):
        if access_cli.access_state.fcntl is None:
            self.skipTest("POSIX flock is unavailable")
        result = self.run_cli("grant", "dev", "--target", "github-api",
                              "--url", "https://api.github.com", "--rest")
        self.assertEqual(result.returncode, 0, result.stderr)
        saved = access_cli.access_state.AccessState(self.root).load_configured("dev")
        self.assertEqual(saved["targets"], {"github-api": "https://api.github.com"})
        self.assertEqual(saved["operations"], {"rest.request": ["github-api"]})
        access_cli._write_credential(self.root, "github-api", "https://api.github.com",
                                     "user", "secret")
        self.assertEqual(access_cli.read_credential(self.root, "github-api",
                                                    "https://api.github.com"),
                         ("user", "secret"))

    def test_credentials_are_private_and_bound_to_url(self):
        access_cli._write_credential(self.root, "origin", "https://github.com/acme/widget.git",
                                     "alice", "secret-token")
        username, token = access_cli.read_credential(self.root, "origin", "https://github.com/acme/widget.git")
        self.assertEqual((username, token), ("alice", "secret-token"))
        with self.assertRaisesRegex(access_cli.CliError, "malformed"):
            access_cli.read_credential(self.root, "origin", "https://evil.example/other/repo.git")
        path = self.root / "credentials/origin.json"
        if os.name != "nt":
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
        result = self.run_cli("credential", "list")
        self.assertEqual(result.stdout.strip(), "origin")
        self.assertNotIn("secret-token", result.stdout)

    def test_removing_missing_credential_reports_error_without_traceback(self):
        access_cli._write_credential(self.root, "other", "https://github.com/acme/widget.git",
                                     "alice", "secret-token")
        result = self.run_cli("credential", "remove", "missing")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("credential is missing", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_credential_symlink_is_rejected(self):
        if os.name == "nt":
            self.skipTest("Windows symlink creation requires elevated privileges")
        directory = self.root / "credentials"
        directory.mkdir(parents=True, mode=0o700)
        target = Path(self.temp.name) / "outside.json"
        target.write_text(json.dumps({"username": "alice", "token": "secret",
                                      "url": "https://github.com/acme/widget.git"}))
        (directory / "origin.json").symlink_to(target)
        with self.assertRaisesRegex(access_cli.CliError, "symlink"):
            access_cli.read_credential(self.root, "origin", "https://github.com/acme/widget.git")

    def test_crowsl_configure_replacement_requires_explicit_confirmation(self):
        if os.name == "nt":
            self.skipTest("the Windows checkout is not mounted into this WSL environment")
        access_cli.access_state.AccessState(self.root).configure("demo", configured("demo"))
        script = f'''set -Eeuo pipefail
KIT_DIR={str(ROOT)!r}
STATE_DIR={str(self.root.parent)!r}
source "$KIT_DIR/lib/common.sh"
source "$KIT_DIR/lib/access_service.sh"
source "$KIT_DIR/lib/access_cli.sh"
load_instance() {{ INSTANCE_NETWORK=restricted; }}
NON_INTERACTIVE=yes
access_command configure demo --target origin --url https://github.com/acme/widget.git --fetch
'''
        result = subprocess.run(["bash", "-c", script], capture_output=True, text=True,
                                env=dict(os.environ, HOME=str(self.root.parent)))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Supply --yes to confirm', result.stderr)
        self.assertEqual(access_cli.access_state.AccessState(self.root).load_configured("demo"),
                         configured("demo"))

        result = subprocess.run(["bash", "-c", script.replace("NON_INTERACTIVE=yes", "ASSUME_YES=yes\nNON_INTERACTIVE=yes")],
                                capture_output=True, text=True,
                                env=dict(os.environ, HOME=str(self.root.parent)))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("active policy was not changed", result.stdout)
        self.assertIn("crowsl access apply demo", result.stdout)
        state = access_cli.access_state.AccessState(self.root)
        saved = state.load_configured("demo")
        self.assertEqual(saved["targets"], {"origin": "https://github.com/acme/widget.git"})
        self.assertEqual(saved["operations"], {"git.fetch": ["origin"]})
        self.assertNotIn("network", saved)
        self.assertFalse((self.root / "active/demo.json").exists())
        self.assertFalse(list(self.root.parent.glob(".access-policy.*")))

    def test_crowsl_refuses_offline_configuration(self):
        if os.name == "nt":
            self.skipTest("the Windows checkout is not mounted into this WSL environment")
        script = f'''set -Eeuo pipefail
KIT_DIR={str(ROOT)!r}
STATE_DIR={str(self.root.parent)!r}
source "$KIT_DIR/lib/common.sh"
source "$KIT_DIR/lib/access_service.sh"
source "$KIT_DIR/lib/access_cli.sh"
load_instance() {{ INSTANCE_NETWORK=offline; }}
NON_INTERACTIVE=yes
access_command configure demo --target origin --url https://github.com/acme/widget.git --fetch
'''
        result = subprocess.run(["bash", "-c", script], capture_output=True, text=True,
                                env=dict(os.environ, HOME=str(self.root.parent)))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("online restricted network profile", result.stderr)
        self.assertFalse(self.root.exists())

    def test_crowsl_grant_is_additive_and_keeps_apply_explicit(self):
        if os.name == "nt":
            self.skipTest("the Windows checkout is not mounted into this WSL environment")
        state = access_cli.access_state.AccessState(self.root)
        state.configure("demo", configured("demo"))
        script = f'''set -Eeuo pipefail
KIT_DIR={str(ROOT)!r}
STATE_DIR={str(self.root.parent)!r}
source "$KIT_DIR/lib/common.sh"
source "$KIT_DIR/lib/access_service.sh"
source "$KIT_DIR/lib/access_cli.sh"
load_instance() {{ INSTANCE_NETWORK=restricted; }}
NON_INTERACTIVE=yes
access_command grant demo --target origin --url https://github.com/acme/widget.git --push
'''
        result = subprocess.run(["bash", "-c", script], capture_output=True, text=True,
                                env=dict(os.environ, HOME=str(self.root.parent)))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("active policy was not changed", result.stdout)
        self.assertIn("crowsl access apply demo", result.stdout)
        saved = state.load_configured("demo")
        self.assertEqual(saved["operations"]["git.fetch"], ["origin"])
        self.assertEqual(saved["operations"]["git.push"], ["origin"])
        self.assertFalse((self.root / "active/demo.json").exists())

    def test_crowsl_can_configure_a_rest_target_without_git_branch_flags(self):
        if os.name == "nt":
            self.skipTest("the Windows checkout is not mounted into this WSL environment")
        script = f'''set -Eeuo pipefail
KIT_DIR={str(ROOT)!r}
STATE_DIR={str(self.root.parent)!r}
source "$KIT_DIR/lib/common.sh"
source "$KIT_DIR/lib/access_service.sh"
source "$KIT_DIR/lib/access_cli.sh"
load_instance() {{ INSTANCE_NETWORK=restricted; }}
NON_INTERACTIVE=yes
access_command grant demo --tool rest --target github-api --url https://api.github.com
'''
        result = subprocess.run(["bash", "-c", script], capture_output=True, text=True,
                                env=dict(os.environ, HOME=str(self.root.parent)))
        self.assertEqual(result.returncode, 0, result.stderr)
        saved = access_cli.access_state.AccessState(self.root).load_configured("demo")
        self.assertEqual(saved["targets"], {"github-api": "https://api.github.com"})
        self.assertEqual(saved["operations"], {"rest.request": ["github-api"]})

    def test_crowsl_disable_revokes_active_grants_without_restart_or_credential_removal(self):
        if os.name == "nt":
            self.skipTest("the Windows checkout is not mounted into this WSL environment")
        state = access_cli.access_state.AccessState(self.root)
        state.configure("demo", configured("demo"))
        state.apply_configured("demo", trusted_network_profile="restricted")
        access_cli._write_credential(self.root, "origin", "https://github.com/acme/widget.git",
                                     "alice", "secret-token")
        script = f'''set -Eeuo pipefail
KIT_DIR={str(ROOT)!r}
STATE_DIR={str(self.root.parent)!r}
source "$KIT_DIR/lib/common.sh"
source "$KIT_DIR/lib/access_service.sh"
source "$KIT_DIR/lib/access_cli.sh"
load_instance() {{ INSTANCE_NETWORK=restricted; }}
service_action() {{ printf called > {str(self.root.parent / "service-action-called")!r}; }}
systemctl() {{ printf called > {str(self.root.parent / "systemctl-called")!r}; }}
access_command disable demo
'''
        result = subprocess.run(["bash", "-c", script], capture_output=True, text=True,
                                env=dict(os.environ, HOME=str(self.root.parent)))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("disabled and applied", result.stdout)
        self.assertIn("existing access endpoint are denied immediately", result.stdout)
        self.assertIn("If the instance is running, restart it to remove the endpoint mount", result.stdout)
        self.assertNotIn("service_action-called", result.stdout)
        self.assertFalse((self.root.parent / "service-action-called").exists())
        self.assertFalse((self.root.parent / "systemctl-called").exists())
        configured_policy = state.load_configured("demo")
        active_policy = state.load_active("demo", trusted_network_profile="restricted")
        disabled = {"version": 2, "instance": "demo", "enabled": False,
                    "targets": {}, "operations": {}}
        self.assertEqual(configured_policy, disabled)
        self.assertFalse(active_policy["enabled"])
        self.assertEqual(active_policy["operations"], {})
        self.assertEqual(access_cli.read_credential(
            self.root, "origin", "https://github.com/acme/widget.git"), ("alice", "secret-token"))

    def test_noninteractive_apply_reports_restart_after_applying_without_confirmation_error(self):
        if os.name == "nt":
            self.skipTest("the Windows checkout is not mounted into this WSL environment")
        state = access_cli.access_state.AccessState(self.root)
        state.configure("demo", configured("demo"))
        script = f'''set -Eeuo pipefail
KIT_DIR={str(ROOT)!r}
STATE_DIR={str(self.root.parent)!r}
source "$KIT_DIR/lib/common.sh"
source "$KIT_DIR/lib/access_service.sh"
source "$KIT_DIR/lib/access_cli.sh"
load_instance() {{ INSTANCE_NETWORK=restricted; }}
service_name() {{ printf 'crowsl-%s.service\\n' "$1"; }}
systemctl() {{ return 0; }}
service_action() {{ printf called > {str(self.root.parent / 'service-action-called')!r}; }}
NON_INTERACTIVE=yes
access_command apply demo
'''
        result = subprocess.run(["bash", "-c", script], capture_output=True, text=True,
                                env=dict(os.environ, HOME=str(self.root.parent)))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Access grants are applied. Restart instance demo", result.stdout)
        self.assertIn("crowsl restart demo", result.stdout)
        self.assertFalse((self.root.parent / "service-action-called").exists())
        self.assertTrue(state.load_active("demo", trusted_network_profile="restricted")["enabled"])

    def test_pi_image_installs_client_command(self):
        recipe = (ROOT / "images/pi/Containerfile").read_text(encoding="utf-8")
        self.assertIn("COPY pi/crowsl-access-client.py /usr/local/bin/crowsl-access", recipe)
        self.assertIn("/usr/local/bin/crowsl-access", recipe)


if __name__ == "__main__":
    unittest.main()
