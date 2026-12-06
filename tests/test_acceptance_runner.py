"""Host-safe orchestration checks. The fixture replaces all WSL operations."""
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from test_acceptance_catalog import POWERSHELL

TESTS = Path(__file__).resolve().parent
FAKE_HOST = """
function Import-CroWSLTestDistro($Name) { $script:registeredDistros += $Name }
function Assert-CroWSLFileHash { }
function Copy-CroWSLWslBytes { }
function Get-CroWSLRegisteredDistros { $script:registeredDistros }
function Export-CroWSLTestDistro($Name, $Path) {
  [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($Path))
  [IO.File]::WriteAllText($Path, $Name)
}
function Get-CroWSLWorkspace($Root, $Name) {
  $path = Join-Path $Root $Name
  [void][IO.Directory]::CreateDirectory($path)
  $path
}
function Invoke-CroWSLNative($Program, $Arguments) {
  if ($Arguments[0] -eq '-d') { 'tester' }
}
function Invoke-CroWSLLinux($Distro, $User, $Arguments) {
  switch ($Arguments[0]) {
    sha256sum { 'unchanged' }
    uname { 'x86_64' }
    cat { 'VERSION_ID="24.04"' }
    bash {
      if ($Arguments[3] -eq 'first') { $script:fixtureWorkspace = $Arguments[6] }
      if ($Arguments[3] -eq 'existing') {
        [IO.File]::WriteAllText((Join-Path $script:fixtureWorkspace 'crowsl-acceptance.txt'), 'smoke')
      }
    }
  }
}
"""


