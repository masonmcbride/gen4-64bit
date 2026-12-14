"""Validate Platinum's matching cartridge and extract its trainer AI bytecode."""

import hashlib
import re
import struct
import subprocess

from source_rules import write_if_changed


def verify_cartridge(game, ds_build):
    rom = ds_build / 'pokeplatinum.us.nds'
    expected = (game / 'platinum.us/rom_rev1.sha1').read_text().split()[0]
    sha1 = hashlib.sha1()
    with rom.open('rb') as binary:
        for block in iter(lambda: binary.read(1024 * 1024), b''):
            sha1.update(block)
    actual = sha1.hexdigest()
    if actual != expected:
        raise ValueError(f'{rom} must match the pinned US Revision 1 SHA-1 {expected}')
    return rom, actual


def trainer_ai_data(game, ds_build, output, readelf):
    source = ds_build / 'trainer_ai_script.o'
    metadata = subprocess.check_output([readelf, '--sections', '--symbols', '--relocs', '--wide', source], text=True)
    sections = re.findall(r'^\s*\[\s*(\d+)\]\s+\.text\s+PROGBITS\s+\S+\s+(\w+)\s+(\w+)', metadata, re.M)
    globals_ = re.findall(r'^\s*\d+:\s+([0-9a-fA-F]+)\s+\d+\s+\S+\s+GLOBAL\s+\S+\s+(\d+)\s+(\w+)$', metadata, re.M)
    if len(sections) != 1 or 'There are no relocations in this file.' not in metadata:
        raise ValueError('Review the original trainer AI bytecode representation before native compilation')
    section, offset_hex, size_hex = sections[0]
    if globals_ != [('00000000', section, 'gTrainerAITable')]:
        raise ValueError('Original trainer AI export changed')

    offset, size = int(offset_hex, 16), int(size_hex, 16)
    data = source.read_bytes()[offset:offset + size]
    checksums = (game / 'platinum.us/sbins_shared.sha1').read_text().splitlines()
    expected = next(line.split()[0] for line in checksums if line.endswith(' *trainer_ai.sbin'))
    overlay = (ds_build / 'trainer_ai.sbin').read_bytes()
    if len(data) != size or not size or hashlib.sha1(overlay).hexdigest() != expected or overlay.count(data) != 1:
        raise ValueError('Trainer AI bytecode differs from the matching DS overlay')

    words = [f'0x{value:08x}' for (value,) in struct.iter_unpack('<I', data)]
    lines = [', '.join(words[i:i + 8]) for i in range(0, len(words), 8)]
    path = output / 'trainer_ai_script.c'
    write_if_changed(path, '#include <nitro/types.h>\n\nu32 gTrainerAITable[] = {\n    '
                     + ',\n    '.join(lines) + ',\n};\n')
    return path, len(data), hashlib.sha256(data).hexdigest()
