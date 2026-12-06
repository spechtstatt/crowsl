"""Inspect instance-local Pi setup and prepare a fresh Paperclip via its local API."""
import argparse
import json
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parent
CODES = {'ready': 0, 'credentials_missing': 3, 'model_missing': 4, 'unknown': 2}


def container_script(instance, filename, *args, lock=False):
    command = ['podman', 'exec', '-i', '-w', '/workspace', f'crowsl-{instance}']
    if lock:
        command += ['flock', '-w', '10', '/paperclip/.crowsl-setup.lock']
    command += ['sh', '-c', 'exec node --input-type=module - "$(command -v pi)" "$@"', 'crowsl', *args]
    return subprocess.run(command, input=(ROOT / filename).read_text(),
                          capture_output=True, text=True, timeout=30 if lock else 15)


def inspect(instance):
    try:
        result = container_script(instance, 'pi_state.mjs')
        state = json.loads(result.stdout) if result.returncode == 0 else {}
        if not isinstance(state, dict) or state.get('status') not in CODES:
            return {'status': 'unknown'}
        if state['status'] == 'ready' and (not isinstance(state.get('model'), str)
                                           or '/' not in state['model']):
            return {'status': 'unknown'}
        return state
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return {'status': 'unknown'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['check', 'prepare-paperclip'])
    parser.add_argument('--instance', required=True)
    args = parser.parse_args()
    state = inspect(args.instance)
    if args.action == 'check':
        return CODES[state['status']]
    if state['status'] != 'ready':
        return CODES[state['status']]
    try:
        result = container_script(args.instance, 'paperclip_setup.mjs', args.instance,
                                  state['model'], lock=True)
        if result.returncode == 0:
            print(result.stdout.strip())
            return 0
    except (OSError, subprocess.TimeoutExpired):
        pass
    print('Paperclip Pi preparation failed. Existing configuration has not been replaced.')
    return 2


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print('Stopped checking agent setup. The instance has not been stopped.')
        raise SystemExit(130)
