"""Split upstream Nitro archives into ordered source members and rebuild their tables."""
from pathlib import Path
from struct import iter_unpack, pack, unpack_from
import sys


def split(data):
    if data.startswith(b'NARC'):
        common = Path(__file__).resolve().parents[2] / 'common'
        if 'nitrofs' not in sys.modules:
            sys.path[:0] = [str(common / 'cartridge'), str(common / 'compiler')]
        from nitrofs import narc_members
        yield from narc_members(data)
    elif data.startswith(b'SDAT'):
        # Keep the name and instrument metadata. Split FILE into individual
        # sequences, banks and wave archives using the original FAT.
        for offset, length in iter_unpack('<II', data[16:32]):
            yield data[offset+8:offset+length]
        fat, size = unpack_from('<II', data, 32)
        for start, length, _, _ in iter_unpack('<IIII', data[fat+12:fat+size]):
            yield data[start:start+length]
    else:
        raise ValueError('Unsupported archive')


def block(tag, data):
    return pack('<4sI', tag, len(data) + 8) + data


def assemble(members, kind):
    payload = bytearray()
    table = bytearray()
    if kind == b'NARC':
        for member in members:
            start = len(payload)
            payload.extend(member)
            table.extend(pack('<II', start, len(payload)))
            payload.extend(b'\xff' * (-len(payload) % 4))
        fat = block(b'BTAF', pack('<I', len(members)) + table)
        names = block(b'BTNF', pack('<IHH', 4, 0, 1))
        body = fat + names + block(b'GMIF', payload)
        return pack('<4sHHIHH', kind, 0xfffe, 0x100, 16 + len(body), 16, 3) + body
    if kind != b'SDAT':
        raise ValueError('Unsupported archive')
    symbols, info, *sounds = members
    blocks = [block(b'SYMB', symbols), block(b'INFO', info)]
    count = pack('<I', len(sounds))
    start = 64 + sum(map(len, blocks)) + 12 + 16 * len(sounds) + 12
    payload.extend(bytes(-start % 32))
    for sound in sounds:
        table.extend(pack('<II8x', start + len(payload), len(sound)))
        payload.extend(sound)
        payload.extend(bytes(-(start + len(payload)) % 32))
    blocks.extend([block(b'FAT ', count + table), block(b'FILE', count + payload)])
    offset = 64
    index = bytearray()
    for section in blocks:
        index.extend(pack('<II', offset, len(section)))
        offset += len(section)
    return pack('<4sHHIHH', kind, 0xfeff, 0x100, offset, 64, 4) + index + bytes(16) + b''.join(blocks)
