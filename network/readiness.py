"""Bounded, read-only startup probes; no application or host state changes."""
import argparse
import http.client
import json
import subprocess
import time


def command(args, timeout):
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout)


def application_ready(instance, variant, port, timeout):
    if not port:
        # Pi is launched interactively later. Verify the container can execute it,
        # without starting a session or requiring provider authentication.
        probe = ['sh', '-c', 'command -v pi >/dev/null'] if variant == 'pi' else ['true']
        return command(['podman', 'exec', f'crowsl-{instance}', *probe], timeout).returncode == 0
    path = '/api/health' if variant == 'paperclip' else '/api/workspaces'
    # Pi Web 0.21.0 (agegr) removed the old workspaces API. Its public provider
    # listing is a lightweight unauthenticated route and proves the app is live.
    # Epsilondelta v1.21.2 exposes a simpler provider list at the same path.
    if variant == 'pi-web':
        response = _get_json(port, '/api/auth/providers', timeout)
        if response is not None:
            status, data = response
            if status == 200 and isinstance(data, dict) and any(
                    key in data for key in ('oauthProviders', 'apiKeyProviders', 'providerNames')):
                return (isinstance(data.get('providers'), list)
                        and isinstance(data.get('oauthProviders'), list)
                        and isinstance(data.get('apiKeyProviders'), list)
                        and isinstance(data.get('providerNames'), dict))
            legacy = status == 200 and isinstance(data, dict) and isinstance(data.get('providers'), list)
            if not legacy and status not in (404, 405):
                return False
    response = _get_json(port, path, timeout)
    if response is None:
        return False
    status, data = response
    if status != 200 or not isinstance(data, dict):
        return False
    if variant == 'paperclip':
        return data.get('status') == 'ok'
    return 'workspaces' in data and (data['workspaces'] is None or isinstance(data['workspaces'], list))


def _get_json(port, path, timeout):
    """Return (HTTP status, decoded JSON) from loopback, or None for bad JSON."""
    # HTTPConnection ignores ambient proxy variables and never follows redirects.
    connection = http.client.HTTPConnection('127.0.0.1', port, timeout=timeout)
    try:
        connection.request('GET', path)
        response = connection.getresponse()
        body = response.read(1024 * 1024)
        try:
            data = json.loads(body)
        except (ValueError, UnicodeDecodeError):
            data = None
        return response.status, data
    finally:
        connection.close()


def wait_ready(instance, variant, port=None, timeout=120):
    """Return 0 when ready, 1 on timeout, 2 if the service stops/fails."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            remaining = min(2, deadline - time.monotonic())
            state = command(['systemctl', '--user', 'show', '--property=ActiveState',
                             '--value', f'crowsl-{instance}.service'], remaining)
            if state.stdout.strip() in ('failed', 'inactive', 'deactivating'):
                return 2
            if state.returncode == 0 and state.stdout.strip() == 'active':
                remaining = deadline - time.monotonic()
                if (remaining > 0 and application_ready(instance, variant, port, min(2, remaining))
                        and time.monotonic() <= deadline):
                    return 0
        except (OSError, subprocess.TimeoutExpired, http.client.HTTPException, ValueError):
            pass
        time.sleep(max(0, min(1, deadline - time.monotonic())))
    return 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--instance', required=True)
    parser.add_argument('--variant', required=True)
    parser.add_argument('--port', type=int)
    args = parser.parse_args()
    try:
        return wait_ready(args.instance, args.variant, args.port)
    except KeyboardInterrupt:
        print(f'Stopped waiting. Instance {args.instance} has not been stopped.', flush=True)
        return 130


if __name__ == '__main__':
    raise SystemExit(main())
