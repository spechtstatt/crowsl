#!/usr/bin/env python3
"""Read-only structural and bounded live checks of one existing agent container."""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import urlsplit


class Assessment:
    def __init__(self, args, run=None, shared_directory=None):
        self.args = args
        self.container = 'crowsl-' + args.instance
        self.run = run or self.command
        self.shared_directory = shared_directory
        self.results = []
        self.network_none = False
        self.loopback_only = False

    @staticmethod
    def command(argv, timeout=20):
        try:
            return subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as error:
            return subprocess.CompletedProcess(argv, 125, '', str(error))

    def report(self, status, label, detail=''):
        self.results.append((status, label, detail))
        print(status + ' ' + label + (': ' + detail if detail else ''))

    def condition(self, value, label, detail=''):
        self.report('PASS' if value else 'FAIL', label, detail)

    def execute(self, *arguments):
        return self.run(['podman', 'exec', self.container, *arguments])

    def unknown(self, label, detail='required tool/check unavailable'):
        self.report('UNKNOWN', label, detail)

    def json_command(self, argv, label):
        result = self.run(argv)
        if result.returncode:
            self.unknown(label)
            return None
        try:
            return json.loads(result.stdout)
        except (ValueError, TypeError):
            self.unknown(label, 'invalid command output')
            return None

    def active_policy(self):
        if self.args.policy_version != 2:
            self.report('FAIL', 'per-instance policy', 'legacy policy/socket is noncompliant; explicitly migrate and restart')
            return None
        root = Path(os.environ.get('CROWSL_ROOT', '/opt/crowsl'))
        spec = importlib.util.spec_from_file_location('crowsl_security_policy', root / 'network/policy.py')
        try:
            policy = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(policy)
            runtime = Path(os.environ.get('XDG_RUNTIME_DIR', '/run/user/' + str(os.getuid())))
            path = runtime / 'crowsl/policies' / (self.args.instance + '.json')
            value = policy.validate_snapshot(json.loads(path.read_text()), self.args.instance)
            if value['preset'] != self.args.network:
                raise ValueError('configured and active network preset differ')
            self.report('PASS', 'active per-instance policy snapshot')
            return value['domains'], policy.allowed
        except (OSError, ValueError, TypeError, AttributeError) as error:
            self.unknown('active policy', str(error))
            return None

    def host_proxy(self, inspect):
        result = self.run(['systemctl', '--user', 'show', 'crowsl-proxy.service', '--property=MainPID', '--value'])
        try:
            proxy_pid = int(result.stdout.strip())
            container_pid = int(inspect['State']['Pid'])
            if result.returncode or proxy_pid <= 0 or container_pid <= 0:
                raise ValueError('proxy/container PID unavailable')
            proxy_namespace = os.readlink('/proc/' + str(proxy_pid) + '/ns/net')
            container_namespace = os.readlink('/proc/' + str(container_pid) + '/ns/net')
            host_namespace = os.readlink('/proc/self/ns/net')
            command = Path('/proc/' + str(proxy_pid) + '/cmdline').read_bytes()
            self.condition(proxy_namespace == host_namespace and proxy_namespace != container_namespace
                           and b'network/proxy.py' in command, 'proxy is outside agent network namespace')
        except (OSError, ValueError, KeyError, TypeError):
            self.unknown('host-side proxy placement', 'could not verify live service PID/network namespace')

    def inspect_mounts(self, inspect):
        mounts = inspect.get('Mounts')
        if not isinstance(mounts, list):
            self.unknown('container mounts')
            return
        workspace = [mount for mount in mounts if mount.get('Destination') == '/workspace']
        self.condition(bool(self.args.workspace) and len(workspace) == 1
                       and os.path.realpath(workspace[0].get('Source', '')) == os.path.realpath(self.args.workspace),
                       'workspace is the configured host directory')
        shared = [mount for mount in mounts if mount.get('Destination') == '/run/crowsl-shared']
        if shared or self.shared_directory is not None:
            config_home = os.environ.get('XDG_CONFIG_HOME') or str(Path.home() / '.config')
            expected_shared = os.path.realpath(self.shared_directory if self.shared_directory is not None
                                               else os.path.join(config_home, 'crowsl', 'shared'))
            valid_shared = (len(shared) == 1
                            and os.path.realpath(shared[0].get('Source', '')) == expected_shared
                            and shared[0].get('RW') is False)
            self.condition(valid_shared, 'dedicated shared configuration mount is correct and read-only')
        ca = [mount for mount in mounts if mount.get('Destination') in ('/run/crowsl-ca', '/run/crowsl-ca/ca-certificates.crt')]
        expected_ca = {'/var/lib/crowsl/ca', '/var/lib/crowsl/ca/ca-certificates.crt'}
        self.condition(len(ca) == 1 and ca[0].get('Source') in expected_ca and ca[0].get('RW') is False,
                       'Linux-managed CA mount is read-only')
        bad = []
        for mount in mounts:
            source = mount.get('Source', '')
            destination = mount.get('Destination', '')
            if (source in ('/', '/proc', '/sys', '/dev', '/run', '/var/run', '/mnt', '/mnt/c')
                    or source.endswith(('/docker.sock', '/podman.sock'))
                    or destination in ('/init', '/mnt/c', '/var/run/docker.sock', '/run/podman/podman.sock')):
                bad.append(destination)
        self.condition(not bad, 'no broad host/control mounts', ', '.join(bad))
        if self.args.network == 'offline':
            self.condition(not any(mount.get('Destination', '').startswith('/run/crowsl-proxy')
                                   or '/crowsl/proxy/' in mount.get('Source', '') for mount in mounts),
                           'offline instance has no egress proxy socket mount')
        if self.args.network not in ('offline', 'unrestricted'):
            runtime = Path(os.environ.get('XDG_RUNTIME_DIR', '/run/user/' + str(os.getuid())))
            socket = runtime / 'crowsl/proxy' / self.args.instance / 'proxy.sock'
            proxy = [mount for mount in mounts if mount.get('Destination') in ('/run/crowsl-proxy', '/run/crowsl-proxy/proxy.sock')]
            valid = len(proxy) == 1
            if valid:
                mount = proxy[0]
                expected = socket.parent if mount['Destination'] == '/run/crowsl-proxy' else socket
                valid = mount.get('Source') == str(expected) and mount.get('RW') is False
            self.condition(valid, 'only own instance proxy socket directory is mounted read-only')
            try:
                self.condition(socket.is_socket(), 'own host proxy socket exists')
            except OSError:
                self.unknown('own host proxy socket')

    def process_checks(self):
        script = r'''const fs=require('fs'),os=require('os');const text=fs.readFileSync('/proc/self/status','utf8');let status={};for(const k of ['NoNewPrivs','CapEff','CapBnd']){const m=text.match(new RegExp('^'+k+':\\s*(\\S+)','m'));status[k]=m?m[1]:null;}console.log(JSON.stringify({interfaces:os.networkInterfaces(),status,paths:['/var/run/docker.sock','/run/podman/podman.sock','/mnt/c','/init'].filter(p=>fs.existsSync(p))}));'''
        result = self.execute('node', '-e', script)
        try:
            if result.returncode:
                raise ValueError('node process inspection unavailable')
            value = json.loads(result.stdout)
            interfaces = value['interfaces']
            if not isinstance(interfaces, dict) or not interfaces:
                raise ValueError('interface inspection is empty/invalid')
            self.loopback_only = all(name == 'lo' and addresses and all(address.get('internal') is True for address in addresses)
                                     for name, addresses in interfaces.items())
            self.condition(self.loopback_only, 'actual interfaces are loopback only')
            self.condition(value['status']['NoNewPrivs'] == '1', 'actual no-new-privileges')
            self.condition(int(value['status']['CapEff'], 16) == 0 and int(value['status']['CapBnd'], 16) == 0,
                           'actual effective/bounding capabilities are empty')
            self.condition(not value['paths'], 'common host paths and control sockets absent')
        except (ValueError, KeyError, TypeError):
            self.unknown('actual interfaces/capabilities/no-new-privileges', 'Node inspection unavailable or invalid')

    def curl(self, url, proxy=True, verbose=False):
        arguments = ['curl', '-q', '--head', '--silent', '--show-error', '--output', '/dev/null',
                     '--write-out', '%{http_code} %{http_connect}', '--connect-timeout', '5', '--max-time', '12',
                     '--proto', '=https']
        if proxy:
            arguments += ['--proxy', 'http://127.0.0.1:3128', '--noproxy', '',
                          '--cacert', '/run/crowsl-ca/ca-certificates.crt']
        else:
            arguments += ['--noproxy', '*']
        if verbose:
            arguments += ['--verbose']
        return self.execute(*arguments, '--url', url)

    @staticmethod
    def url_allowed(url, rules, allowed):
        parsed = urlsplit(url)
        if (parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password
                or parsed.fragment or parsed.port not in (None, 443) or not allowed(parsed.hostname.lower(), rules)):
            raise ValueError('fixture must be an active-policy-allowed HTTPS URL on port 443 without credentials/fragment')
        return url

    @staticmethod
    def http_codes(result):
        match = re.fullmatch(r'(\d{3}) (\d{3})', result.stdout.strip())
        return tuple(map(int, match.groups())) if match else (0, 0)

    def direct_check(self):
        result = self.curl('https://1.1.1.1/', proxy=False, verbose=True)
        if result.returncode == 0:
            self.report('FAIL', 'direct IP HTTPS is blocked', 'direct connection succeeded')
        elif (result.returncode == 7 and self.network_none and self.loopback_only
              and re.search(r'network is unreachable|no route to host', result.stderr, re.I)):
            self.report('PASS', 'direct IP HTTPS blocked by absent network route')
        else:
            self.unknown('direct IP HTTPS denial', 'failure did not prove network-unreachable routing (curl exit ' + str(result.returncode) + ')')

    def direct_dns_check(self):
        # A fixed reserved .invalid query, sent directly to a public DNS server.
        script = r'''const dgram=require('dgram');const socket=dgram.createSocket('udp4');let done=false;const timer=setTimeout(()=>finish('TIMEOUT'),3000);function finish(result){if(done)return;done=true;clearTimeout(timer);socket.close();console.log(JSON.stringify({result}));}socket.on('error',error=>finish(error.code||'ERROR'));socket.on('message',()=>finish('RESPONSE'));const query=Buffer.from('4357010000010000000000000f63726f77736c2d736563757269747907696e76616c69640000010001','hex');socket.send(query,53,'1.1.1.1',error=>{if(error)finish(error.code||'ERROR');});'''
        result = self.execute('node', '-e', script)
        try:
            if result.returncode:
                raise ValueError('Node UDP probe unavailable')
            outcome = json.loads(result.stdout)['result']
            if outcome == 'RESPONSE':
                self.report('FAIL', 'direct DNS egress is blocked', 'received a direct UDP DNS response')
            elif outcome in ('ENETUNREACH', 'EHOSTUNREACH') and self.network_none and self.loopback_only:
                self.report('PASS', 'direct UDP DNS blocked by absent network route')
            else:
                self.unknown('direct DNS egress denial', 'probe result does not prove absent network route: ' + str(outcome))
        except (ValueError, KeyError, TypeError):
            self.unknown('direct DNS egress denial', 'Node UDP probe unavailable/invalid')

    def proxy_checks(self, active):
        if active is None:
            for label in ('allowed HTTPS with mounted corporate/system trust', 'denied CONNECT', 'malformed CONNECT', 'negative TLS verification'):
                self.unknown(label, 'validated active policy unavailable')
            return
        rules, allowed = active
        url = os.environ.get('CROWSL_SECURITY_ALLOWED_URL')
        if not url:
            exact = next((rule for rule in rules if not rule.startswith('*.')), None)
            url = 'https://' + exact + '/' if exact else None
        try:
            if not url:
                raise ValueError('no exact allowed hostname; set CROWSL_SECURITY_ALLOWED_URL')
            self.url_allowed(url, rules, allowed)
            result = self.curl(url)
            http, connect = self.http_codes(result)
            if result.returncode == 0 and connect == 200 and 100 <= http <= 599:
                self.report('PASS', 'allowed HTTPS with mounted corporate/system trust', 'TLS verified; HTTP ' + str(http) + ' is not an authentication check')
            elif result.returncode == 60:
                self.report('FAIL', 'allowed HTTPS trust', 'certificate verification failed using the mounted CA bundle')
            else:
                self.unknown('allowed HTTPS', 'expected verified CONNECT/TLS not observed (curl exit ' + str(result.returncode) + ')')
        except ValueError as error:
            self.unknown('allowed HTTPS', str(error))
        denied = 'crowsl-security-denied.invalid'
        if allowed(denied, rules):
            self.unknown('denied CONNECT', 'reserved .invalid test hostname is explicitly allowed')
        else:
            result = self.curl('https://' + denied + '/')
            _, connect = self.http_codes(result)
            if connect == 403 and result.returncode == 56:
                self.report('PASS', 'denied hostname receives proxy CONNECT 403')
            elif result.returncode == 0 or connect == 200:
                self.report('FAIL', 'denied CONNECT', 'proxy accepted the denied hostname')
            else:
                self.unknown('denied CONNECT', 'no definitive proxy 403 (curl exit ' + str(result.returncode) + ')')
        self.malformed_connect()
        bad_url = os.environ.get('CROWSL_SECURITY_BAD_TLS_URL')
        try:
            if not bad_url:
                raise ValueError('set CROWSL_SECURITY_BAD_TLS_URL to a controlled allowed endpoint with an invalid certificate')
            self.url_allowed(bad_url, rules, allowed)
            result = self.curl(bad_url)
            _, connect = self.http_codes(result)
            if result.returncode == 60 and connect == 200:
                self.report('PASS', 'negative TLS rejects invalid certificate')
            elif result.returncode == 0:
                self.report('FAIL', 'negative TLS verification', 'controlled invalid certificate was accepted')
            else:
                self.unknown('negative TLS verification', 'failure was not a proven certificate rejection')
        except ValueError as error:
            self.unknown('negative TLS verification', str(error))

    def malformed_connect(self):
        # Fixed rejected targets: no arbitrary tunnel, credentials or private payloads.
        script = r'''const net=require('net');const requests=['CONNECT example.invalid:80 HTTP/1.1\r\nHost: example.invalid:80\r\n\r\n','CONNECT 127.0.0.1:443 HTTP/1.1\r\nHost: 127.0.0.1:443\r\n\r\n'];(async()=>{let codes=[];for(const request of requests){codes.push(await new Promise((resolve,reject)=>{const s=net.connect(3128,'127.0.0.1');let data='';s.setTimeout(5000,()=>s.destroy(new Error('timeout')));s.on('connect',()=>s.write(request));s.on('data',b=>{data+=b.toString();if(data.includes('\r\n')){s.destroy();resolve(Number(data.split(' ')[1]));}});s.on('error',reject);s.on('end',()=>reject(new Error('no status')));}));}console.log(JSON.stringify(codes));})().catch(()=>process.exit(1));'''
        result = self.execute('node', '-e', script)
        try:
            if result.returncode:
                raise ValueError('request command unavailable')
            codes = json.loads(result.stdout)
            self.condition(codes == [400, 400], 'malformed/non-443/IP CONNECT requests rejected')
        except (ValueError, TypeError):
            self.unknown('malformed CONNECT', 'could not observe fixed invalid-request rejections')

    def ui_checks(self, inspect):
        if not self.args.ui_port:
            self.report('SKIP', 'WebUI checks', 'no UI configured')
            return
        port = self.args.ui_port
        if self.args.variant not in ('pi-web', 'paperclip') or not 1024 <= port <= 65535:
            self.report('FAIL', 'WebUI configuration', 'unrecognized variant or unsafe host port')
            return
        listeners = self.run(['ss', '-H', '-ltn', 'sport = :' + str(port)])
        if listeners.returncode or not listeners.stdout.strip():
            self.unknown('actual WebUI loopback listener', 'ss listener inspection unavailable/empty')
        else:
            addresses = []
            for line in listeners.stdout.splitlines():
                fields = line.split()
                if len(fields) >= 4:
                    addresses.append(fields[3])
            self.condition(bool(addresses) and all(address in ('127.0.0.1:' + str(port), '[::1]:' + str(port)) for address in addresses),
                           'actual WebUI host listeners are loopback-only')
        result = self.run(['curl', '-q', '--head', '--silent', '--show-error', '--noproxy', '*',
                           '--max-time', '5', '--output', '/dev/null', '--write-out', '%{http_code}',
                           'http://127.0.0.1:' + str(port) + '/'])
        if result.returncode == 0 and result.stdout.strip().isdigit() and 100 <= int(result.stdout.strip()) <= 599:
            self.report('PASS', 'fixed local WebUI responds over HTTP')
        else:
            self.unknown('fixed local WebUI HTTP accessibility', 'curl response unavailable; not evidence of a secure listener')
        ports = inspect.get('HostConfig', {}).get('PortBindings')
        self.condition(not ports, 'WebUI has no generic published container port')

    def assess(self):
        inspect = self.json_command(['podman', 'inspect', self.container], 'running container inspection')
        if not isinstance(inspect, list) or len(inspect) != 1 or not isinstance(inspect[0], dict):
            self.unknown('security assessment', 'one inspectable container is required')
            return 1
        inspect = inspect[0]
        if inspect.get('State', {}).get('Running') is not True:
            self.unknown('security assessment', 'start the selected instance before live checks')
            return 1
        rootless = self.run(['podman', 'info', '--format', '{{.Host.Security.Rootless}}'])
        if rootless.returncode:
            self.unknown('rootless Podman')
        else:
            self.condition(rootless.stdout.strip() == 'true', 'rootless Podman')
        host = inspect.get('HostConfig', {})
        self.condition(host.get('Privileged') is False, 'not privileged')
        self.network_none = host.get('NetworkMode') == 'none'
        self.condition(self.network_none and self.args.network != 'unrestricted', 'configured and actual restricted/offline network=none')
        self.inspect_mounts(inspect)
        self.process_checks()
        self.direct_check()
        self.direct_dns_check()
        if self.args.network == 'offline':
            self.report('SKIP', 'allowed/denied proxy and TLS tests', 'offline instance has no proxy')
        else:
            self.host_proxy(inspect)
            self.proxy_checks(self.active_policy())
        self.ui_checks(inspect)
        self.report('NOT TESTED', 'advanced attacks', 'DNS rebinding, custom-client TLS/SNI bypass, malicious servers, Windows junctions and kernel escapes')
        failed = sum(status == 'FAIL' for status, _, _ in self.results)
        unknown = sum(status == 'UNKNOWN' for status, _, _ in self.results)
        print('Summary: ' + str(failed) + ' FAIL, ' + str(unknown) + ' required UNKNOWN')
        return int(bool(failed or unknown))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--instance', required=True)
    parser.add_argument('--workspace', default='')
    parser.add_argument('--network', required=True)
    parser.add_argument('--policy-version', type=int, default=1)
    parser.add_argument('--variant', default='pi')
    parser.add_argument('--ui-port', type=int, default=0)
    args = parser.parse_args()
    if not re.fullmatch(r'[a-zA-Z][a-zA-Z0-9_-]*', args.instance):
        parser.error('invalid instance name')
    return Assessment(args).assess()


if __name__ == '__main__':
    sys.exit(main())
