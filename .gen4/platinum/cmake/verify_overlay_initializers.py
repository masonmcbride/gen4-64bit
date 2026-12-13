"""Check native initializer storage against the matching DS overlay tables."""

import argparse
import json
from pathlib import Path
import struct


def initializer_count(path):
    data = path.read_bytes()
    magic, cpu, _, image_type, commands = struct.unpack_from('<5I', data)
    if (magic, cpu, image_type) != (0xFEEDFACF, 0x0100000C, 6):
        raise ValueError(f'Expected an ARM64 dylib: {path}')
    cursor = 32
    counts = []
    for _ in range(commands):
        kind, size = struct.unpack_from('<II', data, cursor)
        if kind == 0x19:  # LC_SEGMENT_64
            sections = struct.unpack_from('<I', data, cursor + 64)[0]
            for i in range(sections):
                item = cursor + 72 + i * 80
                name, _, _, length = struct.unpack_from('<16s16sQQ', data, item)
                if name.rstrip(b'\x00') == b'__ntr_sinit':
                    if length % 8:
                        raise ValueError(f'Misaligned native initializer section: {path}')
                    counts.append(length // 8)
        cursor += size
    if len(counts) > 1:
        raise ValueError(f'Multiple native initializer sections: {path}')
    return sum(counts)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('original', type=Path)
    parser.add_argument('--image', action='append', required=True)
    args = parser.parse_args()
    expected = json.loads(args.original.read_text())
    images = dict(item.split('=', 1) for item in args.image)
    if images.keys() != expected.keys() or len(images) != len(args.image):
        raise ValueError('Registered native overlay IDs differ from the matching cartridge')
    for ident, path in images.items():
        actual = initializer_count(Path(path))
        if actual != expected[ident]:
            raise ValueError(f'Overlay {ident} has {actual} native initializers, expected {expected[ident]}')


if __name__ == '__main__':
    main()
