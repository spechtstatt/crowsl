"""Host-safe installer selection tests; require PowerShell, never invoke real WSL."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PWSH = shutil.which('pwsh') or (shutil.which('powershell') if os.name == 'nt' else None)


@unittest.skipUnless(PWSH, 'PowerShell required for interactive installer selection tests')
class InstallerSelectionTests(unittest.TestCase):
    def select(self, instances, answers=(), distro=None, list_exit=0, interactive=True, running=()):
        # Execute the actual installer through target selection, before any WSL probes/writes.
        installer = (ROOT / 'Install-CroWSL.ps1').read_text().split('$kernel =', 1)[0]
        if interactive:
            installer = installer.replace('[Console]::IsInputRedirected -or [Console]::IsOutputRedirected', '$false')
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'installer.ps1').write_text(installer + '\nWrite-Output "SELECTED:$Distro"\n')
            (root / 'VERSION').write_text('9.8.7\n', encoding='utf-8')
            (root / 'input.json').write_text(json.dumps(dict(instances=instances, answers=answers, running=running)))
            (root / 'test.ps1').write_text('''
$ErrorActionPreference = 'Stop'
$data = Get-Content -Raw "$PSScriptRoot/input.json" | ConvertFrom-Json
$answers = New-Object 'System.Collections.Generic.Queue[string]'
foreach ($answer in $data.answers) { $answers.Enqueue($answer) }
function wsl.exe {
  $global:LASTEXITCODE = LIST_EXIT
  if ($args -contains '--running') { $data.running } else { $data.instances }
}
function Read-Host {
  param([string]$Prompt)
  if (-not $answers.Count) { throw 'Unexpected prompt' }
  return $answers.Dequeue()
}
& "$PSScriptRoot/installer.ps1" -Source $PSScriptRoot DISTRO_ARG
'''.replace('LIST_EXIT', str(list_exit)).replace(
                'DISTRO_ARG', '' if distro is None else "-Distro '" + distro.replace("'", "''") + "'"))
            return subprocess.run([PWSH, '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
                                   '-File', str(root / 'test.ps1')],
                                  capture_output=True, text=True, timeout=20)

    def test_numbered_selection_and_invalid_answer_retry(self):
        result = self.select(['Ubuntu', 'Agent Sandbox'], ['invalid', '3', '2'], running=['Ubuntu'])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.startswith('CroWSL 9.8.7 installer\n\nWSL distribution\n'), result.stdout)
        self.assertIn('  1) Ubuntu\n  2) Agent Sandbox\n  0) Exit\n\n', result.stdout)
        self.assertIn("Starting WSL distribution 'Agent Sandbox'...\n\nSELECTED:Agent Sandbox", result.stdout)

    def test_single_distribution_still_requires_selection(self):
        result = self.select(['Ubuntu'], ['1'])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('SELECTED:Ubuntu', result.stdout)
        self.assertNotEqual(self.select(['Ubuntu']).returncode, 0)

    def test_explicit_distribution_skips_prompt(self):
        result = self.select(['Ubuntu', 'Other'], distro='Ubuntu', running=['Ubuntu'])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.startswith('CroWSL 9.8.7 installer\n\n'), result.stdout)
        self.assertNotIn('Choose a dedicated Ubuntu WSL2 distribution', result.stdout)
        self.assertNotIn('Starting WSL distribution', result.stdout)
        self.assertIn('SELECTED:Ubuntu', result.stdout)

    def test_cancel_does_not_select_target(self):
        for answer in ('q', '0', ''):
            with self.subTest(answer=answer):
                result = self.select(['Ubuntu'], [answer])
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('Installation cancelled', result.stderr)
                self.assertNotIn('SELECTED:', result.stdout)

    def test_empty_list_and_unknown_explicit_target(self):
        for instances, distro in (([], None), (['Ubuntu'], 'Missing')):
            with self.subTest(instances=instances, distro=distro):
                result = self.select(instances, distro=distro)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn('SELECTED:', result.stdout)

    def test_failed_list_does_not_prompt_or_select(self):
        result = self.select(['Ubuntu'], list_exit=1)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Could not list WSL distributions', result.stderr)

    def test_redirected_installer_requires_explicit_distribution(self):
        result = self.select(['Ubuntu'], interactive=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Supply -Distro', result.stderr)
