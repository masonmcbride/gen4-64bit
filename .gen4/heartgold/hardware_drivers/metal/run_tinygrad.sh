#!/bin/sh
# Complete story-save launch; overrides remain available through the environment.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
exec env HEARTGOLD_GRAPHICS_BACKEND=tinygrad \
    HEARTGOLD_RENDER_SCALE="${HEARTGOLD_RENDER_SCALE:-16}" \
    HEARTGOLD_SAVE="${HEARTGOLD_SAVE:-$root/local-runtime/source-cartridge.nds.sav}" \
    HEARTGOLD_CARTRIDGE="${HEARTGOLD_CARTRIDGE:-$root/local-runtime/source-cartridge.nds}" \
    HEARTGOLD_FIRMWARE="${HEARTGOLD_FIRMWARE:-$root/local-runtime/runtime-firmware.bin}" \
    "$root/build/game/heartgold" "$@"
