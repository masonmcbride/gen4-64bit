#!/usr/bin/env -S uv run --script
# /// script
# requires-python = "==3.12.12"
# dependencies = []
# ///
"""Clear Wonder Cards, pending gifts and receipt history in the current native save.

Close the game first. Party/PC Pokemon, story progress and Mystery Gift menu
unlock state are preserved. This is for the migrated HeartGold Silicon layout,
not arbitrary downloaded DS saves. With no path, edit the canonical save.
"""
import argparse
import os
from pathlib import Path
import stat
import sys
import struct
import tempfile

from migrate_pokemon_abi_save import BANK_SIZE, FOOTER, MAGIC, SIZES, crc16, make_layout, specs

if sys.implementation.name != 'cpython' or sys.version_info[:3] != (3, 12, 12):
    raise SystemExit('Use uv run tools/clear_mystery_gift.py; CPython 3.12.12 is required.')

ROOT = Path(__file__).resolve().parents[1]
ROWS = make_layout(SIZES)
GIFT = ROWS[27]
SECTORS = specs(ROWS)
EVENTS = {'arceus': (19,), 'raikou-shinsegae': (28,), 'raikou-cgv': (30,), 'raikou': (28, 30)}


def validate(data):
    if len(data) != 2 * BANK_SIZE:
        raise ValueError('Expected a raw 512 KiB save in the migrated native layout')
    for bank in range(2):
        base = bank * BANK_SIZE
        for slot, (offset, size) in enumerate(SECTORS):
            start, footer = base + offset, base + offset + size - FOOTER.size
            _, stored_size, magic, stored_slot, checksum = FOOTER.unpack_from(data, footer)
            if (stored_size, magic, stored_slot) != (size, MAGIC, slot):
                raise ValueError(f'Bank {bank}, sector {slot}: unsupported layout or invalid footer')
            if crc16(data[start:footer]) != checksum:
                raise ValueError(f'Bank {bank}, sector {slot}: checksum mismatch')
        start = base + GIFT['offset']
        end = start + GIFT['size'] - 4
        if crc16(data[start:end]) != struct.unpack_from('<H', data, end)[0]:
            raise ValueError(f'Bank {bank}: Mystery Gift checksum mismatch')


def clear_mystery_gift(data, card_ids=None):
    if card_ids is not None:
        card_ids = frozenset(card_ids)
        if not card_ids or any(type(i) is not int or not 0 <= i < 0x7ff for i in card_ids):
            raise ValueError('Choose event receipt IDs from 0 through 2046')
    validate(data)
    result = bytearray(data)
    for bank in range(2):
        base = bank * BANK_SIZE
        start = base + GIFT['offset']
        end = start + GIFT['size'] - 4
        if card_ids is None:
            # Receipt flag 0x7ff controls menu state rather than an event receipt.
            unlocked = result[start + 255] & 0x80
            result[start:end] = bytes(end - start)
            result[start + 255] = unlocked
        else:
            slots = set()
            for slot in range(3):
                card = start + 0x920 + slot * 856
                if struct.unpack_from('<H', result, card + 0x150)[0] in card_ids:
                    slots.add(slot)
                    result[card:card + 856] = bytes(856)
            for slot in range(8):
                gift = start + 0x100 + slot * 260
                tag, flag = struct.unpack_from('<HH', result, gift)
                if tag and (flag & 3) in slots:
                    result[gift:gift + 260] = bytes(260)
            for card_id in card_ids:
                result[start + card_id // 8] &= ~(1 << (card_id % 8))
        struct.pack_into('<H', result, end, crc16(result[start:end]))
        # Preserve sector counter/size/magic/slot; replace only its checksum.
        offset, size = SECTORS[0]
        footer = base + offset + size - FOOTER.size
        struct.pack_into('<H', result, footer + FOOTER.size - 2,
                         crc16(result[base + offset:footer]))
    validate(result)
    return bytes(result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('save', nargs='?', type=Path,
                        default=ROOT / 'local-runtime/source-cartridge.nds.sav')
    parser.add_argument('--event', choices=EVENTS, help='Delete only this event and its receipt history; default: all events')
    args = parser.parse_args()
    temporary = None
    try:
        path = args.save.resolve(strict=True)
        original = path.read_bytes()
        cleared = clear_mystery_gift(original, EVENTS[args.event] if args.event else None)
        if cleared == original:
            print('Mystery Gift is already clear; save unchanged.')
            return
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.' + path.name + '.', delete=False) as output:
            temporary = Path(output.name)
            output.write(cleared)
            output.flush()
            os.fsync(output.fileno())
        temporary.chmod(stat.S_IMODE(path.stat().st_mode))
        if path.read_bytes() != original:
            raise ValueError('Save changed during editing; close the game and try again')
        os.replace(temporary, path)
        print(f'Cleared {args.event or "all Mystery Gift events"} in both banks; checksums valid: {path}')
    except (OSError, ValueError) as error:
        parser.exit(1, f'Error: {error}\n')
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


if __name__ == '__main__':
    main()
