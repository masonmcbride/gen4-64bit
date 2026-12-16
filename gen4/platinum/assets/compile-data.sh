#!/usr/bin/env bash
# The word bank and script constants use little-endian, 32-bit data layouts.
exec clang --target=armv5te-none-eabi -ffreestanding -DSDK_DATA_ONLY -I"$(dirname "$0")/libntr/include" "$@"
