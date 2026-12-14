#!/bin/sh
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/../../../.." && pwd)
export HEARTGOLD_GRAPHICS_BACKEND=tinygrad
export HEARTGOLD_RENDER_SCALE="${HEARTGOLD_RENDER_SCALE:-16}"
exec "$root/run_cmd" heartgold "$@"
