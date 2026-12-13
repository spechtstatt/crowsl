import asyncio
import contextlib
import io
import json
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'network'))
import proxy


class ProxyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.servers = []
        self.output = io.StringIO()
        self.capture = contextlib.redirect_stdout(self.output)
        self.capture.__enter__()
        self.addCleanup(self.capture.__exit__, None, None, None)

    async def asyncTearDown(self):
        for server in self.servers:
            server.close()
        await asyncio.gather(*(server.wait_closed() for server in self.servers))
        await asyncio.sleep(0)

    async def fixture(self, instance='one', rules=('allowed.example',)):
        endpoint = self.directory / instance / 'proxy.sock'
        self.servers.append(await proxy.listen(endpoint, rules, instance))
        return endpoint

    async def request(self, endpoint, target='allowed.example:443', extra=b''):
        reader, writer = await asyncio.open_unix_connection(str(endpoint))
        writer.write(b'CONNECT ' + target.encode() + b' HTTP/1.1\r\n' + extra + b'\r\n')
        await writer.drain()
        response = await asyncio.wait_for(reader.readuntil(b'\r\n\r\n'), 2)
        writer.close()
        await writer.wait_closed()
        await asyncio.sleep(0.01)
        return response

    def events(self):
        return [json.loads(line) for line in self.output.getvalue().splitlines()]

    async def test_socket_identity_and_domain_denial(self):
        first = await self.fixture('one')
        second = await self.fixture('two', ('other.example',))
        for endpoint in (first, second):
            self.assertIn(b'403', await self.request(endpoint, 'denied.example:443', b'X-Instance: forged\r\nAuthorization: topsecret\r\n'))
        self.assertEqual([e['instance'] for e in self.events()], ['one', 'two'])
        self.assertTrue(all(e['decision'] == 'DENY' for e in self.events()))
        self.assertNotIn('topsecret', self.output.getvalue())
        self.assertEqual(first.stat().st_mode & 0o777, 0o600)

    async def test_dns_failure_is_error(self):
        endpoint = await self.fixture()
        with patch.object(asyncio.get_running_loop(), 'getaddrinfo', side_effect=socket.gaierror()):
            self.assertIn(b'502', await self.request(endpoint))
        self.assertEqual(self.events()[0]['decision'], 'ERROR')
        self.assertEqual(self.events()[0]['reason'], 'dns_failure')

    async def test_private_address_denied(self):
        endpoint = await self.fixture()
        for address in ('127.0.0.1', '10.0.0.1', '169.254.169.254', '::1'):
            with patch.object(asyncio.get_running_loop(), 'getaddrinfo', return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, '', (address, 443))]):
                self.assertIn(b'403', await self.request(endpoint))
        self.assertTrue(all(e['reason'] == 'non_public_address' for e in self.events()))

    async def test_public_ip_is_pinned_and_tunnel_relays(self):
        async def echo(reader, writer):
            try:
                while data := await reader.read(100):
                    writer.write(data)
                    await writer.drain()
            finally:
                writer.close()
                await writer.wait_closed()
        upstream = await asyncio.start_server(echo, '127.0.0.1', 0)
        self.servers.append(upstream)
        port = upstream.sockets[0].getsockname()[1]
        original = asyncio.open_connection
        connected = []

        async def connect(host, requested_port):
            connected.append((host, requested_port))
            return await original('127.0.0.1', port)

        endpoint = await self.fixture()
        with patch.object(asyncio.get_running_loop(), 'getaddrinfo', return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('8.8.8.8', 443))]), patch.object(asyncio, 'open_connection', side_effect=connect):
            reader, writer = await asyncio.open_unix_connection(str(endpoint))
            writer.write(b'CONNECT allowed.example:443 HTTP/1.1\r\n\r\n')
            await writer.drain()
            self.assertIn(b'200', await reader.readuntil(b'\r\n\r\n'))
            writer.write(b'hello')
            await writer.drain()
            self.assertEqual(await reader.readexactly(5), b'hello')
            writer.close()
            await writer.wait_closed()
            await asyncio.sleep(0.01)
        self.assertEqual(connected, [('8.8.8.8', 443)])
        self.assertEqual(self.events()[0]['decision'], 'ALLOW')

    async def test_invalid_requests_no_echo(self):
        endpoint = await self.fixture()
        for target in ('127.0.0.1:443', '*.example.com:443', 'allowed.example:80', 'SECRET@allowed.example:443'):
            self.assertIn(b'400', await self.request(endpoint, target))
        self.assertNotIn('SECRET', self.output.getvalue())

    async def test_restart_loads_prepared_snapshot_and_legacy_socket(self):
        import os
        import policy
        root = self.directory / 'app'
        legacy = root / 'config/network/presets'
        legacy.mkdir(parents=True)
        (legacy / 'openai.domains').write_text('allowed.example\n')
        user = self.directory / 'config'
        runtime = self.directory / 'runtime'
        async def start():
            task = asyncio.create_task(proxy.main())
            endpoint = runtime / 'crowsl/proxy/one/proxy.sock'
            for _ in range(100):
                if endpoint.exists():
                    await asyncio.sleep(0.01)
                    return task, endpoint
                if task.done():
                    await task
                await asyncio.sleep(0.01)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            self.fail('Proxy did not start')
        with patch.multiple(policy, ROOT=root, USER=user), patch.dict(os.environ, {'XDG_RUNTIME_DIR': str(runtime)}):
            policy.prepare('one', 'pi', 'openai')
            task, endpoint = await start()
            try:
                self.assertTrue((runtime / 'crowsl-proxy/openai/proxy.sock').exists())
                self.assertFalse(policy.show('one')['pending'])
                (legacy / 'openai.domains').write_text('new.example\n')
                policy.prepare('one', 'pi', 'openai', approve=True)
                self.assertTrue(policy.show('one')['pending'])
                self.assertIn(b'403', await self.request(endpoint, 'new.example:443'))
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            endpoint.unlink(missing_ok=True)
            task, endpoint = await start()
            try:
                self.assertFalse(policy.show('one')['pending'])
                self.assertIn(b'403', await self.request(endpoint, 'allowed.example:443'))
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
