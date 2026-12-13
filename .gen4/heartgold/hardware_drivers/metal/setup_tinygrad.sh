#!/bin/sh
# Optional runtime dependency installation; production outputs remain build/game.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
export UV_CACHE_DIR="$root/build/game/bootstrap/cache"
if [ ! -x "$root/build/game/tinygrad-env/bin/python" ]; then
    uv venv --managed-python --python "$(cat "$root/.python-version")" "$root/build/game/tinygrad-env"
fi
uv pip install --python "$root/build/game/tinygrad-env/bin/python" 'tinygrad==0.11.0'
