"""Ensure source/runtime packaging cannot drift as modules are added."""
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class ManifestTests(unittest.TestCase):
    def test_manifest_complete_safe_and_ordered(self):
        paths = [line.strip() for line in (ROOT / 'install-manifest.txt').read_text().splitlines()
                 if line.strip() and not line.lstrip().startswith('#')]
        self.assertEqual(paths, sorted(set(paths)))
        for entry in paths:
            self.assertNotIn('..', Path(entry).parts)
            self.assertFalse(Path(entry).is_absolute())
            self.assertTrue((ROOT / entry).is_file(), entry)
            self.assertFalse(entry.startswith('tests/'))
        expected = {'LICENSE', 'crowsl', 'VERSION', 'install-manifest.txt', 'README.md'}
        for directory in ('lib', 'network', 'provisioning', 'diagnostics', 'images', 'config'):
            expected.update(path.relative_to(ROOT).as_posix() for path in (ROOT / directory).rglob('*')
                            if path.is_file() and '__pycache__' not in path.parts)
        self.assertTrue(expected.issubset(paths), 'Missing runtime files: ' + repr(expected.difference(paths)))


if __name__ == '__main__':
    unittest.main()
