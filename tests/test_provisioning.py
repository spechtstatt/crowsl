"""Offline provisioning helper tests; never edit host WSL/system trust."""
import argparse
from contextlib import redirect_stdout
import io
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / 'provisioning' / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


wsl = load('wsl_config')
ca = load('certificates')


class WslConfigTests(unittest.TestCase):
    def test_merge_preserves_comments_user_hostname_unknown_keys(self):
        old = '# important\n[network]\nhostname=custom\n[interop]\nenabled=true # disabled below\n[user]\ndefault=alice\n'
        new = wsl.merge(old, 'alice')
        self.assertIn('# important\n[network]\nhostname=custom\n', new)
        self.assertIn('enabled = false # disabled below', new)
        self.assertIn('default=alice', new)
        self.assertEqual(new, wsl.merge(new, 'alice'))
        _, keys = wsl.parse(new)
        self.assertEqual(keys['automount']['mountfstab'][1], 'true')
        self.assertEqual(keys['interop']['appendwindowspath'][1], 'false')

    def test_rejects_ambiguous_duplicates(self):
        for text in ('[boot]\nsystemd=true\nsystemd=false\n', '[boot]\n[BOOT]\n', 'broken\n'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                wsl.merge(text)

    def test_no_newline_at_end_and_missing_keys(self):
        text = '[boot]\nother=keep\n[interop]\nother=keep'
        result = wsl.merge(text)
        self.assertEqual(result, wsl.merge(result))
        self.assertEqual(result.count('other=keep'), 2)

    def test_atomic_repeat_configure_and_backup(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'wsl.conf'
            path.write_text('[network]\nhostname=keep\n')
            self.assertTrue(wsl.configure(path, 'alice'))
            self.assertFalse(wsl.configure(path, 'alice'))
            backups = list(path.parent.glob('wsl.conf.crowsl-backup-*'))
            self.assertEqual(len(backups), 1)
            self.assertIn('hostname=keep', backups[0].read_text())
            path.unlink()
            path.symlink_to(backups[0])
            with self.assertRaises(ValueError):
                wsl.configure(path, 'alice')

    def test_live_boundary_verification_uses_actual_proc(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            conf = root / 'wsl.conf'
            conf.write_text(wsl.merge(''))
            (root / '1').mkdir()
            (root / '1/comm').write_text('systemd\n')
            (root / 'sys/fs/binfmt_misc').mkdir(parents=True)
            # The WSL2 VM-wide handler may remain enabled while this distro's
            # directly launched process has no interop session.
            interop = root / 'sys/fs/binfmt_misc/WSLInterop'
            interop.write_text('enabled\ninterpreter /init\nflags: PF\n')
            (root / 'mounts').write_text('none /mnt/agent-workspace 9p rw,aname=drvfs 0 0\n')
            wsl.verify(conf, root, {'PATH': '/usr/bin:/bin'})
            for failure in ('path', 'interop', 'pid', 'mount'):
                with self.subTest(failure=failure):
                    environ = {'PATH': '/usr/bin:/bin'}
                    (root / '1/comm').write_text('systemd\n')
                    (root / 'mounts').write_text('')
                    if failure == 'path':
                        environ['PATH'] += ':/mnt/c/Windows'
                    elif failure == 'interop':
                        environ['WSL_INTEROP'] = '/run/WSL/123_interop'
                    elif failure == 'pid':
                        (root / '1/comm').write_text('init\n')
                    else:
                        (root / 'mounts').write_text('C: /mnt/c 9p rw,aname=drvfs 0 0\n')
                    with self.assertRaises(ValueError):
                        wsl.verify(conf, root, environ)

            (root / '1/comm').write_text('systemd\n')
            (root / 'mounts').write_text('')
            with self.assertRaisesRegex(ValueError, 'WSL_INTEROP'):
                wsl.verify(conf, root, {'PATH': '/usr/bin:/bin', 'WSL_INTEROP': ''})

            # No runtime session does not excuse permissive persisted settings.
            conf.write_text(wsl.merge('').replace('enabled=false', 'enabled=true'))
            with self.assertRaisesRegex(ValueError, 'required setting'):
                wsl.verify(conf, root, {'PATH': '/usr/bin:/bin'})


class CertificateTests(unittest.TestCase):
    def test_readable_probe_output_and_exit_codes(self):
        for category, status, code, expected in (
                ('ok', '200', 0, '(HTTP 200)'),
                ('http', '404', 0, 'Connectivity only; not a provider sign-in check'),
                ('dns', '000', 1, 'DNS lookup failed'),
                ('connect', '000', 1, 'connection failed'),
                ('timeout', '000', 1, 'connection timed out'),
                ('tls', '000', 2, 'TLS/certificate verification failed'),
                ('transport', '000', 1, 'transport failed')):
            event = dict(category=category, http_status=status, url='https://test/',
                         curl_exit=0 if code == 0 else 60, detail='diagnostic detail')
            output = io.StringIO()
            with self.subTest(category=category), \
                 patch('sys.argv', ['certificates.py', '--check-only']), \
                 patch.object(ca, 'probe', return_value=event), redirect_stdout(output):
                with self.assertRaises(SystemExit) as result:
                    ca.main()
                self.assertEqual(result.exception.code, code)
                self.assertIn(expected, output.getvalue())
                self.assertIn('https://test/', output.getvalue())
                self.assertNotIn('{', output.getvalue())
                if code:
                    self.assertIn('diagnostic detail', output.getvalue())

    def test_json_output_is_opt_in(self):
        event = dict(category='http', http_status='404', url='https://test/', curl_exit=0, detail='')
        output = io.StringIO()
        with patch('sys.argv', ['certificates.py', '--check-only', '--json', '--url', 'https://test/']), \
             patch.object(ca, 'probe', return_value=event), redirect_stdout(output):
            with self.assertRaises(SystemExit) as result:
                ca.main()
        self.assertEqual(result.exception.code, 0)
        self.assertEqual(json.loads(output.getvalue()), event)

    def test_check_only_summarizes_all_unreachable_endpoints(self):
        events = [
            {'category': 'timeout', 'http_status': '000', 'url': 'https://one/', 'curl_exit': 28, 'detail': ''},
            {'category': 'connect', 'http_status': '000', 'url': 'https://two/', 'curl_exit': 7, 'detail': ''},
            {'category': 'dns', 'http_status': '000', 'url': 'https://three/', 'curl_exit': 6, 'detail': ''},
        ]
        output = io.StringIO()
        with patch('sys.argv', ['certificates.py', '--check-only', '--url', 'https://one/',
                                '--url', 'https://two/', '--url', 'https://three/']), \
             patch.object(ca, 'probe', side_effect=events), redirect_stdout(output):
            with self.assertRaises(SystemExit) as result:
                ca.main()
        self.assertEqual(result.exception.code, 1)
        self.assertIn('HTTPS reachability: 0 of 3 configured endpoints reachable; 3 failed.', output.getvalue())
        self.assertIn('Check this WSL distribution\'s', output.getvalue())
        self.assertIn('network connection and any host firewall or proxy settings', output.getvalue())
        self.assertIn('These probes check HTTPS reachability only', output.getvalue())

    def test_check_only_suggests_retry_for_partial_endpoint_failure(self):
        events = [
            {'category': 'ok', 'http_status': '200', 'url': 'https://one/', 'curl_exit': 0, 'detail': ''},
            {'category': 'http', 'http_status': '404', 'url': 'https://two/', 'curl_exit': 0, 'detail': ''},
            {'category': 'timeout', 'http_status': '000', 'url': 'https://three/', 'curl_exit': 28, 'detail': ''},
        ]
        output = io.StringIO()
        with patch('sys.argv', ['certificates.py', '--check-only', '--url', 'https://one/',
                                '--url', 'https://two/', '--url', 'https://three/']), \
             patch.object(ca, 'probe', side_effect=events), redirect_stdout(output):
            with self.assertRaises(SystemExit) as result:
                ca.main()
        self.assertEqual(result.exception.code, 1)
        self.assertIn('HTTPS reachability: 2 of 3 configured endpoints reachable; 1 failed.', output.getvalue())
        self.assertIn('wait briefly and retry', output.getvalue())
        self.assertIn('Connectivity only; not a provider sign-in check.', output.getvalue())

    def test_check_only_keeps_mixed_tls_and_network_failures_distinct(self):
        events = [
            {'category': 'tls', 'http_status': '000', 'url': 'https://one/', 'curl_exit': 60, 'detail': ''},
            {'category': 'timeout', 'http_status': '000', 'url': 'https://two/', 'curl_exit': 28, 'detail': ''},
        ]
        output = io.StringIO()
        with patch('sys.argv', ['certificates.py', '--check-only', '--url', 'https://one/',
                                '--url', 'https://two/']), \
             patch.object(ca, 'probe', side_effect=events), redirect_stdout(output):
            with self.assertRaises(SystemExit) as result:
                ca.main()
        self.assertEqual(result.exception.code, 1)
        self.assertIn('TLS/certificate failures are listed separately', output.getvalue())
        self.assertIn('will not fix the other connection failures', output.getvalue())

    def test_trust_messages_and_json_events(self):
        events = [
            ({'system_trust_changed': False, 'installed_fingerprints': []}, 'no changes needed'),
            ({'system_trust_changed': True, 'installed_fingerprints': ['abc']}, '1 Windows root CA(s) activated'),
            ({'warning': 'managed CA is expired', 'file': 'abc.crt'}, 'Warning: managed CA is expired (abc.crt)'),
        ]
        for event, expected in events:
            with self.subTest(event=event):
                output = io.StringIO()
                with redirect_stdout(output):
                    ca.report(event)
                self.assertIn(expected, output.getvalue())
                output = io.StringIO()
                with redirect_stdout(output):
                    ca.report(event, json_output=True)
                self.assertEqual(json.loads(output.getvalue()), event)

    def test_curl_error_categories_and_no_insecure_option(self):
        for code, status, category in ((6, '000', 'dns'), (7, '000', 'connect'),
                                       (28, '000', 'timeout'), (60, '000', 'tls'),
                                       (0, '403', 'http'), (0, '200', 'ok')):
            with self.subTest(code=code), patch.object(ca, 'run', return_value=subprocess.CompletedProcess([], code, status, 'detail')) as run:
                result = ca.probe('https://example.test/')
                self.assertEqual(result['category'], category)
                self.assertNotIn('-k', run.call_args.args[0])
                self.assertNotIn('--insecure', run.call_args.args[0])
        with self.assertRaises(ValueError):
            ca.probe('http://example.test/')

    def test_check_only_reports_trust_failure_without_mutation(self):
        with patch.object(ca.sys if hasattr(ca, 'sys') else __import__('sys'), 'argv', ['certificates.py', '--check-only']), \
             patch.object(ca, 'probe', return_value={'category': 'tls'}), \
             patch.object(ca, 'repair') as repair, redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as result:
                ca.main()
            self.assertEqual(result.exception.code, 2)
            repair.assert_not_called()

    def test_selects_only_ca_that_demonstrably_fixes_tls(self):
        candidates = [('unneeded', b'UNNEEDED'), ('needed', b'NEEDED-ROOT')]

        def probe(url, bundle):
            return {'category': 'ok' if b'NEEDED-ROOT' in bundle.read_bytes() else 'tls'}

        selected = ca.minimal_candidates(candidates, b'SYSTEM', ['https://test/'], probe)
        self.assertEqual(selected, [candidates[1]])
        with self.assertRaises(ValueError):
            ca.minimal_candidates(candidates, b'SYSTEM', ['https://test/'], lambda *args: {'category': 'tls'})

    def test_working_trust_does_not_install_candidates(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            system = root / 'system.crt'
            system.write_bytes(b'preserved system bundle')
            args = argparse.Namespace(json_output=False, system_bundle=system, cert_dir=root / 'certs',
                                      bundle_dir=root / 'bundle', candidates=None, url=['https://test/'])
            with patch.object(ca, 'probe', return_value={'category': 'ok', 'url': 'https://test/'}), patch.object(ca, 'run') as run:
                with redirect_stdout(io.StringIO()):
                    ca.repair(args)
                run.assert_not_called()
            self.assertEqual(system.read_bytes(), b'preserved system bundle')
            self.assertEqual((root / 'bundle/ca-certificates.crt').read_bytes(), system.read_bytes())
            self.assertFalse((root / 'certs').exists())

    def test_selected_certificate_only_and_bundle_refresh(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            system = root / 'system.crt'
            system.write_bytes(b'SYSTEM')
            candidates = root / 'candidates'
            candidates.mkdir()
            (candidates / 'one.der').write_bytes(b'public DER')
            args = argparse.Namespace(json_output=False, system_bundle=system, cert_dir=root / 'certs',
                                      bundle_dir=root / 'bundle', candidates=candidates,
                                      url=['https://test/'])
            def command(argv, **kwargs):
                if argv[0] == 'update-ca-certificates':
                    system.write_bytes(b'SYSTEM plus selected CA')
                    return subprocess.CompletedProcess(argv, 0, '', '')
                return subprocess.CompletedProcess(argv, 1, b'', b'untrusted')
            with patch.object(ca, 'probe', side_effect=[{'category': 'tls', 'url': 'https://test/'},
                                                       {'category': 'ok', 'url': 'https://test/'}]), \
                 patch.object(ca, 'certificate', return_value=('f' * 64, b'PUBLIC PEM')), \
                 patch.object(ca, 'minimal_candidates', return_value=[('f' * 64, b'PUBLIC PEM')]), \
                 patch.object(ca, 'run', side_effect=command), redirect_stdout(io.StringIO()):
                ca.repair(args)
            self.assertEqual(list((root / 'certs').iterdir()), [root / 'certs' / ('f' * 64 + '.crt')])
            self.assertEqual((root / 'bundle/ca-certificates.crt').read_bytes(), system.read_bytes())


    def test_failed_trust_activation_retries_when_certificate_file_already_exists(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            system = root / 'system.crt'
            system.write_bytes(b'SYSTEM')
            candidates = root / 'candidates'
            candidates.mkdir()
            (candidates / 'one.der').write_bytes(b'public DER')
            args = argparse.Namespace(json_output=False, system_bundle=system, cert_dir=root / 'certs',
                                      bundle_dir=root / 'bundle', candidates=candidates,
                                      url=['https://test/'])
            update_calls = []

            def command(argv, **kwargs):
                if argv[0] == 'openssl':
                    return subprocess.CompletedProcess(argv, 1, '', 'not in system trust')
                if argv[0] == 'update-ca-certificates':
                    update_calls.append(argv)
                    if len(update_calls) == 1:
                        return subprocess.CompletedProcess(argv, 1, '', 'temporary update failure')
                    system.write_bytes(b'SYSTEM plus selected CA')
                    return subprocess.CompletedProcess(argv, 0, '', '')
                raise AssertionError(argv)

            output = io.StringIO()
            with patch.object(ca, 'probe', side_effect=[
                    {'category': 'tls', 'url': 'https://test/'},
                    {'category': 'tls', 'url': 'https://test/'},
                    {'category': 'ok', 'url': 'https://test/'}]), \
                 patch.object(ca, 'certificate', return_value=('f' * 64, b'PUBLIC PEM')), \
                 patch.object(ca, 'minimal_candidates', return_value=[('f' * 64, b'PUBLIC PEM')]), \
                 patch.object(ca, 'run', side_effect=command), redirect_stdout(output):
                with self.assertRaisesRegex(ValueError, 'update-ca-certificates failed'):
                    ca.repair(args)
                self.assertTrue((root / 'certs' / ('f' * 64 + '.crt')).is_file())
                ca.repair(args)

            self.assertEqual(len(update_calls), 2)
            self.assertIn('Certificate trust updated: 1 Windows root CA(s) activated.', output.getvalue())
            self.assertEqual((root / 'bundle/ca-certificates.crt').read_bytes(), system.read_bytes())

    @unittest.skipUnless(shutil.which('openssl'), 'openssl required for DER validation')
    def test_ca_validation_rejects_leaf_and_noncertificate(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for is_ca in (True, False):
                name = str(is_ca)
                pem = root / (name + '.pem')
                der = root / (name + '.der')
                command = ['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes',
                           '-keyout', str(root / 'key'), '-out', str(pem), '-days', '1',
                           '-subj', '/CN=CroWSL Offline Test', '-addext',
                           'basicConstraints=critical,CA:' + ('TRUE' if is_ca else 'FALSE')]
                subprocess.run(command, check=True, capture_output=True)
                subprocess.run(['openssl', 'x509', '-in', str(pem), '-outform', 'DER', '-out', str(der)], check=True)
                if is_ca:
                    fingerprint, result = ca.certificate(der)
                    self.assertEqual(len(fingerprint), 64)
                    self.assertIn(b'BEGIN CERTIFICATE', result)
                else:
                    with self.assertRaises(ValueError):
                        ca.certificate(der)
            bad = root / 'invalid.der'
            bad.write_text('not a certificate')
            with self.assertRaises(ValueError):
                ca.certificate(bad)


if __name__ == '__main__':
    unittest.main()
