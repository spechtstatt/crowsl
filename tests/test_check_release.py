"""Host-safe tests for release preflight; never contact GitHub."""
import importlib.util
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

SPEC = importlib.util.spec_from_file_location(
    'check_release', Path(__file__).resolve().parents[1] / 'scripts/check_release.py')
release = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(release)


def http_error(code):
    return HTTPError('https://api.github.com/test', code, 'test', {}, None)


class ReleasePreflightTests(unittest.TestCase):
    def test_numeric_version(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'VERSION'
            path.write_text('0.5.1\n')
            self.assertEqual(release.release_version(path), '0.5.1')
            for invalid in ('v0.5.1', '01.2.3', '1.2', '1.2.3-alpha', '1.2.3\nx'):
                path.write_text(invalid)
                with self.subTest(version=invalid), self.assertRaises(ValueError):
                    release.release_version(path)

    @patch.object(release.urllib.request, 'urlopen')
    def test_only_two_missing_objects_allow_release(self, urlopen):
        urlopen.side_effect = [http_error(404), http_error(404)]
        release.ensure_available('spechtstatt/crowsl', '0.5.1', 'test-token')
        self.assertEqual(urlopen.call_count, 2)
        self.assertIn('/git/ref/tags/v0.5.1', urlopen.call_args_list[0].args[0].full_url)
        self.assertIn('/releases/tags/v0.5.1', urlopen.call_args_list[1].args[0].full_url)

    @patch.object(release.urllib.request, 'urlopen')
    def test_existing_tag_or_release_is_rejected(self, urlopen):
        for existing in ('tag', 'release'):
            response = unittest.mock.MagicMock()
            response.__enter__.return_value = io.StringIO('{}')
            urlopen.side_effect = [response] if existing == 'tag' else [http_error(404), response]
            with self.subTest(existing=existing), self.assertRaises(ValueError):
                release.ensure_available('spechtstatt/crowsl', '0.5.1', 'test-token')

    @patch.object(release.urllib.request, 'urlopen')
    def test_api_failures_never_mean_available(self, urlopen):
        for error in (http_error(401), http_error(403), http_error(500), URLError('offline')):
            urlopen.side_effect = error
            with self.subTest(error=error), self.assertRaises((HTTPError, URLError)):
                release.ensure_available('spechtstatt/crowsl', '0.5.1', 'test-token')


if __name__ == '__main__':
    unittest.main()
