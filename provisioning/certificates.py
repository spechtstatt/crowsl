#!/usr/bin/env python3
"""Probe HTTPS and install only Windows CAs demonstrated to repair TLS failures."""
import argparse
import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from urllib.parse import urlsplit


DEFAULT_URLS = ('https://registry.npmjs.org/-/ping', 'https://github.com/',
                'https://api.githubcopilot.com/')
TLS_ERRORS = {35, 51, 58, 60, 77, 80, 82, 83, 90, 91}


def run(command, **kwargs):
    return subprocess.run(command, capture_output=True, **kwargs)


def probe(url, ca_file=None):
    parts = urlsplit(url)
    if parts.scheme != 'https' or not parts.hostname or parts.username or parts.password:
        raise ValueError('test URL must be HTTPS without credentials: ' + url)
    command = ['curl', '-q', '--proto', '=https', '--silent', '--show-error', '--output', '/dev/null',
               '--write-out', '%{http_code}', '--connect-timeout', '10', '--max-time', '30']
    command += ['--cacert', str(ca_file or '/etc/ssl/certs/ca-certificates.crt')]
    result = run([*command, '--url', url], text=True)
    code = result.returncode
    status = result.stdout.strip()
    if code in (5, 6):
        category = 'dns'
    elif code == 7:
        category = 'connect'
    elif code == 28:
        category = 'timeout'
    elif code in TLS_ERRORS:
        category = 'tls'
    elif code:
        category = 'transport'
    else:
        category = 'http' if not status.isdigit() or int(status) >= 400 else 'ok'
    return {'url': url, 'category': category, 'curl_exit': code,
            'http_status': status, 'detail': result.stderr.strip()}


def report(event, json_output=False):
    """Render probe/trust events without changing their diagnostic meaning."""
    if json_output:
        print(json.dumps(event, sort_keys=True), flush=True)
        return
    if 'warning' in event:
        message = 'Warning: ' + event['warning'] + ' (' + event['file'] + ')'
    elif 'system_trust_changed' in event:
        if event['system_trust_changed']:
            message = f"Certificate trust updated: {len(event['installed_fingerprints'])} Windows root CA(s) activated."
        else:
            message = 'Certificate trust: no changes needed.'
    else:
        category = event['category']
        url = event.get('url', '')
        status = event.get('http_status', 'unknown')
        if category in ('ok', 'http'):
            message = f'PASS  HTTPS reachable at {url} (HTTP {status}).'
            if category == 'http':
                message += ' Connectivity only; not a provider sign-in check.'
        else:
            reason = {'dns': 'DNS lookup failed', 'connect': 'connection failed',
                      'timeout': 'connection timed out', 'tls': 'TLS/certificate verification failed',
                      'transport': 'transport failed'}[category]
            message = f"FAIL  HTTPS check for {url}: {reason} (curl exit {event.get('curl_exit', 'unknown')})."
            if event.get('detail'):
                message += ' ' + event['detail']
    print(message, flush=True)


def report_check_summary(results, json_output=False):
    """Explain failed reachability probes without changing their exit semantics."""
    if json_output:
        return
    reachable = sum(item['category'] in ('ok', 'http') for item in results)
    failed = len(results) - reachable
    if not failed:
        return

    print(f'HTTPS reachability: {reachable} of {len(results)} configured endpoints reachable; {failed} failed.')
    print('These probes check HTTPS reachability only; they do not verify provider')
    print('sign-in or authentication.')

    non_tls_failures = [item for item in results
                        if item['category'] not in ('ok', 'http', 'tls')]
    tls_failures = [item for item in results if item['category'] == 'tls']
    if non_tls_failures:
        if reachable == 0:
            print('No configured endpoint was reachable. Check this WSL distribution\'s')
            print('network connection and any host firewall or proxy settings, then retry.')
        else:
            print('Some endpoints were reachable and others failed. A failure may be')
            print('temporary or endpoint-specific; wait briefly and retry.')
        if tls_failures:
            print('TLS/certificate failures are listed separately. Certificate repair')
            print('will not fix the other connection failures.')
    else:
        print('Failed endpoints report TLS/certificate verification errors. This is a')
        print('trust issue; Windows CA repair may help with a corporate TLS proxy.')


