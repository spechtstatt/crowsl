"""Startup probes are bounded and distinguish application readiness from ports."""
import http.client
import http.server
import os
import json
from pathlib import Path
import subprocess
import sys
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'network'))
import readiness


class ReadinessTests(unittest.TestCase):
    def test_http_probes_require_application_payload(self):
        for variant, payload, status, expected in (
            ('paperclip', {'status': 'ok'}, 200, True),
            ('paperclip', {'status': 'starting'}, 200, False),
            ('paperclip', {'status': 'ok'}, 503, False),
            ('paperclip', {'workspaces': []}, 200, False),
            ('pi-web', {'workspaces': []}, 200, True),
            ('pi-web', {'workspaces': None}, 200, True),
            ('pi-web', {'workspaces': 'invalid'}, 200, False),
            ('pi-web', {}, 200, False),
            ('pi-web', [], 200, False),
        ):
            with self.subTest(variant=variant, payload=payload, status=status), \
                    patch.object(readiness.http.client, 'HTTPConnection') as http:
                connection = http.return_value
                response = connection.getresponse.return_value
                response.status = status
                response.read.return_value = json.dumps(payload).encode()
                if variant == 'pi-web':
                    providers_response = Mock(status=200)
                    providers_response.read.return_value = b'{"providers":[{"id":"openai","configured":false}]}'
                    connection.getresponse.side_effect = [providers_response, response]
                self.assertEqual(readiness.application_ready('dev', variant, 12345, 2), expected)
                http.assert_called_with('127.0.0.1', 12345, timeout=2)
                expected_paths = (['/api/health'] if variant == 'paperclip' else
                                  ['/api/auth/providers', '/api/workspaces'])
                self.assertEqual([call.args[1] for call in connection.request.call_args_list], expected_paths)
                self.assertEqual(connection.close.call_count, len(expected_paths))

    def test_agegr_provider_listing_is_readiness_without_legacy_route(self):
        payload = {'providers': [], 'oauthProviders': [], 'apiKeyProviders': [], 'providerNames': {}}
        with patch.object(readiness.http.client, 'HTTPConnection') as http:
            connection = http.return_value
            response = connection.getresponse.return_value
            response.status = 200
            response.read.return_value = json.dumps(payload).encode()
            self.assertTrue(readiness.application_ready('dev', 'pi-web', 12345, 2))
            connection.request.assert_called_once_with('GET', '/api/auth/providers')
            connection.close.assert_called_once()

    def test_real_http_ignores_proxy_and_checks_health_payload(self):
        requests = []
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                requests.append(self.path)
                body = b'{"status":"ok"}'
                self.send_response(200)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with patch.dict(os.environ, {'HTTP_PROXY': 'http://127.0.0.1:1',
                                         'http_proxy': 'http://127.0.0.1:1', 'NO_PROXY': '',
                                         'no_proxy': ''}):
                self.assertTrue(readiness.application_ready('dev', 'paperclip',
                                                            server.server_port, 2))
            self.assertEqual(requests, ['/api/health'])
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_terminal_checks_executable_without_launching_pi(self):
        with patch.object(readiness, 'command', return_value=Mock(returncode=0)) as command:
            self.assertTrue(readiness.application_ready('dev', 'pi', None, 2))
            command.assert_called_once_with(['podman', 'exec', 'crowsl-dev',
                                            'sh', '-c', 'command -v pi >/dev/null'], 2)

    def test_failed_or_stopped_service_returns_early(self):
        for state in ('failed', 'inactive', 'deactivating'):
            with self.subTest(state=state), \
                    patch.object(readiness, 'command', return_value=Mock(stdout=state)), \
                    patch.object(readiness, 'application_ready') as probe:
                self.assertEqual(readiness.wait_ready('dev', 'paperclip', 3100), 2)
                probe.assert_not_called()

    def test_wait_retries_until_ready(self):
        with patch.object(readiness, 'command', return_value=Mock(stdout='active', returncode=0)), \
                patch.object(readiness, 'application_ready', side_effect=[False, True]) as probe, \
                patch.object(readiness.time, 'sleep'):
            self.assertEqual(readiness.wait_ready('dev', 'paperclip', 3100), 0)
            self.assertEqual(probe.call_count, 2)

    def test_timeout_and_retryable_errors_are_bounded(self):
        for error in (OSError(), http.client.HTTPException(), ValueError(),
                      subprocess.TimeoutExpired('probe', 2)):
            now = [0]
            def sleep(seconds):
                now[0] += seconds
            with self.subTest(error=error), \
                    patch.object(readiness, 'command', side_effect=error), \
                    patch.object(readiness.time, 'monotonic', side_effect=lambda: now[0]), \
                    patch.object(readiness.time, 'sleep', side_effect=sleep):
                self.assertEqual(readiness.wait_ready('dev', 'pi', timeout=3), 1)
                self.assertEqual(now[0], 3)

    def test_activating_does_not_probe_application_yet(self):
        with patch.object(readiness, 'command', side_effect=[Mock(stdout='activating', returncode=0),
                                                           Mock(stdout='active', returncode=0)]), \
                patch.object(readiness, 'application_ready', return_value=True) as probe, \
                patch.object(readiness.time, 'sleep'):
            self.assertEqual(readiness.wait_ready('dev', 'pi'), 0)
            probe.assert_called_once()

    def test_keyboard_interrupt_does_not_stop_instance(self):
        with patch.object(sys, 'argv', ['readiness', '--instance', 'dev', '--variant', 'pi']), \
                patch.object(readiness, 'wait_ready', side_effect=KeyboardInterrupt), \
                patch('builtins.print') as output:
            self.assertEqual(readiness.main(), 130)
            self.assertIn('has not been stopped', output.call_args.args[0])
