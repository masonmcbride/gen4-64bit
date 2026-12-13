#!/usr/bin/env -S uv run --managed-python --script
"""Prepare native compile inputs from Platinum's matching Nintendo DS build."""

import argparse
from collections import defaultdict
import configparser
import hashlib
import json
from pathlib import Path
import re
import shlex
import struct
import subprocess
import sys

from native_image_graph import read_images

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / '.gen4/common/cmake'))
from native_sources import apply_patch_record, digest, write_if_changed


DS_DEFINES = {'SDK_ARM9', 'SDK_CW', 'SDK_CODE_ARM'}
OVERLAY_ID = re.compile(r'^\s*\d+:\s+([0-9a-fA-F]+)\s+.*\sSDK_OVERLAY_(\w+)_ID\s*$', re.M)
SOURCE_LIBRARIES = {
    'libnnsfnd.a', 'libnnsgfd.a', 'libnnsg2d.a', 'libnnsg3d.a', 'libnnssnd.a',
    'libdwcaccount.a', 'libdwcbase.a', 'libdwcgscommon.a', 'libdwcgsgp.a',
    'libdwcgsgstats.a', 'libdwcgsgt2.a', 'libdwcgsnatneg.a', 'libdwcgsqr2.a',
    'libdwcgsserverbrowsing.a', 'libdwcgsghttp.a', 'libdwcgschat.a', 'libdwcenc.a',
    'libdwcilobby.a', 'libdwcppwlobby.a', 'libcrypto_static.a', 'libcrypto_ov97.a',
    'libvct.a', 'libspl.a', 'libgds.a', 'libsoc.a', 'libwcm.a',
}


def git(path, *args):
    return subprocess.check_output(['git', '--no-optional-locks', '-C', str(path), *args], text=True).strip()


def wrap_checkouts(game, checkout):
    roots = {}
    for path in (game / 'subprojects').glob('*.wrap'):
        wrap = configparser.ConfigParser(interpolation=None)
        wrap.read(path)
        if 'wrap-git' not in wrap:
            continue
        info = wrap['wrap-git']
        name = info.get('directory', path.stem)
        root = checkout / 'subprojects' / name
        if root.is_dir():
            if git(root, 'rev-parse', 'HEAD') != info['revision']:
                # Tool-only wraps can pin a release tag rather than a commit.
                if git(root, 'rev-parse', f'{info["revision"]}^{{commit}}') != git(root, 'rev-parse', 'HEAD'):
                    raise ValueError(f'SDK wrap revision drift: {root}')
            dirty = git(root, 'status', '--porcelain', '--untracked-files=all')
            if any(line != '?? .meson-subproject-wrap-hash.txt' for line in dirty.splitlines()):
                raise ValueError(f'SDK wrap contains local changes: {root}')
            roots[name] = root
    return roots


def cmake_quote(value):
    value = str(value)
    delimiter = '='
    while f']{delimiter}]' in value:
        delimiter += '='
    return f'[{delimiter}[{value}]{delimiter}]'


def source_libraries(commands, images, ds_build, checkout, game, wraps):
    owners = defaultdict(list)
    for image in images:
        for library in image['libraries']:
            if library in SOURCE_LIBRARIES:
                owners[library].append(image['name'])
    if set(owners) != SOURCE_LIBRARIES:
        raise ValueError(f'Native source libraries absent from DS link: {SOURCE_LIBRARIES - set(owners)}')

    def resolve(path):
        if path.is_relative_to(ds_build):
            return path if path == ds_build else None
        relative = path.relative_to(checkout)
        if relative.parts[:1] == ('subprojects',):
            name = relative.parts[1]
            if name.startswith('NitroSDK-'):
                return None
            if name not in wraps:
                raise ValueError(f'Unpinned middleware path: {path}')
            return path
        return game / relative

    libraries = {}
    for row in commands:
        output = Path(row['output'])
        library = output.parent.name.removesuffix('.p')
        if library not in owners or Path(row['file']).suffix not in {'.c', '.cpp'}:
            continue
        if Path(row['directory']).resolve() != ds_build:
            raise ValueError(f'Unexpected compiler directory for {library}')
        source = resolve((ds_build / row['file']).resolve())
        if source is None or not source.is_file():
            raise ValueError(f'Pinned source missing for {output}')
        includes, definitions = [], []
        for option in shlex.split(row['command']):
            if option.startswith('-I'):
                include = resolve((ds_build / option[2:]).resolve())
                if include is not None:
                    includes.append(include)
            elif option.startswith('-D') and option[2:] not in DS_DEFINES:
                definitions.append(option[2:])
        record = libraries.setdefault(library, (includes, definitions, []))
        if record[:2] != (includes, definitions) or source in record[2]:
            raise ValueError(f'Inconsistent compilation inputs for {library}')
        record[2].append(source)
    if set(libraries) != set(owners):
        raise ValueError(f'Source archive missing from DS compilation: {set(owners) - set(libraries)}')

    cmake = []
    for library, (includes, definitions, sources) in sorted(libraries.items()):
        cmake.extend([f'platinum_middleware({library.removesuffix(".a")}',
                      '    IMAGES', *(cmake_quote(name) for name in owners[library]),
                      '    INCLUDES', *(cmake_quote(path) for path in includes),
                      '    DEFINITIONS', *(cmake_quote(item) for item in definitions),
                      '    SOURCES', *(cmake_quote(path) for path in sources), ')'])
    return cmake, {name: {'images': owners[name], 'compiled_members': len(record[2])}
                   for name, record in sorted(libraries.items())}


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


