"""Shutdown consent and final termination checks; no real WSL execution."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PWSH = shutil.which('pwsh') or (shutil.which('powershell') if os.name == 'nt' else None)


class InstallerUpdateTests(unittest.TestCase):
    def test_scoped_termination_and_cleanup_order(self):
        source = (ROOT / 'Install-CroWSL.ps1').read_text()
        self.assertLess(source.index('$wasRunning ='), source.index('$kernel ='))
        self.assertLess(source.index("Read-Host 'Update CroWSL"), source.index('$stage = $null'))
        self.assertNotIn('wsl.exe --shutdown', source)
        self.assertIn('if ($leaveStopped)', source)
        # Installation needs a running target; no unconditional update shutdown
        # may precede staging. Configuration-triggered restarts remain separate.
        before_staging = source.split("$stage = (Invoke-Wsl", 1)[0]
        self.assertNotIn('wsl.exe --terminate', before_staging)
        final = source[source.index('} finally {\n  try {'):]
        self.assertLess(final.index("@('rm', '-rf', '--', $stage)"), final.index('& wsl.exe --terminate $Distro'))
        self.assertIn('  crowsl upgrade', final)

    @unittest.skipUnless(PWSH, 'PowerShell is not installed')
    def test_consent_decision_matrix(self):
        source = (ROOT / 'Install-CroWSL.ps1').read_text()
        block = source.split('# Read metadata only; do not execute the previous installation.\n', 1)[1]
        block = block.split('# WSL must restart after configuration changes.', 1)[0]
        with tempfile.TemporaryDirectory() as directory:
            script = Path(directory) / 'decision.ps1'
            for old, running, consent, noninteractive, answer, allowed, stopped in (
                ('0.2.0', True, False, False, 'n', False, False),
                ('0.2.0', True, False, False, '', False, False),
                ('0.2.0', True, False, False, 'y', True, True),
                ('0.2.0', True, False, True, '', False, False),
                ('0.2.0', True, True, True, '', True, True),
                ('0.2.0', False, False, True, '', True, True),
                ('', True, False, True, '', True, False),
            ):
                with self.subTest(old=old, running=running, consent=consent, noninteractive=noninteractive, answer=answer):
                    script.write_text(
                        "$ErrorActionPreference='Stop'\n$Distro='Fixture'\n$RepairCertificates=$false\n"
                        f"$wasRunning=${str(running).lower()}\n$ConfirmShutdown=${str(consent).lower()}\n"
                        f"$canPrompt=${str(not noninteractive).lower()}\n"
                        f"function Invoke-Wsl {{ return '{old}' }}\n"
                        f"function Read-Host {{ return '{answer}' }}\n"
                        'try {\n' + block + '\nWrite-Output "allowed:$leaveStopped"\n} catch { Write-Output "cancelled" }')
                    result = subprocess.run([PWSH, '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
                                             '-File', str(script)],
                                            capture_output=True, text=True, timeout=10)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    expected = f'allowed:{str(stopped)}' if allowed else 'cancelled'
                    self.assertIn(expected, result.stdout)
