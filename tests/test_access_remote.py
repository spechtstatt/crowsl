import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'network'))
import access_remote


class AccessRemoteTests(unittest.TestCase):
    target = 'https://github.com/acme/widget.git'
    ref = 'refs/heads/topic'
    old = 'a' * 40
    new = 'b' * 40
    username = 'fixture-user'
    token = 'secret-token-fixture'

    def setUp(self):
        self.image_env = patch.dict(os.environ, {'CROWSL_ACCESS_WORKER_IMAGE_ID': 'sha256:' + 'c' * 64})
        self.image_env.start()

    def tearDown(self):
        self.image_env.stop()

    def repo(self, root):
        path = Path(root) / 'broker.git'
        path.mkdir(mode=0o700)
        if os.name == 'posix':
            path.chmod(0o700)
        return path

    def test_policy_rejects_non_https_or_unapproved_ref_before_worker(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(access_remote, '_run') as run:
            repo = self.repo(temp)
            with self.assertRaises(access_remote.RemoteGitError):
                access_remote.fetch_ref(repo, 'http://github.com/acme/widget.git', self.ref,
                                        self.username, self.token)
            with self.assertRaises(access_remote.RemoteGitError):
                access_remote.push_ref(repo, self.target, 'refs/heads/*', self.new,
                                       self.username, self.token)
            run.assert_not_called()

    @unittest.skipUnless(os.name == "posix", "constrained worker requires Linux")
    def test_private_credential_file_is_not_in_worker_argv_or_env(self):
        with tempfile.TemporaryDirectory() as temp:
            credentials = access_remote._private_credential_dir(
                temp, self.username, self.token, self.target)
            data = json.loads((credentials / 'credentials.json').read_text())
            self.assertEqual(data['token'], self.token)
            if os.name == 'posix':
                self.assertEqual(credentials.stat().st_mode & 0o777, 0o700)
                self.assertEqual((credentials / 'credentials.json').stat().st_mode & 0o777, 0o600)
                self.assertEqual((credentials / 'helper').stat().st_mode & 0o777, 0o500)
            podman = Path(temp) / 'podman'
            podman.write_text('#!/bin/sh\nexit 0\n')
            podman.chmod(0o700)
            ca_bundle = Path(temp) / 'ca-certificates.crt'
            ca_bundle.write_text('test CA bundle')
            command = access_remote._worker_command(
                Path('/broker.git'), credentials, str(podman), None,
                ['fetch', self.target, f'{self.ref}:{self.ref}'], ca_bundle=ca_bundle)
            self.assertIn('--network=none', command)
            self.assertIn('--cap-drop=ALL', command)
            self.assertIn('--security-opt=no-new-privileges', command)
            self.assertIn('--read-only', command)
            self.assertNotIn('--share-net', command)
            self.assertNotIn(self.target, command)
            self.assertIn(str(credentials) + ':/credential:ro', command)
            self.assertIn(str(ca_bundle) + ':/run/crowsl/ca.crt:ro', command)
            self.assertIn('SSL_CERT_FILE=/run/crowsl/ca.crt', command)
            self.assertIn('GIT_SSL_CAINFO=/run/crowsl/ca.crt', command)
            self.assertNotIn(self.token, ' '.join(command))
            self.assertNotIn(self.username, ' '.join(command))
            self.assertNotIn('secret-token-fixture', access_remote._HELPER)

    def test_credential_helper_matches_worker_python_contract(self):
        containerfile = (Path(__file__).resolve().parents[1] /
                         'images' / 'access-worker' / 'Containerfile').read_text()
        self.assertIn('FROM docker.io/library/python:3.13-slim@', containerfile)
        self.assertIn('ENTRYPOINT ["python3", "/worker.py"]', containerfile)
        self.assertEqual(access_remote._HELPER.splitlines()[0], '#!/usr/local/bin/python3')
        self.assertNotIn(self.token, access_remote._HELPER)

    def test_fetch_uses_exact_ref_staging_and_compare_and_swap(self):
        calls = []

        def fake_run(repo, credentials, git, bwrap, prlimit, args, **kwargs):
            calls.append(list(args))
            if args[:2] == ['rev-parse', '--is-bare-repository']:
                return 'true'
            if args and args[0] == 'for-each-ref':
                queried = args[-1]
                oid = self.old if queried == self.ref else self.new
                return f'{queried} {oid}'
            return ''

        with tempfile.TemporaryDirectory() as temp, patch.object(access_remote, '_run', side_effect=fake_run):
            repo = self.repo(temp)
            result = access_remote.fetch_ref(repo, self.target, self.ref, self.username, self.token,
                                             expected_oid=self.new, expected_old_oid=self.old)
        self.assertEqual(result, self.new)
        fetch = next(args for args in calls if args and args[0] == 'fetch')
        self.assertEqual(fetch[1:5], ['--no-tags', '--no-recurse-submodules', '--no-write-fetch-head', self.target])
        self.assertEqual(fetch[5].split(':')[0], self.ref)
        self.assertFalse(fetch[5].startswith('+'))
        self.assertIn(['update-ref', self.ref, self.new, self.old], calls)

    def test_push_is_exact_non_force_and_checks_remote_old_oid(self):
        calls = []

        def fake_run(repo, credentials, git, bwrap, prlimit, args, **kwargs):
            calls.append(list(args))
            if args[:2] == ['rev-parse', '--is-bare-repository']:
                return 'true'
            if args and args[0] == 'for-each-ref':
                return f'{args[-1]} {self.new}'
            if args and args[0] == 'ls-remote':
                return f'{self.old}\t{self.ref}'
            return ''

        with tempfile.TemporaryDirectory() as temp, patch.object(access_remote, '_run', side_effect=fake_run):
            repo = self.repo(temp)
            result = access_remote.push_ref(repo, self.target, self.ref, self.new,
                                            self.username, self.token, expected_old_oid=self.old)
        self.assertEqual(result, self.new)
        push = next(args for args in calls if args and args[0] == 'push')
        self.assertIn('--no-verify', push)
        self.assertEqual(push[-2:], [self.target, f'{self.ref}:{self.ref}'])
        self.assertFalse(any(arg.startswith('+') for arg in push))
        self.assertFalse(any(arg.startswith('--force') for arg in push))

    def test_push_ref_mismatch_or_remote_old_mismatch_rejects(self):
        def fake_run(repo, credentials, git, bwrap, prlimit, args, **kwargs):
            if args[:2] == ['rev-parse', '--is-bare-repository']:
                return 'true'
            if args and args[0] == 'for-each-ref':
                return f'{args[-1]} {self.old}'
            return ''

        with tempfile.TemporaryDirectory() as temp, patch.object(access_remote, '_run', side_effect=fake_run):
            repo = self.repo(temp)
            with self.assertRaisesRegex(access_remote.RemoteGitError, 'does not match'):
                access_remote.push_ref(repo, self.target, self.ref, self.new,
                                       self.username, self.token)

    @unittest.skipUnless(os.name == "posix", "constrained worker requires Linux")
    def test_worker_paths_and_timeout_are_bounded(self):
        with tempfile.TemporaryDirectory() as temp:
            credentials = access_remote._private_credential_dir(temp, self.username, self.token, self.target)
            repo = self.repo(temp)
            podman = Path(temp) / 'podman'
            podman.write_text('#!/bin/sh\nexit 0\n')
            podman.chmod(0o700)
            ca_bundle = Path(temp) / 'ca-certificates.crt'
            ca_bundle.write_text('test CA bundle')
            with self.assertRaises(access_remote.RemoteGitError):
                access_remote._worker_command(repo, credentials, str(Path(temp) / 'missing'), None, [])
            with self.assertRaises(access_remote.RemoteGitError):
                access_remote._worker_command(repo, credentials, str(podman), None, [],
                                               image='untrusted/worker:latest', ca_bundle=ca_bundle)
            with patch.dict(os.environ, {'CROWSL_ACCESS_WORKER_IMAGE_ID': 'localhost/worker:latest'}):
                with self.assertRaisesRegex(access_remote.RemoteGitError, 'image identity'):
                    access_remote._worker_command(repo, credentials, str(podman), None, [],
                                                   ca_bundle=ca_bundle)
            with self.assertRaisesRegex(access_remote.RemoteGitError, 'CA bundle'):
                access_remote._worker_command(repo, credentials, str(podman), None, [],
                                               ca_bundle=Path(temp) / 'missing-ca.crt')
            with self.assertRaises(access_remote.RemoteGitError):
                access_remote._run(repo, credentials, args=[], podman=str(podman), timeout=1000)

    @unittest.skipUnless(os.name == "posix", "constrained worker requires Linux")
    def test_worker_removal_failure_is_reported(self):
        class FakeProcess:
            stdin = type('Input', (), {'write': lambda self, data: None,
                                       'close': lambda self: None})()

            def poll(self):
                return 0

            def wait(self):
                return 0

        with tempfile.TemporaryDirectory() as temp:
            repo = self.repo(temp)
            credentials = access_remote._private_credential_dir(temp, self.username, self.token, self.target)
            podman = Path(temp) / 'podman'
            podman.write_text('#!/bin/sh\nexit 0\n')
            podman.chmod(0o700)
            ca_bundle = Path(temp) / 'ca-certificates.crt'
            ca_bundle.write_text('test CA bundle')
            failed_rm = type('Result', (), {'returncode': 1})()
            with patch.object(access_remote.subprocess, 'Popen', return_value=FakeProcess()), \
                    patch.object(access_remote.subprocess, 'run', return_value=failed_rm) as run:
                with self.assertRaisesRegex(access_remote.RemoteGitError, 'could not be removed'):
                    access_remote._run(repo, credentials, args=[], podman=str(podman),
                                       ca_bundle=ca_bundle)
            self.assertEqual(run.call_args.args[0][1:4], ['rm', '--ignore', '-f'])

    @unittest.skipUnless(os.name == "posix", "constrained worker requires Linux")
    def test_worker_setup_failure_closes_started_relay(self):
        with tempfile.TemporaryDirectory() as temp:
            repo = self.repo(temp)
            credentials = access_remote._private_credential_dir(temp, self.username, self.token, self.target)
            podman = Path(temp) / 'podman'
            podman.write_text('#!/bin/sh\nexit 0\n')
            podman.chmod(0o700)
            ca_bundle = Path(temp) / 'ca-certificates.crt'
            ca_bundle.write_text('test CA bundle')
            relay = type('Relay', (), {'socket_path': Path(temp) / 'relay.sock',
                                       'start': lambda self: None,
                                       'close': lambda self: setattr(self, 'closed', True)})()
            relay.closed = False
            temp_relay = type('TemporaryDirectory', (), {'name': temp,
                                                         'cleanup': lambda self: setattr(self, 'cleaned', True)})()
            temp_relay.cleaned = False
            with patch.object(access_remote, '_worker_command', side_effect=[['podman'],
                                                                            access_remote.RemoteGitError('setup failed')]), \
                    patch.object(access_remote.tempfile, 'TemporaryDirectory', return_value=temp_relay), \
                    patch.object(access_remote.access_relay, 'FilteredRelay', return_value=relay):
                with self.assertRaisesRegex(access_remote.RemoteGitError, 'setup failed'):
                    access_remote._run(repo, credentials, args=['fetch', self.target], podman=str(podman),
                                       ca_bundle=ca_bundle)
            self.assertTrue(relay.closed)
            self.assertTrue(temp_relay.cleaned)


if __name__ == '__main__':
    unittest.main()
