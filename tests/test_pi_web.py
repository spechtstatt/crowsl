"""First-use registration preserves application-owned persistent state."""
import asyncio
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'network'))
import pi_web


class PreparationTests(unittest.TestCase):
    def test_empty_workspace_registration_is_repeatable(self):
        for empty in ([], None):
            with self.subTest(empty=empty), patch.object(pi_web, 'request', side_effect=[
                {'workspaces': empty}, {'id': 'one'}, {'workspaces': [{'id': 'one'}]},
            ]) as request:
                pi_web.prepare_workspace('/fixed/socket')
                pi_web.prepare_workspace('/fixed/socket')
                self.assertEqual(request.call_count, 3)
                self.assertEqual(request.call_args_list[1].args,
                                 ('/fixed/socket', 'POST', '/api/workspaces/open', {'path': '/workspace'}))

    def test_existing_workspace_is_not_changed(self):
        with patch.object(pi_web, 'request', return_value={'workspaces': [{'path': '/other'}]}) as request:
            pi_web.prepare_workspace('/fixed/socket')
            request.assert_called_once_with('/fixed/socket', 'GET', '/api/workspaces')

    def test_readiness_retry_and_failure_are_bounded(self):
        with patch.object(pi_web, 'request', side_effect=OSError('not ready')) as request, \
             patch.object(pi_web.time, 'sleep'):
            with self.assertRaises(OSError):
                pi_web.prepare_workspace('/fixed/socket')
            self.assertEqual(request.call_count, 30)

    def test_readiness_recovers_without_duplicate_registration(self):
        with patch.object(pi_web, 'request', side_effect=[
            OSError('starting'), {'workspaces': []}, {'id': 'one'},
        ]) as request, patch.object(pi_web.time, 'sleep') as sleep:
            pi_web.prepare_workspace('/fixed/socket')
            self.assertEqual(request.call_count, 3)
            sleep.assert_called_once_with(1)

    def test_invalid_response_does_not_register_workspace(self):
        for listing in ({}, [], {'workspaces': 'invalid'}):
            with patch.object(pi_web, 'request', return_value=listing) as request:
                with self.assertRaises(ValueError):
                    pi_web.prepare_workspace('/fixed/socket')
                self.assertEqual(request.call_count, 1)


class ApiTransportTests(unittest.IsolatedAsyncioTestCase):
    async def test_api_uses_unix_socket_and_checks_http_status(self):
        with tempfile.TemporaryDirectory() as directory:
            endpoint = Path(directory) / 'ui.sock'
            requests = []
            status = 200

            async def handle(reader, writer):
                headers = await reader.readuntil(b'\r\n\r\n')
                requests.append(headers)
                length = next(int(line.split(b':')[1]) for line in headers.split(b'\r\n')
                              if line.lower().startswith(b'content-length:'))
                requests.append(await reader.readexactly(length))
                body = b'{"id":"one"}'
                writer.write(f'HTTP/1.1 {status} Result\r\nContent-Length: {len(body)}\r\n\r\n'.encode() + body)
                await writer.drain()
                writer.close()
                await writer.wait_closed()

            server = await asyncio.start_unix_server(handle, str(endpoint))
            try:
                result = await asyncio.to_thread(pi_web.request, endpoint, 'POST',
                                                 '/api/workspaces/open', {'path': '/workspace'})
                self.assertEqual(result, {'id': 'one'})
                self.assertIn(b'POST /api/workspaces/open HTTP/1.1', requests[0])
                self.assertEqual(json.loads(requests[1]), {'path': '/workspace'})
                status = 500
                with self.assertRaises(ValueError):
                    await asyncio.to_thread(pi_web.request, endpoint, 'POST', '/api/workspaces/open', {})
            finally:
                server.close()
                await server.wait_closed()