def overlay_initializers(rom, game, ds_build, ids, images):
    checksums = {}
    for manifest in ('sbins_shared.sha1', 'sbins_rev1.sha1'):
        checksums.update({name.lstrip('*'): digest for digest, name in
                          (line.split() for line in (game / 'platinum.us' / manifest).read_text().splitlines())})
    with rom.open('rb') as file:
        file.seek(0x50)
        offset, length = struct.unpack('<II', file.read(8))
        file.seek(offset)
        records = {record[0]: record for record in struct.iter_unpack('<8I', file.read(length))}
    if set(records) != set(ids.values()):
        raise ValueError('Original cartridge and linked overlay IDs disagree')

    counts = {}
    for image in images:
        name = image['name']
        if name not in ids:
            continue
        ident = ids[name]
        _, base, length, bss, begin, end, _, _ = records[ident]
        binary = ds_build / f'{name}.sbin'
        contents = binary.read_bytes()
        if hashlib.sha1(contents).hexdigest() != checksums.get(binary.name):
            raise ValueError(f'Overlay binary differs from the matching Platinum build: {name}')
        start, stop = begin - base, end - base
        if not 0 <= start <= stop <= min(length, len(contents)) or (stop - start) % 4:
            raise ValueError(f'Invalid original overlay initializer table: {name}')
        counts[ident] = sum(word != 0 for (word,) in struct.iter_unpack('<I', contents[start:stop]))
        if not image['objects'] and (any(contents) or bss):
            raise ValueError(f'Empty native overlay needs original storage or code: {name}')
    return counts


