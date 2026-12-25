#!/usr/bin/env python3
"""Loopback-only raw UI transport to one fixed instance Unix socket."""
import argparse
import asyncio
import http.client
import os
from pathlib import Path
import signal
import socket
import stat
import sys
import time

from policy import name
from readiness import application_ready


def socket_failure(error):
    if isinstance(error, FileNotFoundError):
        return 'missing'
    if isinstance(error, ConnectionRefusedError):
        return 'refused'
    if isinstance(error, TimeoutError):
        return 'timeout'
    return 'unavailable'


class UpstreamStatus:
    def __init__(self, instance):
        self.instance = instance
        self.reason = None
        self.last_report = 0

    def failed(self, error):
        reason = socket_failure(error)
        now = time.monotonic()
        if reason != self.reason or now - self.last_report >= 60:
            print(f'CroWSL UI {self.instance}: upstream socket {reason}', file=sys.stderr, flush=True)
            self.last_report = now
        self.reason = reason

    def connected(self):
        if self.reason is not None:
            print(f'CroWSL UI {self.instance}: upstream socket recovered', file=sys.stderr, flush=True)
            self.reason = None


async def pump(reader, writer):
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
        if writer.can_write_eof():
            writer.write_eof()
            await writer.drain()
    except (ConnectionError, OSError):
        pass


async def close_writer(writer):
    writer.close()
    try:
        await asyncio.wait_for(writer.wait_closed(), 1)
    except (OSError, asyncio.TimeoutError):
        writer.transport.abort()


async def forward(reader, writer, endpoint, status=None):
    upstream = None
    try:
        upstream_reader, upstream = await asyncio.wait_for(asyncio.open_unix_connection(str(endpoint)), 5)
        if status:
            status.connected()
        tasks = [asyncio.create_task(pump(reader, upstream)), asyncio.create_task(pump(upstream_reader, writer))]
        try:
            await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
    except (OSError, asyncio.TimeoutError) as error:
        if upstream is None and status:
            status.failed(error)
    finally:
        if upstream:
            await close_writer(upstream)
        await close_writer(writer)


def endpoint(instance, preview=False):
    kind = 'preview' if preview else 'ui'
    sock = 'preview.sock' if preview else 'ui.sock'
    return Path(os.environ['XDG_RUNTIME_DIR']) / 'crowsl' / kind / name(instance) / sock


def check_browser_path(instance, variant, port):
    listener_ok = upstream_ok = False
    try:
        with socket.create_connection(('127.0.0.1', port), timeout=2):
            listener_ok = True
        print('PASS WebUI loopback listener accepts connections')
    except OSError as error:
        print(f'FAIL WebUI loopback listener {socket_failure(error)}')
    try:
        target = endpoint(instance)
        if not stat.S_ISSOCK(target.stat().st_mode):
            print('FAIL WebUI upstream path is not a Unix socket')
        else:
            with socket.socket(socket.AF_UNIX) as upstream:
                upstream.settimeout(2)
                upstream.connect(str(target))
            upstream_ok = True
            print('PASS WebUI upstream socket accepts connections')
    except KeyError:
        print('FAIL WebUI runtime directory is unavailable')
    except OSError as error:
        print(f'FAIL WebUI upstream socket {socket_failure(error)}')
    if not (listener_ok and upstream_ok):
        print('SKIP WebUI application API (transport unavailable)')
        return 1
    try:
        if application_ready(instance, variant, port, 2):
            print('PASS WebUI application API responds through the loopback listener')
            return 0
    except (OSError, http.client.HTTPException, ValueError):
        pass
    print('FAIL WebUI application API did not return a ready response')
    return 1


def check_preview_path(instance, port):
    try:
        with socket.create_connection(('127.0.0.1', port), timeout=2):
            print('PASS preview listener: configured WSL loopback port accepts connections')
    except OSError as error:
        print(f'FAIL preview listener {socket_failure(error)}')
        return 1
    try:
        target = endpoint(instance, True)
        if not stat.S_ISSOCK(target.stat().st_mode):
            print('FAIL preview upstream path is not a Unix socket')
            return 1
        with socket.socket(socket.AF_UNIX) as upstream:
            upstream.settimeout(2)
            upstream.connect(str(target))
        print('PASS preview socket: instance upstream accepts connections (listener-to-socket forwarding not verified)')
        return 0
    except (KeyError, OSError) as error:
        print(f'FAIL preview upstream socket {socket_failure(error)}')
        return 1


async def serve(instance, port, preview=False):
    target = endpoint(instance, preview)
    status = UpstreamStatus(('preview ' if preview else 'UI ') + instance)
    clients = set()
    def connect(reader, writer):
        task = asyncio.create_task(forward(reader, writer, target, status))
        clients.add(task)
        task.add_done_callback(clients.discard)
    server = await asyncio.start_server(connect, '127.0.0.1', port, family=socket.AF_INET)
    try:
        # serve_forever() may itself wait for clients when cancelled.
        await asyncio.Future()
    finally:
        server.close()
        # On recent Python versions wait_closed also waits for active clients.
        # Cancel them first, or a browser WebSocket can block shutdown forever.
        pending = tuple(clients)
        for client in pending:
            client.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        await server.wait_closed()


async def run(instance, port, prepare_pi_web=False, preview=False):
    loop = asyncio.get_running_loop()
    loop.add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
    try:
        if prepare_pi_web:
            from pi_web import prepare_workspace
            await asyncio.to_thread(prepare_workspace, endpoint(instance))
        await serve(instance, port, preview)
    except asyncio.CancelledError:
        pass
    finally:
        loop.remove_signal_handler(signal.SIGTERM)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--instance', required=True, type=name)
    parser.add_argument('--port', required=True, type=int)
    parser.add_argument('--check', choices=('pi-web', 'paperclip'),
                        help='check the existing listener, socket and application API')
    parser.add_argument('--prepare-pi-web', action='store_true',
                        help='register /workspace only when Pi Web has no workspaces')
    parser.add_argument('--preview', action='store_true', help='forward the per-instance development preview socket')
    parser.add_argument('--check-preview', action='store_true', help='check preview listener and upstream socket')
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error('port must be between 1 and 65535')
    if args.check:
        return check_browser_path(args.instance, args.check, args.port)
    if args.check_preview:
        return check_preview_path(args.instance, args.port)
    try:
        asyncio.run(run(args.instance, args.port, args.prepare_pi_web, args.preview))
    except (OSError, KeyError, ValueError) as error:
        print(f'UI transport unavailable (check runtime socket, loopback port and workspace API): {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
