"""Validate Platinum's matching DS images and extract overlay and trainer AI data."""

import hashlib
import re
import struct
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'common/cartridge'))
from nitrofs import read_arm9_overlays
from source_rules import arm_section


def verify_cartridge(game, ds_build):
    rom = ds_build / 'pokeplatinum.us.nds'
    expected = (game / 'platinum.us/rom_rev1.sha1').read_text().split()[0]
    with rom.open('rb') as binary:
        actual = hashlib.file_digest(binary, 'sha1').hexdigest()
    if actual != expected:
        raise ValueError(f'{rom} must match the pinned US Revision 1 SHA-1 {expected}')
    return rom, actual


def image_checksums(*manifests):
    return {name.removeprefix('*'): checksum for path in manifests
            for checksum, name in map(str.split, path.read_text().splitlines())}


def verified_image(path, checksums, name=None):
    contents = path.read_bytes()
    if hashlib.sha1(contents).hexdigest() != checksums.get(name or path.name):
        raise ValueError(f'{path} differs from the matching Platinum DS build')
    return contents


def overlay_initializers(rom, game, ds_build, ids, images):
    checksums = image_checksums(game / 'platinum.us/sbins_shared.sha1', game / 'platinum.us/sbins_rev1.sha1')
    overlays = read_arm9_overlays(rom)
    if set(range(len(overlays))) != set(ids.values()):
        raise ValueError('Original cartridge and linked overlay IDs disagree')

    counts = {}
    for image in images:
        name = image['name']
        if name not in ids:
            continue
        ident = ids[name]
        record, payload = overlays[ident]
        _, base, length, bss, begin, end, _, _ = record
        contents = verified_image(ds_build / f'{name}.sbin', checksums)
        if payload != contents:
            raise ValueError(f'Cartridge payload differs from original overlay: {name}')
        start, stop = begin - base, end - base
        if not 0 <= start <= stop <= min(length, len(contents)) or (stop - start) % 4:
            raise ValueError(f'Invalid original overlay initializer table: {name}')
        counts[ident] = sum(word != 0 for (word,) in struct.iter_unpack('<I', contents[start:stop]))
        if not image['objects'] and (any(contents) or bss):
            raise ValueError(f'Empty native overlay needs original storage or code: {name}')
    return counts


def trainer_ai_data(game, ds_build, readelf):
    source = ds_build / 'trainer_ai_script.o'
    metadata = subprocess.check_output([readelf, '--sections', '--symbols', '--relocs', '--wide', source], text=True)
    section, _, data = arm_section(source, metadata, '.text', 'PROGBITS')
    globals_ = re.findall(r'^\s*\d+:\s+([0-9a-fA-F]+)\s+\d+\s+\S+\s+GLOBAL\s+\S+\s+(\d+)\s+(\w+)$', metadata, re.M)
    if globals_ != [('00000000', section, 'gTrainerAITable')]:
        raise ValueError('Original trainer AI export changed')

    overlay = verified_image(ds_build / 'trainer_ai.sbin', image_checksums(game / 'platinum.us/sbins_shared.sha1'))
    if overlay.count(data) != 1:
        raise ValueError('Trainer AI bytecode differs from the matching DS overlay')

    words = [f'0x{value:08x}' for (value,) in struct.iter_unpack('<I', data)]
    lines = [', '.join(words[i:i + 8]) for i in range(0, len(words), 8)]
    source_text = ('#include <nitro/types.h>\n\nu32 gTrainerAITable[] = {\n    '
                   + ',\n    '.join(lines) + ',\n};\n')
    return source_text, len(data), hashlib.sha256(data).hexdigest()
