#!/usr/bin/env python3
"""Opt-in, disposable offline application acceptance probes on the installed host."""
import argparse
import contextlib
from datetime import datetime, timezone
import http.client
import io
import json
import os
import re
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
from urllib.parse import quote
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'network'))
from pi_web import prepare_workspace
from readiness import wait_ready
from security import Assessment


class ProbeError(Exception):
    pass


def command(argv, timeout=20, **kwargs):
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=timeout, **kwargs)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ProbeError(f'{argv[0]} unavailable or timed out') from error


def checked(argv, **kwargs):
    result = command(argv, **kwargs)
    if result.returncode:
        # Do not reflect arbitrary application output/credentials into reports.
        raise ProbeError(f'{argv[0]} exited {result.returncode}')
    return result.stdout.strip()


def api(port, method, path, body=None):
    connection = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
    try:
        connection.request(method, path, body=None if body is None else json.dumps(body), headers={
            'Content-Type': 'application/json', 'Origin': f'http://127.0.0.1:{port}'})
        response = connection.getresponse()
        data = response.read(1024 * 1024)
        if not 200 <= response.status < 300:
            raise ProbeError(f'local API returned HTTP {response.status}')
        return json.loads(data)
    finally:
        connection.close()


def stream_probe(port, path):
    """Observe an actual SSE heartbeat through the same loopback bridge as the UI."""
    connection = http.client.HTTPConnection('127.0.0.1', port, timeout=20)
    try:
        connection.request('GET', path, headers={'Accept': 'text/event-stream'})
        response = connection.getresponse()
        if response.status != 200 or response.getheader('Content-Type', '').split(';')[0] != 'text/event-stream':
            raise ProbeError('Pi Web SSE endpoint did not open a stream')
        deadline = time.monotonic() + 20
        size = 0
        while size < 8192 and time.monotonic() < deadline:
            # Bound both individual reads and the complete observation.
            connection.sock.settimeout(max(0.01, deadline - time.monotonic()))
            line = response.readline(4096)
            if not line:
                break
            size += len(line)
            if line.strip() == b'event: heartbeat':
                return
        raise ProbeError('Pi Web SSE heartbeat not observed')
    finally:
        connection.close()


def free_port():
    # A later competing bind is possible; startup/readiness must fail, not reuse it.
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        return listener.getsockname()[1]


