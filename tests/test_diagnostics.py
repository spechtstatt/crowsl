"""Security diagnostics against a simulated engine, never production containers."""
import argparse
from contextlib import redirect_stdout
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import shutil
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('crowsl_security', ROOT / 'diagnostics/security.py')
security = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(security)


class FakeEngine:
    def __init__(self):
        self.calls = []
        self.curl_missing = False
        self.node_missing = False
        self.dns_result = 'ENETUNREACH'
        self.direct_code = 7
        self.direct_detail = 'Immediate connect fail: Network is unreachable'
        self.bad_tls_code = 60
        self.denied_code = 403
        self.interfaces = {'lo': [{'internal': True}]}
        self.status = {'NoNewPrivs': '1', 'CapEff': '0000000000000000', 'CapBnd': '0000000000000000'}
        self.listener = 'LISTEN 0 100 127.0.0.1:8732 0.0.0.0:*\n'
        self.inspect = {'State': {'Running': True, 'Pid': 42},
                        'HostConfig': {'Privileged': False, 'NetworkMode': 'none', 'PortBindings': {}},
                        'Mounts': [{'Source': '/tmp/workspace', 'Destination': '/workspace', 'RW': True},
                                   {'Source': '/var/lib/crowsl/ca', 'Destination': '/run/crowsl-ca', 'RW': False},
                                   {'Source': '/run/user/1000/crowsl/proxy/test', 'Destination': '/run/crowsl-proxy', 'RW': False}]}

    def __call__(self, argv):
        self.calls.append(argv)
        code, output, detail = 0, '', ''
        if argv[:2] == ['podman', 'inspect']:
            output = json.dumps([self.inspect])
        elif argv[:2] == ['podman', 'info']:
            output = 'true\n'
        elif argv[:2] == ['podman', 'exec']:
            if argv[3] == 'node':
                if self.node_missing:
                    code = 127
                elif 'dgram' in argv[-1]:
                    output = json.dumps({'result': self.dns_result})
                elif 'networkInterfaces' in argv[-1]:
                    output = json.dumps({'interfaces': self.interfaces, 'status': self.status, 'paths': []})
                else:
                    output = '[400, 400]'
            elif argv[3] == 'curl':
                url = argv[-1]
                if self.curl_missing:
                    code = 127
                elif url == 'https://1.1.1.1/':
                    code, detail = self.direct_code, self.direct_detail
                elif '.invalid' in url:
                    code, output = (56 if self.denied_code == 403 else 0), '000 ' + str(self.denied_code)
                elif url == 'https://bad.example.test/':
                    code, output = self.bad_tls_code, '000 200'
                else:
                    output = '200 200'
        elif argv[0] == 'ss':
            output = self.listener
        elif argv[0] == 'curl':
            code, output = (127, '') if self.curl_missing else (0, '200')
        elif argv[0] == 'systemctl':
            output = '51\n'
        else:
            raise AssertionError('Unexpected engine command: ' + repr(argv))
        return subprocess.CompletedProcess(argv, code, output, detail)


class DiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self.engine = FakeEngine()
        self.args = argparse.Namespace(instance='test', workspace='/tmp/workspace', network='openai',
                                       policy_version=2, variant='pi', ui_port=0)
        self.environment = {'XDG_RUNTIME_DIR': '/run/user/1000',
                            'CROWSL_SECURITY_ALLOWED_URL': 'https://allowed.example.test/',
                            'CROWSL_SECURITY_BAD_TLS_URL': 'https://bad.example.test/'}
        self.rules = ['allowed.example.test', 'bad.example.test']

    def assess(self, env=None):
        assessment = security.Assessment(self.args, self.engine)
        stream = io.StringIO()
        active = (self.rules, lambda host, rules: host in rules)
        with patch.dict(os.environ, self.environment if env is None else env, clear=True), \
             patch.object(assessment, 'active_policy', return_value=active), \
             patch.object(assessment, 'host_proxy', side_effect=lambda _: assessment.report('PASS', 'host proxy fixture')), \
             patch.object(Path, 'is_socket', return_value=True), redirect_stdout(stream):
            result = assessment.assess()
        return result, stream.getvalue(), assessment

    def test_all_required_observations_can_pass(self):
        result, output, assessment = self.assess()
        self.assertEqual(result, 0, output)
        self.assertIn('TLS verified', output)
        self.assertIn('CONNECT 403', output)
        self.assertIn('negative TLS rejects', output)
        self.assertIn('Summary: 0 FAIL, 0 required UNKNOWN', output)
        self.assertTrue(all('-k' not in call and '--insecure' not in call for call in self.engine.calls))
        self.assertFalse(any(call[0] in ('sudo', 'systemctl') for call in self.engine.calls))

    def test_missing_controlled_negative_tls_is_nonzero_unknown(self):
        env = dict(self.environment)
        del env['CROWSL_SECURITY_BAD_TLS_URL']
        result, output, _ = self.assess(env)
        self.assertEqual(result, 1)
        self.assertIn('UNKNOWN negative TLS verification', output)

    def test_missing_or_failed_curl_never_proves_denial(self):
        self.engine.curl_missing = True
        result, output, _ = self.assess()
        self.assertEqual(result, 1)
        self.assertIn('UNKNOWN direct IP HTTPS denial', output)
        self.assertIn('UNKNOWN denied CONNECT', output)
        self.assertNotIn('PASS direct IP HTTPS', output)
        self.assertNotIn('PASS denied hostname', output)

    def test_timeout_and_refusal_are_not_routing_proof(self):
        for code, detail in ((28, 'timeout'), (7, 'connection refused')):
            with self.subTest(code=code):
                self.engine.direct_code = code
                self.engine.direct_detail = detail
                result, output, _ = self.assess()
                self.assertEqual(result, 1)
                self.assertIn('UNKNOWN direct IP HTTPS denial', output)

    def test_direct_dns_requires_explicit_route_error(self):
        for outcome, status in (('RESPONSE', 'FAIL'), ('TIMEOUT', 'UNKNOWN'),
                                ('ECONNREFUSED', 'UNKNOWN'), ('ENETUNREACH', 'PASS')):
            with self.subTest(outcome=outcome):
                self.engine.dns_result = outcome
                result, output, _ = self.assess()
                self.assertEqual(result, int(status != 'PASS'), output)
                expected = 'PASS direct UDP DNS' if status == 'PASS' else status + ' direct DNS egress'
                self.assertIn(expected, output)

    def test_missing_node_cannot_prove_dns_denial(self):
        self.engine.node_missing = True
        result, output, _ = self.assess()
        self.assertEqual(result, 1)
        self.assertIn('UNKNOWN direct DNS egress denial', output)
        self.assertNotIn('PASS direct UDP DNS', output)

    def test_direct_success_and_bad_tls_acceptance_fail(self):
        self.engine.direct_code = 0
        self.engine.bad_tls_code = 0
        result, output, _ = self.assess()
        self.assertEqual(result, 1)
        self.assertIn('FAIL direct IP HTTPS', output)
        self.assertIn('FAIL negative TLS verification', output)

    def test_denied_hostname_accepted_is_failure(self):
        self.engine.denied_code = 200
        result, output, _ = self.assess()
        self.assertEqual(result, 1)
        self.assertIn('FAIL denied CONNECT', output)

    def test_fixture_does_not_broaden_policy(self):
        self.environment['CROWSL_SECURITY_BAD_TLS_URL'] = 'https://unapproved.test/'
        result, output, _ = self.assess()
        self.assertEqual(result, 1)
        self.assertIn('UNKNOWN negative TLS verification', output)
        self.assertFalse(any(call[-1] == 'https://unapproved.test/' for call in self.engine.calls))

    def test_offline_skips_only_proxy_tests(self):
        self.args.network = 'offline'
        self.engine.inspect['Mounts'].pop()
        result, output, _ = self.assess({})
        self.assertEqual(result, 0, output)
        self.assertIn('SKIP allowed/denied proxy and TLS tests', output)
        self.assertIn('PASS direct IP HTTPS', output)
        self.assertFalse(any(call[-1] == 'https://allowed.example.test/' for call in self.engine.calls))

    def test_offline_proxy_mount_is_failure(self):
        self.args.network = 'offline'
        result, output, _ = self.assess()
        self.assertEqual(result, 1)
        self.assertIn('FAIL offline instance has no egress proxy socket mount', output)

    def test_optional_shared_mount_is_checked_when_present(self):
        expected = str(Path.home() / '.config' / 'crowsl' / 'shared')
        with patch.dict(os.environ, {'XDG_RUNTIME_DIR': '/run/user/1000'}, clear=True):
            for source, writable, count, status in (
                    (expected, False, 1, 'PASS'),
                    ('/wrong/shared', False, 1, 'FAIL'),
                    (expected, True, 1, 'FAIL'),
                    (expected, False, 2, 'FAIL')):
                with self.subTest(source=source, writable=writable, count=count):
                    mounts = self.engine.inspect['Mounts']
                    mounts[:] = [mount for mount in mounts if mount.get('Destination') != '/run/crowsl-shared']
                    mounts.extend({'Source': source, 'Destination': '/run/crowsl-shared', 'RW': writable}
                                  for _ in range(count))
                    result, output, _ = self.assess()
                    self.assertEqual(result, int(status == 'FAIL'), output)
                    self.assertIn(status + ' dedicated shared configuration mount', output)

    def test_absent_optional_shared_mount_is_not_required_or_claimed(self):
        self.engine.inspect['Mounts'] = [mount for mount in self.engine.inspect['Mounts']
                                          if mount.get('Destination') != '/run/crowsl-shared']
        result, output, _ = self.assess()
        self.assertEqual(result, 0, output)
        self.assertNotIn('shared configuration mount', output)

    def test_deep_shared_mount_requires_the_exact_private_read_only_directory(self):
        private_shared = '/tmp/deep-private/shared'
        for source, writable, present, status in (
                (private_shared, False, True, 'PASS'),
                ('/tmp/other/shared', False, True, 'FAIL'),
                (private_shared, True, True, 'FAIL'),
                (private_shared, False, False, 'FAIL')):
            with self.subTest(source=source, writable=writable, present=present):
                mounts = [mount for mount in self.engine.inspect['Mounts']
                          if mount.get('Destination') != '/run/crowsl-shared']
                if present:
                    mounts.append({'Source': source, 'Destination': '/run/crowsl-shared', 'RW': writable})
                assessment = security.Assessment(self.args, shared_directory=private_shared)
                with redirect_stdout(io.StringIO()):
                    assessment.inspect_mounts({'Mounts': mounts})
                shared = [result for result in assessment.results if result[1].startswith('dedicated shared')]
                self.assertEqual(len(shared), 1)
                self.assertEqual(shared[0][0], status)

    def test_mount_privilege_interface_and_capability_regressions_fail(self):
        self.engine.inspect['HostConfig']['Privileged'] = True
        self.engine.inspect['Mounts'][0]['Source'] = '/wrong/workspace'
        self.engine.inspect['Mounts'][1]['RW'] = True
        self.engine.interfaces['eth0'] = [{'internal': False}]
        self.engine.status['CapEff'] = 'ff'
        result, output, _ = self.assess()
        self.assertEqual(result, 1)
        for label in ('not privileged', 'workspace is the configured', 'Linux-managed CA mount',
                      'actual interfaces are loopback only', 'actual effective/bounding capabilities'):
            self.assertIn('FAIL ' + label, output)

    def test_stopped_container_runs_no_live_exec(self):
        self.engine.inspect['State']['Running'] = False
        result, output, _ = self.assess()
        self.assertEqual(result, 1)
        self.assertIn('UNKNOWN security assessment', output)
        self.assertFalse(any(call[:2] == ['podman', 'exec'] for call in self.engine.calls))

    def test_actual_host_ui_listener_not_code_intent_is_checked(self):
        self.args.ui_port, self.args.variant = 8732, 'pi-web'
        self.engine.listener = 'LISTEN 0 100 0.0.0.0:8732 0.0.0.0:*\n'
        result, output, _ = self.assess()
        self.assertEqual(result, 1)
        self.assertIn('FAIL actual WebUI host listeners are loopback-only', output)
        self.engine.listener = 'LISTEN 0 100 127.0.0.1:8732 0.0.0.0:*\n'
        result, output, _ = self.assess()
        self.assertEqual(result, 0, output)
        self.assertIn('PASS fixed local WebUI responds', output)

    def test_doctor_required_failures_return_nonzero_without_mutation(self):
        script = r'''source "$1/lib/diagnostics.sh"
KIT_DIR=$1
WINDOWS_WORKSPACE=''
WORKSPACE_ROOT=/unused
log() { printf '%s\n' "$*"; }
kit_version() { echo test; }
all_instances() { :; }
ps() { echo systemd; }
uname() { echo fake; }
python3() { return "${BOUNDARY_FAILURE:-0}"; }
timeout() { shift; "$@"; }
systemctl() { [[ "$*" != *show-environment* ]] || return "${MANAGER_FAILURE:-0}"; }
podman() { if [[ "$1" == info ]]; then echo "${ROOTLESS:-true}"; else echo mock-podman; fi; }
journalctl() { :; }
doctor_health
'''
        for environment, expected in (({}, 0), ({'MANAGER_FAILURE': '1'}, 1),
                                      ({'BOUNDARY_FAILURE': '1'}, 1), ({'ROOTLESS': 'false'}, 1)):
            with self.subTest(environment=environment):
                result = subprocess.run(['bash', '-c', script, 'test', str(ROOT)],
                                        env=dict(os.environ, **environment), capture_output=True, text=True)
                self.assertEqual(result.returncode, expected, result.stdout + result.stderr)

    def test_selected_health_is_readonly_and_reports_stopped_or_mismatched_instances(self):
        script = r'''
source "$1/lib/common.sh"
source "$1/lib/diagnostics.sh"
KIT_DIR=$1; WINDOWS_WORKSPACE=''; WORKSPACE_ROOT=/unused
kit_version() { echo test; }
ps() { echo systemd; }; uname() { echo fake; }; python3() { return 0; }
timeout() { shift; "$@"; }; journalctl() { :; }
service_name() { echo "crowsl-$1.service"; }
load_instance() { INSTANCE_WORKSPACE=/fixture; INSTANCE_NETWORK=offline; INSTANCE_POLICY_VERSION=2; }
resolve_workspace() { [[ "${WORKSPACE_FAILURE:-0}" == 0 ]] || return 1; echo /fixture; }
podman_mount_visible() { return 0; }
network_container_state() { echo "${ACTUAL_STATE:-compatible}"; }
proxy_policy_pending() { return 1; }
systemctl() {
  case "$*" in
    *show-environment*|*list-jobs*) return 0 ;;
    *is-active*crowsl-proxy*) echo active ;;
    *is-active*) echo "${SERVICE_STATE:-active}" ;;
    *) echo MUTATION; return 99 ;;
  esac
}
podman() {
  case "$1" in info) echo true ;; --version) echo fixture-podman ;; *) echo MUTATION; return 99 ;; esac
}
doctor_health dev
'''
        for environment, expected, message in (
            ({}, 0, 'PASS container network/proxy configuration'),
            ({'SERVICE_STATE': 'inactive'}, 0, 'SKIP running container checks'),
            ({'ACTUAL_STATE': 'running'}, 1, 'FAIL container network/proxy configuration'),
            ({'WORKSPACE_FAILURE': '1'}, 1, 'FAIL selected instance workspace'),
        ):
            with self.subTest(environment=environment):
                result = subprocess.run(['bash', '-c', script, 'test', str(ROOT)],
                                        env=dict(os.environ, **environment), capture_output=True, text=True)
                self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
                self.assertIn(message, result.stdout)
                self.assertNotIn('MUTATION', result.stdout)

    @unittest.skipUnless(shutil.which('node'), 'Node optional offline probe syntax test')
    def test_embedded_node_state_probe_with_fake_proc(self):
        self.assess()
        script = next(call[-1] for call in self.engine.calls if call[:4] == ['podman', 'exec', 'crowsl-test', 'node'])
        # Evaluate with fake fs/os: no real /proc, network or container operations.
        harness = r'''const vm=require('vm');vm.runInNewContext(process.argv[1],{
require:name=>name==='fs'?{readFileSync:()=> 'NoNewPrivs: 1\nCapEff: 0000\nCapBnd: 0000\n',existsSync:()=>false}:{networkInterfaces:()=>({lo:[{internal:true}]})},console});'''
        result = subprocess.run(['node', '-e', harness, script], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        state = json.loads(result.stdout)
        self.assertEqual(state['status']['NoNewPrivs'], '1')
        self.assertEqual(state['status']['CapEff'], '0000')

    @unittest.skipUnless(shutil.which('node'), 'Node optional offline CONNECT probe test')
    def test_embedded_connect_probe_uses_only_fixed_invalid_requests(self):
        self.assess()
        script = next(call[-1] for call in self.engine.calls if call[:4] == ['podman', 'exec', 'crowsl-test', 'node'] and 'requests=' in call[-1])
        harness = r'''const vm=require('vm'),EventEmitter=require('events');
const net={connect:(port,host)=>{if(port!==3128||host!=='127.0.0.1')throw Error('unsafe proxy');
const socket=new EventEmitter();socket.setTimeout=()=>socket;socket.destroy=()=>socket;
socket.write=request=>{if(!request.includes('\r\n\r\n')||!(request.startsWith('CONNECT example.invalid:80 ')||request.startsWith('CONNECT 127.0.0.1:443 ')))throw Error('unsafe request');
queueMicrotask(()=>socket.emit('data',Buffer.from('HTTP/1.1 400 Bad Request\r\n\r\n')));};
queueMicrotask(()=>socket.emit('connect'));return socket;}};
vm.runInNewContext(process.argv[1],{require:()=>net,console,process:{exit:code=>{process.exitCode=code;}}});'''
        result = subprocess.run(['node', '-e', harness, script], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), [400, 400])

    def test_host_proxy_checks_actual_namespaces(self):
        assessment = security.Assessment(self.args, self.engine)
        mapping = {'/proc/51/ns/net': 'net:[1]', '/proc/42/ns/net': 'net:[2]', '/proc/self/ns/net': 'net:[1]'}
        with patch.object(os, 'readlink', side_effect=lambda path: mapping[path]), \
             patch.object(Path, 'read_bytes', return_value=b'python3\0/opt/crowsl/network/proxy.py\0'), redirect_stdout(io.StringIO()):
            assessment.host_proxy(self.engine.inspect)
        self.assertEqual(assessment.results[-1][0], 'PASS')
        mapping['/proc/51/ns/net'] = 'net:[2]'
        with patch.object(os, 'readlink', side_effect=lambda path: mapping[path]), \
             patch.object(Path, 'read_bytes', return_value=b'network/proxy.py'), redirect_stdout(io.StringIO()):
            assessment.host_proxy(self.engine.inspect)
        self.assertEqual(assessment.results[-1][0], 'FAIL')


if __name__ == '__main__':
    unittest.main()
