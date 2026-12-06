"""Delivery packaging is host-safe and excludes developer/runtime-local artifacts."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile

from test_documentation import missing_local_links

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('crowsl_packager', ROOT / 'scripts/package.py')
packager = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(packager)


class PackageTests(unittest.TestCase):
    def test_cli_builds_both_editions_by_default(self):
        with tempfile.TemporaryDirectory() as temporary:
            command = [sys.executable, str(ROOT / 'scripts/package.py'), '--output-dir']
            version = (ROOT / 'VERSION').read_text().strip()
            root = Path(temporary)
            subprocess.run([*command, str(root / 'both')], check=True, capture_output=True)
            self.assertTrue((root / 'both' / f'crowsl-{version}.zip').is_file())
            self.assertTrue((root / 'both' / f'crowsl-{version}-test.zip').is_file())
            subprocess.run([*command, str(root / 'standard'), '--standard-only'],
                           check=True, capture_output=True)
            self.assertTrue((root / 'standard' / f'crowsl-{version}.zip').is_file())
            self.assertFalse((root / 'standard' / f'crowsl-{version}-test.zip').exists())

    def source(self, root):
        source = root / 'source'
        source.mkdir()
        for path, text in {'VERSION': '0.2.0\n', 'crowsl': '#!/bin/bash\necho test\n',
                           'Install-CroWSL.ps1': '# public bootstrap\n',
                           'install-manifest.txt': '# comment\n\nVERSION\ncrowsl\ninstall-manifest.txt\n'}.items():
            (source / path).write_text(text)
        return source

    def test_manifest_delivery_zip_checksums_and_repeatability(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            folder, archive, digest = packager.package(ROOT, root / 'dist')
            self.assertTrue((folder / 'Install-CroWSL.ps1').is_file())
            self.assertEqual((folder / 'LICENSE').read_bytes(), (ROOT / 'LICENSE').read_bytes())
            self.assertTrue((folder / 'lib/manifest.py').is_file())
            for omitted in ('tests', '.git', 'AGENTS.md', '.vscode', 'scripts', 'agent',
                            'CONTRIBUTING.md', 'docs/development', 'docs/experimental-agents.md',
                            'docs/browser-image-validation.md', 'docs/implementation-plan.md'):
                self.assertFalse((folder / omitted).exists(), omitted)
            self.assertTrue((folder / 'docs/index.md').is_file())
            self.assertTrue((folder / 'images/development/AGENTS.md').is_file())
            self.assertEqual(missing_local_links(folder), [])
            first = archive.read_bytes()
            self.assertEqual(digest.read_text().split()[0], hashlib.sha256(first).hexdigest())
            with zipfile.ZipFile(archive) as bundle:
                self.assertEqual(bundle.testzip(), None)
                self.assertIn('Install-CroWSL.ps1', bundle.namelist())
                self.assertEqual(set(bundle.namelist()), {
                    path.relative_to(folder).as_posix()
                    for path in folder.rglob('*') if path.is_file()
                })
                self.assertEqual(bundle.read('LICENSE'), (ROOT / 'LICENSE').read_bytes())
                self.assertEqual(bundle.getinfo('crowsl').external_attr >> 16 & 0o777, 0o755)
                for line in (folder / 'SHA256SUMS').read_text().splitlines()[1:]:
                    checksum, relative = line.split('  ', 1)
                    self.assertEqual(hashlib.sha256(bundle.read(relative)).hexdigest(), checksum)
            packager.package(ROOT, root / 'dist')
            self.assertEqual(archive.read_bytes(), first)
            self.assertFalse((root / 'dist/.package.lock').exists())
            # Test the delivered tree, not the development checkout's installer implementation.
            result = subprocess.run(['bash', str(folder / 'crowsl'), 'install', '--source', str(folder),
                                     '--prefix', str(root / 'installed'), '--bin-dir', str(root / 'bin'),
                                     '--profile-dir', str(root / 'profile.d')],
                                    env=dict(os.environ, HOME=str(root)), capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((root / 'profile.d/crowsl.sh').resolve(),
                             root / 'installed/provisioning/login.sh')
            result = subprocess.run([str(root / 'bin/crowsl'), 'version'], capture_output=True, text=True,
                                    env=dict(os.environ, HOME=str(root), XDG_CONFIG_HOME=str(root / 'config')))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), (ROOT / 'VERSION').read_text().strip())

    def test_rotation_keeps_five_versions_and_preserves_modified_output(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = self.source(root)
            output = root / 'dist'
            (source / 'tests').mkdir()
            (source / 'tests/run.sh').write_text('#!/bin/bash\n')
            (source / 'tests/package-manifest.txt').write_text(
                'tests/package-manifest.txt\ntests/run.sh\n')
            builds = {}
            for version in ('0.3.1', '0.3.2', '0.3.10', '0.3.11', '0.3.12'):
                (source / 'VERSION').write_text(version + '\n')
                builds[version] = packager.package(source, output, with_tests=True)
            modified = builds['0.3.1'][3] / 'local.txt'
            modified.write_text('local edit')
            unrelated = output / 'workspace-check'
            unrelated.mkdir()
            (source / 'VERSION').write_text('0.4.0\n')
            builds['0.4.0'] = packager.package(source, output, with_tests=True)
            self.assertEqual(modified.read_text(), 'local edit')
            self.assertTrue(all(path.exists() for paths in builds.values() for path in paths))

            modified.unlink()
            archive = builds['0.3.1'][1]
            original = archive.read_bytes()
            archive.write_bytes(b'local replacement')
            packager.package(source, output, with_tests=True)
            self.assertEqual(archive.read_bytes(), b'local replacement')

            archive.write_bytes(original)
            packager.package(source, output, with_tests=True)
            self.assertTrue(all(not path.exists() for path in builds['0.3.1']))
            self.assertTrue(unrelated.is_dir())

            (source / 'VERSION').write_text('0.3.0\n')
            rebuilt = packager.package(source, output)
            self.assertTrue(all(path.exists() for path in rebuilt))
            self.assertTrue(all(not path.exists() for path in builds['0.3.2']))
            for version in ('0.3.10', '0.3.11', '0.3.12', '0.4.0'):
                self.assertTrue(all(path.exists() for path in builds[version]))

    def test_test_edition_keeps_the_runtime_and_adds_only_allowlisted_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / 'dist'
            folder, archive, _, test_folder, test_archive, test_digest = packager.package(
                ROOT, output, with_tests=True)
            self.assertEqual(test_folder.name, folder.name + '-test')
            self.assertEqual(test_archive.name, test_folder.name + '.zip')
            self.assertEqual(test_digest.read_text().split()[0],
                             hashlib.sha256(test_archive.read_bytes()).hexdigest())
            with zipfile.ZipFile(archive) as standard, zipfile.ZipFile(test_archive) as test:
                self.assertEqual(test.testzip(), None)
                for name in standard.namelist():
                    self.assertEqual(test.read(name), standard.read(name), name)
                extras = set(test.namelist()) - set(standard.namelist())
                verified = {'TEST-SHA256SUMS'}
                for line in test.read('TEST-SHA256SUMS').decode().splitlines()[1:]:
                    checksum, name = line.split('  ', 1)
                    self.assertEqual(hashlib.sha256(test.read(name)).hexdigest(), checksum)
                    verified.add(name)
                self.assertEqual(extras, verified)
                self.assertIn('tests/run.sh', extras)
                self.assertIn('tests/Invoke-CroWSLTests.ps1', extras)
                self.assertEqual(missing_local_links(test_folder), [])
            first = test_archive.read_bytes()
            packager.package(ROOT, output, with_tests=True)
            self.assertEqual(test_archive.read_bytes(), first)
            (test_folder / 'tests/run.sh').write_text('local edit')
            with self.assertRaisesRegex(ValueError, 'was modified'):
                packager.package(ROOT, output, with_tests=True)
            self.assertEqual((test_folder / 'tests/run.sh').read_text(), 'local edit')

    def test_test_edition_does_not_collect_local_test_configuration(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = self.source(root)
            (source / 'tests').mkdir()
            (source / 'tests/run.sh').write_text('#!/bin/bash\n')
            (source / 'tests/test-config.json').write_text('private')
            manifest = source / 'tests/package-manifest.txt'
            manifest.write_text('tests/package-manifest.txt\ntests/run.sh\n')
            _, _, _, test_folder, _, _ = packager.package(source, root / 'dist', with_tests=True)
            self.assertFalse((test_folder / 'tests/test-config.json').exists())
            manifest.write_text(manifest.read_text() + 'VERSION\n')
            with self.assertRaisesRegex(ValueError, 'duplicate test package path'):
                packager.package(source, root / 'dist2', with_tests=True)
            self.assertFalse((root / 'dist2').exists())

    def test_unsafe_or_missing_source_entries_fail_before_output(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = self.source(root)
            original = (source / 'install-manifest.txt').read_text()
            for invalid in ('../escape', '/absolute', 'C:relative', 'missing', 'crowsl', 'CROWSL'):
                with self.subTest(invalid=invalid):
                    (source / 'install-manifest.txt').write_text(original + invalid + '\n')
                    with self.assertRaises(ValueError):
                        packager.package(source, root / 'dist')
                    self.assertFalse((root / 'dist').exists())

    def test_contributor_files_rejected_by_runtime_manifest(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = self.source(root)
            manifest = source / 'install-manifest.txt'
            original = manifest.read_text()
            for relative in ('AGENTS.md', 'CONTRIBUTING.md', 'agent/index.md',
                             'docs/development/validation/evidence/result.md'):
                with self.subTest(relative=relative):
                    target = source / relative
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text('# Contributor-only documentation\n')
                    manifest.write_text(original + relative + '\n')
                    with self.assertRaisesRegex(ValueError, 'development-only'):
                        packager.package(source, root / 'dist')
                    self.assertFalse((root / 'dist').exists())

    def test_symlink_and_source_overlap_refused(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = self.source(root)
            (source / 'crowsl').unlink()
            (source / 'crowsl').symlink_to(source / 'VERSION')
            with self.assertRaises(ValueError):
                packager.package(source, root / 'dist')
            with self.assertRaises(ValueError):
                packager.package(source, source)
            with self.assertRaises(ValueError):
                packager.package(source, root)
            external = root / 'external'
            external.mkdir()
            (root / 'dist').symlink_to(external, target_is_directory=True)
            with self.assertRaises(ValueError):
                packager.package(source, root / 'dist')

    def test_modified_or_unrelated_output_is_never_deleted(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = self.source(root)
            folder, _, _ = packager.package(source, root / 'dist')
            (folder / 'my-file').write_text('valuable')
            with self.assertRaises(ValueError):
                packager.package(source, root / 'dist')
            self.assertEqual((folder / 'my-file').read_text(), 'valuable')
            (folder / 'my-file').unlink()
            (folder / 'crowsl').write_text('local edit')
            with self.assertRaises(ValueError):
                packager.package(source, root / 'dist')
            self.assertEqual((folder / 'crowsl').read_text(), 'local edit')

    def test_concurrent_build_lock_is_not_removed(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = self.source(root)
            output = root / 'dist'
            output.mkdir()
            lock = output / '.package.lock'
            lock.touch()
            with self.assertRaisesRegex(ValueError, 'already running'):
                packager.package(source, output)
            self.assertTrue(lock.exists())

    def test_source_updates_replace_generated_output_without_stale_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = self.source(root)
            (source / 'old.txt').write_text('old')
            manifest = source / 'install-manifest.txt'
            manifest.write_text(manifest.read_text() + 'old.txt\n')
            folder, _, _ = packager.package(source, root / 'dist')
            manifest.write_text(manifest.read_text().replace('old.txt\n', ''))
            packager.package(source, root / 'dist')
            self.assertFalse((folder / 'old.txt').exists())

    def test_editor_configs_are_portable(self):
        for name in ('launch.json', 'tasks.json', 'extensions.json'):
            content = (ROOT / '.vscode' / name).read_text()
            self.assertIsInstance(json.loads(content), dict)
            self.assertNotIn('/workspace/', content)
        self.assertIn('${workspaceFolder}', (ROOT / '.vscode/launch.json').read_text())

    @unittest.skipUnless((ROOT / '.git').exists(), 'requires a source checkout with Git metadata')
    def test_git_ignores_dist(self):
        result = subprocess.run(['git', 'check-ignore', 'dist/example.zip'], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == '__main__':
    unittest.main()
