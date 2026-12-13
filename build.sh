#!/usr/bin/env bash
set -euo pipefail
root=$(cd -- "$(dirname -- "$0")" && pwd)
export UV_CACHE_DIR="${UV_CACHE_DIR:-$root/build/uv}"
export PYTHONDONTWRITEBYTECODE=1
exec uv run --managed-python --python "$(cat "$root/.python-version")" --script "$root/.gen4/build/build.py" "$@"