def prepare(game, ntr, ds_build, output, readelf):
    rom = ds_build / 'pokeplatinum.us.nds'
    expected = (game / 'platinum.us/rom_rev1.sha1').read_text().split()[0]
    sha1 = hashlib.sha1()
    with rom.open('rb') as binary:
        for block in iter(lambda: binary.read(1024 * 1024), b''):
            sha1.update(block)
    actual = sha1.hexdigest()
    if actual != expected:
        raise ValueError(f'{rom} must match the pinned US Revision 1 SHA-1 {expected}')

    commands = json.loads((ds_build / 'compile_commands.json').read_text())
    rows = [row for row in commands
            if Path(row['output']).parent == Path('main.nef.p') and row['file'].endswith('.c')]
    if not rows:
        raise ValueError('No original ARM9 C compilation commands')
    first_source = (Path(rows[0]['directory']) / rows[0]['file']).resolve()
    checkout = Path(git(first_source.parent, 'rev-parse', '--show-toplevel'))
    wraps = wrap_checkouts(game, checkout)

    def options(row):
        return [opt for opt in shlex.split(row['command']) if opt.startswith(('-D', '-I'))]

    opts = options(rows[0])
    if any(options(row) != opts or Path(row['directory']).resolve() != ds_build for row in rows):
        raise ValueError('Platinum ARM9 C compiler environments differ')

    tracked = set(git(game, 'ls-files', '-z').rstrip('\0').split('\0'))
    images = read_images(game / 'platinum.us/main.lsf.in', tracked)
    members = [member for image in images for member in image['objects'] if member.endswith('.c')]
    compiled = [str((ds_build / row['file']).resolve().relative_to(checkout)) for row in rows]
    if len(members) != len(set(members)) or sorted(members) != sorted(compiled):
        raise ValueError('Matching DS compile commands and pinned ARM9 image ownership disagree')

    compiled_symbols = subprocess.check_output([readelf, '--symbols', '--wide', ds_build / 'main.nef'], text=True)
    for name in ('qr2_initA', 'qr2_initW', 'qr2_register_keyW'):
        if re.search(rf'\s{name}\s*$', compiled_symbols, re.M):
            raise ValueError(f'Original link now requires unported GameSpy export {name}')
    ids = {name: int(value, 16) for value, name in OVERLAY_ID.findall(compiled_symbols)}
    overlay_names = [image['name'] for image in images if image['kind'] == 'Overlay']
    if ids != dict(zip(overlay_names, range(len(overlay_names)))):
        raise ValueError('Pinned overlay assignments differ from the matching DS link')
    counts = overlay_initializers(rom, game, ds_build, ids, images)
    write_if_changed(output / 'overlay-initializers.json', json.dumps(counts, indent=2) + '\n')
    ai_owners = [image['name'] for image in images if 'trainer_ai_script.o' in image['objects']]
    if ai_owners != ['trainer_ai']:
        raise ValueError('Original trainer AI image ownership changed')
    ai_data, ai_size, ai_digest = trainer_ai_data(game, ds_build, output, readelf)

    includes, defines = [], []
    for opt in opts:
        if opt.startswith('-D'):
            definition = opt[2:]
            if definition not in DS_DEFINES:
                defines.append(definition)
            continue
        path = (ds_build / opt[2:]).resolve()
        if path == ds_build / 'main.nef.p':
            continue
        if not path.is_relative_to(ds_build):
            relative = path.relative_to(checkout)
            if relative.parts[:1] == ('subprojects',):
                if relative.parts[1] not in wraps:
                    raise ValueError(f'Unpinned native header lookup: {path}')
                if relative.parts[1].startswith('NitroSDK-'):
                    # The only generated NitroSDK header used by the native
                    # build is provided from our fork's fixed-point CSV.
                    continue
            else:
                path = game / relative
        elif path.is_relative_to(ds_build / 'subprojects'):
            continue
        includes.append(path)

    catalogue = Path(__file__).parent / 'data/game_patches.json'
    roots = []
    for name, record in json.loads(catalogue.read_text()).items():
        if name.startswith('sdk/'):
            _, wrap, relative = name.split('/', 2)
            source = wraps[wrap] / relative
        elif name.startswith('libntr/'):
            source = ntr / name.removeprefix('libntr/')
        else:
            source = game / name
        adapted = output / 'adapted' / name
        write_if_changed(adapted, apply_patch_record(name, source.read_text(), record))
        roots.append({'type': 'file', 'name': str(source), 'external-contents': str(adapted)})
    write_if_changed(output / 'vfs.json', json.dumps({'version': 0, 'use-external-names': False, 'roots': roots}, indent=2) + '\n')

    overlay_header = ['#pragma once', '#undef FS_OVERLAY_ID', '#define FS_OVERLAY_ID(name) PLATINUM_OVERLAY_ID_##name']
    overlay_header += [f'#define PLATINUM_OVERLAY_ID_{name} {idx}' for name, idx in ids.items()]
    # Let the shared PCH invalidate native objects if any source adaptation changes.
    overlay_header.append(f'/* Native source catalogue SHA-256 {digest(catalogue.read_text())} */')
    write_if_changed(output / 'overlay_ids.h', '\n'.join(overlay_header) + '\n')

    cmake = [f'set(platinum_ds_nitro_sdk {cmake_quote(wraps["NitroSDK-4.2.30001"])})',
             'set(platinum_overlay_names', *overlay_names, ')',
             'set(platinum_compile_includes', *(cmake_quote(path) for path in includes), ')',
             'set(platinum_compile_definitions', *(cmake_quote(definition) for definition in defines), ')']
    middleware, middleware_inventory = source_libraries(commands, images, ds_build, checkout, game, wraps)
    cmake.extend(middleware)
    built_images = []
    for image in images:
        sources = [game / member for member in image['objects'] if member.endswith('.c')]
        if image['name'] == ai_owners[0]:
            sources.append(ai_data)
        if sources:
            name = image['name']
            built_images.append(name)
            cmake.extend([f'platinum_image({name}', *(cmake_quote(path) for path in sources), ')'])
    write_if_changed(output / 'sources.cmake', '\n'.join(cmake) + '\n')
    write_if_changed(output / 'compile-inventory.json', json.dumps({
        'revision': git(game, 'rev-parse', 'HEAD'), 'ds_rom_sha1': actual, 'c_members': len(members),
        'trainer_ai_data': {'bytes': ai_size, 'sha256': ai_digest},
        'image_archives': built_images, 'overlays': ids, 'images': images,
        'source_libraries': middleware_inventory,
    }, indent=2) + '\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--game', type=Path, required=True)
    parser.add_argument('--libntr', type=Path, required=True)
    parser.add_argument('--ds-build', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--readelf', type=Path, required=True)
    args = parser.parse_args()
    prepare(args.game.resolve(), args.libntr.resolve(), args.ds_build.resolve(), args.output.resolve(), args.readelf)


if __name__ == '__main__':
    main()
