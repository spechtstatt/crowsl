import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "network"))
import access_git


class AccessGitValidationTests(unittest.TestCase):
    def test_ref_and_oid_validation(self):
        self.assertEqual(access_git._validate_ref("refs/heads/topic-1"), "refs/heads/topic-1")
        for ref in ("main", "refs/tags/x", "refs/heads/a..b", "refs/heads/a//b",
                    "refs/heads/.hidden", "refs/heads/x.lock", "refs/heads/a^b"):
            with self.subTest(ref=ref), self.assertRaises(access_git.BundleImportError):
                access_git._validate_ref(ref)
        for oid in ("a" * 39, "A" * 40, "g" * 40, "a" * 65, None):
            with self.subTest(oid=oid), self.assertRaises(access_git.BundleImportError):
                access_git._validate_oid(oid)

    def test_snapshot_rejects_symlink_and_oversize_and_copies_regular_input(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            incoming = root / "incoming"
            incoming.mkdir()
            source = root / "input.bundle"
            source.write_bytes(b"fixture")
            target = access_git._snapshot(source, incoming, 7)
            self.assertEqual(target.read_bytes(), b"fixture")
            if os.name == "posix":
                self.assertEqual(target.stat().st_mode & 0o777, 0o400)

            oversized = root / "large.bundle"
            oversized.write_bytes(b"12345678")
            with self.assertRaises(access_git.BundleImportError):
                access_git._snapshot(oversized, incoming, 7)
            link = root / "link.bundle"
            try:
                link.symlink_to(source)
            except (OSError, NotImplementedError):
                self.skipTest("symlink creation unavailable")
            with self.assertRaises(access_git.BundleImportError):
                access_git._snapshot(link, incoming, 7)

    def test_snapshot_rejects_growth_after_initial_stat(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "input.bundle"
            source.write_bytes(b"1234567")
            incoming = root / "incoming"
            incoming.mkdir()
            original_fstat = access_git.os.fstat

            def grow_after_stat(fd):
                info = original_fstat(fd)
                with source.open("ab") as stream:
                    stream.write(b"8")
                return info

            with patch.object(access_git.os, "fstat", side_effect=grow_after_stat):
                with self.assertRaisesRegex(access_git.BundleImportError, "exceeds the size limit"):
                    access_git._snapshot(source, incoming, 7)

    def test_worker_command_is_fixed_and_clears_environment(self):
        command = access_git._worker_command(Path("/srv/repo.git"), Path("/tmp/input"),
                                             "/opt/bwrap", "/opt/git", ["bundle", "verify", "/incoming/input.bundle"])
        self.assertEqual(command[0], "/usr/bin/prlimit")
        self.assertIn(f"--cpu={access_git.WORKER_CPU_SECONDS}", command)
        self.assertIn(f"--as={access_git.WORKER_ADDRESS_SPACE_BYTES}", command)
        self.assertIn(f"--fsize={access_git.WORKER_FILE_SIZE_BYTES}", command)
        self.assertEqual(command[command.index("--") + 1], "/opt/bwrap")
        self.assertIn("--unshare-all", command)
        self.assertIn("--clearenv", command)
        self.assertIn("--ro-bind", command)
        self.assertIn("--bind", command)
        self.assertEqual(command[-5:], ["-c", "protocol.file.allow=always", "bundle", "verify", "/incoming/input.bundle"])
        self.assertFalse(any("credential" in item.lower() and "=" not in item for item in command))

    def test_worker_output_is_bounded_and_excess_terminates_process(self):
        child = [sys.executable, "-c", "import sys; sys.stdout.write('x' * 100000); sys.stderr.write('y' * 100000)"]
        with patch.object(access_git, "_worker_command", return_value=child):
            with self.assertRaisesRegex(access_git.BundleImportError, "output exceeded"):
                access_git._run(Path("."), None, "/unused/bwrap", "/unused/git", [],
                                timeout=5, max_output_bytes=1024)

    def test_missing_resource_limiter_fails_closed(self):
        with tempfile.TemporaryDirectory() as temp:
            repo = Path(temp)
            with self.assertRaisesRegex(access_git.BundleImportError, "unavailable"):
                access_git.import_bundle("unused", repo, "refs/heads/a", "a" * 40,
                                         prlimit=str(repo / "missing-prlimit"))

    def test_rejects_non_absolute_worker_path_and_old_oid_format_mismatch(self):
        with tempfile.TemporaryDirectory() as temp:
            repo = Path(temp)
            with self.assertRaises(access_git.BundleImportError):
                access_git.import_bundle("unused", repo, "refs/heads/a", "a" * 40, bwrap="bwrap")
            with self.assertRaises(access_git.BundleImportError):
                access_git.import_bundle("unused", repo, "refs/heads/a", "a" * 40,
                                         expected_old_oid="b" * 64)


@unittest.skipUnless(os.name == "posix" and sys.platform.startswith("linux")
                     and Path("/usr/bin/git").is_file() and Path("/usr/bin/bwrap").is_file(),
                     "requires Linux, /usr/bin/git and bubblewrap")
class AccessGitBundleRoundtripTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "source"
        self.repo = self.root / "broker.git"
        self.bundle = self.root / "bundle"
        self.ref = "refs/heads/approved"
        self._git("init", "-q", "--initial-branch=approved", str(self.source))
        self._git("config", "user.name", "Fixture", cwd=self.source)
        self._git("config", "user.email", "fixture@example.invalid", cwd=self.source)
        (self.source / "file.txt").write_text("approved commit\n")
        self._git("add", "file.txt", cwd=self.source)
        self._git("commit", "-qm", "fixture", cwd=self.source)
        self.oid = self._git("rev-parse", "HEAD", cwd=self.source)
        self._git("bundle", "create", str(self.bundle), self.ref, cwd=self.source)
        self._git("init", "--bare", "-q", str(self.repo))

    def _git(self, *args, cwd=None):
        result = subprocess.run(["/usr/bin/git", *args], cwd=cwd, text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20)
        if result.returncode:
            self.fail(f"Git fixture setup failed ({result.returncode})")
        return result.stdout.strip()

    def _ref(self):
        return self._git("--git-dir", str(self.repo), "show-ref", "--verify", "--hash", self.ref)

    def test_imports_only_exact_approved_head_and_rejects_unexpected_heads(self):
        self.assertEqual(access_git.import_bundle(self.bundle, self.repo, self.ref, self.oid), self.oid)
        self.assertEqual(self._ref(), self.oid)
        # Exact reruns are idempotent.
        self.assertEqual(access_git.import_bundle(self.bundle, self.repo, self.ref, self.oid), self.oid)

        # Export includes only the explicitly selected ref, even when another ref exists.
        self._git("--git-dir", str(self.repo), "update-ref", "refs/heads/other", self.oid)
        returned = self.root / "returned.bundle"
        self.assertEqual(access_git.export_bundle(self.repo, returned, self.ref, self.oid), returned)
        self.assertEqual(self._git("bundle", "list-heads", str(returned)), f"{self.oid} {self.ref}")
        with self.assertRaises(access_git.BundleImportError):
            access_git.export_bundle(self.repo, self.root / "stale.bundle", self.ref, "f" * len(self.oid))
        self.assertFalse((self.root / "stale.bundle").exists())

        # A matching prefix is not an exact branch ref.
        self._git("--git-dir", str(self.repo), "update-ref", "-d", self.ref)
        self._git("--git-dir", str(self.repo), "update-ref", "refs/heads/approved/child", self.oid)
        with self.assertRaisesRegex(access_git.BundleImportError, "namespace is already occupied"):
            access_git.import_bundle(self.bundle, self.repo, self.ref, self.oid)
        with self.assertRaisesRegex(access_git.BundleImportError, "does not match"):
            access_git.export_bundle(self.repo, self.root / "prefix.bundle", "refs/heads/approved", self.oid)
        self.assertFalse((self.root / "prefix.bundle").exists())
        self._git("--git-dir", str(self.repo), "update-ref", "-d", "refs/heads/approved/child")
        self._git("--git-dir", str(self.repo), "update-ref", self.ref, self.oid)

        extra_ref = "refs/heads/extra"
        self._git("branch", "extra", cwd=self.source)
        extra_bundle = self.root / "extra.bundle"
        self._git("bundle", "create", str(extra_bundle), self.ref, extra_ref, cwd=self.source)
        with self.assertRaises(access_git.BundleImportError):
            access_git.import_bundle(extra_bundle, self.repo, self.ref, self.oid)
        self.assertEqual(self._ref(), self.oid)

    def test_compare_and_swap_rejects_existing_or_changed_ref(self):
        (self.source / "file.txt").write_text("different descendant\n")
        self._git("commit", "-qam", "descendant", cwd=self.source)
        descendant = self._git("rev-parse", "HEAD", cwd=self.source)
        descendant_bundle = self.root / "descendant.bundle"
        self._git("bundle", "create", str(descendant_bundle), self.ref, cwd=self.source)
        self._git("--git-dir", str(self.repo), "fetch", "--no-tags", str(descendant_bundle),
                  f"+{self.ref}:refs/crowsl/test")
        self._git("--git-dir", str(self.repo), "update-ref", self.ref, descendant)
        with self.assertRaisesRegex(access_git.BundleImportError, "already exists"):
            access_git.import_bundle(self.bundle, self.repo, self.ref, self.oid)
        with self.assertRaisesRegex(access_git.BundleImportError, "changed since authorization"):
            access_git.import_bundle(self.bundle, self.repo, self.ref, self.oid,
                                     expected_old_oid=self.oid)
        with self.assertRaisesRegex(access_git.BundleImportError, "Non-fast-forward"):
            access_git.import_bundle(self.bundle, self.repo, self.ref, self.oid,
                                     expected_old_oid=descendant)
        self.assertEqual(self._ref(), descendant)

    def test_snapshot_failure_does_not_change_repo(self):
        symlink = self.root / "link.bundle"
        symlink.symlink_to(self.bundle)
        with self.assertRaises(access_git.BundleImportError):
            access_git.import_bundle(symlink, self.repo, self.ref, self.oid)
        with self.assertRaises(subprocess.CalledProcessError):
            subprocess.run(["/usr/bin/git", "--git-dir", str(self.repo), "show-ref", "--verify", self.ref],
                           check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def test_export_rejects_existing_output(self):
        access_git.import_bundle(self.bundle, self.repo, self.ref, self.oid)
        target = self.root / "occupied.bundle"
        target.write_bytes(b"preserve")
        with self.assertRaisesRegex(access_git.BundleImportError, "already exists"):
            access_git.export_bundle(self.repo, target, self.ref, self.oid)
        self.assertEqual(target.read_bytes(), b"preserve")


if __name__ == "__main__":
    unittest.main()
