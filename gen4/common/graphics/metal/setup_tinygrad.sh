#!/bin/sh
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/../../../.." && pwd)
export UV_CACHE_DIR="$root/build/uv"
export UV_PYTHON_INSTALL_DIR="$root/build/tinygrad/python"
venv="$root/build/tinygrad/venv"
if [ ! -x "$venv/bin/python" ]; then
    uv venv --managed-python --python 3.12.12 "$venv"
fi
uv pip install --python "$venv/bin/python" 'tinygrad==0.11.0'
