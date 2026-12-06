"""Host-safe tests for optional shared Pi instructions integration."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
EXTENSION = ROOT / 'images/pi/crowsl-shared-instructions.mjs'
ENTRYPOINT = ROOT / 'images/pi/proxy-entrypoint.sh'


class SharedInstructionsExtensionTests(unittest.TestCase):
    def test_handler_preserves_prompt_reads_each_invocation_and_tolerates_missing_file(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('Node.js unavailable')
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fixture = root / 'AGENTS.md'
            fixture.write_text('first instructions')
            source = EXTENSION.read_text().replace('/run/crowsl-shared/AGENTS.md', str(fixture))
            module = root / 'extension.mjs'
            module.write_text(source)
            runner = root / 'runner.mjs'
            runner.write_text('''
import extension from './extension.mjs';
let handler;
extension({ on(name, fn) { if (name !== 'before_agent_start') throw new Error(name); handler = fn; } });
const first = await handler({ systemPrompt: 'original prompt' });
if (first.systemPrompt !== 'original prompt\\n\\nfirst instructions') throw new Error(JSON.stringify(first));
await import('node:fs/promises').then(({ writeFile }) => writeFile(process.argv[2], 'replacement instructions'));
const second = await handler({ systemPrompt: 'next original' });
if (second.systemPrompt !== 'next original\\n\\nreplacement instructions') throw new Error(JSON.stringify(second));
await import('node:fs/promises').then(({ unlink }) => unlink(process.argv[2]));
const missing = await handler({ systemPrompt: 'untouched' });
if (missing !== undefined) throw new Error(JSON.stringify(missing));
''')
            result = subprocess.run([node, str(runner), str(fixture)], cwd=root, capture_output=True,
                                    text=True, timeout=5)
            self.assertEqual(result.returncode, 0, result.stderr)


class SharedInstructionsEntrypointTests(unittest.TestCase):
    def test_registers_extension_without_replacing_existing_and_is_repeatable(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shared = root / 'shared'
            shared.mkdir()
            install = root / 'lib/crowsl-shared-instructions.mjs'
            install.parent.mkdir()
            install.write_text('// fixture extension')
            home = root / 'home'
            extensions = home / '.pi/agent/extensions'
            extensions.mkdir(parents=True)
            existing = extensions / 'crowsl-shared-instructions.js'
            existing.write_text('user-owned file')
            script = ENTRYPOINT.read_text().replace('/run/crowsl-shared', str(shared)).replace(
                '/usr/local/lib/crowsl/crowsl-shared-instructions.mjs', str(install))
            env = {key: value for key, value in os.environ.items()
                   if key not in ('CROWSL_PROXY_ENABLED', 'CROWSL_UI_PORT', 'CROWSL_WORKSPACE_ALIAS')}
            env.update(HOME=str(home), CROWSL_PROXY_ENABLED='0')
            for _ in range(2):
                result = subprocess.run(['bash', '-c', script, 'entrypoint', 'fixture', '--', 'sleep', '0.05'],
                                        env=env, text=True, capture_output=True, timeout=3)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse(existing.is_symlink())
                self.assertEqual(existing.read_text(), 'user-owned file')
            existing.unlink()
            for _ in range(2):
                result = subprocess.run(['bash', '-c', script, 'entrypoint', 'fixture', '--', 'sleep', '0.05'],
                                        env=env, text=True, capture_output=True, timeout=3)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue(existing.is_symlink())
                self.assertEqual(existing.resolve(), install)

    def test_missing_shared_mount_does_not_register_extension(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shared = root / 'missing'
            install = root / 'crowsl-shared-instructions.mjs'
            install.write_text('// fixture')
            home = root / 'home'
            script = ENTRYPOINT.read_text().replace('/run/crowsl-shared', str(shared)).replace(
                '/usr/local/lib/crowsl/crowsl-shared-instructions.mjs', str(install))
            env = {key: value for key, value in os.environ.items()
                   if key not in ('CROWSL_PROXY_ENABLED', 'CROWSL_UI_PORT', 'CROWSL_WORKSPACE_ALIAS')}
            env.update(HOME=str(home), CROWSL_PROXY_ENABLED='0')
            result = subprocess.run(['bash', '-c', script, 'entrypoint', 'fixture', '--', 'sleep', '0.05'],
                                    env=env, text=True, capture_output=True, timeout=3)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse((home / '.pi/agent/extensions').exists())
