#!/usr/bin/env bash
set -Eeuo pipefail

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
cd "$root"
python3 -m unittest discover -s tests -p 'test_*.py' -v
bash -n crowsl
while IFS= read -r -d '' script; do
  bash -n "$script"
done < <(find . -type d \( -name .git -o -name dist -o -name .venv -o -name venv \) -prune -o -type f \( -name '*.sh' -o -path './bin/*' \) -print0)
