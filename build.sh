#!/usr/bin/env bash
set -euo pipefail
if [[ $(uname -s) == Darwin && $(/usr/sbin/sysctl -in sysctl.proc_translated 2>/dev/null) == 1 ]]; then
    exec /usr/bin/arch -arm64 /bin/bash "$0" "$@"
fi
root=$(cd -- "$(dirname -- "$0")" && pwd -P)
# Set these before uv starts. Also inherited by CMake, compilers and tests.
export TMPDIR="$root/build/tmp" TEMP="$root/build/tmp" TMP="$root/build/tmp"
export XDG_CACHE_HOME="$root/build/cache" XDG_DATA_HOME="$root/build/data"
export CLANG_MODULE_CACHE_PATH="$root/build/cache/clang"
export HOMEBREW_NO_AUTO_UPDATE=1 HOMEBREW_NO_ANALYTICS=1 HOMEBREW_TEMP="$TMPDIR"
export HOMEBREW_CACHE="$root/build/cache/brew" HOMEBREW_LOGS="$root/build/logs/brew"
export UV_CACHE_DIR="$root/build/uv" UV_PYTHON_INSTALL_DIR="$root/build/tools/python"
export UV_PYTHON_BIN_DIR="$root/build/tools/bin" UV_PYTHON_INSTALL_BIN=0
export UV_TOOL_DIR="$root/build/tools/uv" UV_TOOL_BIN_DIR="$root/build/tools/bin"
export PYTHONDONTWRITEBYTECODE=1 PYTHONNOUSERSITE=1
mkdir -p "$TMPDIR" "$XDG_CACHE_HOME" "$XDG_DATA_HOME"
export GEN4_PYTHON_VERSION=3.12.12
case "${1:-}" in
    --launch) script=build/desktop.py; shift ;;
    --check) script=tests/run.py; shift ;;
    *) script=build/build.py ;;
esac
exec uv run --no-config --managed-python --python "$GEN4_PYTHON_VERSION" --script "$root/gen4/$script" "$@"