def certificate(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError('candidate must be a regular DER certificate: ' + str(path))
    data = path.read_bytes()
    info = run(['openssl', 'x509', '-inform', 'DER', '-in', str(path), '-noout',
                '-text', '-startdate', '-enddate'], text=True)
    if info.returncode or not re.search(r'X509v3 Basic Constraints:[^\n]*\n\s*CA:TRUE\b', info.stdout):
        raise ValueError('candidate is not a valid CA certificate: ' + str(path))
    dates = dict(re.findall(r'^(notBefore|notAfter)=(.+)$', info.stdout, re.M))
    now = datetime.datetime.now(datetime.timezone.utc)
    for field in ('notBefore', 'notAfter'):
        if field not in dates:
            raise ValueError('candidate validity is missing')
    before, after = [datetime.datetime.strptime(dates[field], '%b %d %H:%M:%S %Y %Z').replace(
        tzinfo=datetime.timezone.utc) for field in ('notBefore', 'notAfter')]
    if not before <= now <= after:
        raise ValueError('candidate is outside its validity period: ' + str(path))
    identities = run(['openssl', 'x509', '-inform', 'DER', '-in', str(path), '-noout', '-subject', '-issuer', '-nameopt', 'RFC2253'], text=True)
    identity = dict(line.split('=', 1) for line in identities.stdout.splitlines() if '=' in line)
    if identities.returncode or identity.get('subject') != identity.get('issuer'):
        raise ValueError('only self-signed Windows-trusted root CAs may become Linux trust anchors')
    pem = run(['openssl', 'x509', '-inform', 'DER', '-in', str(path), '-outform', 'PEM'])
    if pem.returncode:
        raise ValueError('certificate PEM conversion failed: ' + str(path))
    # Prove the root's self-signature, not only matching subject/issuer text.
    with tempfile.NamedTemporaryFile() as temporary:
        temporary.write(pem.stdout)
        temporary.flush()
        verified = run(['openssl', 'verify', '-check_ss_sig', '-CAfile', temporary.name, temporary.name])
        if verified.returncode:
            raise ValueError('invalid root self-signature')
    return hashlib.sha256(data).hexdigest(), pem.stdout


def atomic_write(path, data):
    if path.is_symlink():
        raise ValueError('refusing symlink: ' + str(path))
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix='.crowsl-ca-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            os.fchmod(stream.fileno(), 0o644)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def minimal_candidates(candidates, system_data, urls, probe_fn=probe):
    """Greedy removal produces an inclusion-minimal, demonstrated useful CA set."""
    with tempfile.TemporaryDirectory(prefix='crowsl-trust-probe-') as temporary:
        bundle = Path(temporary) / 'ca-bundle.pem'

        def works(selected):
            bundle.write_bytes(system_data + b'\n' + b'\n'.join(pem for _, pem in selected))
            return all(probe_fn(url, bundle)['category'] in ('ok', 'http') for url in urls)

        selected = list(candidates)
        if not works(selected):
            raise ValueError('Windows CA candidates do not repair TLS; system trust was not changed')
        for candidate in list(selected):
            remaining = [item for item in selected if item[0] != candidate[0]]
            if works(remaining):
                selected = remaining
        return selected


def safe_directory(path):
    for part in (path, *path.parents):
        if part.is_symlink() or (part.exists() and not part.is_dir()):
            raise ValueError('unsafe certificate directory: ' + str(part))


def repair(args):
    system = args.system_bundle
    if system.is_symlink() or not system.is_file():
        raise ValueError('system CA bundle must be a regular file')
    safe_directory(args.cert_dir)
    safe_directory(args.bundle_dir)
    args.bundle_dir.mkdir(parents=True, exist_ok=True)
    fd = os.open(args.bundle_dir / '.repair.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        for existing in sorted(args.cert_dir.glob('*.crt')):
            if not re.fullmatch(r'[a-fA-F0-9]{64}\.crt', existing.name) or existing.is_symlink():
                continue
            validity = run(['openssl', 'x509', '-in', str(existing), '-noout', '-checkend', '0'], text=True)
            if validity.returncode:
                report({'warning': 'managed CA is expired or invalid; review trust rotation', 'file': existing.name}, args.json_output)
        initial = [probe(url) for url in args.url]
        for item in initial:
            report(dict(item, phase='initial'), args.json_output)
        failed = [item['url'] for item in initial if item['category'] == 'tls']
        selected = []
        if failed:
            if args.candidates is None:
                raise ValueError('TLS verification failed; provide Windows CA candidates')
            safe_directory(args.candidates)
            candidates = {}
            # Explicit .der files in an isolated transfer directory, never system/temp globs.
            for path in sorted(args.candidates.iterdir()):
                if path.suffix != '.der':
                    raise ValueError('unexpected candidate transfer file: ' + str(path))
                fingerprint, pem = certificate(path)
                trusted = run(['openssl', 'verify', '-CAfile', str(system)], input=pem)
                if trusted.returncode != 0:
                    candidates[fingerprint] = pem
            selected = minimal_candidates(list(candidates.items()), system.read_bytes(), failed)
        pending = []
        for fingerprint, pem in selected:
            target = args.cert_dir / (fingerprint + '.crt')
            if target.is_symlink():
                raise ValueError('refusing symlink CA certificate: ' + str(target))
            if target.exists() and not target.is_file():
                raise ValueError('CA target is not a regular file: ' + str(target))
            if not target.exists() or target.read_bytes() != pem:
                pending.append((target, pem))
        # Selected roots were shown missing from the active system trust when
        # tested. Retry activation even if a previous attempt wrote their files
        # but failed before update-ca-certificates completed.
        activation_needed = bool(pending or selected)
        for target, pem in pending:
            atomic_write(target, pem)
        if activation_needed:
            update = run(['update-ca-certificates'], text=True)
            if update.returncode:
                raise ValueError('update-ca-certificates failed: ' + update.stderr.strip())
        atomic_write(args.bundle_dir / 'ca-certificates.crt', system.read_bytes())
        final = [probe(url) for url in args.url]
        for result in final:
            report(result, args.json_output)
        report({'installed_fingerprints': [fingerprint for fingerprint, _ in selected],
                'system_trust_changed': activation_needed}, args.json_output)
        if any(item['category'] not in ('ok', 'http') for item in final):
            raise ValueError('HTTPS connectivity checks failed; see per-URL DNS/connect/TLS results')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--candidates', type=Path)
    parser.add_argument('--check-only', action='store_true')
    parser.add_argument('--json', dest='json_output', action='store_true',
                        help='emit JSON lines instead of readable status messages')
    parser.add_argument('--url', action='append')
    parser.add_argument('--system-bundle', type=Path, default=Path('/etc/ssl/certs/ca-certificates.crt'))
    parser.add_argument('--cert-dir', type=Path, default=Path('/usr/local/share/ca-certificates/crowsl'))
    parser.add_argument('--bundle-dir', type=Path, default=Path('/var/lib/crowsl/ca'))
    args = parser.parse_args()
    args.url = args.url or list(DEFAULT_URLS)
    if args.check_only:
        results = [probe(url) for url in args.url]
        for result in results:
            report(result, args.json_output)
        report_check_summary(results, args.json_output)
        if any(item['category'] not in ('ok', 'http', 'tls') for item in results):
            raise SystemExit(1)
        raise SystemExit(2 if any(item['category'] == 'tls' for item in results) else 0)
    repair(args)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError) as error:
        raise SystemExit('CroWSL certificate repair: ' + str(error))
