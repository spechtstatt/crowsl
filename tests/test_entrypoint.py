"""Host-safe entrypoint supervision tests; no host /run paths or sockets created."""
import os
from pathlib import Path
from shutil import which
import signal
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
ENTRYPOINT = ROOT / 'images/pi/proxy-entrypoint.sh'


class EntrypointTests(unittest.TestCase):
    def setUp(self):
        self.env = {key: value for key, value in os.environ.items()
                    if key not in ('CROWSL_PROXY_ENABLED', 'CROWSL_UI_PORT', 'CROWSL_WORKSPACE_ALIAS')}

    def test_offline_supervisor_runs_command_and_propagates_status(self):
        result = subprocess.run(['bash', str(ENTRYPOINT), 'one', '--', 'bash', '-c', 'echo application; exit 7'], env=dict(self.env, CROWSL_PROXY_ENABLED='0'), text=True, capture_output=True)
        self.assertEqual(result.returncode, 7, result.stderr)
        self.assertEqual(result.stdout.strip(), 'application')

    def test_legacy_single_argument_requires_socket(self):
        with tempfile.TemporaryDirectory() as directory:
            script = ENTRYPOINT.read_text().replace('/run/crowsl-proxy', directory)
            result = subprocess.run(['bash', '-c', script, 'entrypoint', 'one'], env=self.env,
                                    text=True, capture_output=True, timeout=3)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('proxy socket missing', result.stderr)

    def test_invalid_ui_port_rejected_before_starting_application(self):
        result = subprocess.run(
            ['bash', str(ENTRYPOINT), 'one', '--', 'echo', 'application-started'],
            env=dict(self.env, CROWSL_PROXY_ENABLED='0', CROWSL_UI_PORT='8080'),
            text=True, capture_output=True, timeout=3)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn('unsupported UI application port', result.stderr)
        self.assertNotIn('application-started', result.stdout)

    def test_preview_relay_targets_only_container_loopback_4173(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            preview = root / 'preview'
            preview.mkdir()
            record = root / 'socat-args'
            stub = root / 'socat'
            stub.write_text(f'#!/usr/bin/env bash\nprintf "%s\\n" "$*" >> "{record}"\nexec sleep 30\n')
            stub.chmod(0o755)
            script = ENTRYPOINT.read_text().replace('/run/crowsl-preview', str(preview))
            result = subprocess.run(['bash', '-c', script, 'entrypoint', 'one', '--', 'sleep', '0.1'],
                                    env=dict(self.env, PATH=str(root) + os.pathsep + os.environ['PATH'],
                                             CROWSL_PROXY_ENABLED='0', CROWSL_PREVIEW_ENABLED='1'),
                                    text=True, capture_output=True, timeout=3)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(f'UNIX-LISTEN:{preview}/preview.sock,mode=0600,fork TCP:127.0.0.1:4173',
                          record.read_text())
            self.assertFalse((preview / 'preview.sock').exists())

    def test_workspace_alias_exists_before_launch_and_rejects_retargeting(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace = root / 'workspace-fixture'
            workspace.mkdir()
            (workspace / 'project').write_text('ScriptRig')
            aliases = root / 'pi'
            alias = aliases / '42' / 'ClientA~ScriptRig'
            env = dict(self.env, CROWSL_PROXY_ENABLED='0', CROWSL_WORKSPACE_ALIAS=str(alias))
            # Relocate the two container paths into the fixture; no host paths
            # under /workspace or the container's /tmp namespace are modified.
            script = ENTRYPOINT.read_text().replace('/pi', str(aliases)).replace(
                '/workspace', str(workspace))

            def start():
                return subprocess.run(['bash', '-c', script, 'entrypoint', 'one', '--',
                                       'bash', '-c', '[[ -f "$CROWSL_WORKSPACE_ALIAS/project" ]]'],
                                      env=env, text=True, capture_output=True, timeout=3)

            for _ in range(2):
                result = start()
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(alias.readlink(), workspace)
            alias.unlink()
            alias.symlink_to(root)
            self.assertEqual(start().returncode, 2)
            self.assertEqual(alias.readlink(), root)

    def test_workspace_alias_rejects_legacy_and_malformed_paths(self):
        for alias in (
                '/tmp/crowsl-workspaces/' + '1' * 32 + '/ClientA',
                '/pi/../escape', '/pi/4/..', '/pi/4/.', '/pi/4/../escape', '/pi/4/unsafe+ZZ',
                '/pi/4/ClientA/ScriptRig'):
            with self.subTest(alias=alias):
                result = subprocess.run(
                    ['bash', str(ENTRYPOINT), 'one', '--', 'echo', 'application-started'],
                    env=dict(self.env, CROWSL_PROXY_ENABLED='0', CROWSL_WORKSPACE_ALIAS=alias),
                    text=True, capture_output=True, timeout=3)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn('invalid CroWSL workspace alias', result.stderr)
                self.assertNotIn('application-started', result.stdout)

    def test_term_reaches_application_and_descendants(self):
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory, 'ready')
            stopped = Path(directory, 'stopped')
            application = '''
import os, signal, subprocess, sys
from pathlib import Path
child = subprocess.Popen(['sleep', '60'])
def stop(signum, frame):
    child.wait(timeout=2)
    Path(sys.argv[2]).write_text('terminated')
    sys.exit(0)
signal.signal(signal.SIGTERM, stop)
Path(sys.argv[1]).write_text(str(os.getpid()))
signal.pause()
'''
            env = dict(self.env, CROWSL_PROXY_ENABLED='0')
            process = subprocess.Popen(
                ['bash', str(ENTRYPOINT), 'one', '--', sys.executable,
                 '-c', application, str(marker), str(stopped)],
                env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            try:
                deadline = time.monotonic() + 3
                while not marker.exists() and time.monotonic() < deadline:
                    if process.poll() is not None:
                        break
                    time.sleep(0.01)
                self.assertTrue(marker.exists(), 'application did not become ready')
                process.terminate()
                out, error = process.communicate(timeout=4)
                self.assertEqual(process.returncode, 143, error)
                self.assertEqual(stopped.read_text(), 'terminated')
            finally:
                if marker.exists():
                    try:
                        os.killpg(int(marker.read_text()), signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                if process.poll() is None:
                    process.kill()
                process.communicate(timeout=3)


class PaperclipEntrypointTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.env = os.environ.copy()
        self.env.pop('PAPERCLIP_AGENT_JWT_SECRET', None)
        self.env.pop('BETTER_AUTH_SECRET', None)
        self.env['PATH'] = str(self.root) + os.pathsep + self.env['PATH']
        node = self.root / 'node'
        node.write_bytes(br'''#!/usr/bin/env bash
if [[ "$1" == -p ]]; then
  exec "$REAL_NODE" "$@"
fi
[[ "$1" == /app/server/dist-runtime/index.mjs ]] || exit 2
printf '%s\n' "${PAPERCLIP_AGENT_JWT_SECRET:-${BETTER_AUTH_SECRET:-}}"
''')
        node.chmod(0o755)

    def start(self, home, **overrides):
        real_node = which('node')
        if not real_node:
            self.skipTest('Node.js unavailable')
        home.mkdir(exist_ok=True)
        return subprocess.run(
            ['bash', str(ROOT / 'images/paperclip/start.sh'), 'node', '/app/server/dist-runtime/index.mjs'],
            env=dict(self.env, PAPERCLIP_HOME=str(home), REAL_NODE=real_node, **overrides),
            capture_output=True, text=True, timeout=5)

    def test_paperclip_reuses_a_private_key_per_instance(self):
        first = self.root / 'first'
        results = [self.start(first), self.start(first), self.start(self.root / 'second')]
        for result in results:
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertRegex(result.stdout.strip(), r'^[a-f0-9]{64}$')
        self.assertEqual(results[0].stdout, results[1].stdout)
        self.assertNotEqual(results[0].stdout, results[2].stdout)
        secret = first / '.crowsl-agent-jwt-secret'
        self.assertEqual(secret.read_text(), results[0].stdout)
        if os.name == 'posix':
            self.assertEqual(secret.stat().st_mode & 0o777, 0o600)

    def test_paperclip_respects_configured_signing_secret(self):
        configured = self.root / 'configured'
        configured.mkdir()
        for setting in ('PAPERCLIP_AGENT_JWT_SECRET', 'BETTER_AUTH_SECRET'):
            with self.subTest(setting=setting):
                result = self.start(configured, **{setting: 'configured'})
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.strip(), 'configured')
        self.assertEqual(list(configured.iterdir()), [])

    def test_paperclip_refuses_to_replace_a_damaged_key(self):
        home = self.root / 'damaged'
        home.mkdir()
        secret = home / '.crowsl-agent-jwt-secret'
        secret.write_text('invalid')
        result = self.start(home)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('invalid Paperclip signing secret file', result.stderr)
        self.assertEqual(secret.read_text(), 'invalid')
