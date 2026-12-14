"""Embed validated SPIR-V words without alignment or host-endian assumptions."""
from pathlib import Path
import struct
import sys

output, *inputs = map(Path, sys.argv[1:])
rows = ['#pragma once', '#include <stdint.h>']
for path in inputs:
    data = path.read_bytes()
    if len(data) % 4 or data[:4] != b'\x03\x02\x23\x07':
        raise SystemExit(f'Invalid SPIR-V: {path}')
    words = struct.unpack('<' + 'I' * (len(data) // 4), data)
    name = path.stem.replace('.', '_')
    rows.append(f'static const uint32_t {name}[] = {{')
    rows.extend(','.join(f'0x{word:08x}' for word in words[i:i+8]) + ',' for i in range(0, len(words), 8))
    rows.append('};')
output.parent.mkdir(parents=True, exist_ok=True)
output.write_text('\n'.join(rows) + '\n')
