"""Host-safe tests for optional shared Git identity onboarding."""
import os
from pathlib import Path
import pty
import re
import select
import time
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
GIT_ENV = dict(os.environ, GIT_CEILING_DIRECTORIES=str(ROOT.parent))


class SharedIdentityTests(unittest.TestCase):
    def git_config(self, target, *args):
        return subprocess.run(['git', 'config', '--file', str(target), *args],
                              capture_output=True, text=True, check=True, cwd=target.parents[2])

    def run_bash(self, body, *, noninteractive=None):
        with self.subTest():
            temporary = tempfile.TemporaryDirectory()
            self.addCleanup(temporary.cleanup)
            directory = temporary.name
            repo = Path(directory) / 'project'
            repo.mkdir()
            subprocess.run(['git', 'init', '-q', str(repo)], check=True)
            subprocess.run(['git', '-C', str(repo), '-c', 'user.name=Latest Author',
                            '-c', 'user.email=latest@example.test', 'commit', '--allow-empty', '-qm', 'initial'], check=True)
            state = Path(directory) / 'state'
            env = dict(GIT_ENV, STATE_DIR=str(state), PROJECT=str(repo))
            if noninteractive is not None:
                env['NON_INTERACTIVE'] = noninteractive
            state_shell = "'" + str(state).replace("'", "'\\''") + "'"
            body = body.replace('"$STATE_DIR', f'"{state}').replace('$STATE_DIR', str(state))
            script = f'set -Eeuo pipefail\nSTATE_DIR={state_shell}\nsource lib/common.sh\nsource lib/shared_identity.sh\ncd "$HOME"\n' + body
            result = subprocess.run(['bash', '-c', script], cwd=ROOT, env=env,
                                    capture_output=True, text=True)
            target = state / 'shared' / '.gitconfig'
            return result, target, Path(directory)

    def test_sourcing_does_not_create_shared_state(self):
        result, target, _ = self.run_bash(':')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(target.exists())

    def test_noninteractive_never_guesses_or_creates_file(self):
        result, target, _ = self.run_bash('shared_identity_onboard "$PROJECT"', noninteractive='yes')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(target.exists())

    def test_existing_empty_file_is_preserved(self):
        result, target, _ = self.run_bash('mkdir -p "$STATE_DIR/shared"; : > "$STATE_DIR/shared/.gitconfig"; shared_identity_onboard "$PROJECT"')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(target.read_bytes(), b'')

    def test_writer_stores_only_identity_and_refuses_overwrite(self):
        result, target, _ = self.run_bash('shared_identity_write "A User" "a@example.test"; shared_identity_write Changed changed@example.test || :')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(target.read_text(), '[user]\n\tname = A User\n\temail = a@example.test\n')
        parsed = self.git_config(target, '--get-regexp', '^user\\.')
        self.assertIn('user.name A User', parsed.stdout)
        self.assertIn('user.email a@example.test', parsed.stdout)
        self.assertEqual(target.stat().st_mode & 0o777, 0o600)
        self.assertFalse(any(word in target.read_text().lower() for word in ('token', 'password', 'credential')))

    def test_writer_handles_symlink_without_following_or_replacing(self):
        result, target, directory = self.run_bash('mkdir -p "$STATE_DIR/shared"; printf sentinel > "$STATE_DIR/outside"; ln -s "$STATE_DIR/outside" "$STATE_DIR/shared/.gitconfig"; shared_identity_write Name name@example.test || :')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(target.is_symlink())
        self.assertEqual((directory / 'state' / 'outside').read_text(), 'sentinel')

    def test_writer_rejects_newlines(self):
        result, target, _ = self.run_bash("shared_identity_write $'Name\\n[evil]' email@example.test || :")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(target.exists())

    def test_writer_quotes_git_metacharacters(self):
        result, target, _ = self.run_bash("shared_identity_write 'A # user' 'a@example.test'")
        self.assertEqual(result.returncode, 0, result.stderr)
        parsed = self.git_config(target, '--get', 'user.name')
        self.assertEqual(parsed.stdout.strip(), 'A # user')

    def test_yes_does_not_confirm_latest_author_suggestion(self):
        result, target, _ = self.run_bash('shared_identity_onboard "$PROJECT"', noninteractive='yes')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(target.exists())

    def test_interactive_suggested_author_requires_explicit_confirmation(self):
        result, target, _ = self.run_pty('y\n')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(target.exists())
        self.assertEqual(self.git_config(target, '--get', 'user.email').stdout.strip(),
                         'latest@example.test')
        self.assertIn('Latest Author', result.stderr)

    def test_interactive_decline_suggestion_then_decline_custom_identity(self):
        result, target, _ = self.run_pty('n\nn\n')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(target.exists())
        self.assertIn('Set a custom shared Git identity?', result.stderr)

    def test_interactive_decline_suggestion_then_enter_custom_identity(self):
        result, target, _ = self.run_pty('n\ny\nCustom Author\ncustom@example.test\n')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.git_config(target, '--get', 'user.name').stdout.strip(),
                         'Custom Author')
        output = re.sub(r'\n{3,}', '\n\n', result.stderr.replace('\r\n', '\n'))
        self.assertIn('Email: latest@example.test\n\nUse this Git identity?', output)
        self.assertIn('Use this Git identity? [y/N]: n\n\nSet a custom shared Git identity?', output)
        self.assertIn('Git author name: Custom Author\n\nGit author email: custom@example.test\n\nSaved shared Git identity', output)

    def test_interactive_yes_does_not_skip_confirmation(self):
        result, target, _ = self.run_pty('n\nn\n', yes=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(target.exists())
        self.assertIn('Use this Git identity?', result.stderr)

    def run_pty(self, answers, *, yes=False):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        directory = Path(temporary.name)
        repo = directory / 'project'
        repo.mkdir()
        subprocess.run(['git', 'init', '-q', str(repo)], check=True)
        subprocess.run(['git', '-C', str(repo), '-c', 'user.name=Latest Author',
                        '-c', 'user.email=latest@example.test', 'commit', '--allow-empty',
                        '-qm', 'initial'], check=True)
        state = directory / 'state'
        script = (f"set -Eeuo pipefail\nSTATE_DIR='{state}'\n"
                  f"source '{ROOT}/lib/common.sh'\nsource '{ROOT}/lib/shared_identity.sh'\ncd '{directory}'\n"
                  f"ASSUME_YES={'yes' if yes else 'no'}\n"
                  f"shared_identity_onboard '{repo}'\n")
        master, slave = pty.openpty()
        process = subprocess.Popen(['bash', '-c', script], cwd=ROOT, stdin=slave, stdout=slave,
                                   stderr=slave, close_fds=True, preexec_fn=os.setsid)
        os.close(slave)
        output = bytearray()
        pending = answers.encode()
        deadline = time.monotonic() + 5
        prompt_count = 0
        sent_count = 0
        while process.poll() is None and time.monotonic() < deadline:
            readable, _, _ = select.select([master], [], [], 0.05)
            if readable:
                try:
                    output.extend(os.read(master, 4096))
                except OSError:
                    break
            prompts = output.count(b'Use this Git identity?') + output.count(b'Set a custom shared Git identity?')
            prompts += output.count(b'Git author name:') + output.count(b'Git author email:')
            if prompts > prompt_count and sent_count < len(answers.splitlines()):
                prompt_count = prompts
                line = answers.splitlines()[sent_count] + '\n'
                os.write(master, line.encode())
                sent_count += 1
        if process.poll() is None:
            process.kill()
        process.wait()
        os.close(master)
        decoded = output.decode(errors='replace')
        return subprocess.CompletedProcess(['bash'], process.returncode, decoded, decoded), state / 'shared' / '.gitconfig', directory

    def test_latest_author_extraction_returns_author_not_commit_message(self):
        result, _, _ = self.run_bash('shared_identity_latest_author "$PROJECT"')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip().splitlines(), ['Latest Author', 'latest@example.test'])


if __name__ == '__main__':
    unittest.main()
