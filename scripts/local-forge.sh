#!/usr/bin/env bash
set -euo pipefail

if ! command -v uv >/dev/null 2>&1; then
  printf '%s\n' 'Install uv and reopen your shell. See https://docs.astral.sh/uv/getting-started/installation/.' >&2
  exit 1
fi

script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
python_version=$(tr -d '\r\n' < "$script_dir/../backend/.python-version")
exec uv run --no-project --python "$python_version" python -u "$script_dir/local_forge.py" "$@"
