import io
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "network"))
import access_handler


class AccessHandlerTests(unittest.TestCase):
    url = "https://github.com/acme/widget.git"
    ref = "refs/heads/topic"
    oid = "a" * 40

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.gitdir = self.workspace / ".git"
        (self.gitdir / "objects" / "info").mkdir(parents=True)
        self.handler = access_handler.GitOperationHandler(
            lambda _root, _target, _url: ("fixture-user", "fixture-token"),
            credential_root=self.root / "credentials",
            workspace_for_instance=lambda name: self.workspace if name == "alpha" else self.root,
            workspace_root=self.root,
        )

    def request(self, operation="git.fetch", **extra):
        value = {"instance": "alpha", "operation": operation,
                 "target": "origin", "ref": self.ref, "payload_bytes": 0}
        if operation == "git.push":
            value["oid"] = self.oid
        value.update(extra)
        return value

    @staticmethod
    def fake_init(command, **_kwargs):
        repo = Path(command[-1])
        (repo / "objects" / "info").mkdir(parents=True)
        return subprocess.CompletedProcess(command, 0, b"", b"")

    def test_fetch_uses_clean_gitdir_and_promotes_only_selected_incoming_ref(self):
        events = []

        def run(_repo, args, _helper):
            events.append(list(args))
            if args[0] == "rev-parse":
                return self.oid
            return ""

        with patch.object(self.handler, "_run", side_effect=run), \
                patch.object(self.handler, "_promote_packs") as promote, \
                patch.object(access_handler.subprocess, "run", side_effect=self.fake_init):
            result, body = self.handler(self.request(), self.url, io.BytesIO())
        incoming = "refs/crowsl/incoming/origin/topic"
        self.assertEqual(result, {"ref": self.ref, "oid": self.oid})
        self.assertEqual(body, b"")
        self.assertEqual(events[0][0], "fetch")
        self.assertEqual(events[0][-2:], [self.url, f"+{self.ref}:{incoming}"])
        self.assertEqual(events[1], ["rev-parse", "--verify", f"{incoming}^{{commit}}"])
        self.assertEqual(events[2], ["repack", "-a", "-d"])
        promote.assert_called_once()
        self.assertEqual(access_handler._read_ref(self.gitdir, incoming), self.oid)

    def test_push_uses_workspace_ref_and_compare_and_swap_lease(self):
        (self.gitdir / "refs" / "heads").mkdir(parents=True)
        (self.gitdir / "refs" / "heads" / "topic").write_text(self.oid + "\n")
        events = []

        def run(_repo, args, _helper):
            events.append(list(args))
            return ""

        with patch.object(self.handler, "_run", side_effect=run), \
                patch.object(access_handler.subprocess, "run", side_effect=self.fake_init):
            result, body = self.handler(self.request("git.push", expected_old_oid="b" * 40),
                                        self.url, io.BytesIO(b"ignored"))
        self.assertEqual(result, {"ref": self.ref, "oid": self.oid})
        self.assertEqual(body, b"")
        self.assertEqual(events[-1], ["push", "--porcelain",
                                      f"--force-with-lease={self.ref}:{'b' * 40}",
                                      self.url, f"{self.ref}:{self.ref}"])

    def test_push_rejects_workspace_ref_change_before_remote_operation(self):
        (self.gitdir / "refs" / "heads").mkdir(parents=True)
        (self.gitdir / "refs" / "heads" / "topic").write_text("c" * 40 + "\n")
        with patch.object(self.handler, "_run") as run:
            with self.assertRaisesRegex(access_handler.AccessOperationError, "branch changed"):
                self.handler(self.request("git.push"), self.url, io.BytesIO())
        run.assert_not_called()

    def test_workspace_object_alternates_are_rejected(self):
        (self.gitdir / "objects" / "info" / "alternates").write_text("/outside/objects\n")
        with self.assertRaisesRegex(access_handler.AccessOperationError, "alternates"):
            self.handler(self.request(), self.url, io.BytesIO())

    def test_workspace_provider_is_trusted_and_escape_is_rejected(self):
        handler = access_handler.GitOperationHandler(
            lambda *_args: ("user", "secret"), credential_root=self.root,
            workspace_for_instance=lambda _name: self.root, workspace_root=self.root / "workspace")
        with self.assertRaises(access_handler.AccessOperationError):
            handler(self.request(), self.url, io.BytesIO())

    def test_target_credential_provider_errors_are_sanitized(self):
        handler = access_handler.GitOperationHandler(
            lambda *_args: (_ for _ in ()).throw(RuntimeError("secret token")),
            credential_root=self.root,
            workspace_for_instance=lambda _name: self.workspace,
            workspace_root=self.root,
        )
        with self.assertRaisesRegex(access_handler.AccessOperationError, "Git operation failed") as caught:
            handler(self.request(), self.url, io.BytesIO())
        self.assertNotIn("secret", str(caught.exception))

    def test_ref_update_uses_compare_and_swap_and_packed_refs(self):
        packed = self.gitdir / "packed-refs"
        packed.write_text(f"# pack-refs with: peeled fully-peeled\n{'b' * 40} {self.ref}\n")
        self.assertEqual(access_handler._read_ref(self.gitdir, self.ref), "b" * 40)
        incoming = "refs/crowsl/incoming/origin/topic"
        access_handler._write_ref(self.gitdir, incoming, self.oid, None)
        self.assertEqual(access_handler._read_ref(self.gitdir, incoming), self.oid)
        with self.assertRaisesRegex(access_handler.AccessOperationError, "changed during fetch"):
            access_handler._write_ref(self.gitdir, incoming, "c" * 40, None)

    def test_large_fetched_pack_is_promoted_without_socket_size_cap(self):
        source = self.root / "temporary.git"
        destination = self.gitdir
        pack_dir = source / "objects" / "pack"
        pack_dir.mkdir(parents=True)
        content = b"large pack fixture" * 150_000
        (pack_dir / "pack-fixture.pack").write_bytes(content)
        (pack_dir / "pack-fixture.idx").write_bytes(b"index")
        access_handler.GitOperationHandler._promote_packs(source, destination)
        self.assertEqual((destination / "objects/pack/pack-fixture.pack").stat().st_size,
                         len(content))
        self.assertEqual((destination / "objects/pack/pack-fixture.idx").read_bytes(), b"index")

    def test_git_commands_use_clean_config_and_disable_hooks(self):
        handler = self.handler
        helper = self.root / "helper"
        with patch.object(access_handler.subprocess, "run",
                          return_value=subprocess.CompletedProcess([], 0, b"", b"")) as run:
            handler._run(self.root / "clean.git", ["fetch", self.url], helper)
        command = run.call_args.args[0]
        self.assertIn("core.hooksPath=/dev/null", command)
        self.assertIn("credential.helper=", command)
        self.assertIn("protocol.https.allow=always", command)
        self.assertEqual(run.call_args.kwargs["env"]["GIT_CONFIG_NOSYSTEM"], "1")
        self.assertEqual(run.call_args.kwargs["stderr"], subprocess.DEVNULL)


if __name__ == "__main__":
    unittest.main()
