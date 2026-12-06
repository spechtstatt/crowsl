#!/usr/bin/env python3
"""Compare actual Podman networking with the desired per-instance socket setup."""
import argparse
import json
import os
import sys


def state(container, preset, socket_directory):
    running = container['State']['Running']
    if not isinstance(running, bool):
        raise ValueError('Invalid container running state')
    mounts = [mount for mount in container['Mounts'] if mount['Destination'] == '/run/crowsl-proxy']
    env = dict(value.split('=', 1) for value in container['Config']['Env'] if '=' in value)
    compatible = container['HostConfig']['NetworkMode'] == 'none'
    if preset == 'offline':
        compatible = compatible and not mounts and not any(
            env.get(key) for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy'))
    else:
        compatible = (compatible and len(mounts) == 1 and mounts[0].get('RW') is False and
                      os.path.normpath(mounts[0]['Source']) == os.path.normpath(socket_directory) and
                      all(env.get(key) == 'http://127.0.0.1:3128'
                          for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy')))
    return 'compatible' if compatible else 'running' if running else 'stopped'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--preset', required=True)
    parser.add_argument('--socket-directory', required=True)
    args = parser.parse_args()
    try:
        containers = json.load(sys.stdin)
        if not isinstance(containers, list) or len(containers) != 1:
            raise ValueError('Expected exactly one inspected container')
        print(state(containers[0], args.preset, args.socket_directory))
    except (ValueError, TypeError, KeyError) as error:
        print('Cannot inspect actual container networking: ' + str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
