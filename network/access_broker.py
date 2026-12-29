#!/usr/bin/env python3
"""Experimental per-instance Unix-socket access broker core.

The service provides trusted instance state and a narrowly implemented operation handler.
It accepts one bounded protocol frame per connection, stores any payload in an
anonymous temporary file, and authorizes before calling the handler. It does
not implement Git, credential access, network transport, or host commands.
"""

from __future__ import annotations

import os
from pathlib import Path
import socket
import stat
import tempfile
import threading
import time
from typing import BinaryIO, Callable

import access_policy
import access_protocol
import access_state


class BrokerError(RuntimeError):
    """The experimental endpoint could not be safely started or served."""


class _DeadlineReader:
    """Bound the entire request, including clients that send a byte at a time."""

    def __init__(self, connection, timeout):
        self.connection = connection
        self.deadline = time.monotonic() + timeout

    def read(self, size):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("request deadline exceeded")
        self.connection.settimeout(remaining)
        return self.connection.recv(size)


class AccessBroker:
    """Bind one fixed socket and dispatch only authorized framed requests.

    ``network_profile_for_instance`` receives only this broker's trusted
    instance name. Its returned profile is never read from the request.
    ``operation_handler`` receives a validated request dict, the authorized URL,
    and an anonymous binary payload file. It returns ``(result, response_bytes)``.
    The handler is injected and must implement one named capability only; this
    core does not accept a command, path, URL, or executable from the wire.
    """

    def __init__(self, runtime_dir: str | os.PathLike, instance: str,
                 state: access_state.AccessState,
                 network_profile_for_instance: Callable[[str], str],
                 operation_handler: Callable[[dict, str, BinaryIO], tuple[object, bytes]],
                 *, client_timeout: float = 5.0):
        try:
            access_policy.compile_policy({
                "version": 2, "instance": instance, "enabled": False,
                "network": "restricted", "targets": {}, "operations": {},
            }, trusted_network_profile="restricted")
        except access_policy.PolicyError as exc:
            raise BrokerError("invalid broker instance") from exc
        if not isinstance(state, access_state.AccessState):
            raise BrokerError("invalid broker state provider")
        if not callable(network_profile_for_instance) or not callable(operation_handler):
            raise BrokerError("broker callbacks must be callable")
        if isinstance(client_timeout, bool) or not isinstance(client_timeout, (int, float)) or client_timeout <= 0:
            raise BrokerError("client timeout must be positive")
        self.instance = instance
        self.runtime_dir = Path(runtime_dir)
        self.state = state
        self.network_profile_for_instance = network_profile_for_instance
        self.operation_handler = operation_handler
        self.client_timeout = float(client_timeout)
        self.socket_path = self.runtime_dir / "crowsl-access" / instance / "access.sock"
        if len(os.fsencode(self.socket_path)) >= 104:
            raise BrokerError("per-instance socket path is too long")
        self._listener: socket.socket | None = None
        self._socket_identity: tuple[int, int] | None = None
        self._stopping = threading.Event()

    @staticmethod
    def _private_directory(path: Path, *, create: bool) -> None:
        if path.is_symlink():
            raise BrokerError("broker socket directory must not be a symlink")
        if create:
            try:
                path.mkdir(mode=0o700)
            except FileExistsError:
                pass
        try:
            info = path.stat(follow_symlinks=False)
        except OSError as exc:
            raise BrokerError("broker socket directory is unavailable") from exc
        if not stat.S_ISDIR(info.st_mode):
            raise BrokerError("broker socket path component is not a directory")
        if os.name != "nt" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
            raise BrokerError("broker socket directories must be private to the current user")

    def start(self) -> Path:
        """Create and bind the fixed private per-instance AF_UNIX endpoint."""
        if self._listener is not None:
            raise BrokerError("broker endpoint is already started")
        if not hasattr(socket, "AF_UNIX"):
            raise BrokerError("Unix domain sockets are unavailable")
        self._private_directory(self.runtime_dir, create=False)
        path = self.socket_path
        self._private_directory(path.parent.parent, create=True)
        self._private_directory(path.parent, create=True)
        if path.exists() or path.is_symlink():
            raise BrokerError("broker endpoint path already exists")
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        bound_identity = None
        try:
            listener.bind(str(path))
            bound = path.stat(follow_symlinks=False)
            if stat.S_ISSOCK(bound.st_mode):
                bound_identity = (bound.st_dev, bound.st_ino)
            os.chmod(path, 0o600)
            listener.listen(16)
            listener.settimeout(0.2)
            info = path.stat(follow_symlinks=False)
            if not stat.S_ISSOCK(info.st_mode):
                raise BrokerError("broker endpoint is not a socket")
            self._socket_identity = (info.st_dev, info.st_ino)
            self._listener = listener
            self._stopping.clear()
            return path
        except BaseException:
            listener.close()
            if bound_identity is not None:
                try:
                    info = path.stat(follow_symlinks=False)
                    if stat.S_ISSOCK(info.st_mode) and (info.st_dev, info.st_ino) == bound_identity:
                        path.unlink()
                except OSError:
                    pass
            raise

    def serve_forever(self) -> None:
        """Serve requests until :meth:`close` is called."""
        if self._listener is None:
            raise BrokerError("broker endpoint is not started")
        while not self._stopping.is_set():
            try:
                connection, _ = self._listener.accept()
            except socket.timeout:
                continue
            except OSError:
                if self._stopping.is_set():
                    return
                raise
            with connection:
                self._serve_connection(connection)

    def close(self) -> None:
        """Stop accepting requests and remove only this broker's own socket."""
        self._stopping.set()
        listener, self._listener = self._listener, None
        if listener is not None:
            listener.close()
        identity = self._socket_identity
        self._socket_identity = None
        if identity is not None:
            try:
                info = self.socket_path.stat(follow_symlinks=False)
                if stat.S_ISSOCK(info.st_mode) and (info.st_dev, info.st_ino) == identity:
                    self.socket_path.unlink()
            except FileNotFoundError:
                pass

    def _serve_connection(self, connection: socket.socket) -> None:
        connection.settimeout(self.client_timeout)
        request_id = "invalid"
        try:
            with tempfile.TemporaryFile("w+b") as payload:
                request = access_protocol.read_request_frame(
                    _DeadlineReader(connection, self.client_timeout), payload)
                request_id = request["id"]
                try:
                    profile = self.network_profile_for_instance(self.instance)
                    snapshot = self.state.load_active(self.instance,
                                                      trusted_network_profile=profile)
                    target_url = access_policy.authorize(
                        snapshot,
                        trusted_instance=self.instance,
                        trusted_network_profile=profile,
                        operation=request["operation"],
                        target=request["target"],
                        ref=request.get("ref"),
                    )
                except Exception:
                    self._send(connection, request_id,
                               error={"code": "access_denied", "message": "Access denied"})
                    return
                payload.seek(0)
                connection.settimeout(self.client_timeout)
                try:
                    # Attach the socket's trusted instance identity for handlers
                    # that resolve paths from CroWSL state. Never trust a caller
                    # supplied instance name on the wire.
                    handler_request = {**request, "instance": self.instance}
                    result, response_payload = self.operation_handler(handler_request, target_url, payload)
                    response = access_protocol.build_response(request_id, result=result,
                                                              payload=response_payload)
                except Exception:
                    response = access_protocol.build_response(
                        request_id,
                        error={"code": "operation_failed", "message": "Operation failed"},
                    )
                connection.sendall(response)
        except (access_protocol.ProtocolError, OSError, TimeoutError):
            self._send(connection, request_id,
                       error={"code": "invalid_request", "message": "Request rejected"})

    @staticmethod
    def _send(connection: socket.socket, request_id: str, *, error: dict) -> None:
        try:
            connection.sendall(access_protocol.build_response(request_id, error=error))
        except (OSError, access_protocol.ProtocolError):
            pass
