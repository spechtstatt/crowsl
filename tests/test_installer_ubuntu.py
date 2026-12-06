"""Exercise the installer's Ubuntu probe without WSL or host configuration writes."""
import os
from pathlib import Path
import re
import shlex
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class InstallerUbuntuTests(unittest.TestCase):
    def test_linux_commands_bypass_default_shell(self):
        installer = (ROOT / 'Install-CroWSL.ps1').read_text()
        commands = [line for line in installer.splitlines()
                    if '& wsl.exe -d $Distro' in line]
        self.assertTrue(commands)
        for command in commands:
            self.assertIn(' --exec ', command)

    def test_probe_survives_legacy_native_quote_removal(self):
        installer = (ROOT / 'Install-CroWSL.ps1').read_text()
        probe, = re.findall(r"Invoke-Wsl -LinuxArgs @\('sh', '-c', '([^']*)'\)", installer)
        with tempfile.TemporaryDirectory() as directory:
            release = Path(directory) / 'os-release'
            for value in ('ubuntu', 'debian', '', 'ubuntu debian', 'ubuntu*'):
                for legacy in (False, True):
                    with self.subTest(value=value, legacy=legacy):
                        release.write_text('ID=' + shlex.quote(value) + '\n')
                        command = probe.replace('"', '') if legacy else probe
                        command = command.replace('/etc/os-release', shlex.quote(str(release)))
                        env = dict(os.environ, ID='')
                        result = subprocess.run(['sh', '-c', command], env=env,
                                                capture_output=True, text=True, timeout=5)
                        self.assertEqual(result.returncode, 0 if value == 'ubuntu' else 1,
                                         result.stderr)

            # Missing ID must be rejected, not treated as a shell syntax error.
            release.write_text('NAME=Unknown\n')
            env = dict(os.environ)
            env.pop('ID', None)
            command = probe.replace('/etc/os-release', shlex.quote(str(release)))
            result = subprocess.run(['sh', '-c', command], env=env,
                                    capture_output=True, text=True, timeout=5)
            self.assertEqual(result.returncode, 1, result.stderr)
