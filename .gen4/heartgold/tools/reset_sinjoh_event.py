#!/usr/bin/env -S uv run --script
# /// script
# requires-python = "==3.12.12"
# dependencies = []
# ///
"""Reset the Sinjoh creation event in the native save; preview unless --apply.

Save outside Sinjoh and the Alph event rooms, then close the game first.
Existing Pokemon and Mystery Gifts are preserved. Only this project's migrated
512 KiB native save layout is supported.
"""
import argparse
from datetime import datetime
import os
from pathlib import Path
import stat
import struct
import tempfile

from clear_mystery_gift import BANK_SIZE, FOOTER, ROOT, ROWS, SECTORS, crc16, validate

VARIABLES = {0x40FB: 1, 0x4102: 0, 0x4103: 0, 0x4104: 0}
# Restore the initial hiker/Cynthia and Alph event NPC visibility.
FLAGS = {0x2DB: False, 0x2DC: True, 0x2DD: False, 0x2E6: True, 0x2E7: True}
VARS_BYTES = 0x170 * 2


def reset_sinjoh(data):
    validate(data)
    result = bytearray(data)
    for bank in range(2):
        base = bank * BANK_SIZE
        start = base + ROWS[4]['offset']
        for variable, value in VARIABLES.items():
            struct.pack_into('<H', result, start + (variable - 0x4000) * 2, value)
        for flag, enabled in FLAGS.items():
            address = start + VARS_BYTES + flag // 8
            mask = 1 << (flag % 8)
            result[address] = (result[address] | mask) if enabled else (result[address] & ~mask)
        end = start + ROWS[4]['size'] - 4
        struct.pack_into('<H', result, end, crc16(result[start:end]))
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
    parser.add_argument('--apply', action='store_true', help='back up and write the reset')
    args = parser.parse_args()
    temporary = None
    try:
        path = args.save.resolve(strict=True)
        original = path.read_bytes()
        updated = reset_sinjoh(original)
        if original == updated:
            print('Sinjoh event is already reset; save unchanged.')
            return
        if not args.apply:
            print('Preview: reset Sinjoh scene, completion, legend choice and event NPCs in both banks.')
            print('Pokemon and other story progress preserved. Use --apply after closing the game.')
            return
        mode = stat.S_IMODE(path.stat().st_mode)
        backup = path.with_name(path.name + '.before-sinjoh-' + datetime.now().strftime('%Y%m%d-%H%M%S-%f'))
        with backup.open('xb') as output:
            backup.chmod(mode)
            output.write(original)
            output.flush()
            os.fsync(output.fileno())
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.' + path.name + '.', delete=False) as output:
            temporary = Path(output.name)
            output.write(updated)
            output.flush()
            os.fsync(output.fileno())
        temporary.chmod(mode)
        if path.read_bytes() != original:
            raise ValueError('Save changed during editing; close the game and try again')
        os.replace(temporary, path)
        print(f'Sinjoh event reset; checksums valid. Backup: {backup}')
    except (OSError, ValueError) as error:
        parser.exit(1, f'Error: {error}\n')
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


if __name__ == '__main__':
    main()