@unittest.skipUnless(POWERSHELL, 'PowerShell is required for runner tests')
class AcceptanceRunnerTests(unittest.TestCase):
    def fixture_package(self, local, host):
        package = local / 'crowsl-0.2.3'
        scripts = package / 'tests'
        scripts.mkdir(parents=True)
        for name in ('Invoke-CroWSLTests.ps1', 'CroWSL.TestCatalog.ps1'):
            shutil.copyfile(TESTS / name, scripts / name)
        defaults = json.loads((TESTS / 'test-config.example.json').read_text(encoding='utf-8'))
        for key in defaults:
            if key.endswith('Directory') and key != 'sourceDirectory':
                defaults[key] = key.removesuffix('Directory')
        defaults['packagesDirectory'] = '.'
        (scripts / 'test-config.example.json').write_text(json.dumps(defaults), encoding='utf-8')
        (scripts / 'CroWSL.TestHost.ps1').write_text(host, encoding='utf-8')
        for name, content in (
            ('VERSION', '0.2.3'),
            ('crowsl', 'fixture'),
            ('Install-CroWSL.ps1', '# fixture'),
            ('install-manifest.txt', 'VERSION\ninstall-manifest.txt\ncrowsl\n'),
            ('SHA256SUMS', 'fixture'),
        ):
            (package / name).write_text(content, encoding='utf-8')
        return scripts / 'Invoke-CroWSLTests.ps1'

    def run_runner(self, script, *args):
        return subprocess.run(
            [POWERSHELL, '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
             '-File', str(script), *map(str, args)],
            capture_output=True, encoding='utf-8', timeout=30,
        )

    def test_first_run_shows_shared_inputs_and_rerun_without_prompting(self):
        with tempfile.TemporaryDirectory() as temporary:
            local = Path(temporary).resolve()
            runner = self.fixture_package(local, "function wsl.exe { throw 'Unexpected WSL call' }")
            config = local / "operator's config.json"
            result = self.run_runner(runner, '-Config', config)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertTrue(result.stdout.startswith('CroWSL 0.2.3 test runner\n\n'), result.stdout)
            self.assertTrue(config.is_file())
            self.assertIn(f'No tests are available with the current inputs.\n\n'
                          f'Tests that start from Ubuntu\n  Config created: {config}\n', result.stdout)
            self.assertEqual(result.stdout.count('  ubuntuImage  '), 1)
            self.assertEqual(result.stdout.count('  ubuntuUser   '), 1)
            self.assertIn("operator''s config.json'\n\nOther test inputs", result.stdout)
            self.assertNotIn('Place an extracted CroWSL package', result.stdout)
            self.assertNotIn('Choose a number', result.stdout)
            self.assertNotIn('unavailable. Configure', result.stdout)
            self.assertFalse((local / 'reports').exists())

            settings = json.loads(config.read_text(encoding='utf-8'))
            settings.update(ubuntuImage='missing Ubuntu.tar', ubuntuUser='tester')
            config.write_text(json.dumps(settings), encoding='utf-8')
            result = self.run_runner(runner, '-Config', config)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn(f'Current path:\n    {local / settings["ubuntuImage"]}', result.stdout)
            self.assertNotIn('  ubuntuUser   ', result.stdout)
            self.assertNotIn('Config created', result.stdout)

    def test_available_menu_precedes_blocked_choices_and_uses_exit_default(self):
        with tempfile.TemporaryDirectory() as temporary:
            local = Path(temporary).resolve()
            host = '''
function wsl.exe { throw 'Unexpected WSL call' }
function Read-Host {
    param($Prompt)
    Write-Host $Prompt
    if ($false -and $Prompt -eq 'Choose a number [0]') { return '1' }
    return ''
}
'''
            runner = self.fixture_package(local, host)
            older = runner.parent.parent
            for version in ('0.2.9', '0.2.10'):
                package = local / f'crowsl-{version}'
                shutil.copytree(older, package)
                (package / 'VERSION').write_text(version + '\n', encoding='utf-8')
            (local / 'ubuntu.tar').touch()
            defaults = json.loads(runner.with_name('test-config.example.json').read_text(encoding='utf-8'))
            config = local / 'test-config.json'
            config.write_text(json.dumps(dict(defaults, ubuntuImage='ubuntu.tar', ubuntuUser='tester')), encoding='utf-8')

            redirected = self.run_runner(runner, '-Config', config)
            self.assertNotEqual(redirected.returncode, 0)
            self.assertIn('Specify -Stage', redirected.stderr)
            script = runner.read_text(encoding='utf-8').replace(
                '[Console]::IsInputRedirected -or [Console]::IsOutputRedirected', '$false')
            runner.write_text(script, encoding='utf-8')
            result = self.run_runner(runner, '-Config', config)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertTrue(result.stdout.startswith('CroWSL 0.2.3 test runner\n\nSelect a test\n'), result.stdout)
            self.assertIn('  1) WSL provisioning - Check the Windows installer in Ubuntu\n'
                          '  2) First crow - Test first setup for selected agent variants\n'
                          '  3) Full validation - Run source, provisioning and first setup checks\n'
                          '  0) Exit\n\nOther test inputs', result.stdout)
            self.assertTrue(result.stdout.endswith('\n\nChoose a number [0]\n'), result.stdout)
            self.assertNotIn('  ubuntuImage  ', result.stdout)
            self.assertFalse((local / 'reports').exists())

            runner.with_name('CroWSL.TestHost.ps1').write_text(
                host.replace('$false', '$true'), encoding='utf-8',
            )
            selected = self.run_runner(runner, '-Config', config)
            self.assertEqual(selected.returncode, 0, selected.stdout + selected.stderr)
            self.assertIn('\nWSL provisioning\n'
                          '  Imports a clean copy of the configured Ubuntu WSL2 export.\n'
                          '  Runs the Windows installer and checks WSL settings and certificate trust in the imported copy.\n'
                          '  Runs the installer again to check that repeat installation works.\n\n'
                          'CroWSL package version', selected.stdout)
            self.assertRegex(selected.stdout, r'  1\) 0\.2\.10 \(build [^\n]+\n'
                                              r'  2\) 0\.2\.9 \(build [^\n]+\n'
                                              r'  3\) 0\.2\.3 \(build [^\n]+\n')
            self.assertRegex(selected.stdout, r'Choose a number \[1\]\n\nWSL provisioning\n'
                                              r'  Package: 0\.2\.10 \(build ')
            self.assertTrue(selected.stdout.endswith(
                'Run this test on disposable WSL distributions? [y/N]\nTest cancelled.\n'))
            self.assertFalse((local / 'reports').exists())

    def test_pi_first_crow_exports_and_checks_one_fresh_import(self):
        self.check_first_crow()

    def test_paperclip_cache_snapshots_and_restores_exact_podman_store(self):
        with tempfile.TemporaryDirectory() as temporary:
            local = Path(temporary).resolve()
            calls = local / 'cache-calls.txt'
            host = FAKE_HOST + f'''
function Copy-CroWSLWslBytes {{
  param($Distro,$User,$Path,$Arguments,[switch]$FromLinux)
  if ($FromLinux) {{ [IO.File]::WriteAllText($Path, 'rootless storage snapshot') }}
  elseif ($Arguments[0] -eq 'podman') {{ Add-Content -LiteralPath '{str(calls).replace("'", "''")}' -Value 'restore' }}
}}
function Invoke-CroWSLLinux($Distro,$User,$Arguments) {{
  if ($Arguments[0] -eq 'uname') {{ return 'x86_64' }}
  if ($Arguments[0] -eq 'id') {{ return '1000' }}
  if ($Arguments[0] -eq 'podman' -and $Arguments[1] -eq 'version') {{ return '5.7.0' }}
  if ($Arguments[0] -eq 'podman' -and $Arguments[1] -eq 'info') {{ return 'overlay|/home/tester/.local/share/containers/storage' }}
  if ($Arguments[0] -eq 'podman' -and $Arguments[1] -eq 'pull') {{ Add-Content -LiteralPath '{str(calls).replace("'", "''")}' -Value 'pull'; return }}
  if ($Arguments[0] -eq 'bash' -and $Arguments[1] -eq '-lc') {{ return 'tester:100000:65536' }}
  if ($Arguments[0] -eq 'bash' -and $Arguments[3] -eq 'cache-image') {{ return 'ghcr.io/paperclipai/paperclip:1@sha256:' + ('a' * 64) }}
  if ($Arguments[0] -eq 'bash' -and $Arguments[3] -eq 'first') {{ $script:fixtureWorkspace = $Arguments[6] }}
  if ($Arguments[0] -eq 'bash' -and $Arguments[3] -eq 'existing') {{
    [IO.File]::WriteAllText((Join-Path $script:fixtureWorkspace 'crowsl-acceptance.txt'), 'smoke')
  }}
  if ($Arguments[0] -eq 'sha256sum') {{ return 'unchanged' }}
  if ($Arguments[0] -eq 'cat') {{ return 'VERSION_ID="24.04"' }}
}}
'''
            runner = self.fixture_package(local, host)
            (local / 'ubuntu.tar').touch()
            config = local / 'test-config.json'
            config.write_text(json.dumps(dict(
                packagesDirectory=str(local), templatesDirectory='templates',
                instancesDirectory='instances', imageCacheDirectory='cache',
                reportsDirectory='reports', workspaceDirectory='workspaces',
                ubuntuImage='ubuntu.tar', ubuntuUser='tester',
            )), encoding='utf-8')

            for _ in range(2):
                result = self.run_runner(runner, '-Config', config, '-Stage', 'first',
                                         '-Version', '0.2.3', '-Variant', 'paperclip', '-AllowWsl')
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

            self.assertEqual(calls.read_text(encoding='utf-8').splitlines(), ['pull', 'restore'])
            archive, = (local / 'cache').glob('*.storage.tar.gz')
            metadata = json.loads(Path(str(archive) + '.json').read_text(encoding='utf-8-sig'))
            self.assertEqual(metadata['reference'],
                             'ghcr.io/paperclipai/paperclip:1@sha256:' + ('a' * 64))
            self.assertEqual(metadata['architecture'], 'x86_64')
            self.assertEqual(metadata['graphDriver'], 'overlay')
            self.assertEqual(len(metadata['sha256']), 64)

    def test_cleanup_unregisters_only_reported_distros_for_run(self):
        with tempfile.TemporaryDirectory() as temporary:
            local = Path(temporary).resolve()
            calls = local / 'unregistered.txt'
            host = f'''\nfunction Get-CroWSLRegisteredDistros {{\n  'crowsl-test-0123456789ab-source'\n  'crowsl-test-0123456789ab-provision'\n  'crowsl-test-ffffffffffff-source'\n}}\nfunction Invoke-CroWSLNative($Program, $Arguments) {{\n  if ($Arguments[0] -eq '--unregister') {{\n    Add-Content -LiteralPath '{str(calls).replace("'", "''")}' -Value $Arguments[1]\n  }}\n}}\n'''
            runner = self.fixture_package(local, host)
            config = local / 'test-config.json'
            config.write_text(json.dumps(dict(
                packagesDirectory='.', templatesDirectory='templates',
                instancesDirectory='instances', imageCacheDirectory='cache',
                reportsDirectory='reports', workspaceDirectory='workspaces',
                ubuntuImage='', ubuntuUser='',
            )), encoding='utf-8')
            report_dir = local / 'reports' / '0123456789ab'
            report_dir.mkdir(parents=True)
            report_path = report_dir / 'run.json'
            report_path.write_text(json.dumps(dict(
                id='0123456789ab', status='FAIL', distributions=[
                    'crowsl-test-0123456789ab-source',
                    'crowsl-test-0123456789ab-missing',
                ],
            )), encoding='utf-8')

            result = self.run_runner(runner, '-Config', config, '-Stage', 'cleanup',
                                     '-RunId', '0123456789ab', '-AllowWsl')

            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(calls.read_text(encoding='utf-8').splitlines(),
                             ['crowsl-test-0123456789ab-source'])
            self.assertIn('NOT FOUND  crowsl-test-0123456789ab-missing', result.stdout)
            self.assertIn('Cleanup complete: 1 distro(s) unregistered.', result.stdout)
            report = json.loads(report_path.read_text(encoding='utf-8-sig'))
            self.assertEqual(report['status'], 'FAIL')
            self.assertEqual(report['cleanup']['distributions'],
                             ['crowsl-test-0123456789ab-source'])

    def test_missing_passwordless_sudo_stops_before_installing_crowsl(self):
        self.check_first_crow(sudo_failure='command')

    def test_sudo_validation_failure_stops_before_installing_crowsl(self):
        self.check_first_crow(sudo_failure='validate')

    def check_first_crow(self, *, sudo_failure=None):
        with tempfile.TemporaryDirectory() as temporary:
            local = Path(temporary).resolve()
            unregistered = local / 'unregistered.txt'
            sudo = """
if ($Arguments[0] -eq 'sudo') {
  $script:sudoChecks += ,($Arguments -join ' ')
  if (($Arguments -join ' ') -eq 'sudo -n -k -- /usr/bin/true') {
    if ('FAILURE' -eq 'command') { throw 'sudo requires a password.' }
    return
  }
  if (($Arguments -join ' ') -eq 'sudo -n -k -v') {
    if ('FAILURE' -eq 'validate') { throw 'sudo validation requires a password.' }
    return
  }
  throw 'Unexpected sudo check.'
}
""".replace('FAILURE', sudo_failure or '')
            host = FAKE_HOST.replace(
                "  if ($Arguments[0] -eq '-d') { 'tester' }",
                f"  if ($Arguments[0] -eq '-d') {{ 'tester' }}\n"
                f"  if ($Arguments[0] -eq '--unregister') {{ Add-Content -LiteralPath "
                f"'{str(unregistered).replace(chr(39), chr(39) * 2)}' -Value $Arguments[1] }}",
            ).replace('    sha256sum', f'    sudo {{ {sudo} }}\n    sha256sum')
            host = "$script:registeredDistros = @()\n$script:sudoChecks = @()\n" + host
            runner = self.fixture_package(local, host)
            (local / 'ubuntu.tar').touch()
            config = local / 'test-config.json'
            config.write_text(json.dumps(dict(
                packagesDirectory=str(local), templatesDirectory='templates',
                instancesDirectory='instances', imageCacheDirectory='cache',
                reportsDirectory='reports', workspaceDirectory='workspaces',
                ubuntuImage='ubuntu.tar', ubuntuUser='tester',
            )), encoding='utf-8')
            result = self.run_runner(runner, '-Config', config, '-Stage', 'first',
                                     '-Version', '0.2.3', '-Variant', 'pi', '-ExportTemplates', '-AllowWsl')
            report_path, = (local / 'reports').glob('*/run.json')
            report = json.loads(report_path.read_text(encoding='utf-8-sig'))
            run_id = report['id']
            self.assertEqual(report['build'], 'cached')
            if sudo_failure:
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(report['status'], 'FAIL')
                self.assertEqual(report['distributions'], [f'crowsl-test-{run_id}-provision'])
                step = report['steps'][0]
                self.assertEqual(step['name'], 'Check base Ubuntu WSL distribution')
                self.assertIn('sudo visudo -f /etc/sudoers.d/crowsl-test', step['detail'])
                self.assertIn('sudo gpasswd -d tester sudo', step['detail'])
                self.assertIn('sudo -n -k -v', step['detail'])
                self.assertIn(f'Set ubuntuImage to the new archive in {config}.', step['detail'])
                self.assertEqual(report['templates'], [])
                self.assertEqual(unregistered.read_text(encoding='utf-8').splitlines(),
                                 [f'crowsl-test-{run_id}-provision'])
                cleanup = report['steps'][1]
                self.assertEqual(cleanup['name'], 'Unregister distros after test failure')
                self.assertEqual(cleanup['status'], 'PASS')
                return
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(report['steps'][0]['name'], 'Check base Ubuntu WSL distribution')
            self.assertEqual(report['steps'][0]['status'], 'PASS')
            self.assertEqual(report['status'], 'PASS')
            self.assertIn(f'PASS  First crow\n  Report: {report_path}', result.stdout)
            self.assertEqual(report['distributions'], [
                f'crowsl-test-{run_id}-provision',
                f'crowsl-test-{run_id}-pi',
                f'crowsl-test-{run_id}-pi-restore',
            ])
            image, = map(Path, report['templates'])
            self.assertTrue(image.is_file())
            metadata = json.loads(Path(str(image) + '.json').read_text(encoding='utf-8-sig'))
            self.assertEqual(metadata['variant'], 'pi')
            self.assertEqual(metadata['fingerprint'], report['package']['Fingerprint'])
            self.assertFalse((Path(metadata['workspace']) / 'crowsl-acceptance.txt').exists())
