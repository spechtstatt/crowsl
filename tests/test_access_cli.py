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
        "version": 1,
        "instance": name,
        "enabled": True,
        "targets": {"origin": "https://github.com/acme/widget.git"},
        "operations": {"git.fetch": {"origin": ["refs/heads/main"]}},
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


if __name__ == "__main__":
    unittest.main()
