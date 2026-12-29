import io
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'network'))
import access_protocol
import access_rest


class Response:
    status = 200
    headers = {'Content-Type': 'application/json'}

    def __init__(self, body):
        self.stream = io.BytesIO(body)

    def read(self, size=-1):
        return self.stream.read(size)

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.stream.close()


class Opener:
    def __init__(self, response):
        self.response = response
        self.request = None

    def open(self, request, timeout):
        self.request = request
        self.timeout = timeout
        return self.response


class AccessRestTests(unittest.TestCase):
    def handler(self, body=b'{"ok":true}'):
        handler = access_rest.RestOperationHandler(lambda target, url: ('user', 'secret-token'))
        handler.opener = Opener(Response(body))
        return handler

    def request(self, **updates):
        return {'operation': 'rest.request', 'target': 'api', 'method': 'POST',
                'path': 'repos/acme/app/issues', 'payload_bytes': 2, **updates}

    def test_sends_auth_only_to_fixed_api_base_and_bounds_output(self):
        handler = self.handler()
        result, body = handler(self.request(), 'https://api.github.com', io.BytesIO(b'{}'))
        self.assertEqual(result['status'], 200)
        self.assertEqual(body, b'{"ok":true}')
        sent = handler.opener.request
        self.assertEqual(sent.full_url, 'https://api.github.com/repos/acme/app/issues')
        self.assertEqual(sent.get_method(), 'POST')
        self.assertEqual(sent.get_header('Authorization'), 'Bearer secret-token')
        self.assertNotIn('secret-token', repr(result))

    def test_rejects_cross_origin_and_path_escape(self):
        for path in ('https://evil.example/steal', '../steal', '/repos/acme/app',
                     'repos/%2e%2e/steal', 'repos\\acme'):
            with self.subTest(path=path), self.assertRaises(ValueError):
                access_rest.RestOperationHandler._url('https://api.github.com/base', path)

    def test_redirect_handler_never_reissues_a_request_with_credentials(self):
        redirect = access_rest._NoRedirect().redirect_request(
            None, None, 302, 'Found', {}, 'https://other.example/collect')
        self.assertIsNone(redirect)

    def test_rejects_oversized_body_and_response(self):
        handler = self.handler(b'x' * (access_protocol.MAX_RESPONSE_BODY_BYTES + 1))
        with self.assertRaises(ValueError):
            handler(self.request(payload_bytes=access_protocol.MAX_REQUEST_BODY_BYTES + 1),
                    'https://api.github.com', io.BytesIO())
        with self.assertRaises(ValueError):
            handler(self.request(), 'https://api.github.com', io.BytesIO(b'{}'))


if __name__ == '__main__':
    unittest.main()
