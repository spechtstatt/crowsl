#!/usr/bin/env python3
"""Disposable proof of a fixed Unix relay for rootless Podman HTTPS Git.

Run inside the crowsl-git-poc-296fd415 WSL distro:
  python3 tests/experiments/podman_access_transport.py

The container uses --network none. It can reach only its own loopback proxy
and a mounted Unix socket. The host-side relay accepts exactly github.com:443,
resolves it itself, rejects non-public addresses, and tunnels opaque TLS bytes.
This is research code, not a production broker or complete threat model.
"""

from __future__ import annotations

import ipaddress
import json
import os
from pathlib import Path
import select
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time


IMAGE = "localhost/crowsl-pi:0.2.0-pi1.5.2"
REMOTE = "https://github.com/git/git.git"
ALLOWED_HOST = "github.com"
ALLOWED_PORT = 443
PROXY_PORT = 18081


def tunnel(left: socket.socket, right: socket.socket) -> None:
    """Copy both directions, preserving TLS bytes without inspecting them."""
    active = {left, right}
    while active:
        readable, _, _ = select.select(active, [], [], 30)
        if not readable:
            return
        for source in readable:
            try:
                data = source.recv(65536)
            except OSError:
                return
            if not data:
                active.discard(source)
                try:
                    (right if source is left else left).shutdown(socket.SHUT_WR)
                except OSError:
                    pass
                continue
            destination = right if source is left else left
            try:
                destination.sendall(data)
            except OSError:
                return


class RelayHandler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        self.request.settimeout(10)
        line = bytearray()
        while len(line) < 2048 and not line.endswith(b"\n"):
            chunk = self.request.recv(1)
            if not chunk:
                return
            line.extend(chunk)
        try:
            request = json.loads(line)
            host = request.get("host")
            port = request.get("port")
        except (ValueError, AttributeError):
            self.request.sendall(b"DENY\n")
            return
        if host != ALLOWED_HOST or port != ALLOWED_PORT:
            self.server.denied += 1
            self.request.sendall(b"DENY\n")
            return

        upstream = None
        try:
            addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            for family, socktype, proto, _, address in addresses:
                if not ipaddress.ip_address(address[0]).is_global:
                    continue
                candidate = socket.socket(family, socktype, proto)
                candidate.settimeout(10)
                try:
                    candidate.connect(address)
                except OSError:
                    candidate.close()
                    continue
                upstream = candidate
                break
            if upstream is None:
                self.request.sendall(b"DENY\n")
                return
            self.server.allowed += 1
            upstream.settimeout(None)
            self.request.sendall(b"OK\n")
            tunnel(self.request, upstream)
        except OSError as exc:
            print(f"relay connection failed: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
            try:
                self.request.sendall(b"DENY\n")
            except OSError:
                pass
        finally:
            if upstream is not None:
                upstream.close()


class RelayServer(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, path: str):
        self.denied = 0
        self.allowed = 0
        super().__init__(path, RelayHandler)


class LoopbackProxy(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        self.request.settimeout(15)
        request_line = self.request.recv(8192).split(b"\r\n", 1)[0].decode("ascii", "replace")
        parts = request_line.split()
        if len(parts) != 3 or parts[0].upper() != "CONNECT":
            self.request.sendall(b"HTTP/1.1 405 Method Not Allowed\r\nConnection: close\r\n\r\n")
            return
        try:
            host, port_text = parts[1].rsplit(":", 1)
            port = int(port_text)
            relay = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            relay.settimeout(15)
            relay.connect(self.server.relay_path)
            relay.sendall(json.dumps({"host": host.lower(), "port": port}).encode() + b"\n")
            response = bytearray()
            while len(response) < 16 and not response.endswith(b"\n"):
                byte = relay.recv(1)
                if not byte:
                    break
                response.extend(byte)
            if response != b"OK\n":
                relay.close()
                self.request.sendall(b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n")
                return
            self.request.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            self.request.settimeout(None)
            relay.settimeout(None)
            tunnel(self.request, relay)
            relay.close()
        except (OSError, ValueError) as exc:
            print(f"loopback proxy failed: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
            try:
                self.request.sendall(b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n")
            except OSError:
                pass


class ProxyServer(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, relay_path: str):
        self.relay_path = relay_path
        super().__init__(("127.0.0.1", PROXY_PORT), LoopbackProxy)


def worker(relay_path: str) -> int:
    """Container-side checks and Git read using only loopback + Unix socket."""
    import urllib.error
    import urllib.request

    direct = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    direct.settimeout(2)
    try:
        direct.connect(("1.1.1.1", 443))
    except OSError as exc:
        print(f"PASS: direct public TCP egress denied ({exc.errno})", flush=True)
    else:
        direct.close()
        print("FAIL: direct public TCP egress succeeded", flush=True)
        return 1
    finally:
        direct.close()

    proxy = ProxyServer(relay_path)
    thread = threading.Thread(target=proxy.serve_forever, daemon=True)
    thread.start()
    time.sleep(0.1)
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({"https": f"http://127.0.0.1:{PROXY_PORT}"}))
        try:
            opener.open("https://example.com/", timeout=8)
        except urllib.error.URLError:
            print("PASS: loopback proxy denied an unapproved hostname", flush=True)
        else:
            print("FAIL: loopback proxy allowed an unapproved hostname", flush=True)
            return 1

        result = subprocess.run(
            ["git", "-c", f"http.proxy=http://127.0.0.1:{PROXY_PORT}", "ls-remote", REMOTE, "HEAD"],
            env={**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
                 "GIT_TERMINAL_PROMPT": "0", "GIT_TRACE_CURL": "0"},
            text=True, capture_output=True, timeout=45,
        )
        if result.returncode or not result.stdout.strip():
            print(f"FAIL: Git HTTPS read failed (exit {result.returncode})", flush=True)
            print(result.stderr[-1200:], flush=True)
            return 1
        print("PASS: Git ls-remote completed HTTPS through the fixed-host relay", flush=True)
        print("PASS: worker used --network none; no credentials or write operation were used", flush=True)
        return 0
    finally:
        proxy.shutdown()
        proxy.server_close()


def main() -> int:
    if len(sys.argv) == 3 and sys.argv[1] == "worker":
        return worker(sys.argv[2])
    script = Path(__file__).resolve()
    with tempfile.TemporaryDirectory(prefix="crowsl-podman-relay-") as temp:
        relay_path = str(Path(temp) / "relay.sock")
        relay = RelayServer(relay_path)
        thread = threading.Thread(target=relay.serve_forever, daemon=True)
        thread.start()
        try:
            command = [
                "podman", "run", "--rm", "--network", "none",
                "--userns", "keep-id",
                "--volume", f"{temp}:/relay:ro",
                "--volume", f"{script}:/experiment.py:ro",
                IMAGE, "python3", "/experiment.py", "worker", "/relay/relay.sock",
            ]
            result = subprocess.run(command, text=True, timeout=90)
            if result.returncode == 0 and relay.denied >= 1 and relay.allowed >= 1:
                print(f"PASS: host relay allowed {relay.allowed} github.com:443 tunnel(s) and rejected {relay.denied} unapproved request(s)", flush=True)
                return 0
            if result.returncode == 0:
                print("FAIL: host relay denial counter did not advance", flush=True)
                return 1
            return result.returncode
        finally:
            relay.shutdown()
            relay.server_close()


if __name__ == "__main__":
    raise SystemExit(main())
