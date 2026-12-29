import json
import io
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'network'))
import access_protocol as protocol


class AccessProtocolTests(unittest.TestCase):
    def request(self, **updates):
        value = {'version': 3, 'id': 'req-1', 'operation': 'git.fetch',
                 'target': 'origin', 'ref': 'refs/heads/main', 'payload_bytes': 0}
        value.update(updates)
        return (json.dumps(value, separators=(',', ':')) + '\n').encode()

    def test_accepts_fetch_and_push_shapes(self):
        fetch = protocol.parse_request_line(self.request())
        self.assertEqual(fetch['operation'], 'git.fetch')
        push = protocol.parse_request_line(self.request(
            operation='git.push', oid='a' * 40, expected_old_oid='b' * 40))
        self.assertEqual(push['oid'], 'a' * 40)
        self.assertEqual(push['expected_old_oid'], 'b' * 40)

    def test_rejects_missing_unknown_and_operation_specific_keys(self):
        for raw in (self.request().replace(b'"target":"origin",', b''),
                    self.request(extra='no'),
                    self.request(path='/tmp/agent.bundle'),
                    self.request(expected_old_oid='b' * 40),
                    self.request(operation='git.fetch', payload_bytes=1)):
            with self.subTest(raw=raw), self.assertRaises(protocol.ProtocolError):
                protocol.parse_request_line(raw)

    def test_rejects_invalid_version_and_operation(self):
        for updates in ({'version': True}, {'version': 2}, {'operation': 'git.clone'}):
            with self.subTest(updates=updates), self.assertRaises(protocol.ProtocolError):
                protocol.parse_request_line(self.request(**updates))

    def test_rejects_bad_framing_encoding_and_json(self):
        for raw in (b'', b'{}', b'{}\n{}\n', b'{\xff}\n', b'{bad}\n',
                    b'{"version":1,"version":1}\n'):
            with self.subTest(raw=raw), self.assertRaises(protocol.ProtocolError):
                protocol.parse_request_line(raw)
        self.assertEqual(protocol.parse_request_line(self.request().replace(b'\n', b'\r\n'))['id'], 'req-1')

    def test_rejects_oversized_request(self):
        with self.assertRaises(protocol.ProtocolError):
            protocol.parse_request_line(b' ' * protocol.MAX_HEADER_BYTES + b'\n')

    def test_rejects_invalid_target_ref_and_oid(self):
        invalid = [
            {'target': '../remote'}, {'target': 'a/b'},
            {'ref': 'refs/tags/v1'}, {'ref': 'refs/heads/../main'},
            {'ref': 'refs/heads/a..b'}, {'ref': 'refs/heads/a.lock'},
            {'ref': 'refs/heads/a//b'}, {'ref': 'refs/heads/a*'},
            {'ref': 'refs/heads/caf\u00e9'}, {'ref': 'refs/heads/' + 'a' * 1014},
        ]
        for updates in invalid:
            with self.subTest(updates=updates), self.assertRaises(protocol.ProtocolError):
                protocol.parse_request_line(self.request(**updates))
        for oid in ('A' * 40, 'a' * 39, 'a' * 41, 'g' * 40):
            with self.subTest(oid=oid), self.assertRaises(protocol.ProtocolError):
                protocol.parse_request_line(self.request(operation='git.push', oid=oid))
        for old_oid in ('C' * 40, 'c' * 39, 'c' * 41, 'c' * 64, 'g' * 40):
            with self.subTest(old_oid=old_oid), self.assertRaises(protocol.ProtocolError):
                protocol.parse_request_line(self.request(operation='git.push', oid='d' * 40,
                                                         expected_old_oid=old_oid))

    def test_builds_success_and_error_lines(self):
        success = protocol.build_response('req-1', result={'fetched': True})
        self.assertTrue(success.endswith(b'\n'))
        self.assertEqual(json.loads(success), {'version': 3, 'id': 'req-1', 'ok': True,
                                               'payload_bytes': 0, 'result': {'fetched': True}})
        failure = protocol.build_response('req-2', error={'code': 'denied', 'message': 'not allowed'})
        self.assertEqual(json.loads(failure), {'version': 3, 'id': 'req-2', 'ok': False,
                                               'payload_bytes': 0,
                                               'error': {'code': 'denied', 'message': 'not allowed'}})

    def test_response_requires_one_bounded_valid_payload(self):
        cases = [
            lambda: protocol.build_response('bad id', result={}),
            lambda: protocol.build_response('req'),
            lambda: protocol.build_response('req', result={}, error={'code': 'x', 'message': 'x'}),
            lambda: protocol.build_response('req', error={'code': 'bad code', 'message': 'x'}),
            lambda: protocol.build_response('req', error={'code': 'bad', 'message': 'x\n'}),
            lambda: protocol.build_response('req', result={'oversized': 'x' * protocol.MAX_HEADER_BYTES}),
            lambda: protocol.build_response('req', result={object(): 'x'}),
        ]
        for build in cases:
            with self.assertRaises(protocol.ProtocolError):
                build()
        self.assertEqual(json.loads(protocol.build_response('req', result=None))['result'], None)

    def test_request_frames_carry_metadata_only(self):
        header = self.request(operation='git.push', oid='b' * 40)
        sink = io.BytesIO()
        parsed = protocol.read_request_frame(io.BytesIO(header), sink)
        self.assertEqual(parsed['payload_bytes'], 0)
        self.assertEqual(sink.getvalue(), b'')

        for raw in (self.request(operation='git.push', oid='c' * 40, payload_bytes=1) + b'x',
                    self.request(operation='git.fetch', payload_bytes=1) + b'x',
                    b' ' * protocol.MAX_HEADER_BYTES):
            with self.subTest(length=len(raw)), self.assertRaises(protocol.ProtocolError):
                protocol.read_request_frame(io.BytesIO(raw), io.BytesIO())

    def test_response_frame_has_bounded_payload(self):
        frame = protocol.build_response('req-3', result={'oid': 'd' * 40})
        self.assertEqual(json.loads(frame)['payload_bytes'], 0)
        for bad in (None, 'bytes'):
            with self.subTest(payload_type=type(bad).__name__), self.assertRaises(protocol.ProtocolError):
                protocol.build_response('req', result={}, payload=bad)
        with self.assertRaises(protocol.ProtocolError):
            protocol.build_response('req', result={}, payload=b'x' * (protocol.MAX_RESPONSE_BODY_BYTES + 1))
        with self.assertRaises(protocol.ProtocolError):
            protocol.build_response('req', error={'code': 'denied', 'message': 'no'}, payload=b'x')

    def test_rest_request_shape_and_bounded_body(self):
        request = {'version': 3, 'id': 'rest-1', 'operation': 'rest.request',
                   'target': 'api', 'method': 'POST', 'path': 'repos/acme/app/issues',
                   'payload_bytes': 3}
        parsed = protocol.parse_request_line((json.dumps(request) + '\n').encode())
        self.assertEqual(parsed['method'], 'POST')
        with self.assertRaises(protocol.ProtocolError):
            protocol.parse_request_line((json.dumps({**request,
                'payload_bytes': protocol.MAX_REQUEST_BODY_BYTES + 1}) + '\n').encode())
        with self.assertRaises(protocol.ProtocolError):
            protocol.parse_request_line((json.dumps({**request, 'path': '\ud800'}) + '\n').encode())


if __name__ == '__main__':
    unittest.main()
