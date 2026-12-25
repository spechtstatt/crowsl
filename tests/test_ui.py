import asyncio
from contextlib import redirect_stderr
import http.server
import io
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'network'))
import ui


class UiTests(unittest.IsolatedAsyncioTestCase):
    def test_preview_endpoint_is_per_instance_and_separate_from_bundled_ui(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {'XDG_RUNTIME_DIR': directory}):
            self.assertEqual(ui.endpoint('dev'), Path(directory) / 'crowsl/ui/dev/ui.sock')
            self.assertEqual(ui.endpoint('dev', True), Path(directory) / 'crowsl/preview/dev/preview.sock')
            self.assertNotEqual(ui.endpoint('dev'), ui.endpoint('dev', True))

    def test_upstream_status_reports_first_different_and_recovered_state(self):
        now = [10.0]
        output = io.StringIO()
        with patch.object(ui.time, 'monotonic', side_effect=lambda: now[0]), \
                redirect_stderr(output):
            status = ui.UpstreamStatus('dev')
            status.failed(FileNotFoundError('missing socket'))
            status.failed(ConnectionRefusedError('refused'))
            status.failed(OSError('generic transport error'))
            status.connected()

        logs = output.getvalue().lower()
        self.assertIn('dev', logs)
        self.assertIn('missing', logs)
        self.assertIn('refused', logs)
        self.assertIn('unavailable', logs)
        self.assertIn('recovered', logs)

    def test_upstream_status_throttles_repeated_reason_for_sixty_seconds(self):
        now = [0.0]
        output = io.StringIO()
        secret = 'GET /private?token=do-not-log HTTP/1.1'
        with patch.object(ui.time, 'monotonic', side_effect=lambda: now[0]), \
                redirect_stderr(output):
            status = ui.UpstreamStatus('dev')
            status.failed(TimeoutError(secret))
            status.failed(TimeoutError(secret))
            now[0] = 59.9
            status.failed(TimeoutError(secret))
            self.assertEqual(output.getvalue().lower().count('timeout'), 1)
            now[0] = 60.0
            status.failed(TimeoutError(secret))

        logs = output.getvalue().lower()
        self.assertEqual(logs.count('timeout'), 2)
        self.assertNotIn(secret.lower(), logs)
        self.assertNotIn('do-not-log', logs)

    def test_browser_path_requires_transport_and_ready_application(self):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header('Content-Length', str(len(b'{"status":"ok"}')))
                self.end_headers()
                self.wfile.write(b'{"status":"ok"}')

            def log_message(self, *_args):
                pass

        with tempfile.TemporaryDirectory() as directory, \
                patch.dict(os.environ, {'XDG_RUNTIME_DIR': directory}):
            endpoint = ui.endpoint('dev')
            endpoint.parent.mkdir(parents=True)
            upstream = socket.socket(socket.AF_UNIX)
            upstream.bind(str(endpoint))
            upstream.listen(1)
            server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with patch.dict(os.environ, {'HTTP_PROXY': 'http://127.0.0.1:1',
                                             'http_proxy': 'http://127.0.0.1:1',
                                             'NO_PROXY': '', 'no_proxy': ''}), \
                        patch('sys.stdout', new_callable=io.StringIO) as output:
                    self.assertEqual(ui.check_browser_path('dev', 'paperclip', server.server_port), 0)
                self.assertIn('PASS WebUI application API', output.getvalue())
                endpoint.unlink()
                with patch('sys.stdout', new_callable=io.StringIO) as output:
                    self.assertEqual(ui.check_browser_path('dev', 'paperclip', server.server_port), 1)
                self.assertIn('PASS WebUI loopback listener', output.getvalue())
                self.assertIn('FAIL WebUI upstream socket missing', output.getvalue())
                self.assertIn('SKIP WebUI application API', output.getvalue())
            finally:
                server.shutdown()
                server.server_close()
                thread.join()
                upstream.close()

    async def test_loopback_fixed_unix_target_and_raw_websocket_bytes(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {'XDG_RUNTIME_DIR': directory}):
            endpoint = ui.endpoint('one')
            endpoint.parent.mkdir(parents=True)
            messages = []
            async def upstream(reader, writer):
                data = await reader.readuntil(b'\r\n\r\n')
                messages.append(data)
                writer.write(b'HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n\r\n')
                await writer.drain()
                data = await reader.readexactly(4)
                writer.write(data)
                await writer.drain()
                writer.close()
                await writer.wait_closed()
            unix = await asyncio.start_unix_server(upstream, str(endpoint))
            original = asyncio.start_server
            ready = asyncio.Event()
            address = []
            async def start(callback, host, port, **kwargs):
                server = await original(callback, host, port, **kwargs)
                address.extend(server.sockets[0].getsockname())
                self.assertEqual(host, '127.0.0.1')
                ready.set()
                return server
            task = None
            try:
                with patch.object(ui.asyncio, 'start_server', side_effect=start):
                    task = asyncio.create_task(ui.serve('one', 0))
                    await asyncio.wait_for(ready.wait(), 2)
                    reader, writer = await asyncio.open_connection('127.0.0.1', address[1])
                    request = b'GET /ws HTTP/1.1\r\nHost: arbitrary.example\r\nUpgrade: websocket\r\n\r\n'
                    writer.write(request)
                    await writer.drain()
                    self.assertIn(b'101', await reader.readuntil(b'\r\n\r\n'))
                    writer.write(b'\x82\x02hi')
                    await writer.drain()
                    self.assertEqual(await reader.readexactly(4), b'\x82\x02hi')
                    writer.close()
                    await writer.wait_closed()
                    self.assertEqual(messages, [request])
            finally:
                if task:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                unix.close()
                await unix.wait_closed()

    async def test_preview_forwards_websocket_upgrade_through_its_own_loopback_listener(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {'XDG_RUNTIME_DIR': directory}):
            target = ui.endpoint('preview-websocket', True)
            target.parent.mkdir(parents=True)
            received = []
            async def upstream(reader, writer):
                received.append(await reader.readuntil(b'\r\n\r\n'))
                writer.write(b'HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n\r\n')
                await writer.drain()
                frame = await reader.readexactly(4)
                received.append(frame)
                writer.write(frame)
                await writer.drain()
                writer.close()
                await writer.wait_closed()
            unix = await asyncio.start_unix_server(upstream, str(target))
            original = asyncio.start_server
            ready = asyncio.Event()
            host_port = []
            async def start(callback, host, port, **kwargs):
                self.assertEqual(host, '127.0.0.1')
                server = await original(callback, host, port, **kwargs)
                host_port.append(server.sockets[0].getsockname()[1])
                ready.set()
                return server
            task = None
            try:
                with patch.object(ui.asyncio, 'start_server', side_effect=start):
                    task = asyncio.create_task(ui.serve('preview-websocket', 0, preview=True))
                    await asyncio.wait_for(ready.wait(), 2)
                    reader, writer = await asyncio.open_connection('127.0.0.1', host_port[0])
                    request = b'GET /hot-reload HTTP/1.1\r\nConnection: Upgrade\r\nUpgrade: websocket\r\n\r\n'
                    writer.write(request)
                    await writer.drain()
                    self.assertIn(b'101 Switching Protocols', await reader.readuntil(b'\r\n\r\n'))
                    frame = b'\x82\x02ok'
                    writer.write(frame)
                    await writer.drain()
                    self.assertEqual(await reader.readexactly(len(frame)), frame)
                    self.assertEqual(received, [request, frame])
                    writer.close()
                    await writer.wait_closed()
            finally:
                if task:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                unix.close()
                await unix.wait_closed()

    async def test_missing_instance_fails_closed_and_name_validation(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {'XDG_RUNTIME_DIR': directory}):
            with self.assertRaises(ValueError):
                ui.endpoint('../escape')
            server = await asyncio.start_server(lambda r, w: ui.forward(r, w, ui.endpoint('missing')), '127.0.0.1', 0)
            try:
                reader, writer = await asyncio.open_connection('127.0.0.1', server.sockets[0].getsockname()[1])
                self.assertEqual(await asyncio.wait_for(reader.read(), 2), b'')
                writer.close()
                await writer.wait_closed()
            finally:
                server.close()
                await server.wait_closed()

    async def test_cancel_live_forward_closes_upstream_without_hanging(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'ui.sock'
            connected = asyncio.Event()
            closed = asyncio.Event()
            tasks = []
            async def upstream(reader, writer):
                connected.set()
                try:
                    await reader.read()
                finally:
                    writer.close()
                    await writer.wait_closed()
                    closed.set()
            def incoming(reader, writer):
                tasks.append(asyncio.create_task(ui.forward(reader, writer, target)))
            unix = await asyncio.start_unix_server(upstream, str(target))
            tcp = await asyncio.start_server(incoming, '127.0.0.1', 0)
            writer = None
            try:
                reader, writer = await asyncio.open_connection('127.0.0.1', tcp.sockets[0].getsockname()[1])
                await asyncio.wait_for(connected.wait(), 2)
                tasks[0].cancel()
                await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 2)
                await asyncio.wait_for(closed.wait(), 2)
                self.assertEqual(await asyncio.wait_for(reader.read(), 2), b'')
            finally:
                if writer:
                    writer.close()
                    await writer.wait_closed()
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                tcp.close()
                unix.close()
                await asyncio.gather(tcp.wait_closed(), unix.wait_closed())

    async def test_server_shutdown_with_open_connection(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {'XDG_RUNTIME_DIR': directory}):
            target = ui.endpoint('one')
            target.parent.mkdir(parents=True)
            connected = asyncio.Event()
            upstream_closed = asyncio.Event()
            ready = asyncio.Event()
            address = []

            async def upstream(reader, writer):
                connected.set()
                try:
                    await reader.read()
                finally:
                    writer.close()
                    await writer.wait_closed()
                    upstream_closed.set()

            original = asyncio.start_server
            async def start(callback, host, port, **kwargs):
                server = await original(callback, host, port, **kwargs)
                address.extend(server.sockets[0].getsockname())
                ready.set()
                return server

            unix = await asyncio.start_unix_server(upstream, str(target))
            writer = None
            task = None
            try:
                with patch.object(ui.asyncio, 'start_server', side_effect=start):
                    task = asyncio.create_task(ui.serve('one', 0))
                    await asyncio.wait_for(ready.wait(), 2)
                    reader, writer = await asyncio.open_connection('127.0.0.1', address[1])
                    await asyncio.wait_for(connected.wait(), 2)
                    task.cancel()
                    await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 3)
                    await asyncio.wait_for(upstream_closed.wait(), 2)
                    self.assertEqual(await asyncio.wait_for(reader.read(), 2), b'')
            finally:
                if writer:
                    writer.close()
                    await writer.wait_closed()
                if task and not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                unix.close()
                await unix.wait_closed()

    async def test_stalled_writer_close_is_bounded(self):
        from unittest.mock import AsyncMock, Mock
        writer = Mock()
        async def stalled():
            await asyncio.Event().wait()
        writer.wait_closed = AsyncMock(side_effect=stalled)
        await asyncio.wait_for(ui.close_writer(writer), 2)
        writer.transport.abort.assert_called_once()
