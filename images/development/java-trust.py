#!/usr/bin/env python3
"""Build a JVM truststore from the mounted Linux CA bundle, without root access."""
import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile


def prepare():
    source = Path(os.environ.get('SSL_CERT_FILE', '/run/crowsl-ca/ca-certificates.crt'))
    directory = Path(os.environ.get('CROWSL_DEV_HOME', '/opt/crowsl-dev'))
    keytool = Path(os.environ['JAVA_HOME']) / 'bin/keytool'
    bundle = source.read_bytes()
    certificates = re.findall(b'-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----', bundle, re.S)
    if not certificates:
        raise ValueError('CA bundle contains no certificates')
    if not keytool.is_file():
        raise ValueError('Install a JDK under JAVA_HOME before preparing Java trust')
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / 'java-cacerts'
    fingerprint = directory / 'java-cacerts.sha256'
    digest = hashlib.sha256(bundle).hexdigest() + '\n'
    if target.is_file() and fingerprint.is_file() and fingerprint.read_text() == digest:
        return
    # Rebuild rather than merge: removed corporate CAs must not be retained.
    with tempfile.TemporaryDirectory(prefix='.java-trust-', dir=directory) as temporary:
        temporary = Path(temporary)
        store = temporary / 'cacerts'
        env = dict(os.environ)
        # Do not make keytool itself depend on the not-yet-created truststore.
        for name in ('JAVA_TOOL_OPTIONS', 'JDK_JAVA_OPTIONS', '_JAVA_OPTIONS'):
            env.pop(name, None)
        for index, certificate in enumerate(certificates):
            path = temporary / 'certificate.pem'
            path.write_bytes(certificate + b'\n')
            subprocess.run([str(keytool), '-importcert', '-noprompt', '-storetype', 'JKS',
                            '-keystore', str(store), '-storepass', 'changeit',
                            '-alias', f'crowsl-{index}', '-file', str(path)],
                           check=True, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        store.chmod(0o600)
        os.replace(store, target)
        marker = temporary / 'sha256'
        marker.write_text(digest)
        os.replace(marker, fingerprint)


def main():
    try:
        prepare()
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        print(f'Java trust setup failed: {error}', file=sys.stderr)
        return 1
    print('Java trust matches the mounted Linux CA bundle.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
