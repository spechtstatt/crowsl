"""Host-safe coverage for the WSL acceptance runner's input catalog."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


CATALOG = Path(__file__).with_name('CroWSL.TestCatalog.ps1').resolve()
POWERSHELL = shutil.which('pwsh') or (shutil.which('powershell') if os.name == 'nt' else None)


@unittest.skipUnless(POWERSHELL, 'PowerShell is required for catalog tests')
class AcceptanceCatalogTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()

    def run_catalog(self, body, *args):
        script = self.root / 'check.ps1'
        script.write_text(
            'param([string]$Catalog, [string]$Fixture)\n'
            '$ErrorActionPreference = "Stop"\n'
            'Set-StrictMode -Version Latest\n'
            '. $Catalog\n' + body,
            encoding='utf-8',
        )
        result = subprocess.run(
            [POWERSHELL, '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
             '-File', str(script), str(CATALOG), str(self.root), *map(str, args)],
            encoding='utf-8', capture_output=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return json.loads(result.stdout.strip().splitlines()[-1])

    def test_config_override_is_created_once_and_paths_follow_its_location(self):
        packages = self.root / 'packages'
        tests = packages / 'crowsl-0.2.3-test' / 'tests'
        tests.mkdir(parents=True)
        (tests.parent / 'SHA256SUMS').write_text('fixture\n', encoding='utf-8')
        defaults = json.loads(CATALOG.with_name('test-config.example.json').read_text(encoding='utf-8'))
        for key in defaults:
            if key.endswith('Directory') and key != 'sourceDirectory':
                defaults[key] = key.removesuffix('Directory')
        defaults['ubuntuImage'] = '../templates/ubuntu.tar'
        defaults['ubuntuUser'] = 'tester'
        (tests / 'test-config.example.json').write_text(json.dumps(defaults), encoding='utf-8')
        records = self.run_catalog('''
$tests = $args[0]
$path = $args[1]
$first = Get-CroWSLTestConfig -ScriptRoot $tests -Path $path
$edited = Get-Content -LiteralPath $first.ConfigPath -Raw | ConvertFrom-Json
$edited.ubuntuUser = 'second'
$edited | ConvertTo-Json | Set-Content -LiteralPath $first.ConfigPath -Encoding UTF8
$second = Get-CroWSLTestConfig -ScriptRoot $tests -Path $path
ConvertTo-Json -InputObject @($first, $second) -Compress
''', tests, packages / 'test-config.json')
        first, second = records
        self.assertTrue(first['Created'])
        self.assertFalse(second['Created'])
        self.assertEqual(Path(first['ConfigPath']), packages / 'test-config.json')
        self.assertEqual(Path(first['reportsDirectory']), packages / 'reports')
        self.assertEqual(Path(first['ubuntuImage']), self.root / 'templates' / 'ubuntu.tar')
        self.assertEqual(second['ubuntuUser'], 'second')

    def test_same_runtime_payload_has_one_identity_with_source_preferred(self):
        for name in ('crowsl-0.2.3', 'crowsl-0.2.3-test', 'crowsl-0.2.3-candidate'):
            package = self.root / name
            package.mkdir()
            for file, content in (
                ('VERSION', '0.2.3'),
                ('crowsl', 'different' if name.endswith('candidate') else 'same'),
                ('Install-CroWSL.ps1', '# fixture'),
                ('install-manifest.txt', 'VERSION\ninstall-manifest.txt\ncrowsl\n'),
                ('SHA256SUMS', name),
            ):
                (package / file).write_text(content, encoding='utf-8')
            if name.endswith('test'):
                (package / 'tests').mkdir()
                (package / 'tests' / 'run.sh').touch()
        records = self.run_catalog('''
$packages = @(Get-CroWSLTestPackages -Directory $Fixture)
ConvertTo-Json -InputObject $packages -Compress
''')
        self.assertEqual(len(records), 2)
        self.assertEqual({item['Version'] for item in records}, {'0.2.3'})
        self.assertEqual(len({item['Fingerprint'] for item in records}), 2)
        bundled = next(item for item in records if item['SourceDirectory'])
        self.assertEqual(Path(bundled['Path']), self.root / 'crowsl-0.2.3-test')

    def test_template_identity_comes_from_matching_sidecar_and_archive(self):
        image = self.root / 'pi.tar'
        image.write_bytes(b'fixture image')
        (self.root / 'unlabelled.vhdx').touch()
        metadata = dict(
            version='0.2.3', fingerprint='c' * 64, variant='pi', ubuntuVersion='24.04',
            sha256=hashlib.sha256(image.read_bytes()).hexdigest(), architecture='amd64',
            linuxUser='tester', workspace={'project': 'fixture'}, imagePath='other.tar',
        )
        Path(str(image) + '.json').write_text(json.dumps(metadata), encoding='utf-8')
        records = self.run_catalog('''
$templates = @(Get-CroWSLTestTemplates -Directory $Fixture)
ConvertTo-Json -InputObject $templates -Compress
''')
        self.assertEqual(len(records), 1)
        self.assertEqual(Path(records[0]['ImagePath']), image)
        self.assertEqual(records[0]['sha256'], metadata['sha256'])
        self.assertIn('Pi'.lower(), records[0]['Label'])

    def test_menu_can_select_distinct_variants_in_the_users_order(self):
        result = self.run_catalog('''
function Read-Host { '3, 1, 3' }
$items = 'pi', 'pi-web', 'paperclip' | ForEach-Object { [PSCustomObject]@{ Label = $_ } }
$selected = @(Select-CroWSLTestItem -Prompt 'Variants' -Items $items -Multiple)
ConvertTo-Json -InputObject @($selected.Label) -Compress
''')
        self.assertEqual(result, ['paperclip', 'pi'])

    def test_confirmation_retries_and_defaults_to_no(self):
        result = self.run_catalog('''
$answers = New-Object 'System.Collections.Generic.Queue[string]'
foreach ($answer in 'maybe', 'YES', '') { $answers.Enqueue($answer) }
function Read-Host { $answers.Dequeue() }
$accepted = Read-CroWSLTestConfirmation 'Run the test?'
$declined = Read-CroWSLTestConfirmation 'Run the test?'
ConvertTo-Json -InputObject @($accepted, $declined) -Compress
''')
        self.assertEqual(result, [True, False])

    def test_wsl_process_arguments_leave_options_unquoted(self):
        result = self.run_catalog('''
. (Join-Path (Split-Path -Parent $Catalog) 'CroWSL.TestHost.ps1')
$arguments = @('-d', 'crowsl-test-0123456789ab-source', '-u', 'tester', '--cd', '/', '--exec',
  'bash', '-c', 'cat > "$1"', 'stage-checks', '/tmp/a file', '')
$command = ($arguments | ForEach-Object { ConvertTo-CroWSLProcessArgument $_ }) -join ' '
ConvertTo-Json -InputObject $command -Compress
''')
        self.assertEqual(result, r'-d crowsl-test-0123456789ab-source -u tester --cd / --exec '
                                 r'bash -c "cat > \"$1\"" stage-checks "/tmp/a file" ""')
