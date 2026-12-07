#!/usr/bin/env python3
"""Read VERSION and fail closed if its GitHub tag or release already exists."""
import json
import os
from pathlib import Path
import re
import urllib.error
import urllib.request


def release_version(path):
    version = path.read_text(encoding='utf-8').strip()
    if not re.fullmatch(r'(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)', version):
        raise ValueError('VERSION must contain a numeric MAJOR.MINOR.PATCH version')
    return version


def ensure_available(repository, version, token):
    for endpoint in (f'git/ref/tags/v{version}', f'releases/tags/v{version}'):
        request = urllib.request.Request(
            f'https://api.github.com/repos/{repository}/{endpoint}',
            headers={'Authorization': f'Bearer {token}',
                     'Accept': 'application/vnd.github+json',
                     'User-Agent': 'crowsl-release'})
        try:
            with urllib.request.urlopen(request) as response:
                json.load(response)
        except urllib.error.HTTPError as error:
            if error.code == 404:
                continue
            raise
        raise ValueError(f'v{version} already exists ({endpoint}); never overwrite a release')


def main():
    version = release_version(Path('VERSION'))
    ensure_available(os.environ['GITHUB_REPOSITORY'], version, os.environ['GH_TOKEN'])
    with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as output:
        output.write(f'version={version}\n')
    print(f'Release candidate: v{version}')


if __name__ == '__main__':
    main()
