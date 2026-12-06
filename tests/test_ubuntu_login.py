"""Ubuntu login behavior is local, conditional and independent of host state."""
from contextlib import redirect_stdout
import importlib.util
import io
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
ADAPTER = ROOT / 'provisioning/distributions'
spec = importlib.util.spec_from_file_location('ubuntu_login', ADAPTER / 'ubuntu.py')
ubuntu = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ubuntu)


class UbuntuLoginTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def test_missing_and_zero_state_are_quiet(self):
        self.assertEqual(ubuntu.notices(self.root), [])
        self.write('var/lib/update-notifier/updates-available',
                   '0 updates can be applied immediately.\nUbuntu Pro advertisement\n')
        self.write('var/lib/unattended-upgrades/kept-back', '\n')
        self.assertEqual(ubuntu.notices(self.root), [])

    def test_cached_notices_and_no_promotional_text(self):
        cache = self.write('var/lib/update-notifier/updates-available',
                           '12 updates can be applied immediately.\n'
                           '3 additional security updates with ESM Apps.\nBuy something!\n')
        self.write('var/lib/unattended-upgrades/kept-back', 'package-a\npackage-b\n')
        self.write('run/reboot-required', '*** System restart required ***\n')
        before = cache.stat().st_mtime_ns
        messages = ubuntu.notices(self.root)
        self.assertEqual(len(messages), 3)
        self.assertIn('12 package updates', messages[0])
        self.assertIn('2 updates could not be installed automatically', messages[1])
        self.assertIn('Stop your agents', messages[2])
        self.assertNotIn('ESM', '\n'.join(messages))
        self.assertNotIn('Buy', '\n'.join(messages))
        self.assertEqual(cache.stat().st_mtime_ns, before)
        cache.write_text('5 packages can be updated.\n')
        self.assertIn('5 package updates', ubuntu.notices(self.root)[0])

    def test_display_only_on_ubuntu_and_only_when_needed(self):
        for distro, messages, expected in [('ubuntu', [], ''), ('debian', ['notice'], ''),
                                          ('ubuntu', ['notice'], 'Ubuntu maintenance:\nnotice\n\n')]:
            output = io.StringIO()
            with patch.object(ubuntu.platform, 'freedesktop_os_release', return_value={'ID': distro}), \
                    patch.object(ubuntu, 'notices', return_value=messages), redirect_stdout(output):
                ubuntu.main()
            self.assertEqual(output.getvalue(), expected)

    def test_global_suppression_precedes_ubuntu_hook_without_user_files(self):
        # Source the real adapter against a fixture os-release, in a fresh shell.
        for distro in ('ubuntu', 'debian'):
            release = self.write('os-release', f'ID={distro}\n')
            adapter = self.write('crowsl-ubuntu.sh', (ADAPTER / 'ubuntu.sh').read_text().replace(
                '/etc/os-release', str(release)))
            hook = self.write('update-motd.sh',
                              '[ -n "${MOTD_SHOWN:-}" ] || echo unwanted-welcome\n')
            command = '. "$1"; . "$2"; env | grep "^MOTD_SHOWN=" || :'
            result = subprocess.run(['dash', '-uc', command, 'test', str(adapter), str(hook)],
                                    env={'PATH': '/usr/bin:/bin', 'HOME': str(self.root)},
                                    capture_output=True, text=True, check=True)
            self.assertEqual(result.stdout, 'MOTD_SHOWN=crowsl\n' if distro == 'ubuntu'
                             else 'unwanted-welcome\n')
            self.assertFalse((self.root / '.hushlogin').exists())
            self.assertFalse((self.root / '.motd_shown').exists())
        self.assertLess('crowsl-ubuntu.sh', 'update-motd.sh')


if __name__ == '__main__':
    unittest.main()
