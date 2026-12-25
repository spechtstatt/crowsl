"""Experimental fixed-target HTTPS byte relay over one private Unix socket.

This module provides transport restriction only. It does not authorize Git
operations, inspect encrypted HTTP paths, manage credentials or integrate with
the access broker. A caller must create one relay for an already-authorized,
canonical target and keep its socket mounted only in that operation's worker.
"""

from __future__ import annotations

import ipaddress
import os
from pathlib import Path
import queue
import re
import select
import socket
import socketserver
import threading
import time


_DNS_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z", re.ASCII)
_DEFAULT_MAX_HEADER_BYTES = 512
_DEFAULT_MAX_CONNECTIONS = 4
_DEFAULT_MAX_TUNNEL_BYTES = 512 * 1024 * 1024


class RelayError(ValueError):
    """The relay could not be configured or started safely."""


def _canonical_host(host: object) -> str:
    if (not isinstance(host, str) or not host or host != host.lower()
            or host.endswith(".") or len(host) > 253 or "." not in host):
        raise RelayError("Relay target host must be a canonical DNS hostname")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise RelayError("Relay target must be a DNS hostname")
    labels = host.split(".")
    if not all(_DNS_LABEL.fullmatch(label) for label in labels):
        raise RelayError("Relay target host must be a canonical DNS hostname")
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        raise RelayError("Local relay targets are not supported")
    return host


def _positive_number(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 < value <= 3600:
        raise RelayError(f"Invalid relay {name}")
    return float(value)


def _private_parent(path: Path) -> Path:
    try:
        parent = Path(os.path.realpath(path.parent))
        info = parent.stat(follow_symlinks=False)
    except OSError as exc:
        raise RelayError("Relay socket directory is unavailable") from exc
    if (not parent.is_dir() or info.st_uid != os.geteuid() or info.st_mode & 0o077):
        raise RelayError("Relay socket directory must be private to the current user")
    return parent


class _RelayHandler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        relay: FilteredRelay = self.server.owner
        request = self.request
        deadline = time.monotonic() + relay.max_connection_seconds
        try:
            header_deadline = min(deadline, time.monotonic() + relay.header_timeout)
            header = bytearray()
            while len(header) < relay.max_header_bytes:
                remaining = header_deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("relay header timed out")
                request.settimeout(remaining)
                byte = request.recv(1)
                if not byte:
                    return
                header.extend(byte)
                if byte == b"\n":
                    break
            else:
                request.sendall(b"DENY\n")
                return
            expected = f"{relay.target_host}:{relay.target_port}\n".encode("ascii")
            if bytes(header) != expected:
                request.sendall(b"DENY\n")
                return

            candidates = relay._resolve_public(deadline)
            upstream = relay._connect_public(candidates, deadline)
            try:
                request.sendall(b"OK\n")
                relay._tunnel(request, upstream, deadline)
            finally:
                upstream.close()
        except (OSError, TimeoutError, ValueError):
            try:
                request.sendall(b"DENY\n")
            except OSError:
                pass


class _UnixServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    address_family = getattr(socket, "AF_UNIX", socket.AF_INET)
    daemon_threads = True
    block_on_close = False
    allow_reuse_address = False

    def __init__(self, path: str, owner: "FilteredRelay"):
        self.owner = owner
        self.slots = threading.BoundedSemaphore(owner.max_connections)
        self.active: set[socket.socket] = set()
        self.active_lock = threading.Lock()
        super().__init__(path, _RelayHandler, bind_and_activate=False)

    def process_request(self, request: socket.socket, client_address: object) -> None:
        if not self.slots.acquire(blocking=False):
            request.close()
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request: socket.socket, client_address: object) -> None:
        with self.active_lock:
            self.active.add(request)
        try:
            super().process_request_thread(request, client_address)
        finally:
            with self.active_lock:
                self.active.discard(request)
            self.slots.release()

    def abort_clients(self) -> None:
        with self.active_lock:
            clients = tuple(self.active)
        for client in clients:
            try:
                client.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            client.close()


