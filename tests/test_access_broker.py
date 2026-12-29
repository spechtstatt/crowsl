import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'network'))
import access_broker
import access_policy
import access_protocol
import access_state
import access_service


class BrokerFixture(unittest.TestCase):
    def setUp(self):
        if not hasattr(socket, 'AF_UNIX'):
            self.skipTest('Unix domain sockets are unavailable')
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.runtime = root / 'runtime'
        self.runtime.mkdir(mode=0o700)
        self.state = access_state.AccessState(root / 'state')
        self.state.configure('dev', {
            'version': 2,
            'instance': 'dev',
            'enabled': True,
            'targets': {'origin': 'https://github.com/acme/widget.git',
                        'api': 'https://api.github.com'},
            'operations': {'git.fetch': ['origin'], 'git.push': ['origin'],
                           'rest.request': ['api']},
        })
        self.state.apply_configured('dev', trusted_network_profile='restricted')
        self.calls = []

        def handler(request, target_url, payload):
            self.calls.append((dict(request), target_url, payload.read()))
            return {'accepted': True}, b''

        self.profile = 'restricted'
        self.broker = access_broker.AccessBroker(
            self.runtime, 'dev', self.state,
            lambda instance: self.profile if instance == 'dev' else 'offline',
            handler, client_timeout=0.25)
        self.socket_path = self.broker.start()
        self.thread = threading.Thread(target=self.broker.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_broker)


    def stop_broker(self):
        if getattr(self, 'broker', None) is not None:
            self.broker.close()
        if getattr(self, 'thread', None) is not None:
            self.thread.join(1)

    def request(self, *, operation='git.fetch', target='origin', ref='refs/heads/main',
                payload=b'', extra=None):
        value = {'version': 3, 'id': 'req-1', 'operation': operation,
                 'target': target, 'ref': ref, 'payload_bytes': len(payload)}
        if operation == 'rest.request':
            value.pop('ref')
            value.update({'method': 'GET', 'path': 'repos/acme/app', 'target': 'api'})
        if operation == 'git.push':
            value['oid'] = 'a' * 40
        if extra:
            value.update(extra)
        return (json.dumps(value, separators=(',', ':')) + '\n').encode() + payload

    def call(self, frame, *, fragmented=False):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(2)
            client.connect(str(self.socket_path))
            if fragmented:
                for offset in range(0, len(frame), 3):
                    client.sendall(frame[offset:offset + 3])
                    time.sleep(0.001)
            else:
                client.sendall(frame)
            response = bytearray()
            while b'\n' not in response:
                response.extend(client.recv(1024))
            header, remainder = bytes(response).split(b'\n', 1)
            value = json.loads(header)
            while len(remainder) < value['payload_bytes']:
                chunk = client.recv(value['payload_bytes'] - len(remainder))
                if not chunk:
                    break
                remainder += chunk
            return value, remainder

    def test_endpoint_is_fixed_private_instance_socket(self):
        self.assertEqual(self.socket_path, self.runtime / 'crowsl-access/dev/access.sock')
        self.assertTrue(self.socket_path.is_socket())
        if os.name != 'nt':
            self.assertEqual(self.socket_path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(self.socket_path.parent.stat().st_mode & 0o777, 0o700)
            self.assertEqual(self.socket_path.parent.parent.stat().st_mode & 0o777, 0o700)

    def test_group_accessible_runtime_is_rejected(self):
        runtime = Path(self.temp.name) / 'shared-runtime'
        runtime.mkdir(mode=0o775)
        if os.name != 'nt':
            runtime.chmod(0o775)
        broker = access_broker.AccessBroker(
            runtime, 'dev', self.state, lambda _instance: 'restricted',
            lambda *_args: ({}, b''))
        if os.name == 'nt':
            self.skipTest('runtime permissions require POSIX ownership checks')
        with self.assertRaisesRegex(access_broker.BrokerError, 'must be private'):
            broker.start()
        self.assertFalse((runtime / 'crowsl-access').exists())

    def test_allowed_exact_request_reaches_injected_handler(self):
        response, payload = self.call(self.request())
        self.assertTrue(response['ok'])
        self.assertEqual(response['result'], {'accepted': True})
        self.assertEqual(payload, b'')
        self.assertEqual(len(self.calls), 1)
        request, url, body = self.calls[0]
        self.assertEqual(request['target'], 'origin')
        self.assertEqual(url, 'https://github.com/acme/widget.git')
        self.assertEqual(body, b'')

    def test_fragmented_metadata_header_works_without_a_payload(self):
        response, _ = self.call(self.request(operation='git.push',
                                             ref='refs/heads/release/v2'), fragmented=True)
        self.assertTrue(response['ok'])
        self.assertEqual(self.calls[0][2], b'')

    def test_ungranted_operation_and_target_never_call_handler(self):
        for operation, target, ref in (
            ('git.delete', 'origin', 'refs/heads/main'),
            ('git.fetch', 'missing', 'refs/heads/main'),
        ):
            with self.subTest(operation=operation, target=target, ref=ref):
                response, _ = self.call(self.request(operation=operation, target=target,
                                                     ref=ref))
                self.assertFalse(response['ok'])
                self.assertIn(response['error']['code'], ('access_denied', 'invalid_request'))
        self.assertEqual(self.calls, [])

    def test_provider_controls_which_branches_succeed(self):
        response, _ = self.call(self.request(ref='refs/heads/private'))
        self.assertTrue(response['ok'])
        self.assertEqual(self.calls[0][0]['ref'], 'refs/heads/private')

    def test_rest_request_is_authorized_for_its_named_api_target(self):
        response, payload = self.call(self.request(operation='rest.request'))
        self.assertTrue(response['ok'])
        self.assertEqual(self.calls[0][0]['path'], 'repos/acme/app')
        self.assertEqual(self.calls[0][1], 'https://api.github.com')
        self.assertEqual(payload, b'')

    def test_trusted_instance_mismatch_denies_before_handler(self):
        path = self.state.root / 'active/dev.json'
        snapshot = json.loads(path.read_text())
        snapshot['instance'] = 'other'
        path.write_text(json.dumps(snapshot))
        response, _ = self.call(self.request())
        self.assertFalse(response['ok'])
        self.assertEqual(response['error']['code'], 'access_denied')
        self.assertEqual(self.calls, [])

    def test_profile_is_loaded_from_host_callback_and_wire_spoof_is_rejected(self):
        response, _ = self.call(self.request(extra={'network': 'restricted'}))
        self.assertFalse(response['ok'])
        self.assertEqual(response['error']['code'], 'invalid_request')
        self.assertEqual(self.calls, [])

        self.profile = 'offline'
        response, _ = self.call(self.request())
        self.assertFalse(response['ok'])
        self.assertEqual(response['error']['code'], 'access_denied')
        self.assertEqual(self.calls, [])

    def test_oversized_payload_and_truncated_frame_are_rejected(self):
        response, _ = self.call(self.request(operation='git.push',
                                             payload=b'', extra={'oid': 'a' * 40,
                                                                 'payload_bytes': access_protocol.MAX_PAYLOAD_BYTES + 1}))
        self.assertFalse(response['ok'])
        self.assertEqual(response['error']['code'], 'invalid_request')
        self.assertEqual(self.calls, [])

        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(2)
            client.connect(str(self.socket_path))
            client.sendall(self.request(operation='git.push', payload=b'abc')[:-1])
            client.shutdown(socket.SHUT_WR)
            response = json.loads(client.makefile('rb').readline())
        self.assertFalse(response['ok'])
        self.assertEqual(response['error']['code'], 'invalid_request')
        self.assertEqual(self.calls, [])

    def test_idle_client_is_closed_after_io_timeout(self):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(2)
            client.connect(str(self.socket_path))
            response = json.loads(client.makefile('rb').readline())
        self.assertFalse(response['ok'])
        self.assertEqual(response['error']['code'], 'invalid_request')
        self.assertEqual(self.calls, [])

    def test_slow_client_cannot_extend_request_deadline(self):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(2)
            client.connect(str(self.socket_path))
            for byte in b'{"version":':
                try:
                    client.sendall(bytes([byte]))
                except OSError:
                    break
                time.sleep(0.06)
            response = json.loads(client.makefile('rb').readline())
        self.assertEqual(response['error']['code'], 'invalid_request')
        response, _ = self.call(self.request())
        self.assertTrue(response['ok'])

    def test_handler_exception_is_sanitized(self):
        self.broker.close()
        self.thread.join(1)

        def broken(_request, _url, _payload):
            raise RuntimeError('secret token at /private/path')

        self.broker = access_broker.AccessBroker(
            self.runtime, 'dev', self.state, lambda _instance: 'restricted',
            broken, client_timeout=0.25)
        self.socket_path = self.broker.start()
        self.thread = threading.Thread(target=self.broker.serve_forever, daemon=True)
        self.thread.start()
        response, _ = self.call(self.request())
        self.assertEqual(response['error']['message'], 'Operation failed')
        self.assertNotIn('secret', json.dumps(response))

    def test_existing_endpoint_is_not_unlinked_or_replaced(self):
        existing = self.socket_path
        other = access_broker.AccessBroker(
            self.runtime, 'dev', self.state, lambda _instance: 'restricted',
            lambda *_args: ({}, b''))
        with self.assertRaises(access_broker.BrokerError):
            other.start()
        self.assertTrue(existing.is_socket())
        self.assertEqual(len(self.calls), 0)


class AccessServiceProfileTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.instances = self.root / 'instances'
        self.instances.mkdir()
        self.state = access_state.AccessState(self.root / 'access')

    def write_active(self, profile):
        directory = self.state.root / 'active'
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        if os.name != 'nt':
            self.state.root.chmod(0o700)
            directory.chmod(0o700)
        snapshot = access_policy.compile_policy({
            'version': 2, 'instance': 'dev', 'enabled': True, 'network': profile,
            'targets': {'origin': 'https://github.com/acme/widget.git'},
            'operations': {'git.fetch': ['origin']},
        }, trusted_network_profile=profile)
        path = directory / 'dev.json'
        path.write_text(json.dumps(snapshot), encoding='utf-8')
        if os.name != 'nt':
            path.chmod(0o600)

    def write_profile(self, profile):
        (self.instances / 'dev.conf').write_text(
            f'INSTANCE_NETWORK={profile}\n', encoding='utf-8')

    def test_service_requires_applied_policy_for_live_saved_profile(self):
        self.write_profile('restricted')
        self.assertFalse(access_service.check_enabled(
            self.state.root, self.instances, 'dev'))
        self.write_active('restricted')
        self.assertTrue(access_service.check_enabled(
            self.state.root, self.instances, 'dev'))

        # A profile change after service startup invalidates the old snapshot.
        self.write_profile('offline')
        self.assertFalse(access_service.check_enabled(
            self.state.root, self.instances, 'dev'))

        self.write_profile('openai')
        self.assertFalse(access_service.check_enabled(
            self.state.root, self.instances, 'dev'))

    def test_duplicate_or_missing_saved_profile_fails_closed(self):
        (self.instances / 'dev.conf').write_text(
            "INSTANCE_NETWORK='restricted'\n", encoding='utf-8')
        self.assertEqual(access_service.trusted_profile(self.instances, 'dev'), 'restricted')
        with (self.instances / 'dev.conf').open('a', encoding='utf-8') as stream:
            stream.write('INSTANCE_NETWORK=offline\n')
        with self.assertRaises(ValueError):
            access_service.trusted_profile(self.instances, 'dev')

class TrustedWorkspaceTests(unittest.TestCase):
    def test_workspace_is_resolved_from_saved_instance_and_confined_to_root(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            workspace_root = root / "workspaces"
            workspace = workspace_root / "Project Space"
            instances = root / "instances"
            workspace.mkdir(parents=True)
            instances.mkdir()
            (instances / "dev.conf").write_text(
                "INSTANCE_WORKSPACE='" + str(workspace) + "'\n", encoding="utf-8")
            self.assertEqual(access_service.trusted_workspace(instances, workspace_root, "dev"),
                             workspace)
            (instances / "dev.conf").write_text(
                "INSTANCE_WORKSPACE='" + str(root) + "'\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "escapes"):
                access_service.trusted_workspace(instances, workspace_root, "dev")

    def test_workspace_config_rejects_missing_value(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            instances = root / "instances"
            instances.mkdir()
            (instances / "dev.conf").write_text("INSTANCE_NETWORK=restricted\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "no valid workspace"):
                access_service.trusted_workspace(instances, root, "dev")


if __name__ == '__main__':
    unittest.main()
