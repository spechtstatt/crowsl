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

    def request(self, operation="git.fetch", **extra):
        value = {"operation": operation, "target": "origin", "ref": self.ref}
        if operation == "git.push":
            value.update(oid=self.oid)
        value.update(extra)
        return value

    def handler(self, provider=None, **kwargs):
        return access_handler.GitOperationHandler(
            provider or (lambda _root, _target, _url: ("fixture-user", "fixture-token")),
            credential_root="/trusted/credentials", **kwargs)

    def test_fetch_uses_authorized_url_and_exports_exact_remote_ref(self):
        calls = []

        def fake_init(command, **kwargs):
            calls.append((list(command), kwargs))
            Path(command[-1]).mkdir(mode=0o700)
            return subprocess.CompletedProcess(command, 0, b"", b"")

        def fetch(repo, url, ref, username, token, **kwargs):
            calls.append(("fetch", repo, url, ref, username, token, kwargs))
            return self.oid

        def export(repo, path, ref, oid, **kwargs):
            calls.append(("export", repo, ref, oid, kwargs))
            Path(path).write_bytes(b"checked bundle")

        with tempfile.TemporaryDirectory() as temp, \
                patch.object(access_handler.subprocess, "run", side_effect=fake_init), \
                patch.object(access_handler.access_remote, "fetch_ref", side_effect=fetch), \
                patch.object(access_handler.access_git, "export_bundle", side_effect=export):
            handler = self.handler(temporary_root=temp)
            result, body = handler(self.request(), self.url, io.BytesIO())
        self.assertEqual(result, {"ref": self.ref, "oid": self.oid})
        self.assertEqual(body, b"checked bundle")
        self.assertEqual(calls[1][0], "fetch")
        self.assertEqual(calls[1][2:6], (self.url, self.ref, "fixture-user", "fixture-token"))
        self.assertEqual(calls[2][2:4], (self.ref, self.oid))
        self.assertFalse(Path(calls[1][1]).exists())  # request-owned repo was removed

    def test_push_imports_payload_then_pushes_only_expected_ref_and_oid(self):
        events = []

        def fake_init(command, **kwargs):
            Path(command[-1]).mkdir(mode=0o700)
            return subprocess.CompletedProcess(command, 0, b"", b"")

        def import_bundle(path, repo, ref, oid, **kwargs):
            events.append(("import", Path(path).read_bytes(), ref, oid, kwargs))

        def push(repo, url, ref, oid, username, token, **kwargs):
            events.append(("push", url, ref, oid, username, token, kwargs))
            return oid

        with tempfile.TemporaryDirectory() as temp, \
                patch.object(access_handler.subprocess, "run", side_effect=fake_init), \
                patch.object(access_handler.access_git, "import_bundle", side_effect=import_bundle), \
                patch.object(access_handler.access_remote, "push_ref", side_effect=push):
            handler = self.handler(temporary_root=temp)
            result, body = handler(self.request("git.push", expected_old_oid="b" * 40),
                                   self.url, io.BytesIO(b"bundle bytes"))
        self.assertEqual(result, {"ref": self.ref, "oid": self.oid})
        self.assertEqual(body, b"")
        self.assertEqual(events[0][1:4], (b"bundle bytes", self.ref, self.oid))
        self.assertEqual(events[0][4], {"git": "/usr/bin/git", "bwrap": "/usr/bin/bwrap",
                                        "prlimit": "/usr/bin/prlimit", "timeout": 30})
        self.assertEqual(events[1][1:6], (self.url, self.ref, self.oid,
                                          "fixture-user", "fixture-token"))
        self.assertEqual(events[1][6], {"expected_old_oid": "b" * 40,
                                        "git": "/usr/bin/git", "bwrap": "/usr/bin/bwrap",
                                        "prlimit": "/usr/bin/prlimit", "timeout": 30})
        self.assertFalse(events[0][4].get("force", False))

    def test_provider_is_bound_to_target_and_authorized_url_and_errors_are_sanitized(self):
        seen = []

        def provider(root, target, url):
            seen.append((root, target, url))
            raise RuntimeError("credential secret /private/path")

        with tempfile.TemporaryDirectory() as temp:
            handler = self.handler(provider, temporary_root=temp)
            with self.assertRaisesRegex(access_handler.AccessOperationError, "Git operation failed") as caught:
                handler(self.request(), self.url, io.BytesIO())
        self.assertEqual(seen, [(Path("/trusted/credentials"), "origin", self.url)])
        self.assertNotIn("secret", str(caught.exception))

    def test_unknown_operation_rejects_before_credential_lookup(self):
        called = []
        handler = self.handler(lambda *_args: called.append(True))
        with self.assertRaises(access_handler.AccessOperationError):
            handler(self.request("git.delete"), self.url, io.BytesIO())
        self.assertEqual(called, [])

    def test_initialization_failure_is_sanitized(self):
        handler = self.handler(temporary_root="/tmp")
        with patch.object(access_handler.subprocess, "run", return_value=
                          subprocess.CompletedProcess([], 1, b"", b"secret output")):
            with self.assertRaisesRegex(access_handler.AccessOperationError,
                                        "Temporary Git repository could not be created"):
                handler(self.request(), self.url, io.BytesIO())


if __name__ == "__main__":
    unittest.main()
