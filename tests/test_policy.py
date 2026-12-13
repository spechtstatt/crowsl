from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'network'))
import policy


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.root = root / 'app'
        self.user = root / 'user'
        self.patch = patch.multiple(policy, ROOT=self.root, USER=self.user)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def write(self, path, content):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)

    def test_layers_and_legacy(self):
        paths = [self.root / 'config/network/common.domains', self.root / 'config/network/images/pi.domains', self.root / 'config/network/presets/openai.domains', self.user / 'global.domains', self.user / 'common.domains', self.user / 'presets/openai.domains', self.user / 'profiles/openai.domains', self.user / 'instances/one.domains']
        for i, path in enumerate(paths):
            self.write(path, f'HOST{i}.example. # comment\n')
        self.assertEqual(policy.compose('one', 'pi', 'openai')['domains'], [f'host{i}.example' for i in range(8)])
        self.assertEqual(policy.compose('one', 'pi', 'offline')['domains'], [])

    def test_snapshot_requires_approval_and_atomic_preservation(self):
        path = self.root / 'config/network/presets/openai.domains'
        self.write(path, 'one.service.example\n')
        self.assertTrue(policy.prepare('one', 'pi', 'openai')['changed'])
        before_stat = (self.user / 'active/one.json').stat()
        self.assertFalse(policy.prepare('one', 'pi', 'openai')['changed'])
        self.assertEqual((self.user / 'active/one.json').stat().st_mtime_ns, before_stat.st_mtime_ns)
        target = self.user / 'active/one.json'
        before = target.read_bytes()
        self.write(path, '*.service.example\n')
        with self.assertRaisesRegex(ValueError, 'network reload required') as error:
            policy.prepare('one', 'pi', 'openai')
        self.assertIn('Existing policy was not changed', str(error.exception))
        self.assertIn('crowsl network profiles show --profile openai', str(error.exception))
        self.assertNotIn('repeat your original command', str(error.exception))
        self.assertNotIn('*.service.example', str(error.exception))
        self.assertEqual(target.read_bytes(), before)
        policy.prepare('one', 'pi', 'openai', True)
        self.write(path, 'one.service.example\n')
        policy.prepare('one', 'pi', 'openai')
        if os.name != 'nt':
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)

    def test_preserved_obsolete_managed_preset_rules_remain_effective(self):
        legacy = self.root / 'config/networks/openai.domains'
        current = self.root / 'config/network/presets/openai.domains'
        self.write(legacy, 'local.example\n')
        self.write(current, 'managed.example\n')
        self.assertIn(legacy, policy.profile_paths('openai'))
        self.assertEqual(policy.compose('one', 'pi', 'openai')['domains'],
                         ['local.example', 'managed.example'])

    def test_legacy_user_path_is_shown_only_while_it_exists(self):
        legacy = self.user / 'profiles/openai.domains'
        self.assertNotIn(legacy, policy.profile_paths('openai'))
        self.write(legacy, 'legacy.example\n')
        self.assertIn(legacy, policy.profile_paths('openai'))

    def test_initialize_creates_selected_custom_profile_and_instance_without_overwrite(self):
        output = io.StringIO()
        with patch.object(sys, 'argv', ['policy.py', 'initialize', '--instance', 'dev', '--preset', 'custom']), \
             redirect_stdout(output):
            self.assertEqual(policy.main(), 0)
        instance = self.user / 'instances/dev.domains'
        custom = self.user / 'presets/custom.domains'
        self.assertTrue(instance.is_file())
        self.assertTrue(custom.is_file())
        self.write(custom, 'custom.example\n')
        with patch.object(sys, 'argv', ['policy.py', 'initialize']), redirect_stdout(io.StringIO()):
            self.assertEqual(policy.main(), 0)
        self.assertEqual(custom.read_text(), 'custom.example\n')

    def test_cli_approval_has_distinct_exit_status_and_preserves_snapshot(self):
        path = self.root / 'config/network/presets/openai.domains'
        self.write(path, 'one.example\n')
        policy.prepare('one', 'pi', 'openai')
        before = policy.load('one')
        self.write(path, 'one.example\ntwo.example\n')
        with patch.object(sys, 'argv', ['policy.py', 'prepare', '--instance', 'one',
                                        '--image', 'pi', '--preset', 'openai']):
            error = io.StringIO()
            with redirect_stderr(error):
                self.assertEqual(policy.main(), 3)
        self.assertIn('network reload required', error.getvalue())
        self.assertNotIn('two.example', error.getvalue())
        self.assertEqual(policy.load('one'), before)

    def test_explicit_aggregate(self):
        for agent in policy.PROVIDERS:
            self.write(self.root / 'config/network/presets' / f'{agent}.domains', f'{agent}.example\n')
        self.write(self.user / 'presets/common-agents.domains', 'custom.example\n')
        self.assertEqual(len(policy.compose('one', 'pi', 'common-agents')['domains']), 7)
        self.assertEqual(policy.compose('one', 'pi', 'openai')['domains'], ['openai.example'])

    def test_shipped_provider_names_and_aggregate(self):
        root = Path(__file__).resolve().parents[1]
        expected = {'openai': 'api.openai.com', 'anthropic': 'api.anthropic.com',
                    'google': 'generativelanguage.googleapis.com',
                    'github-copilot': 'api.githubcopilot.com',
                    'openrouter': 'openrouter.ai', 'cursor': 'cursor.com'}
        with patch.object(policy, 'ROOT', root):
            self.assertEqual(set(policy.presets()), {*expected, 'offline', 'common-agents'})
            self.assertEqual(set(policy.PROVIDERS), set(expected))
            self.assertEqual(policy.compose('one', 'pi', 'offline')['domains'], [])
            records = json.loads((root / 'config/network/validation.json').read_text())
            self.assertEqual(records, dict.fromkeys([*expected, 'common-agents']))
            manifest = (root / 'install-manifest.txt').read_text().splitlines()
            individual = set()
            for provider, hostname in expected.items():
                with self.subTest(provider=provider):
                    self.assertIn(f'config/network/presets/{provider}.domains', manifest)
                    rules = policy.compose('one', 'pi', provider)['domains']
                    self.assertIn(hostname, rules)
                    self.assertIn('pi.dev', rules)
                    self.assertNotIn('*.pi.dev', rules)
                    individual.update(rules)
            self.assertEqual(set(policy.compose('one', 'pi', 'common-agents')['domains']), individual)

    def test_pi_runtime_addition_requires_explicit_reload(self):
        self.write(self.root / 'config/network/presets/openai.domains', 'api.openai.com\n')
        policy.prepare('one', 'pi', 'openai')
        before = policy.load('one')
        shipped = Path(__file__).resolve().parents[1] / 'config/network/images/pi.domains'
        self.write(self.root / 'config/network/images/pi.domains', shipped.read_text())
        with self.assertRaises(policy.ApprovalRequired):
            policy.prepare('one', 'pi', 'openai')
        self.assertEqual(policy.load('one'), before)
        policy.prepare('one', 'pi', 'openai', approve=True)
        self.assertIn('pi.dev', policy.load('one')['domains'])

    def test_development_baseline_is_online_only_for_all_images(self):
        root = Path(__file__).resolve().parents[1]
        with patch.object(policy, 'ROOT', root):
            baseline = policy.domains(root / 'config/network/common.domains')
            self.assertEqual(len(baseline), len(set(baseline)))
            self.assertFalse(any('*' in host for host in baseline))
            for host in ('registry.npmjs.org', 'pypi.org', 'files.pythonhosted.org',
                         'builds.dotnet.microsoft.com', 'api.nuget.org',
                         'static.rust-lang.org', 'static.crates.io', 'proxy.golang.org',
                         'api.adoptium.net', 'repo.maven.apache.org', 'release-assets.githubusercontent.com',
                         'cdn.playwright.dev', 'playwright.download.prss.microsoft.com'):
                self.assertIn(host, baseline)
            self.assertNotIn('*.playwright.dev', baseline)
            self.assertNotIn('*.prss.microsoft.com', baseline)
            for image in ('pi', 'pi-web', 'paperclip'):
                for preset in policy.presets():
                    with self.subTest(image=image, preset=preset):
                        rules = policy.compose('one', image, preset)['domains']
                        if preset == 'offline':
                            self.assertEqual(rules, [])
                        else:
                            self.assertTrue(set(baseline).issubset(rules))
                            self.assertIn('pi.dev', rules)

    def test_development_baseline_upgrade_needs_one_explicit_reload(self):
        self.write(self.root / 'config/network/presets/openai.domains', 'api.openai.com\n')
        policy.prepare('one', 'pi', 'openai')
        original = policy.load('one')
        shipped = Path(__file__).resolve().parents[1] / 'config/network/common.domains'
        self.write(self.root / 'config/network/common.domains', shipped.read_text())
        with self.assertRaises(policy.ApprovalRequired):
            policy.prepare('one', 'pi', 'openai')
        self.assertEqual(policy.load('one'), original)
        policy.prepare('one', 'pi', 'openai', approve=True)
        self.assertFalse(policy.prepare('one', 'pi', 'openai')['changed'])
        self.assertIn('files.pythonhosted.org', policy.load('one')['domains'])

    def test_validation_and_matching(self):
        for bad in ('127.0.0.1', '*.127.0.0.1', '*example.com', 'x..com', '-x.com', 'a/b.com', 'x.com:443', '*.com'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                policy.domain(bad)
        for bad in ('../escape', '', 'x/y'):
            with self.assertRaises(ValueError):
                policy.name(bad)
        self.assertTrue(policy.allowed('sub.example.com', ['*.example.com']))
        self.assertFalse(policy.allowed('example.com', ['*.example.com']))
        self.assertFalse(policy.allowed('badexample.com', ['*.example.com']))

    def test_loaded_view_and_schema(self):
        self.write(self.root / 'config/network/presets/openai.domains', 'a.example\n')
        policy.prepare('one', 'pi', 'openai')
        with patch.dict(os.environ, {'XDG_RUNTIME_DIR': str(Path(self.temp.name) / 'runtime')}):
            self.assertTrue(policy.show('one')['pending'])
            self.write(Path(os.environ['XDG_RUNTIME_DIR']) / 'crowsl/policies/one.json', json.dumps(policy.load('one')))
            self.assertFalse(policy.show('one')['pending'])
        value = policy.load('one')
        value['instance'] = 'two'
        with self.assertRaises(ValueError):
            policy.validate_snapshot(value, 'one')
