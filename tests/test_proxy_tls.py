"""Real local TLS handshakes through CONNECT; only DNS/connect routing is mocked.

This verifies Python TLS trust semantics, not a live WSL/container/Windows setup.
The production proxy's public-address enforcement is unchanged.
"""
import asyncio
import contextlib
import io
import json
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'network'))
import proxy


@unittest.skipUnless(shutil.which('openssl'), 'openssl is needed for ephemeral TLS certificates')
class ProxyTlsTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.certificates = tempfile.TemporaryDirectory(prefix='crowsl-tls-')
        cls.addClassCleanup(cls.certificates.cleanup)
        cls.ca = Path(cls.certificates.name)
        commands = [
            ['req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1', '-keyout', 'root.key', '-out', 'root.crt', '-subj', '/CN=CroWSL temporary test root', '-addext', 'basicConstraints=critical,CA:TRUE', '-addext', 'keyUsage=critical,keyCertSign,cRLSign'],
            ['req', '-newkey', 'rsa:2048', '-nodes', '-keyout', 'server.key', '-out', 'server.csr', '-subj', '/CN=allowed.example.test'],
            ['x509', '-req', '-in', 'server.csr', '-CA', 'root.crt', '-CAkey', 'root.key', '-CAcreateserial', '-days', '1', '-out', 'server.crt', '-extfile', 'server.ext'],
        ]
        (cls.ca / 'server.ext').write_text('subjectAltName=DNS:allowed.example.test\nbasicConstraints=critical,CA:FALSE\nextendedKeyUsage=serverAuth\n')
        for command in commands:
            subprocess.run(['openssl', *command], cwd=cls.ca, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)

    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix='crowsl-tls-sockets-')
        self.addCleanup(self.directory.cleanup)
        self.proxy_tasks = []
        self.upstream_tasks = []
        self.writers = []
        self.connections = []
        self.requests = []
        self.output = io.StringIO()
        self.capture = contextlib.redirect_stdout(self.output)
        self.capture.__enter__()
        self.addCleanup(self.capture.__exit__, None, None, None)
        server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server_context.load_cert_chain(self.ca / 'server.crt', self.ca / 'server.key')

        async def https(reader, writer):
            # Upgrade the accepted TCP stream explicitly so expected rejected client
            # handshakes are caught here, not reported as unhandled loop errors.
            self.upstream_tasks.append(asyncio.current_task())
            try:
                await writer.start_tls(server_context, ssl_handshake_timeout=2)
                request = await asyncio.wait_for(reader.readuntil(b'\r\n\r\n'), 2)
                self.requests.append(request)
                writer.write(b'HTTP/1.1 200 OK\r\nContent-Length: 0\r\nConnection: close\r\n\r\n')
                await writer.drain()
            except (ssl.SSLError, ConnectionError, asyncio.IncompleteReadError):
                # Untrusted roots and hostname mismatches close during handshake.
                pass
            finally:
                writer.close()
                with contextlib.suppress(ssl.SSLError, ConnectionError):
                    await writer.wait_closed()

        self.https = await asyncio.start_server(https, '127.0.0.1', 0)
        port = self.https.sockets[0].getsockname()[1]
        original_connect = asyncio.open_connection

        async def test_route(host, requested_port):
            self.connections.append((host, requested_port))
            # The proxy must first resolve/filter/pin the public literal. Only this
            # fixture redirects that exact validated destination to local TLS.
            self.assertEqual((host, requested_port), ('8.8.8.8', 443))
            return await original_connect('127.0.0.1', port)

        loop = asyncio.get_running_loop()
        self.dns = patch.object(loop, 'getaddrinfo', return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('8.8.8.8', 443))])
        self.connect = patch.object(asyncio, 'open_connection', side_effect=test_route)
        self.dns.start()
        self.connect.start()
        self.addCleanup(self.dns.stop)
        self.addCleanup(self.connect.stop)
        self.endpoint = Path(self.directory.name) / 'proxy.sock'

        def connected(reader, writer):
            self.proxy_tasks.append(asyncio.create_task(proxy.handle(reader, writer, ['allowed.example.test'], 'tls-fixture')))
        self.unix = await asyncio.start_unix_server(connected, str(self.endpoint), limit=proxy.MAX_HEADER)

    async def asyncTearDown(self):
        self.unix.close()
        self.https.close()
        await asyncio.gather(self.unix.wait_closed(), self.https.wait_closed())
        for writer in self.writers:
            writer.close()
            with contextlib.suppress(ssl.SSLError, ConnectionError):
                await asyncio.wait_for(writer.wait_closed(), 2)
        # First allow EOF cleanup, then cancel any fixture task still waiting.
        tasks = self.proxy_tasks + self.upstream_tasks
        if tasks:
            _, pending = await asyncio.wait(tasks, timeout=2)
            for task in pending:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def tunnel(self, host='allowed.example.test'):
        reader, writer = await asyncio.open_unix_connection(str(self.endpoint))
        self.writers.append(writer)
        writer.write(f'CONNECT {host}:443 HTTP/1.1\r\n\r\n'.encode())
        await writer.drain()
        header = await asyncio.wait_for(reader.readuntil(b'\r\n\r\n'), 2)
        return reader, writer, header

    def trusted_context(self):
        return ssl.create_default_context(cafile=str(self.ca / 'root.crt'))

    async def test_trusted_root_allows_real_https_head(self):
        reader, writer, header = await self.tunnel()
        self.assertIn(b'200 Connection Established', header)
        await writer.start_tls(self.trusted_context(), server_hostname='allowed.example.test', ssl_handshake_timeout=2)
        writer.write(b'HEAD /health HTTP/1.1\r\nHost: allowed.example.test\r\nConnection: close\r\n\r\n')
        await writer.drain()
        response = await asyncio.wait_for(reader.readuntil(b'\r\n\r\n'), 2)
        self.assertTrue(response.startswith(b'HTTP/1.1 200 OK'))
        self.assertEqual(self.connections, [('8.8.8.8', 443)])
        self.assertTrue(self.requests[0].startswith(b'HEAD /health HTTP/1.1'))
        event = json.loads(self.output.getvalue().splitlines()[0])
        self.assertEqual((event['decision'], event['instance']), ('ALLOW', 'tls-fixture'))

    async def test_default_trust_rejects_temporary_root(self):
        _, writer, header = await self.tunnel()
        self.assertIn(b'200 Connection Established', header)
        with self.assertRaises(ssl.SSLCertVerificationError):
            await writer.start_tls(ssl.create_default_context(), server_hostname='allowed.example.test', ssl_handshake_timeout=2)
        self.assertEqual(self.requests, [])

    async def test_trusted_root_does_not_disable_hostname_verification(self):
        _, writer, header = await self.tunnel()
        self.assertIn(b'200 Connection Established', header)
        with self.assertRaises(ssl.SSLCertVerificationError) as raised:
            await writer.start_tls(self.trusted_context(), server_hostname='wrong.example.test', ssl_handshake_timeout=2)
        self.assertIn('Hostname mismatch', str(raised.exception))
        self.assertEqual(self.requests, [])

    async def test_denied_domain_never_attempts_upstream_tls(self):
        _, _, header = await self.tunnel('denied.example.test')
        self.assertIn(b'403 Forbidden', header)
        self.assertEqual(self.connections, [])
        self.assertEqual(self.requests, [])
        event = json.loads(self.output.getvalue().splitlines()[0])
        self.assertEqual((event['decision'], event['host']), ('DENY', 'denied.example.test'))
