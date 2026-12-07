import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
CONTAINERFILE = ROOT / 'images/pi/Containerfile'
SHARED_CONFIG = '/run/crowsl-shared/.gitconfig'


class SharedGitIntegrationTests(unittest.TestCase):
    def test_pi_global_git_paths_use_instance_volume(self):
        recipe = CONTAINERFILE.read_text()
        self.assertIn('ln -s .pi/gitconfig /home/node/.gitconfig', recipe)
        self.assertIn('ln -s ../.pi/git /home/node/.config/git', recipe)
        entrypoint = (ROOT / 'images/pi/proxy-entrypoint.sh').read_text()
        self.assertIn('mkdir -p -- /home/node/.pi/git', entrypoint)

    @unittest.skipIf(os.name == 'nt', 'requires Unix symbolic links and Git path semantics')
    def test_standard_global_git_config_survives_recreated_home(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            persistent = root / 'persistent'
            persistent.mkdir()
            (persistent / 'git').mkdir()
            shared = root / 'shared'
            shared.write_text('[user]\n    name = shared\n')
            system = root / 'system'
            system.write_text(f'[include]\n    path = {shared.as_posix()}\n')

            def home(name):
                path = root / name
                (path / '.config').mkdir(parents=True)
                (path / '.pi').symlink_to(persistent, target_is_directory=True)
                (path / '.gitconfig').symlink_to('.pi/gitconfig')
                (path / '.config/git').symlink_to('../.pi/git', target_is_directory=True)
                return path

            # Do not let the source checkout's local Git config override the fixture.
            first = home('first')
            env = dict(os.environ, HOME=str(first), XDG_CONFIG_HOME=str(first / '.config'),
                       GIT_CONFIG_SYSTEM=str(system))
            env.pop('GIT_CONFIG_GLOBAL', None)
            subprocess.run(['git', 'config', '--global', 'user.name', 'instance'], cwd=root, env=env, check=True)
            self.assertTrue((persistent / 'gitconfig').is_file())
            second = home('second')
            env.update(HOME=str(second), XDG_CONFIG_HOME=str(second / '.config'))
            result = subprocess.run(['git', 'config', '--get', 'user.name'], cwd=root, env=env,
                                    text=True, capture_output=True, check=True)
            self.assertEqual(result.stdout.strip(), 'instance')
            subprocess.run(['git', 'config', '--global', '--unset', 'user.name'], cwd=root, env=env, check=True)
            result = subprocess.run(['git', 'config', '--get', 'user.name'], cwd=root, env=env,
                                    text=True, capture_output=True, check=True)
            self.assertEqual(result.stdout.strip(), 'shared')

    def test_image_wires_shared_config_as_system_include(self):
        """Exercise Git's real system/global/local config precedence without touching host config."""
        text = CONTAINERFILE.read_text()
        self.assertIn(str(SHARED_CONFIG), text)
        self.assertRegex(text, r'(?m)^RUN .*git config --system')

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            system = root / 'system.gitconfig'
            global_config = root / 'global.gitconfig'
            local = root / 'repo/.git/config'
            shared = root / 'shared.gitconfig'
            subprocess.run(['git', 'init', '-q', str(root / 'repo')], check=True)
            shared.write_text('[user]\n    name = shared\n[core]\n    editor = shared-editor\n')
            system.write_text(f'[include]\n    path = {shared.as_posix()}\n')
            global_config.write_text('[user]\n    name = instance\n[core]\n    editor = instance-editor\n')
            with local.open('a') as config:
                config.write('\n[user]\n    name = repository\n')

            def git(*args):
                env = dict(os.environ, GIT_CONFIG_NOSYSTEM='0', GIT_CONFIG_SYSTEM=str(system),
                           GIT_CONFIG_GLOBAL=str(global_config), HOME=str(root), XDG_CONFIG_HOME=str(root / 'xdg'))
                return subprocess.run(['git', '-C', str(root / 'repo'), *args], env=env,
                                      text=True, capture_output=True, check=True).stdout.strip()

            self.assertEqual(git('config', '--get', 'user.name'), 'repository')
            self.assertEqual(git('config', '--get', 'core.editor'), 'instance-editor')
            self.assertEqual(git('-c', 'user.name=command', 'config', '--get', 'user.name'), 'command')
            subprocess.run(['git', '-C', str(root / 'repo'), 'config', '--local', '--unset', 'user.name'], check=True)
            self.assertEqual(git('config', '--get', 'user.name'), 'instance')
            global_config.write_text('[core]\n    editor = instance-editor\n')
            self.assertEqual(git('config', '--get', 'user.name'), 'shared')

            # A dangling optional include is harmless; Git returns its normal missing-key status.
            system.write_text(f'[include]\n    path = {(root / "absent.gitconfig").as_posix()}\n')
            result = subprocess.run(['git', '-C', str(root / 'repo'), 'config', '--get', 'user.name'],
                                    env=dict(os.environ, GIT_CONFIG_SYSTEM=str(system),
                                             GIT_CONFIG_GLOBAL=str(root / 'empty-global'), HOME=str(root)),
                                    text=True, capture_output=True)
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertNotIn('unable to read', result.stderr.lower())


if __name__ == '__main__':
    unittest.main()
