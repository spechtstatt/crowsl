"""Per-image invalidation and dependency tests, without building/downloading images."""
import importlib.util
from pathlib import Path
import shlex
import shutil
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'lib'))
spec = importlib.util.spec_from_file_location('image_recipe', ROOT / 'lib/image_recipe.py')
recipe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(recipe)


class RecipeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / 'source'
        shutil.copytree(ROOT, self.root, ignore=shutil.ignore_patterns('.git', 'dist', '__pycache__'))
        self.settings = dict(pi_version='1.5.2', pi_base='localhost/pi:base', uid='1000',
                             gid='1000', arch='x86_64')

    def identities(self, **settings):
        return {variant: recipe.fingerprint(self.root, variant, dict(self.settings, **settings))
                for variant in recipe.INPUTS}

    def modify(self, path):
        with (self.root / path).open('a') as stream:
            stream.write('\n# changed input\n')

    def test_paperclip_only_changes_paperclip(self):
        before = self.identities()
        self.modify('images/paperclip/Containerfile')
        after = self.identities()
        self.assertEqual(before['pi'], after['pi'])
        self.assertEqual(before['pi-web'], after['pi-web'])
        self.assertNotEqual(before['paperclip'], after['paperclip'])

    def test_pi_and_development_changes_invalidate_every_child(self):
        for path in ('images/pi/Containerfile', 'images/pi/proxy-entrypoint.sh',
                     'images/development/java-trust.py'):
            with self.subTest(path=path):
                before = self.identities()
                self.modify(path)
                after = self.identities()
                self.assertTrue(all(before[key] != after[key] for key in before))

    def test_release_version_and_host_code_do_not_change_image_recipes(self):
        before = self.identities()
        (self.root / 'VERSION').write_text('99.0.0\n')
        self.modify('lib/startup.sh')
        self.assertEqual(before, self.identities())

    def test_effective_build_settings_invalidate_images(self):
        before = self.identities()
        for key in ('pi_version', 'pi_base', 'uid', 'gid', 'arch'):
            with self.subTest(setting=key):
                after = self.identities(**{key: 'changed'})
                self.assertTrue(all(before[variant] != after[variant] for variant in before))

    def test_local_copy_inputs_are_covered_by_declared_fingerprints(self):
        # Prevent a new local COPY from silently escaping recipe invalidation.
        for variant, prefixes in recipe.INPUTS.items():
            for line in (self.root / f'images/{variant}/Containerfile').read_text().splitlines():
                if not line.startswith('COPY ') or '--from=' in line:
                    continue
                tokens = [token for token in shlex.split(line)[1:] if not token.startswith('--')]
                for source in tokens[:-1]:
                    self.assertTrue(('images/' + source).startswith(prefixes), (variant, source))
