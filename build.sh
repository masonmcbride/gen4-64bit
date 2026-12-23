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
export UV_CACHE_DIR="$root/build/uv" UV_PYTHON_INSTALL_DIR="$root/build/tools/python"
export UV_PYTHON_BIN_DIR="$root/build/tools/bin" UV_PYTHON_INSTALL_BIN=0
export UV_TOOL_DIR="$root/build/tools/uv" UV_TOOL_BIN_DIR="$root/build/tools/bin"
export PYTHONDONTWRITEBYTECODE=1 PYTHONNOUSERSITE=1
mkdir -p "$TMPDIR" "$XDG_CACHE_HOME" "$XDG_DATA_HOME"
export GEN4_PYTHON_VERSION=3.12.12
if [[ $(uname -s) == Darwin ]]; then
    lock="$root/gen4/build/sources.lock.json"
    pin() { /usr/bin/plutil -extract "toolchains.$1" raw -o - "$lock"; }
    GEN4_PYTHON_VERSION=$(pin python_version)
    export PATH="$root/build/tools/macos/bin:$UV_PYTHON_BIN_DIR:$PATH"
    # Bootstrap Python using only tools shipped with macOS. Publish a verified
    # uv executable at a stable path, shared by build.sh, test.sh and run_cmd.
    uv="$UV_PYTHON_BIN_DIR/uv"
    expected=$(pin macos_uv.executable_sha256)
    if [[ ! -x "$uv" || $(/usr/bin/shasum -a 256 < "$uv") != "$expected  -" ]]; then
        mkdir -p "$UV_PYTHON_BIN_DIR"
        work=$(mktemp -d "$TMPDIR/uv.XXXXXXXX")
        trap 'rm -rf "$work"' EXIT
        echo 'Preparing uv for Apple silicon …' >&2
        /usr/bin/curl --disable -fsSL --proto '=https' --retry 2 --max-filesize "$(pin macos_uv.size)" \
            "$(pin macos_uv.url)" -o "$work/uv.whl"
        [[ $(/usr/bin/shasum -a 256 < "$work/uv.whl") == "$(pin macos_uv.sha256)  -" ]] ||
            { echo 'uv download failed checksum verification' >&2; exit 1; }
        /usr/bin/unzip -p "$work/uv.whl" '*.data/scripts/uv' > "$work/uv"
        [[ $(/usr/bin/shasum -a 256 < "$work/uv") == "$expected  -" ]] ||
            { echo 'uv executable failed checksum verification' >&2; exit 1; }
        chmod +x "$work/uv"
        mv -f "$work/uv" "$uv"
        rm -rf "$work"
        trap - EXIT
    fi
fi
case "${1:-}" in
    --launch) script=build/desktop.py; shift ;;
    --check) script=tests/run.py; shift ;;
    *) script=build/build.py ;;
esac
exec uv run --no-config --managed-python --python "$GEN4_PYTHON_VERSION" --script "$root/gen4/$script" "$@"
