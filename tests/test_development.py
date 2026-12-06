"""Host-safe development image/policy contracts and user-local JVM trust setup."""
import importlib.util
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('java_trust', ROOT / 'images/development/java-trust.py')
java_trust = importlib.util.module_from_spec(spec)
spec.loader.exec_module(java_trust)


class DevelopmentTests(unittest.TestCase):
    def test_smoke_test_requires_opt_in_and_a_restricted_instance(self):
        script = ROOT / 'tests/wsl/development-smoke.sh'
        for arguments in ([], ['--allow-downloads']):
            result = subprocess.run(['bash', str(script), *arguments],
                                    env={'PATH': os.environ['PATH']}, capture_output=True, text=True)
            self.assertEqual(result.returncode, 2, result.stderr)

    def test_shared_foundation_and_persistent_paths(self):
        recipe = (ROOT / 'images/pi/Containerfile').read_text()
        for package in ('build-essential', 'clang', 'cmake', 'ninja-build', 'gdb',
                        'python3-dev', 'python3-venv', 'libssl-dev', 'libicu76', 'libgssapi-krb5-2'):
            self.assertIn(package, recipe)
        for setting in ('UV_PYTHON_INSTALL_DIR', 'DOTNET_ROOT', 'CARGO_HOME', 'RUSTUP_HOME',
                        'GOPATH', 'JAVA_HOME', 'GRADLE_USER_HOME', 'BUN_INSTALL', 'DENO_INSTALL',
                        'NPM_CONFIG_PREFIX', 'UV_TOOL_DIR', 'XDG_CACHE_HOME'):
            self.assertRegex(recipe, setting + r'=/opt/crowsl-dev/[^\s]+')
        self.assertIn('uv==${UV_VERSION}', recipe)
        self.assertIn('COPY development/AGENTS.md /AGENTS.md', recipe)
        self.assertIn('USER node', recipe)
        for variant in ('pi-web', 'paperclip'):
            self.assertIn('FROM ${PI_BASE}', (ROOT / f'images/{variant}/Containerfile').read_text())


class JavaTrustTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.bundle = self.root / 'bundle.pem'
        self.bundle.write_bytes(self.certificate('one') + self.certificate('two'))
        self.dev = self.root / 'sdk'
        keytool = self.root / 'jdk/bin/keytool'
        keytool.parent.mkdir(parents=True)
        keytool.write_text('')
        self.environment = patch.dict(os.environ, {
            'SSL_CERT_FILE': str(self.bundle), 'CROWSL_DEV_HOME': str(self.dev),
            'JAVA_HOME': str(self.root / 'jdk'), 'JAVA_TOOL_OPTIONS': 'old-store',
            'JDK_JAVA_OPTIONS': 'proxy', '_JAVA_OPTIONS': 'injected'}, clear=True)
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.calls = []

    @staticmethod
    def certificate(name):
        return f'-----BEGIN CERTIFICATE-----\n{name}\n-----END CERTIFICATE-----\n'.encode()

    def keytool(self, command, **kwargs):
        for variable in ('JAVA_TOOL_OPTIONS', 'JDK_JAVA_OPTIONS', '_JAVA_OPTIONS'):
            self.assertNotIn(variable, kwargs['env'])
        self.assertTrue(kwargs['check'])
        store = Path(command[command.index('-keystore') + 1])
        certificate = Path(command[command.index('-file') + 1]).read_bytes()
        self.calls.append(certificate)
        with store.open('ab') as stream:
            stream.write(certificate)

    def test_repeat_is_noop_and_removed_cas_are_not_retained(self):
        with patch.object(java_trust.subprocess, 'run', side_effect=self.keytool):
            java_trust.prepare()
            target = self.dev / 'java-cacerts'
            before = target.stat().st_mtime_ns
            java_trust.prepare()
            self.assertEqual(len(self.calls), 2)
            self.assertEqual(target.stat().st_mtime_ns, before)
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)
            self.bundle.write_bytes(self.certificate('two'))
            java_trust.prepare()
            self.assertEqual(len(self.calls), 3)
            self.assertEqual(target.read_bytes(), self.certificate('two'))
        self.assertFalse(list(self.dev.glob('.java-trust-*')))

    def test_failed_import_preserves_store_and_fingerprint(self):
        with patch.object(java_trust.subprocess, 'run', side_effect=self.keytool):
            java_trust.prepare()
        original = {p.name: p.read_bytes() for p in self.dev.iterdir()}
        self.bundle.write_bytes(self.certificate('replacement'))
        with patch.object(java_trust.subprocess, 'run', side_effect=subprocess.CalledProcessError(1, 'keytool')):
            self.assertEqual(java_trust.main(), 1)
        self.assertEqual({p.name: p.read_bytes() for p in self.dev.iterdir()}, original)

    def test_missing_jdk_or_invalid_bundle_fails_before_mutation(self):
        with patch.object(java_trust.subprocess, 'run') as run:
            self.bundle.write_text('not a certificate')
            self.assertEqual(java_trust.main(), 1)
            self.bundle.write_bytes(self.certificate('one'))
            (self.root / 'jdk/bin/keytool').unlink()
            self.assertEqual(java_trust.main(), 1)
            run.assert_not_called()
        self.assertFalse(self.dev.exists())