class FilteredRelay:
    """One-use relay for one exact canonical DNS host on HTTPS port 443.

    The private socket protocol is ``<canonical-host>:443\\n`` followed by
    opaque tunnel bytes after the server replies ``OK\\n``. Other target lines
    receive ``DENY\\n``. Default bounds are a 512-byte header, 4 concurrent
    clients, 5-second header/DNS/connect timeouts, 15-second idle timeout,
    120-second total lifetime and 512 MiB total bidirectional tunnel data.
    """

    def __init__(self, socket_path: str | os.PathLike, target_host: str, *,
                 target_port: int = 443, header_timeout: float = 5,
                 resolve_timeout: float = 5, connect_timeout: float = 5,
                 idle_timeout: float = 15, max_connection_seconds: float = 120,
                 max_header_bytes: int = _DEFAULT_MAX_HEADER_BYTES,
                 max_connections: int = _DEFAULT_MAX_CONNECTIONS,
                 max_tunnel_bytes: int = _DEFAULT_MAX_TUNNEL_BYTES,
                 resolver=socket.getaddrinfo):
        self.target_host = _canonical_host(target_host)
        if type(target_port) is not int or target_port != 443:
            raise RelayError("Relay target port must be 443")
        self.target_port = target_port
        self.header_timeout = _positive_number(header_timeout, "header timeout")
        self.resolve_timeout = _positive_number(resolve_timeout, "resolve timeout")
        self.connect_timeout = _positive_number(connect_timeout, "connect timeout")
        self.idle_timeout = _positive_number(idle_timeout, "idle timeout")
        self.max_connection_seconds = _positive_number(max_connection_seconds, "connection lifetime")
        if (type(max_header_bytes) is not int or not 64 <= max_header_bytes <= 4096
                or type(max_connections) is not int or not 1 <= max_connections <= 64
                or type(max_tunnel_bytes) is not int or not 1 <= max_tunnel_bytes <= 2**40):
            raise RelayError("Invalid relay resource bound")
        if not callable(resolver):
            raise RelayError("Relay resolver must be callable")
        if not hasattr(socket, "AF_UNIX"):
            raise RelayError("Unix domain sockets are unavailable")
        self.max_header_bytes = max_header_bytes
        self.max_connections = max_connections
        self.max_tunnel_bytes = max_tunnel_bytes
        self._resolver = resolver
        requested = Path(os.path.abspath(os.fspath(socket_path)))
        self.socket_path = _private_parent(requested) / requested.name
        if self.socket_path.name in ("", ".", ".."):
            raise RelayError("Invalid relay socket path")
        self._server: _UnixServer | None = None
        self._thread: threading.Thread | None = None
        self._identity: tuple[int, int] | None = None
        self._resolver_slots = threading.BoundedSemaphore(max_connections)

    def start(self) -> Path:
        """Create and serve the private socket; refuse to replace any path."""
        if not hasattr(socket, "AF_UNIX"):
            raise RelayError("Unix domain sockets are unavailable")
        if self._server is not None:
            raise RelayError("Relay is already started")
        if os.path.lexists(self.socket_path):
            raise RelayError("Relay socket path already exists")
        server = _UnixServer(str(self.socket_path), self)
        try:
            server.server_bind()
            info = self.socket_path.stat(follow_symlinks=False)
            if not stat_is_socket(info.st_mode):
                raise RelayError("Relay endpoint is not a Unix socket")
            self._identity = (info.st_dev, info.st_ino)
            os.chmod(self.socket_path, 0o600, follow_symlinks=False)
            server.server_activate()
            self._server = server
            self._thread = threading.Thread(target=server.serve_forever,
                                            name="crowsl-access-relay", daemon=True)
            self._thread.start()
            return self.socket_path
        except BaseException:
            server.server_close()
            self._unlink_owned_socket()
            raise

    def close(self) -> None:
        """Stop accepting, close active tunnels and unlink only this socket."""
        server, self._server = self._server, None
        thread, self._thread = self._thread, None
        if server is not None:
            server.shutdown()
            server.abort_clients()
            server.server_close()
        if thread is not None:
            thread.join(timeout=2)
        self._unlink_owned_socket()

    def __enter__(self) -> "FilteredRelay":
        self.start()
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.close()

    def _unlink_owned_socket(self) -> None:
        identity, self._identity = self._identity, None
        if identity is None:
            return
        try:
            info = self.socket_path.stat(follow_symlinks=False)
            if stat_is_socket(info.st_mode) and (info.st_dev, info.st_ino) == identity:
                self.socket_path.unlink()
        except FileNotFoundError:
            pass

    def _resolve_public(self, deadline: float) -> list[tuple[int, int, int, tuple]]:
        """Resolve in a bounded daemon thread and retain only public literals."""
        if not self._resolver_slots.acquire(blocking=False):
            raise TimeoutError("resolver capacity is exhausted")
        result: queue.Queue[tuple[bool, object]] = queue.Queue(maxsize=1)

        def resolve() -> None:
            try:
                result.put((True, self._resolver(self.target_host, self.target_port,
                                                  type=socket.SOCK_STREAM)))
            except BaseException as exc:
                result.put((False, exc))
            finally:
                self._resolver_slots.release()

        threading.Thread(target=resolve, name="crowsl-access-dns", daemon=True).start()
        remaining = min(self.resolve_timeout, deadline - time.monotonic())
        if remaining <= 0:
            raise TimeoutError("relay request deadline exceeded")
        try:
            succeeded, value = result.get(timeout=remaining)
        except queue.Empty as exc:
            raise TimeoutError("relay DNS resolution timed out") from exc
        if not succeeded:
            raise OSError("relay DNS resolution failed") from value
        candidates = []
        seen = set()
        for family, socktype, proto, _, address in value:
            try:
                ip = ipaddress.ip_address(address[0])
            except (ValueError, TypeError, IndexError):
                continue
            if len(address) < 2 or address[1] != self.target_port:
                continue
            key = (family, socktype, proto, address)
            if ip.is_global and key not in seen:
                candidates.append(key)
                seen.add(key)
        if not candidates:
            raise PermissionError("relay target has no public addresses")
        return candidates

    def _connect_public(self, candidates: list[tuple[int, int, int, tuple]],
                        deadline: float) -> socket.socket:
        end = min(deadline, time.monotonic() + self.connect_timeout)
        last_error: OSError | None = None
        for family, socktype, proto, address in candidates:
            remaining = end - time.monotonic()
            if remaining <= 0:
                break
            upstream = socket.socket(family, socktype, proto)
            upstream.settimeout(remaining)
            try:
                # Connect to the resolver-returned numeric sockaddr directly;
                # never perform a second hostname lookup after public filtering.
                upstream.connect(address)
                upstream.settimeout(None)
                return upstream
            except OSError as exc:
                last_error = exc
                upstream.close()
        if last_error is not None:
            raise last_error
        raise TimeoutError("relay connect timed out")

    def _tunnel(self, client: socket.socket, upstream: socket.socket, deadline: float) -> None:
        active = {client, upstream}
        transferred = 0
        while active:
            remaining = min(self.idle_timeout, deadline - time.monotonic())
            if remaining <= 0:
                return
            readable, _, _ = select.select(active, [], [], remaining)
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
                        (upstream if source is client else client).shutdown(socket.SHUT_WR)
                    except OSError:
                        pass
                    continue
                if transferred + len(data) > self.max_tunnel_bytes:
                    return
                destination = upstream if source is client else client
                try:
                    destination.sendall(data)
                except OSError:
                    return
                transferred += len(data)


def stat_is_socket(mode: int) -> bool:
    """Avoid importing the broad stat API into the public module namespace."""
    import stat

    return stat.S_ISSOCK(mode)
