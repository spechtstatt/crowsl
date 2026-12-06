import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from test_acceptance_catalog import POWERSHELL


TESTS = Path(__file__).resolve().parent
SUPERVISOR = TESTS / 'Invoke-CroWSLTestSupervisor.ps1'


@unittest.skipUnless(POWERSHELL, 'PowerShell is unavailable')
class AcceptanceSupervisorTests(unittest.TestCase):
    def run_fixture(self, exit_code=0, prompt=False):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        report = root / 'reports' / 'fixture' / 'run.json'
        report.parent.mkdir(parents=True)
        report.write_text('{}', encoding='utf-8')
        runner = root / 'runner.ps1'
        prompt_line = "Write-Output '[sudo: authenticate] Password:'" if prompt else ''
        runner.write_text(f"""
param(
  [string]$Stage, [string]$Build, [switch]$AllowWsl,
  [string]$Config, [string]$Version, [string]$Template,
  [string[]]$Variant, [switch]$ExportTemplates, [switch]$Cleanup
)
Write-Output 'fixture stdout'
{prompt_line}
[Console]::Error.WriteLine('fixture stderr')
Write-Output '  Report: {report}'
exit {exit_code}
""", encoding='utf-8')
        output = root / 'supervisor'
        result = subprocess.run([
            POWERSHELL, '-NoProfile', '-NonInteractive', '-File', str(SUPERVISOR),
            '-Runner', str(runner), '-OutputDirectory', str(output),
            '-Stage', 'full', '-Version', '1.2.3',
            '-PollSeconds', '1',
        ], text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        state = json.loads((output / 'state.json').read_text(encoding='utf-8-sig'))
        return result, output, state

    def test_captures_logs_and_report_in_compact_state(self):
        result, output, state = self.run_fixture()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(state['status'], 'PASS')
        self.assertEqual(state['exitCode'], 0)
        self.assertEqual(state['variants'], ['pi', 'pi-web', 'paperclip'])
        self.assertTrue(state['report'].endswith('run.json'))
        self.assertIn('fixture stdout', (output / 'stdout.log').read_text())
        self.assertIn('fixture stderr', (output / 'stderr.log').read_text())

    def test_records_failure_and_prompt_without_echoing_full_logs(self):
        result, _, state = self.run_fixture(exit_code=7, prompt=True)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(state['status'], 'FAIL')
        self.assertEqual(state['exitCode'], result.returncode)
        self.assertTrue(state['promptDetected'])
        self.assertNotIn('fixture stdout', result.stdout)
        self.assertNotIn('fixture stderr', result.stderr)


if __name__ == '__main__':
    unittest.main()
