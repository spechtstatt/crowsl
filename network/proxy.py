#!/usr/bin/env python3
"""Public-only CONNECT proxy with individually mounted instance sockets."""
import asyncio
import ipaddress
import json
import os
from pathlib import Path
import socket
import signal
import sys
import tempfile

import policy

MAX_HEADER = 16384


def event(decision, instance, host=None, reason=None):
    record = {'crowsl': 'network', 'decision': decision, 'instance': instance}
    if host:
        record['host'] = host
        record['port'] = 443
    if reason:
        record['reason'] = reason
    print(json.dumps(record, sort_keys=True), flush=True)


async def relay(reader, writer):
    try:
        while chunk := await reader.read(65536):
            writer.write(chunk)
            await writer.drain()
    except (OSError, ConnectionError):
        pass
    finally:
        writer.close()


async def handle(client_r, client_w, rules, instance):
    upstream_w = None
    host = None
    decision, reason, status = 'ERROR', 'invalid_request', b'400 Bad Request'
    try:
        header = await asyncio.wait_for(client_r.readuntil(b'\r\n\r\n'), 10)
        if len(header) > MAX_HEADER:
            raise ValueError()
        parts = header.split(b'\r\n', 1)[0].decode('ascii', 'strict').split(' ')
        if len(parts) != 3 or parts[0] != 'CONNECT' or parts[2] not in ('HTTP/1.0', 'HTTP/1.1') or parts[1].count(':') != 1:
            raise ValueError()
        target, port = parts[1].rsplit(':', 1)
        parsed = policy.domain(target)
        if port != '443' or parsed.startswith('*.'):
            raise ValueError()
        host = parsed
        if not policy.allowed(host, rules):
            decision, reason, status = 'DENY', 'domain_not_allowed', b'403 Forbidden'
            raise ValueError()
        reason, status = 'dns_failure', b'502 Bad Gateway'
        infos = await asyncio.wait_for(asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM), 15)
        addresses = sorted({info[4][0] for info in infos if ipaddress.ip_address(info[4][0]).is_global})
        if not addresses:
            decision, reason, status = 'DENY', 'non_public_address', b'403 Forbidden'
            raise ValueError()
        # Connect only to a validated literal; never resolve again during connect.
        reason = 'upstream_failure'
        upstream_r, upstream_w = await asyncio.wait_for(asyncio.open_connection(addresses[0], 443), 15)
        event('ALLOW', instance, host)
        client_w.write(b'HTTP/1.1 200 Connection Established\r\n\r\n')
        await client_w.drain()
        tasks = [asyncio.create_task(relay(client_r, upstream_w)), asyncio.create_task(relay(upstream_r, client_w))]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
    except (ValueError, UnicodeError, asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, OSError):
        event(decision, instance, host, reason)
        try:
            client_w.write(b'HTTP/1.1 ' + status + b'\r\nContent-Length: 0\r\nConnection: close\r\n\r\n')
            await client_w.drain()
        except OSError:
            pass
    finally:
        if upstream_w:
            upstream_w.close()
        client_w.close()
        try:
            await client_w.wait_closed()
        except OSError:
            pass


def atomic_loaded(path, snapshot):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix='.', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as stream:
            json.dump(snapshot, stream, sort_keys=True)
            stream.write('\n')
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


async def listen(endpoint, rules, instance):
    existing = endpoint.exists()
    endpoint.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    endpoint.unlink(missing_ok=True)
    server = await asyncio.start_unix_server(lambda r, w: handle(r, w, rules, instance), str(endpoint), limit=MAX_HEADER)
    endpoint.chmod(0o600)
    action = 'replaced' if existing else 'created'
    print(f'CroWSL proxy {instance}: {action} listener socket', file=sys.stderr, flush=True)
    return server


async def main():
    runtime = Path(os.environ['XDG_RUNTIME_DIR'])
    # Validate every snapshot before changing any listener; malformed policies fail closed.
    snapshots = [policy.load(path.stem) for path in sorted((policy.USER / 'active').glob('*.json'))]
    legacy_presets = {path.stem for base in (policy.ROOT / 'config/networks', policy.ROOT / 'config/network/presets') for path in base.glob('*.domains') if path.stem != 'common'}
    legacy_common = policy.ROOT / 'config/networks/common.domains'
    common_rules = policy.domains(policy.ROOT / 'config/network/common.domains')
    if legacy_common.exists():
        common_rules += policy.domains(legacy_common)
    legacy = {preset: sorted(set(common_rules + policy.domains(policy.USER / 'global.domains') + policy.profile_rules(preset))) for preset in sorted(legacy_presets)}
    servers = []
    for snapshot in snapshots:
        instance = snapshot['instance']
        servers.append(await listen(runtime / 'crowsl/proxy' / instance / 'proxy.sock', snapshot['domains'], instance))
        atomic_loaded(runtime / 'crowsl/policies' / f'{instance}.json', snapshot)
    # Retain defensive support for existing profile socket mounts; not a pre-baseline upgrade guarantee.
    for profile, rules in legacy.items():
        policy.name(profile)
        servers.append(await listen(runtime / 'crowsl-proxy' / profile / 'proxy.sock', rules, 'legacy-profile:' + profile))
    if not servers:
        raise RuntimeError('No network policies found')
    try:
        await asyncio.gather(*(server.serve_forever() for server in servers))
    finally:
        for server in servers:
            server.close()
        await asyncio.gather(*(server.wait_closed() for server in servers))
        print('CroWSL proxy: closed listener sockets', file=sys.stderr, flush=True)
        for snapshot in snapshots:
            (runtime / 'crowsl/policies' / f"{snapshot['instance']}.json").unlink(missing_ok=True)


async def run():
    loop = asyncio.get_running_loop()
    loop.add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
    try:
        await main()
    except asyncio.CancelledError:
        pass
    finally:
        loop.remove_signal_handler(signal.SIGTERM)


if __name__ == '__main__':
    try:
        asyncio.run(run())
    except (ValueError, RuntimeError, OSError) as exc:
        event('ERROR', 'proxy', reason=type(exc).__name__)
        sys.exit(1)