class DeepCheck:
    def __init__(self, args):
        self.args = args
        self.run_id = uuid.uuid4().hex
        self.results = []
        self.metadata = {'run_id': self.run_id, 'started_at': datetime.now(timezone.utc).isoformat(),
                         'scope': 'offline application smoke', 'images': {}}
        config = Path(os.environ.get('XDG_CONFIG_HOME', Path.home() / '.config'))
        self.quadlets = config / 'containers/systemd'
        self.units = config / 'systemd/user'
        self.runtime = Path(os.environ.get('XDG_RUNTIME_DIR', f'/run/user/{os.getuid()}'))

    def report(self, status, check, detail='', seconds=None):
        result = dict(status=status, check=check, detail=detail)
        if seconds is not None:
            result['seconds'] = round(seconds, 3)
        self.results.append(result)
        if not self.args.json:
            elapsed = f' ({seconds:.3f}s)' if seconds is not None else ''
            print(f'{status} {check}' + (f': {detail}' if detail else '') + elapsed, flush=True)

    def preflight(self):
        if os.geteuid() == 0:
            raise ProbeError('run as the normal WSL user, not root')
        for tool in ('podman', 'systemctl', 'bash', 'mountpoint', 'findmnt', 'ss'):
            if not shutil.which(tool):
                raise ProbeError(f'missing {tool}; prepare the runtime with crowsl crow')
        checked(['python3', str(self.args.root / 'provisioning/wsl_config.py'), 'verify'])
        checked(['systemctl', '--user', 'show-environment'], timeout=5)
        if checked(['podman', 'info', '--format', '{{.Host.Security.Rootless}}']) != 'true':
            raise ProbeError('rootless Podman is required')
        checked(['mountpoint', '-q', str(self.args.workspace_root)])
        filesystem = checked(['findmnt', '-n', '-o', 'FSTYPE', '--mountpoint', str(self.args.workspace_root)])
        if filesystem not in ('9p', 'drvfs'):
            raise ProbeError('configured Windows workspace must be mounted as 9p/drvfs')
        visible = checked(['podman', 'unshare', 'findmnt', '-n', '-o', 'FSTYPE',
                           '--mountpoint', str(self.args.workspace_root)])
        if visible != filesystem:
            raise ProbeError('workspace mount is not visible in the Podman namespace; run doctor')
        if not Path('/var/lib/crowsl/ca/ca-certificates.crt').is_file():
            raise ProbeError('managed CA bundle missing; prepare the runtime with crowsl crow')
        self.metadata.update(crowsl=(self.args.root / 'VERSION').read_text().strip(),
                             kernel=os.uname().release, distro=os.environ.get('WSL_DISTRO_NAME', 'unknown'),
                             os_release=Path('/etc/os-release').read_text(),
                             podman=checked(['podman', '--version']),
                             systemd=checked(['systemctl', '--version']).splitlines()[0])

    def prepare(self, name, image, variant, workspace, port, private):
        script = '''set -Eeuo pipefail
KIT_DIR=$1; WORKSPACE_ROOT=$2
QUADLET_DIR=${XDG_CONFIG_HOME:-$HOME/.config}/containers/systemd
for module in common workspace instances images certificates ui doctor_deep; do
  source "$KIT_DIR/lib/$module.sh"
done
shift 2
deep_prepare "$@"
'''
        checked(['bash', '-c', script, 'crowsl-deep', str(self.args.root), str(self.args.workspace_root),
                 name, image, variant, str(workspace), str(port) if port else '', str(private)])

    def cleanup(self, name, volumes, workspace, private):
        """Never delete mounts while the owning service/container may still run."""
        service = f'crowsl-{name}.service'
        ui = f'crowsl-ui-{name}.service'
        container = f'crowsl-{name}'
        # stop may return nonzero if generation/start failed; prove inactivity separately.
        command(['systemctl', '--user', 'stop', ui, service], timeout=35)
        for unit in (ui, service):
            state = command(['systemctl', '--user', 'show', '--property=ActiveState', '--value', unit])
            if state.stdout.strip() not in ('inactive', 'failed') or state.returncode not in (0, 1, 4):
                raise ProbeError(f'cleanup could not establish stopped service: {unit}')
        exists = command(['podman', 'container', 'exists', container])
        if exists.returncode == 0:
            checked(['podman', 'rm', '-f', container], timeout=30)
        elif exists.returncode != 1:
            raise ProbeError(f'cleanup cannot inspect {container}')
        for volume in volumes:
            exists = command(['podman', 'volume', 'exists', volume])
            if exists.returncode == 0:
                checked(['podman', 'volume', 'rm', volume])
            elif exists.returncode != 1:
                raise ProbeError(f'cleanup cannot inspect volume {volume}')
        for path in (self.quadlets / f'crowsl-{name}.container', self.units / ui):
            path.unlink(missing_ok=True)
        checked(['systemctl', '--user', 'daemon-reload'])
        command(['systemctl', '--user', 'reset-failed', service, ui])
        socket_dir = self.runtime / 'crowsl/ui' / name
        if socket_dir.exists():
            shutil.rmtree(socket_dir)
            with contextlib.suppress(ProbeError):
                command(['logger', '-t', 'crowsl-runtime', '--',
                         f'crowsl doctor deep removed UI socket directory for {name} (run {self.run_id})'],
                        timeout=2)
        shutil.rmtree(workspace)
        shutil.rmtree(private)

    def pi_probe(self, name, variant):
        container = f'crowsl-{name}'
        version = checked(['podman', 'exec', container, 'pi', '--version'])
        self.metadata['images'][variant]['pi_version'] = version
        checked(['podman', 'exec', '-i', '-w', '/workspace', container, 'node', '--input-type=module'],
                input=(self.args.root / 'diagnostics/pi_probe.mjs').read_text())
        self.report('PASS', f'{variant}: Pi RPC and writable workspace/state/development mounts')

    def browser_probe(self, name, variant, port, agegr=False):
        if variant == 'pi-web':
            if agegr:
                providers = api(port, 'GET', '/api/auth/providers')
                sessions = api(port, 'GET', '/api/sessions')
                if (not isinstance(providers, dict)
                        or not all(isinstance(providers.get(key), expected) for key, expected in (
                            ('providers', list), ('oauthProviders', list),
                            ('apiKeyProviders', list), ('providerNames', dict)))
                        or not isinstance(sessions, dict)
                        or not isinstance(sessions.get('sessions'), list)
                        or not isinstance(sessions.get('runningSessionIds'), list)):
                    raise ProbeError('agegr Pi Web read-only API returned an unexpected response')
                self.report('PASS', 'pi-web: agegr provider/session read-only APIs; no session started')
                self.report('NOT TESTED', 'pi-web: browser workspace selection and session streaming')
                return
            endpoint = self.runtime / 'crowsl/ui' / name / 'ui.sock'
            prepare_workspace(endpoint)
            listing = api(port, 'GET', '/api/workspaces')
            workspace = next(item for item in listing['workspaces'] if item['path'] == '/workspace')
            wid = quote(workspace['id'], safe='')
            created = api(port, 'POST', f'/api/workspaces/{wid}/sessions')
            sid = quote(created['session']['id'], safe='')
            session = api(port, 'GET', f'/api/sessions/{sid}')
            if session['session']['id'] != created['session']['id']:
                raise ProbeError('Pi Web session roundtrip mismatch')
            stream_probe(port, f'/api/sessions/{sid}/events')
            self.report('PASS', 'pi-web: socket bridge, workspace/session roundtrip and SSE heartbeat')
        else:
            # Exercise the shipped bootstrap against the real fresh database/API.
            # A placeholder model configures an agent only; never invoke a heartbeat.
            source = (self.args.root / 'network/paperclip_setup.mjs').read_text()
            checked(['podman', 'exec', '-i', f'crowsl-{name}', 'node', '--input-type=module',
                     '-', '/unused', name, 'anthropic/crowsl-deep-no-request'], input=source, timeout=40)
            companies = api(port, 'GET', '/api/companies')
            company = next(item for item in companies if item['description'] == f'CroWSL managed Pi workspace: {name}')
            agents = api(port, 'GET', f'/api/companies/{quote(company["id"], safe="")}/agents')
            if not isinstance(agents, list) or not any(isinstance(agent, dict) and agent.get('adapterType') == 'pi_local' for agent in agents):
                raise ProbeError('Paperclip bootstrap did not retain the Pi-local legacy agent')
            self.report('PASS', 'paperclip: database, socket bridge and real Pi-local agent bootstrap')
            self.report('NOT TESTED', 'paperclip: adapter task execution', 'requires separate provider-backed acceptance')

    def security_probe(self, name, variant, workspace, port, private):
        args = SimpleNamespace(instance=name, workspace=str(workspace), network='offline',
                               policy_version=2, variant=variant, ui_port=port)
        assessment = Assessment(args, shared_directory=private / 'shared')
        with contextlib.redirect_stdout(io.StringIO()):
            assessment.assess()
        for status, label, detail in assessment.results:
            self.report(status, f'{variant}: security: {label}', detail)

    def image(self, variant, tag):
        start = time.monotonic()
        name = f'deep-{self.run_id}-{variant}'
        container = f'crowsl-{name}'
        # No resources are owned until every collision check passes.
        volumes = [f'{container}-{suffix}' for suffix in
                   (('paperclip', 'dev') if variant == 'paperclip' else ('pi', 'dev'))]
        workspace = private = None
        owned = False
        self.metadata['images'][variant] = {'tag': tag}
        try:
            try:
                inspected = checked(['podman', 'image', 'inspect', tag])
            except ProbeError as error:
                raise ProbeError(f'{tag} unavailable/uninspectable locally; '
                                 f'build explicitly with crowsl image build --image {variant}') from error
            details = json.loads(inspected)[0]
            digest = details['Id'].removeprefix('sha256:')
            if not re.fullmatch(r'[0-9a-f]{64}', digest):
                raise ProbeError('image inspect did not return a valid SHA-256 image ID')
            image = 'sha256:' + digest
            self.metadata['images'][variant] = dict(tag=tag, id=image, labels=details.get('Labels') or {})
            for kind, resource in [('container', container), *[('volume', v) for v in volumes]]:
                if command(['podman', kind, 'exists', resource]).returncode != 1:
                    raise ProbeError(f'resource collision or unavailable engine: {resource}')
            for path in (self.quadlets / f'{container}.container', self.units / f'crowsl-ui-{name}.service',
                         self.runtime / 'crowsl/ui' / name):
                if path.exists() or path.is_symlink():
                    raise ProbeError(f'resource path already exists: {path}')
            for unit in (f'{container}.service', f'crowsl-ui-{name}.service'):
                state = command(['systemctl', '--user', 'show', '--property=LoadState', '--value', unit])
                if state.returncode not in (0, 1, 4) or state.stdout.strip() != 'not-found':
                    raise ProbeError(f'service collision or unavailable manager: {unit}')
            workspace = Path(tempfile.mkdtemp(prefix=f'.crowsl-{name}-', dir=self.args.workspace_root))
            private = Path(tempfile.mkdtemp(prefix=f'crowsl-{name}-'))
            owned = True
            (workspace / 'input.txt').write_text('CroWSL deep check\n')
            port = 0 if variant == 'pi' else free_port()
            self.prepare(name, image, variant, workspace, port, private)
            checked(['systemctl', '--user', 'daemon-reload'])
            checked(['systemctl', '--user', 'start', f'{container}.service'], timeout=190)
            if wait_ready(name, variant, port or None) != 0:
                raise ProbeError('application did not become ready within 120 seconds')
            self.report('PASS', f'{variant}: startup')
            self.pi_probe(name, variant)
            if port:
                labels = self.metadata['images'][variant].get('labels', {})
                agegr = (variant == 'pi-web' and
                         (labels.get('io.crowsl.pi-web') == 'agegr' or tag.endswith('-agegr')))
                self.browser_probe(name, variant, port, agegr=agegr)
            self.security_probe(name, variant, workspace, port, private)
        except (ProbeError, OSError, ValueError, KeyError, IndexError, TypeError, AttributeError, StopIteration, http.client.HTTPException) as error:
            self.report('FAIL', f'{variant}: integration', str(error) or 'unexpected application response')
        finally:
            if owned:
                previous = {sig: signal.signal(sig, signal.SIG_IGN) for sig in (signal.SIGINT, signal.SIGTERM)}
                try:
                    self.cleanup(name, volumes, workspace, private)
                    self.report('PASS', f'{variant}: cleanup')
                except (ProbeError, OSError) as error:
                    self.report('FAIL', f'{variant}: cleanup',
                                f'{error}; retained resources: {container}, {volumes}, {workspace}, {private}; '
                                f'units: {self.quadlets / (container + ".container")}, '
                                f'{self.units / ("crowsl-ui-" + name + ".service")}; '
                                f'socket directory: {self.runtime / "crowsl/ui" / name}. '
                                'Stop only these services before removing their resources; do not prune globally.')
                finally:
                    for sig, handler in previous.items():
                        signal.signal(sig, handler)
            elif workspace is not None:
                shutil.rmtree(workspace)
            self.report('INFO', f'{variant}: elapsed', seconds=time.monotonic() - start)

    def run(self):
        try:
            self.preflight()
            self.report('PASS', 'runtime prerequisites')
            tags = self.args.images
            for variant in ([self.args.image] if self.args.image else list(tags)):
                self.image(variant, tags[variant])
        except (ProbeError, OSError, ValueError) as error:
            self.report('FAIL', 'runtime prerequisites', str(error))
        except KeyboardInterrupt:
            self.report('FAIL', 'interrupted', 'remaining images not tested')
        self.report('NOT TESTED', 'online proxy/CA/provider execution', 'offline scope; no user credentials or model requests')
        self.report('NOT TESTED', 'Windows browser, streaming/cancel and upgrade persistence', 'separate target acceptance required')
        failed = any(item['status'] in ('FAIL', 'UNKNOWN') for item in self.results)
        self.metadata['result'] = 'FAIL' if failed else 'PASS (offline scope only)'
        if self.args.json:
            print(json.dumps(dict(metadata=self.metadata, checks=self.results)))
        else:
            print('\nDeep check summary')
            print('  Result: ' + self.metadata['result'])
            print('  Scope: Offline application smoke checks')
            print('  Run ID: ' + self.run_id)
            for variant, image in self.metadata['images'].items():
                print(f"  {variant}: {image['tag']}")
                if 'id' in image:
                    print(f"    Image ID: {image['id']}")
        return int(failed)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', choices=('pi', 'pi-web', 'paperclip'))
    parser.add_argument('--json', action='store_true')
    parser.add_argument('--root', type=Path, default=ROOT, help=argparse.SUPPRESS)
    parser.add_argument('--workspace-root', type=Path, required=True, help=argparse.SUPPRESS)
    parser.add_argument('--pi-image', required=True, help=argparse.SUPPRESS)
    args = parser.parse_args()
    # Resolve tags through the canonical image module, not a duplicate version table.
    script = 'set -eu; source "$1/lib/images.sh"; DEFAULT_IMAGE=$2; for v in pi pi-web paperclip; do resolve_image "$v"; done'
    try:
        tags = checked(['bash', '-c', script, 'crowsl-deep', str(args.root), args.pi_image]).splitlines()
        if len(tags) != 3:
            raise ProbeError('invalid bundled image definitions')
    except ProbeError as error:
        parser.error(str(error))
    args.images = dict(zip(('pi', 'pi-web', 'paperclip'), tags))
    def interrupted(signum, frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, interrupted)
    return DeepCheck(args).run()


if __name__ == '__main__':
    raise SystemExit(main())
