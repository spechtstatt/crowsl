"""Host-safe staging regression: model boot-time /tmp cleanup, never restart WSL."""
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class InstallerStagingTests(unittest.TestCase):
    def test_staging_survives_boot_tmp_cleanup_and_repeated_runs(self):
        installer = (ROOT / 'Install-CroWSL.ps1').read_text()
        template, = re.findall(r"@\('mktemp', '-d', '([^']+)'\)", installer)
        guard, = re.findall(r"\$stage -notmatch '([^']+)'", installer)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'tmp').mkdir()
            (root / 'var/tmp').mkdir(parents=True)
            stages = []
            for _ in range(2):
                result = subprocess.run(['mktemp', '-d', str(root / template.lstrip('/'))],
                                        capture_output=True, text=True, check=True)
                stage = Path(result.stdout.strip())
                stages.append(stage)
                self.assertRegex('/' + stage.relative_to(root).as_posix(), guard)
                self.assertEqual(stage.stat().st_mode & 0o777, 0o700)
                for relative in ('provisioning/wsl_config.py', 'candidates/public.der'):
                    target = stage / relative
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(b'preserved across restart')
            self.assertNotEqual(*stages)
            # Simulate the only relevant restart effect, scoped to the test root.
            shutil.rmtree(root / 'tmp')
            for stage in stages:
                for relative in ('provisioning/wsl_config.py', 'candidates/public.der'):
                    self.assertEqual((stage / relative).read_bytes(), b'preserved across restart')
                shutil.rmtree(stage)
                self.assertFalse(stage.exists())
        for invalid in ('/tmp/crowsl-provision.1234', '/var/tmp/',
                        '/var/tmp/crowsl-provision.1234/../../etc'):
            self.assertIsNone(re.fullmatch(guard, invalid))
