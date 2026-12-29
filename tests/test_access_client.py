import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


CLIENT_PATH = Path(__file__).resolve().parents[1] / "images/pi/crowsl-access-client.py"
SPEC = importlib.util.spec_from_file_location("crowsl_access_client", CLIENT_PATH)
client = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(client)


class FakeSocket:
    def __init__(self, handler):
        self.handler = handler
        self.sent = bytearray()
        self.response = None
        self.path = None
        self.timeouts = []

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def settimeout(self, value):
        self.timeouts.append(value)

    def connect(self, path):
        self.path = path

    def sendall(self, value):
        self.sent.extend(value)

    def recv(self, size):
        if self.response is None:
            line, payload = bytes(self.sent).split(b"\n", 1)
            request = json.loads(line)
            self.response = self.handler(request, payload)
        value = self.response[:size]
        self.response = self.response[len(value):]
        return value


class AccessClientProtocolTests(unittest.TestCase):
    def test_validates_target_ref_and_oid(self):
        self.assertEqual(client._validate_target("origin"), "origin")
        self.assertEqual(client._validate_ref("refs/heads/topic/one"), "refs/heads/topic/one")
        for value in ("../origin", "refs/heads/../x", "refs/heads/a b", "refs/tags/main"):
            with self.subTest(value=value), self.assertRaises(client.AccessClientError):
                client._validate_ref(value)
        with self.assertRaises(client.AccessClientError):
            client._validate_target("../repo")
        with self.assertRaises(client.AccessClientError):
            client._validate_oid("a" * 39)

    @unittest.skipUnless(hasattr(client.socket, "AF_UNIX"), "requires Unix domain sockets")
    def test_exchange_keeps_local_paths_off_wire_and_checks_response(self):
        captured = {}
        request_id = "request-1"

        def handler(request, payload):
            captured.update(request=request, payload=payload)
            response = {"version": 3, "id": request_id, "ok": True,
                        "payload_bytes": 0,
                        "result": {"ref": "refs/heads/main", "oid": "a" * 40}}
            return (json.dumps(response, separators=(",", ":")).encode() + b"\n")

        fake = FakeSocket(handler)
        request = {"version": 3, "id": request_id, "operation": "git.fetch",
                   "target": "origin", "ref": "refs/heads/main", "payload_bytes": 0}
        with patch.object(client.socket, "socket", return_value=fake):
            result, payload = client._exchange(request, b"", socket_path=client.SOCKET_PATH, timeout=1)
        self.assertEqual(fake.path, client.SOCKET_PATH)
        self.assertEqual(captured["request"], request)
        self.assertNotIn("repo", captured["request"])
        self.assertEqual(result["oid"], "a" * 40)
        self.assertEqual(payload, b"")
        self.assertTrue(fake.timeouts)

    @unittest.skipUnless(hasattr(client.socket, "AF_UNIX"), "requires Unix domain sockets")
    def test_exchange_rejects_mismatched_response_id_and_oversize_payload(self):
        request = {"version": 3, "id": "request-1", "operation": "git.fetch",
                   "target": "origin", "ref": "refs/heads/main", "payload_bytes": 0}

        def wrong_id(_request, _payload):
            return (b'{"version":3,"id":"other","ok":true,"payload_bytes":0,'
                    b'"result":{"ref":"refs/heads/main","oid":"' + b"a" * 40 + b'"}}\n')

        fake = FakeSocket(wrong_id)
        with patch.object(client.socket, "socket", return_value=fake):
            with self.assertRaisesRegex(client.AccessClientError, "does not match"):
                client._exchange(request, b"", socket_path=client.SOCKET_PATH, timeout=1)

        def too_large(_request, _payload):
            response = {"version": 3, "id": "request-1", "ok": True,
                        "payload_bytes": client.MAX_PAYLOAD_BYTES + 1,
                        "result": {"ref": "refs/heads/main", "oid": "a" * 40}}
            return json.dumps(response).encode() + b"\n"

        fake = FakeSocket(too_large)
        with patch.object(client.socket, "socket", return_value=fake):
            with self.assertRaisesRegex(client.AccessClientError, "payload size"):
                client._exchange(request, b"", socket_path=client.SOCKET_PATH, timeout=1)


