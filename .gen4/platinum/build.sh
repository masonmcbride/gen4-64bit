#!/bin/bash
set -euo pipefail

source_dir=$(cd -- "$(dirname -- "$0")" && pwd)
binary_dir="${GEN4_BINARY_DIR:-$source_dir/build/game}"
verbose=0
compile_game=OFF
for argument in "$@"; do
    case "$argument" in
        --verbose) verbose=1 ;;
        --compile-game) compile_game=ON ;;
        --help-env) cat "$source_dir/docs/ENVIRONMENT.md"; exit 0 ;;
        --help) echo 'Usage: ./build.sh [--verbose] [--compile-game] [--help-env]'; exit 0 ;;
        *) echo "Unknown argument: $argument" >&2; exit 2 ;;
    esac
done

fail() { echo "$*" >&2; exit 1; }
[ "$(uname -s)/$(uname -m)" = Darwin/arm64 ] || fail 'Native macOS ARM64 is required.'
for tool in cmake ninja brew git; do
    command -v "$tool" >/dev/null || fail "Install $tool and put it on PATH."
done
llvm_prefix=$(brew --prefix llvm)
llvm_version=$("$llvm_prefix/bin/llvm-config" --version)
[ "${llvm_version%%.*}" = 23 ] || fail 'The native build requires LLVM 23.'
xcrun --find metal >/dev/null
xcrun --find metallib >/dev/null
sdk_path=$(xcrun --sdk macosx --show-sdk-path)
export SDKROOT=$(cd -- "$sdk_path" && pwd -P)
export PATH="$llvm_prefix/bin:$PATH"
export PYTHONDONTWRITEBYTECODE=1
export UV_CACHE_DIR="$binary_dir/bootstrap/cache"
export UV_PYTHON_INSTALL_DIR="$binary_dir/bootstrap/python"
export UV_PYTHON_BIN_DIR="$binary_dir/bootstrap/bin"
mkdir -p "$binary_dir/logs" "$UV_PYTHON_BIN_DIR"

run() {
    local log="$binary_dir/logs/$1.log"
    local status
    printf '%s\n' "$1"
    shift
    if [ "$verbose" = 1 ]; then
        "$@" 2>&1 | tee "$log"
    elif "$@" >"$log" 2>&1; then
        return 0
    else
        status=$?
        tail -40 "$log" >&2
        printf 'Failed. Full log at %s\n' "$log" >&2
        return "$status"
    fi
}

python_version=$(cat "$source_dir/.python-version")
command -v uv >/dev/null || fail 'Install uv to provision the pinned Python version.'
run bootstrap uv python install "$python_version"
python=$(uv python find --managed-python "$python_version")
[ "$("$python" --version)" = "Python $python_version" ] || fail 'Unexpected managed Python version.'
game_args=(-DPLATINUM_COMPILE_GAME="$compile_game")
if [ -n "${PLATINUM_SOURCE:-}" ]; then
    game_args+=(-DPLATINUM_SOURCE="$PLATINUM_SOURCE")
fi
if [ -n "${PLATINUM_DS_BUILD:-}" ]; then
    game_args+=(-DPLATINUM_DS_BUILD="$PLATINUM_DS_BUILD")
fi
if [ -n "${HEARTGOLD_SILICON_SOURCE:-}" ]; then
    game_args+=(-DHEARTGOLD_SILICON_SOURCE="$HEARTGOLD_SILICON_SOURCE")
fi
run dependencies-and-configure cmake -S "$source_dir" -B "$binary_dir" -G Ninja \
    -DCMAKE_BUILD_TYPE="${GEN4_CMAKE_BUILD_TYPE:-RelWithDebInfo}" \
    -DCMAKE_C_COMPILER="$llvm_prefix/bin/clang" \
    -DCMAKE_CXX_COMPILER="$llvm_prefix/bin/clang++" \
    -DLLVM_DIR="$("$llvm_prefix/bin/llvm-config" --cmakedir)" \
    -DPython3_EXECUTABLE="$python" "${game_args[@]}"
run native-build cmake --build "$binary_dir"
if [ "$compile_game" = ON ]; then
    run native-game-compile cmake --build "$binary_dir" --target platinum_arm9 platinum_link_check
fi
run source-audit cmake --build "$binary_dir" --target source_audit
run testing ctest --test-dir "$binary_dir" --output-on-failure
if [ "$verbose" = 0 ]; then cat "$binary_dir/logs/testing.log"; fi
