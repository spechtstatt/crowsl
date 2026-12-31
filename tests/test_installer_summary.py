"""Completion output tests; PowerShell cases never invoke WSL."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PWSH = shutil.which('pwsh') or (shutil.which('powershell') if os.name == 'nt' else None)
MARKER = '# Keep the completion summary after all checks and staging cleanup.'


class InstallerSummaryTests(unittest.TestCase):
    def test_connectivity_progress_is_printed_before_the_first_probe(self):
        installer = (ROOT / 'Install-CroWSL.ps1').read_text()
        progress = installer.index("Write-Host 'Testing HTTPS connectivity...'")
        probe = installer.index('& wsl.exe -d $Distro -u root --exec @checkArgs')
        self.assertLess(progress, probe)

    def test_summary_follows_cleanup_and_version_is_captured_before_install(self):
        installer = (ROOT / 'Install-CroWSL.ps1').read_text()
        self.assertLess(installer.index("@('rm', '-rf', '--', $stage)"),
                        installer.index(MARKER))
        self.assertLess(installer.index('$previousVersion ='),
                        installer.index("@('bash', \"$stage/crowsl\", 'install'"))
        self.assertIn('$installedVersion = (Invoke-Wsl -AsUser $defaultUser', installer)

    @unittest.skipUnless(PWSH, 'PowerShell required for installer output tests')
    def test_fresh_update_repeat_and_repair_summaries(self):
        summary = (ROOT / 'Install-CroWSL.ps1').read_text().split(MARKER, 1)[1]
        cases = [
            ('', False, 'CroWSL 0.2.1 installed', True),
            ('0.2.0', False, 'CroWSL updated from 0.2.0 to 0.2.1', False),
            ('0.2.1', False, 'CroWSL 0.2.1 reinstalled', False),
            ('', True, 'CroWSL certificate repair complete.', False),
        ]
        with tempfile.TemporaryDirectory() as directory:
            script = Path(directory) / 'summary.ps1'
            for previous, repair, expected, onboarding in cases:
                with self.subTest(previous=previous, repair=repair):
                    script.write_text(
                        f"$previousVersion = '{previous}'\n"
                        "$installedVersion = '0.2.1'\n"
                        "$Distro = 'Agent''s Sandbox'\n"
                        f"$RepairCertificates = ${str(repair).lower()}\n" + summary)
                    result = subprocess.run(
                        [PWSH, '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', str(script)],
                        capture_output=True, text=True, timeout=20)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertTrue(result.stdout.startswith('\n'), result.stdout)
                    self.assertIn(expected, result.stdout)
                    self.assertEqual('  crowsl crow' in result.stdout, onboarding)
                    self.assertEqual("  wsl -d 'Agent''s Sandbox'" in result.stdout, not repair)
                    last_line = (
                        '  PASS  HTTPS connectivity checks' if repair else
                        '  crowsl crow' if onboarding else '  crowsl upgrade'
                    )
                    self.assertEqual(result.stdout.splitlines()[-2:], [last_line, ''])