@unittest.skipUnless(os.name == "posix" and shutil.which("git"), "requires Linux and Git")
class AccessClientGitTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "source"
        self.receiver = self.root / "receiver"
        self.ref = "refs/heads/main"
        self._git("init", "-q", "--initial-branch=main", str(self.source))
        self._git("config", "user.name", "Fixture", cwd=self.source)
        self._git("config", "user.email", "fixture@example.invalid", cwd=self.source)
        (self.source / "tracked.txt").write_text("source commit\n")
        self._git("add", "tracked.txt", cwd=self.source)
        self._git("commit", "-qm", "fixture", cwd=self.source)
        self.oid = self._git("rev-parse", "HEAD", cwd=self.source)
        self._git("clone", "-q", str(self.source), str(self.receiver))
        (self.receiver / "tracked.txt").write_text("local dirty edit\n")
        (self.receiver / "untracked.txt").write_text("keep me\n")

    def _git(self, *args, cwd=None):
        result = subprocess.run(["git", *args], cwd=cwd, text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20)
        if result.returncode:
            self.fail(f"Git fixture setup failed ({result.returncode})")
        return result.stdout.strip()

    def test_fractional_timeout_works_for_local_git(self):
        self.assertEqual(client._git(self.source, 'rev-parse', 'HEAD', timeout=2.5), self.oid)

    def test_push_sends_metadata_only_and_optional_expected_old_oid(self):
        captured = {}

        def handler(request, payload):
            captured.update(request=request, payload=payload)
            response = {"version": 3, "id": request["id"], "ok": True,
                        "payload_bytes": 0,
                        "result": {"ref": request["ref"], "oid": request["oid"]}}
            return json.dumps(response, separators=(",", ":")).encode() + b"\n"

        fake = FakeSocket(handler)
        with patch.object(client.socket, "socket", return_value=fake):
            result = client.push("origin", self.ref, repo=self.source,
                                 expected_old_oid="b" * len(self.oid), socket_path="/test/socket")
        self.assertEqual(result, {"ref": self.ref, "oid": self.oid})
        self.assertEqual(captured["request"]["expected_old_oid"], "b" * len(self.oid))
        self.assertEqual(captured["request"]["payload_bytes"], 0)
        self.assertEqual(captured["payload"], b"")
        self.assertEqual(fake.path, "/test/socket")
        self.assertNotIn(str(self.source), json.dumps(captured["request"]))

    def test_fetch_returns_workspace_incoming_ref_without_payload(self):
        def handler(request, payload):
            self.assertEqual(request["operation"], "git.fetch")
            self.assertEqual(request["payload_bytes"], 0)
            self.assertEqual(payload, b"")
            response = {"version": 3, "id": request["id"], "ok": True,
                        "payload_bytes": 0,
                        "result": {"ref": self.ref, "oid": self.oid}}
            return json.dumps(response, separators=(",", ":")).encode() + b"\n"

        fake = FakeSocket(handler)
        with patch.object(client.socket, "socket", return_value=fake):
            result = client.fetch("origin", self.ref, repo=self.receiver, socket_path="/test/socket")
        self.assertEqual(result["incoming_ref"], "refs/crowsl/incoming/origin/main")
        self.assertEqual(self._git("rev-parse", "HEAD", cwd=self.receiver), self.oid)

    def test_fetch_rejects_mismatched_response_ref(self):
        def handler(request, _payload):
            response = {"version": 3, "id": request["id"], "ok": True,
                        "payload_bytes": 0,
                        "result": {"ref": "refs/heads/other", "oid": "f" * len(self.oid)}}
            return json.dumps(response, separators=(",", ":")).encode() + b"\n"

        fake = FakeSocket(handler)
        with patch.object(client.socket, "socket", return_value=fake):
            with self.assertRaisesRegex(client.AccessClientError, "does not match"):
                client.fetch("origin", self.ref, repo=self.receiver)

    def test_rest_request_sends_bounded_relative_request(self):
        captured = {}
        def exchange(request, payload, **_kwargs):
            captured.update(request=request, payload=payload)
            return {"status": 201, "content_type": "application/json"}, b'{"id":1}'
        with patch.object(client, "_exchange", side_effect=exchange):
            result = client.rest_request("api", "POST", "repos/acme/app/issues", body=b"{}")
        self.assertEqual(captured["request"]["operation"], "rest.request")
        self.assertEqual(captured["request"]["path"], "repos/acme/app/issues")
        self.assertEqual(captured["payload"], b"{}")
        self.assertEqual(result["status"], 201)
        self.assertEqual(result["body"], b'{"id":1}')


if __name__ == "__main__":
    unittest.main()
