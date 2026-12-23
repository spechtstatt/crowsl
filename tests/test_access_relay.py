import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "network"))
import access_relay


def public_result(address="8.8.8.8"):
    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    sockaddr = (address, 443, 0, 0) if family == socket.AF_INET6 else (address, 443)
    return [(family, socket.SOCK_STREAM, 6, "", sockaddr)]


@unittest.skipUnless(os.name == "posix" and hasattr(socket, "AF_UNIX"),
                     "filtered Unix relay requires a POSIX Unix socket")
class AccessRelayTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def make_relay(self, **kwargs):
        return access_relay.FilteredRelay(self.root / "relay.sock", "github.com", **kwargs)

    def request(self, relay, line=b"github.com:443\n", payload=b""):
        client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        client.settimeout(2)
        client.connect(str(relay.socket_path))
        client.sendall(line)
        response = bytearray()
        while not response.endswith(b"\n") and len(response) < 16:
            byte = client.recv(1)
            if not byte:
                break
            response.extend(byte)
        if response == b"OK\n" and payload:
            client.sendall(payload)
        return client, bytes(response)

    def test_exact_target_and_public_addresses_are_pinned_for_tunnel(self):
        received = []

        def echo(conn, _):
            with conn:
                while data := conn.recv(4096):
                    received.append(data)
                    conn.sendall(data)

        upstream = socket.socket()
        upstream.bind(("127.0.0.1", 0))
        upstream.listen()
        port = upstream.getsockname()[1]
        listener = threading.Thread(target=lambda: echo(*upstream.accept()), daemon=True)
        listener.start()

        class EchoRelay(access_relay.FilteredRelay):
            def _connect_public(self, candidates, deadline):
                self.candidates = candidates
                return socket.create_connection(("127.0.0.1", port), timeout=1)

        relay = EchoRelay(self.root / "relay.sock", "github.com", resolver=lambda *a, **k: public_result())
        with relay:
            client, response = self.request(relay, payload=b"fixture")
            self.assertEqual(response, b"OK\n")
            self.assertEqual(client.recv(7), b"fixture")
            self.assertEqual(relay.candidates[0][3][0], "8.8.8.8")
            self.assertEqual(received, [b"fixture"])
            client.close()
        upstream.close()
        self.assertFalse(relay.socket_path.exists())

    def test_unapproved_or_malformed_target_is_denied_without_resolution(self):
        resolver = Mock(return_value=public_result())
        relay = self.make_relay(resolver=resolver)
        with relay:
            for line in (b"example.com:443\n", b"github.com:444\n", b"github.com.:443\n",
                         b"github.com:443\r\n"):
                client, response = self.request(relay, line)
                try:
                    self.assertEqual(response, b"DENY\n")
                finally:
                    client.close()
        resolver.assert_not_called()

    def test_private_dns_results_are_rejected(self):
        relay = self.make_relay(resolver=lambda *a, **k: public_result("127.0.0.1"))
        with relay:
            client, response = self.request(relay)
            self.assertEqual(response, b"DENY\n")
            client.close()

    def test_connect_uses_the_resolved_numeric_sockaddr(self):
        calls = []

        class FakeSocket:
            def __init__(self, family, socktype, proto):
                calls.append(("create", family, socktype, proto))

            def settimeout(self, value):
                calls.append(("timeout", value))

            def connect(self, address):
                calls.append(("connect", address))

            def close(self):
                calls.append(("close",))

        relay = self.make_relay()
        candidate = public_result()[0]
        with patch("access_relay.socket.socket", FakeSocket):
            connected = relay._connect_public([candidate[:3] + (candidate[4],)],
                                              time.monotonic() + 1)
        self.assertIsInstance(connected, FakeSocket)
        self.assertIn(("connect", ("8.8.8.8", 443)), calls)

    def test_resolution_has_a_deadline(self):
        def slow_resolver(*_args, **_kwargs):
            time.sleep(0.5)
            return public_result()

        relay = self.make_relay(resolver=slow_resolver, resolve_timeout=0.05)
        with relay:
            started = time.monotonic()
            client, response = self.request(relay)
            elapsed = time.monotonic() - started
            self.assertEqual(response, b"DENY\n")
            self.assertLess(elapsed, 0.3)
            client.close()

    def test_tunnel_byte_limit_closes_before_forwarding_over_limit(self):
        class EchoRelay(access_relay.FilteredRelay):
            def _connect_public(self, candidates, deadline):
                return socket.create_connection(("127.0.0.1", port), timeout=1)

        upstream = socket.socket()
        upstream.bind(("127.0.0.1", 0))
        upstream.listen()
        port = upstream.getsockname()[1]

        def echo():
            conn, _ = upstream.accept()
            with conn:
                while data := conn.recv(4096):
                    conn.sendall(data)

        thread = threading.Thread(target=echo, daemon=True)
        thread.start()
        relay = EchoRelay(self.root / "relay.sock", "github.com", max_tunnel_bytes=1,
                          resolver=lambda *a, **k: public_result())
        with relay:
            client, response = self.request(relay, payload=b"x")
            self.assertEqual(response, b"OK\n")
            self.assertEqual(client.recv(1), b"")
            client.close()
        upstream.close()

    def test_header_timeout_is_bounded(self):
        relay = self.make_relay(header_timeout=0.05, resolver=lambda *a, **k: public_result())
        with relay:
            client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            client.settimeout(1)
            client.connect(str(relay.socket_path))
            started = time.monotonic()
            self.assertEqual(client.recv(6), b"DENY\n")
            self.assertLess(time.monotonic() - started, 0.3)
            client.close()
        self.assertFalse(relay.socket_path.exists())

    def test_header_deadline_cannot_be_extended_by_slow_bytes(self):
        relay = self.make_relay(header_timeout=0.08, resolver=lambda *a, **k: public_result())
        with relay:
            client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            client.settimeout(1)
            client.connect(str(relay.socket_path))
            started = time.monotonic()
            for _ in range(5):
                try:
                    client.sendall(b"g")
                except OSError:
                    break
                time.sleep(0.03)
            while True:
                try:
                    if not client.recv(1):
                        break
                except OSError:
                    break
            self.assertLess(time.monotonic() - started, 0.25)
            client.close()
        self.assertFalse(relay.socket_path.exists())

    def test_close_aborts_active_tunnel_and_unlinks_own_socket(self):
        upstream = socket.socket()
        upstream.bind(("127.0.0.1", 0))
        upstream.listen()
        port = upstream.getsockname()[1]
        accepted = threading.Event()
        hold = threading.Event()

        def wait_for_close():
            conn, _ = upstream.accept()
            accepted.set()
            with conn:
                hold.wait(1)

        thread = threading.Thread(target=wait_for_close, daemon=True)
        thread.start()

        class HangingRelay(access_relay.FilteredRelay):
            def _connect_public(self, candidates, deadline):
                return socket.create_connection(("127.0.0.1", port), timeout=1)

        relay = HangingRelay(self.root / "relay.sock", "github.com",
                             resolver=lambda *a, **k: public_result())
        relay.start()
        client, response = self.request(relay)
        self.assertEqual(response, b"OK\n")
        self.assertTrue(accepted.wait(1))
        relay.close()
        self.assertEqual(client.recv(1), b"")
        client.close()
        hold.set()
        upstream.close()
        self.assertFalse(relay.socket_path.exists())

    def test_socket_directory_and_existing_path_are_not_replaced(self):
        public = self.root / "public"
        public.mkdir(mode=0o755)
        with self.assertRaises(access_relay.RelayError):
            access_relay.FilteredRelay(public / "relay.sock", "github.com")
        path = self.root / "relay.sock"
        path.write_text("keep")
        relay = self.make_relay()
        with self.assertRaises(access_relay.RelayError):
            relay.start()
        self.assertEqual(path.read_text(), "keep")

    def test_constructor_rejects_noncanonical_hosts_and_bounds(self):
        for host in ("GitHub.com", "github.com.", "127.0.0.1", "localhost", "a..b"):
            with self.subTest(host=host), self.assertRaises(access_relay.RelayError):
                access_relay.FilteredRelay(self.root / "relay.sock", host)
        for options in ({"target_port": 80}, {"max_connections": 0}, {"max_header_bytes": 32},
                        {"max_tunnel_bytes": 0}, {"resolve_timeout": 0}):
            with self.subTest(options=options), self.assertRaises(access_relay.RelayError):
                self.make_relay(**options)


if __name__ == "__main__":
    unittest.main()
