"""Upgrade mechanics from the current baseline to a synthetic next-patch candidate."""
from pathlib import Path
import hashlib
import os
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


def snapshot(root):
    result = {}
    for path in sorted(root.rglob("*")):
        relative = str(path.relative_to(root))
        stat = path.lstat()
        result[relative] = (
            "link", os.readlink(path), stat.st_mtime_ns
        ) if path.is_symlink() else (
            "file", hashlib.sha256(path.read_bytes()).hexdigest(), stat.st_mode & 0o777,
            stat.st_mtime_ns
        ) if path.is_file() else ("dir", stat.st_mtime_ns)
    return result


class FileUpgradeTests(unittest.TestCase):
    def test_current_baseline_upgrade_preserves_user_state_and_is_repeatable(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            prefix = root / "opt/crowsl"
            bindir = root / "usr/local/bin"
            home = root / "home/user"
            config = home / ".config/crowsl"
            state = root / "fake-runtime-state"
            prefix.mkdir(parents=True)
            home.mkdir(parents=True)

            env = dict(os.environ, HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"),
                       XDG_RUNTIME_DIR=str(root / "runtime"))
            env.pop("CROWSL_DIR", None)

            def install(source):
                return subprocess.run(["bash", str(source / "crowsl"), "install", "--source", str(source),
                                       "--prefix", str(prefix), "--bin-dir", str(bindir),
                                       "--profile-dir", str(root / "etc/profile.d")],
                                      env=env, text=True, capture_output=True)

            baseline = install(ROOT)
            self.assertEqual(baseline.returncode, 0, baseline.stderr)
            current = tuple(map(int, (ROOT / "VERSION").read_text().strip().split('.')))
            future = f"{current[0]}.{current[1]}.{current[2] + 1}"
            candidate = root / "candidate"
            candidate.mkdir()
            for line in (ROOT / "install-manifest.txt").read_text().splitlines():
                if not line.strip() or line.lstrip().startswith('#'):
                    continue
                target = candidate / line
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(ROOT / line, target)
            (candidate / "VERSION").write_text(future + "\n")
            with (candidate / "crowsl").open('a') as stream:
                stream.write("\n# Synthetic next-patch candidate for upgrade mechanics only.\n")

            # Keep a local rule addition in the old installed configuration.
            rules = prefix / "config/network/presets/github-copilot.domains"
            custom_rule = "local.corp.example\n"
            rules.write_text(rules.read_text() + custom_rule)
            instance = config / "containers/dev.conf"
            instance.parent.mkdir(parents=True)
            instance.write_text("INSTANCE_IMAGE=sha256:" + "a" * 64 + "\n"
                                "INSTANCE_WORKSPACE=/mnt/agent-workspace/work\n"
                                "INSTANCE_NETWORK=github-copilot\nINSTANCE_POLICY_VERSION=2\nINSTANCE_VARIANT=pi\n")
            auth = config / "providers/auth.json"
            auth.parent.mkdir(parents=True)
            auth.write_text('{"provider":"sentinel-secret"}\n')
            fake_state = state / "volumes/crowsl-dev-pi/data"
            fake_state.parent.mkdir(parents=True)
            fake_state.write_text("persistent-agent-state\n")
            fake_workspace = root / "mnt/agent-workspace/work/project.txt"
            fake_workspace.parent.mkdir(parents=True)
            fake_workspace.write_text("workspace sentinel\n")

            sentinel = root / "config-was-sourced"
            malicious = config / "crowsl.conf"
            malicious.write_text(f'WINDOWS_WORKSPACE="$(touch {sentinel})"\n')
            domains = config / "network/instances/dev.domains"
            domains.parent.mkdir(parents=True)
            domains.write_text(custom_rule)
            first = install(candidate)
            self.assertEqual(first.returncode, 0, first.stderr + first.stdout)
            self.assertFalse(sentinel.exists(), "install must not source user config")

            installed = bindir / "crowsl"
            self.assertTrue(installed.is_symlink())
            self.assertEqual(os.readlink(installed), str(prefix / "crowsl"))
            for relative in ("lib/crow.sh", "lib/certificates.sh", "lib/templates.sh",
                             "network/policy.py", "network/proxy.py"):
                self.assertTrue((prefix / relative).is_file(), relative)
            clean_env = env.copy()
            clean_env["XDG_CONFIG_HOME"] = str(root / "clean-config")
            for command_args, expected in ((["version"], future), (["help"], "Usage: crowsl")):
                result = subprocess.run([str(installed), *command_args], env=clean_env,
                                        text=True, capture_output=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(expected, result.stdout)

            self.assertIn(custom_rule, rules.read_text())
            self.assertIn("INSTANCE_NETWORK=github-copilot", instance.read_text())
            self.assertEqual(domains.read_text(), custom_rule)
            self.assertEqual((prefix / "VERSION").read_text().strip(), future)
            self.assertIn("Synthetic next-patch", (prefix / "crowsl").read_text())
            self.assertEqual(auth.read_text(), '{"provider":"sentinel-secret"}\n')
            self.assertEqual(fake_state.read_text(), "persistent-agent-state\n")
            self.assertEqual(fake_workspace.read_text(), "workspace sentinel\n")
            self.assertFalse(sentinel.exists())

            before = snapshot(root)
            second_command = [str(installed), "install", "--source", str(candidate),
                             "--prefix", str(prefix), "--bin-dir", str(bindir),
                             "--profile-dir", str(root / "etc/profile.d")]
            second = subprocess.run(second_command, env=env, text=True, capture_output=True)
            self.assertEqual(second.returncode, 0, second.stderr + second.stdout)
            self.assertEqual(snapshot(root), before, "repeat install unexpectedly changed files or mtimes")
            self.assertFalse(sentinel.exists())


if __name__ == "__main__":
    unittest.main()
