#!/usr/bin/env bash
set -euo pipefail
if [[ $(uname -s) == Darwin && $(/usr/sbin/sysctl -in sysctl.proc_translated 2>/dev/null) == 1 ]]; then
    exec /usr/bin/arch -arm64 /bin/bash "$0" "$@"
fi
root=$(cd -- "$(dirname -- "$0")" && pwd)
export UV_CACHE_DIR="${UV_CACHE_DIR:-$root/build/uv}"
export PYTHONDONTWRITEBYTECODE=1
export GEN4_PYTHON_VERSION=3.12.12
case "${1:-}" in
    --launch) script=build/desktop.py; shift ;;
    --check) script=tests/run.py; shift ;;
    *) script=build/build.py ;;
esac
exec uv run --managed-python --python "$GEN4_PYTHON_VERSION" --script "$root/gen4/$script" "$@"
