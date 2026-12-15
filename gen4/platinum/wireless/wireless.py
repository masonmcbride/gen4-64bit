"""Build the ARM7 and Wi-Fi providers from checksum-matched DS images."""
import argparse
from bisect import bisect_left
import json
from pathlib import Path
import re
import struct
import subprocess
import sys

port = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(port / 'assets'), str(port.parent / 'common/compiler'), str(port.parent / 'common/overlays')]
from cartridge import image_checksums, verified_image
from assembly import (Block, SourceLayout, compile_region, emit_data, native_block,
                      pointer_record, storage_blocks, storage_offsets, validate_object)
from compilation import publish_dependencies
from nitro_wireless import ack, compile_archive, generate_dwc_http
from guest_link import MAIN_BASE, place_sections
from source_rules import (WINDOWS_WIFI, arm_section, cmake_set,
                          image_manifest, load_catalogue, write_if_changed)


def arm7_inputs(game, commands):
    sums = image_checksums(game / 'platinum.us/sbins_arm7.sha1')
    image, = sums
    sdk_path = Path(image).parents[2]
    rows = [row for row in commands
            if Path(row['output']).is_relative_to(sdk_path)
            and Path(row['output']).parent.name in ('libwm_arm7.a.p', 'libwl_arm7.a.p')
            and row['file'].endswith('.c')]
    originals = [(Path(row['directory']) / row['file']).resolve() for row in rows]
    return sums, image, rows, originals


def wireless_members(game, ds_build, middleware, commands):
    """Use the DS link map for Download Play and the SDK overlay for settings."""
    link = (ds_build / 'main.nef.xMAP').read_text()
    downloads = dict.fromkeys(re.findall(r'\(libmb\.a src_(mb_[a-z_]+)', link))
    settings = image_manifest(middleware / 'main.lsf')['OVY_13']['objects']
    sources = {
        'mb': [f'src/{name}.c' for name in downloads],
        'wfc_setup': [obj[:-2] + '.c' for obj in settings if obj.startswith('src/wifi_setup/')],
    }
    rules = load_catalogue(port / 'wireless/sources.json')
    for group, members in sources.items():
        if not members:
            raise ValueError(f'Empty original wireless archive: {group}')
        for rule in rules:
            if not rule.startswith(group + '/'):
                continue
            path = rule.removeprefix(group + '/')
            if path.endswith('.h'):
                members.append(path)
            elif path not in members:
                raise ValueError(f'Adapted member absent from original archive: {rule}')
        yield from cmake_set(group + '_members', members)
    _, image, _, originals = arm7_inputs(game, commands)
    yield from cmake_set('arm7_image', [image])
    yield from cmake_set('arm7_members', (source.name for source in originals))
    yield from cmake_set('windows_wifi', WINDOWS_WIFI)
    yield from cmake_set('wireless_adaptations', (name for name in rules if '/' in name))


def arm7(game, build, out, compiler, codegen=None, depfile=None):
    commands = json.loads((build / 'compile_commands.json').read_text())
    sums, image_path, rows, originals = arm7_inputs(game, commands)
    verified_image(build / image_path, sums, image_path)
    meson_dirs = json.loads((build / 'meson-info/meson-info.json').read_text())['directories']
    sdk = Path(meson_dirs['source']).resolve() / Path(image_path).parents[2]
    if len(rows) != 62 or len({p.stem for p in originals}) != len(rows) or not all(
            Path(row['directory']).resolve() == build and source.is_relative_to(sdk)
            for row, source in zip(rows, originals)):
        raise ValueError('Platinum ARM7 wireless compiler inputs changed')

    dependencies = compile_archive(sdk, build, out, compiler, dict(zip(originals, rows)), codegen)
    write_if_changed(out / 'inventory.json', json.dumps({'arm7_sha1': sums[image_path],
        'members': [str(path.relative_to(sdk)) for path in originals]}, indent=2) + '\n')
    publish_dependencies(depfile or out / 'arm7.d', out / 'inventory.json', dependencies)


def backup(args):
    image = verified_image(args.input, image_checksums(args.game / 'platinum.us/sbins_shared.sha1'), 'main.sbin')
    layout = SourceLayout.read(args.assembly)
    link = args.input.with_name('main.nef.xMAP').read_text()
    tables = re.findall(r'^\s*([0-9A-Fa-f]+) (\w+) \.rodata (\w+)\s+\(libdwcbm\.a ', link, re.M)
    names = {block.symbol for block in layout.blocks if block.section == '.rodata'}
    if len(tables) != 3 or {name for _, _, name in tables} != names:
        raise ValueError('Unexpected Platinum DWC backup table count')
    # Every symbol in the linked SDK must agree on the original section base.
    addresses = [(name, int(address, 16)) for address, _, name in tables]
    section = place_sections(layout.raw, layout.labels, addresses)['.rodata']
    if section['address'] != MAIN_BASE + 0xf9534:
        raise ValueError('Platinum DWC backup table placement changed')
    source = [
        '#include "dwc/dwc_bm_internal.h"',
        '',
        '_Static_assert(sizeof(DwcBackupPage) == 0x100, "DWC firmware page");',
        '_Static_assert(sizeof(DwcBackupWork) == 0x700, "DWC SDK workspace");',
        '_Static_assert(offsetof(DwcBackupPage, wifiInfo) == 0xf0, "DWC packed Wi-Fi ID");',
        '',
        'DwcBmNvramState gDwcBmNvramState;',
        'u8 Wifi[WIFI_INFO_SIZE];',
        '_Alignas(32) u8 Work[32];',
        '',
    ]
    for address, extent, name in tables:
        offset, size = int(address, 16) - MAIN_BASE, int(extent, 16)
        data = layout.constant(name, '.rodata', int(address, 16) - section['address'], size)
        if image[offset:offset + size] != data:
            raise ValueError(f'DWC table differs from the shared provider: {name}')
        source.append(f'const u8 {name}[{size}] = {{' + ', '.join(f'0x{byte:02x}' for byte in data) + '};')
    source.extend([
        '',
        '/* Both SDK releases test the same pair of serialized user IDs. */',
        'BOOL DWC_Auth_CheckWiFiIDNeedCreate(void)',
        '{',
        '    return DWC_Auth_CheckPseudoWiFiID();',
        '}',
        '',
    ])
    write_if_changed(args.output, '\n'.join(source))


def auth(args):
    binary = verified_image(args.overlay, image_checksums(args.checksums))
    if args.wds:
        # The original scan callback addresses these four bytes directly.
        start = 0x0221597c - 0x021d0d80
        prefix = binary[start:start + 4]
        if args.overlay.name != 'nintendo_wfc.sbin' or len(prefix) != 4:
            raise ValueError('WDS data requires the matching nintendo_wfc overlay')
        initializer = ', '.join(hex(byte) for byte in prefix)
        write_if_changed(args.output, f'#include <nitro/types.h>\nconst u8 platinumWdsKeyPrefix[4] = {{{initializer}}};\n')
        return

    if not (args.assembly and args.state and args.source):
        raise ValueError('DWC members require their SDK sources, constants and state layout')
    recipes = load_catalogue(Path(__file__).with_name('sources.json'))
    generate_dwc_http(args.source, args.output, args.assembly, args.state, binary, download=args.download,
                      recipes=recipes, description='original Platinum overlay')


OVERLAY_BASE = 0x0221F800
R_ARM_ABS32 = 2
DWC_ASM = 'lib/NitroDWC/asm'
# These member ranges match HeartGold OVY_13 byte for byte outside relocated words.
REGIONS = (
    (f'{DWC_ASM}/wifi_setup_dwc_data.s', '.rodata', 0x2948C),
    (f'{DWC_ASM}/wifi_setup_keyboard_rodata.s', '.rodata', 0x29558),
    (f'{DWC_ASM}/wifi_setup_keypad_rodata.s', '.rodata', 0x2982C),
    (f'{DWC_ASM}/wifi_setup_address_entry_rodata.s', '.rodata', 0x29A88),
    (f'{DWC_ASM}/wifi_setup_screens_rodata.s', '.rodata', 0x29AF4),
    ('asm/wifi_setup_data.s', '.data', 0x29F90),
    (f'{DWC_ASM}/wifi_setup_dwc_data.s', '.data', 0x2A100),
    (f'{DWC_ASM}/wifi_setup_share_data.s', '.data', 0x2B700),
)
# The donor headers declare these as pointer arrays. The original assembler also
# packs some anonymous strings immediately after the arrays.
POINTER_ARRAYS = {
    'gWifiSetupBackgroundScreenPaths': 20,
    'gWifiSetupKeyboardPageKeyCodes': 3,
    'gWifiSetupKeyboardPageLabels': 3,
    'gWifiSetupMessageBankPaths': 7,
    'gWifiSetupBannerScreenPaths': 5,
    'gWifiSetupWhStateNames': 56,
    'gWifiSetupFontPathsKorean': 2,
    'gWifiSetupFontPaths': 2,
}
# Original Platinum addresses and their corresponding native C providers.
POINTER_RECORDS = {
    'gWifiSetupTextEntryParams': {
        16: (0x0223DE08, 'WifiSetupConnections_SetSsid'),
        20: (0x0223DE38, 'WifiSetupConnections_SetWepKey'),
    },
    'gWifiSetupAddressEntryFuncs': {
        0: (0x0223DFD0, 'WifiSetupConnections_SetIpAddress'),
        4: (0x0223DFEC, 'WifiSetupConnections_SetSubnetMask'),
        8: (0x0223E008, 'WifiSetupConnections_SetGateway'),
        12: (0x0223E028, 'WifiSetupConnections_SetPrimaryDns'),
        16: (0x0223E048, 'WifiSetupConnections_SetSecondaryDns'),
    },
    'gWifiSetupConnectionTestParams': {
        0: (0x0223BF84, 'WifiSetupConnectionTest_Alloc'),
        4: (0x0223BF98, 'WifiSetupConnectionTest_Free'),
    },
    'gWifiSetupConfig': {0: (0x0225224C, 'gWifiSetupRecordBuffer + 8')},
    'gWifiSetupSocket': {
        12: (0x02226681, 'WifiSetup_SocketAlloc'),
        16: (0x02226699, 'WifiSetup_SocketFree'),
    },
    'sWifiSetupLinkSocConfig': {
        4: (0x02227BC9, 'WifiSetupLink_Alloc'),
        8: (0x02227BF9, 'WifiSetupLink_Free'),
        72: (0x022498AC, 'sStr_NINTENDO_DS_2'),
    },
    'gWifiSetupTransferSessionParams': {
        0: (0x02249D28, 'sStr_DwcMoveChildSrl'),
        4: (0, None),
        8: (0, None),
        12: (0x02249D54, 'sStr_DwcMoveBannerChar'),
        16: (0x02249D3C, 'sStr_DwcMoveBannerPlt'),
    },
}


def relocations(readelf, elf):
    # Decode only the original settings overlay instead of rendering all ARM9 relocations.
    headers = subprocess.check_output([readelf, '-SW', elf], text=True)
    _, stride, data = arm_section(elf, headers, '.relawfc_settings', 'RELA')
    if stride != 12 or len(data) % stride:
        raise ValueError('Invalid ARM ELF32 relocation stride')
    return sorted((address - OVERLAY_BASE, info & 0xff)
                  for address, info, addend in struct.iter_unpack('<IIi', data))


def setup_record(section, address, data, names, pointers, locals_by_address):
    """Bind verified overlay words to native functions, data and anonymous strings."""
    labels = {name: (section, 0) for name in names}
    labels.update({name: (section, pos - address) for pos, name in locals_by_address.items()
                   if address <= pos < address + len(data)})
    targets = {i: locals_by_address[t] if isinstance(t, int) else t for i, t in pointers.items()}
    functions = {t for t in targets.values() if t and t.startswith('WifiSetup')}
    refs = {(section, i): (t, 4) for i, t in targets.items() if t}
    layout = SourceLayout('wfc_settings.sbin', tuple(Block(n, section, 0, public=n in names) for n in labels),
                          {section: data}, labels, refs)
    records = []
    if targets:
        # Anonymous strings after a pointer array belong to the same span,
        # outside the typed array. Only structured records get tail padding.
        size = len(data) if names[0] in POINTER_RECORDS else 4 * POINTER_ARRAYS[names[0]]
        records.append(pointer_record(names[0], 0, size, targets, functions=functions))
    blocks, _ = compile_region(layout, section, 0, len(data), records,
                               owner='wfc_settings', requested_owner='wfc_settings', function_targets=functions)
    alignment = max(8 if targets else 1, min(address & -address, 32))
    blocks[0]['alignment'] = blocks[0]['explicit_alignment'] = alignment
    if section == '.rodata':
        for block in blocks:
            block['segment'] = '__DATA_CONST' if targets else '__TEXT'
    return blocks


def setup(args):
    overlay = verified_image(args.overlay, image_checksums(args.checksums), 'wfc_settings.sbin')
    original_relocations = relocations(args.readelf, args.elf)
    offsets = [offset for offset, _ in original_relocations]
    chunks = []
    deferred = 0
    sources = dict.fromkeys(source for source, _, _ in REGIONS)
    layouts = {source: SourceLayout.read(args.root / source) for source in sources}
    for source, section, start in REGIONS:
        layout = layouts[source]
        labels = layout.labels
        if source == 'asm/wifi_setup_data.s':
            # SocConfig is embedded in WifiSetupSocketState. Keep them in one
            # linker atom so the native pointer fields follow the socket state.
            labels = labels.copy()
            del labels['sWifiSetupSocConfig']
        raw = layout.raw[section]
        end = start + len(raw)
        native_bytes = overlay[start:end]
        first = bisect_left(offsets, start)
        last = bisect_left(offsets, end)
        words = {offset - start for offset, kind in original_relocations[first:last]
                 if kind == R_ARM_ABS32 and offset % 4 == 0 and offset + 4 <= end}
        if len(words) != last - first or any(offset not in words or width != 4
                for (seg, offset), (_, width) in layout.references.items() if seg == section):
            raise ValueError(f'Unexpected Wi-Fi setup relocations in {source} {section}')
        pointer_bytes = {byte for word in words for byte in range(word, word + 4)}
        if len(native_bytes) != len(raw) or any(a != b and i not in pointer_bytes
                for i, (a, b) in enumerate(zip(raw, native_bytes))):
            raise ValueError(f'Wi-Fi setup data differs between ROMs in {source} {section}')

        by_offset = {}
        for name, (segment, offset) in labels.items():
            if segment == section:
                by_offset.setdefault(offset, []).append(name)
        starts = sorted(by_offset)
        for lo, hi in zip(starts, starts[1:] + [len(raw)]):
            names = by_offset[lo]
            size = POINTER_ARRAYS.get(names[0], 0)
            record = POINTER_RECORDS.get(names[0], {})
            relative_words = sorted(word - lo for word in words if lo <= word < hi)
            if relative_words and not size and not record:
                deferred += len(names)
                continue
            expected_words = sorted(i for i, (address, _) in record.items() if address)
            if lo == hi or relative_words != (expected_words if record else list(range(0, size * 4, 4))):
                raise ValueError(f'Invalid Wi-Fi setup data label at {source} {section}+{lo:#x}')
            data = native_bytes[lo:hi]
            pointers = {}
            for i in sorted(record) if record else relative_words:
                target = int.from_bytes(data[i:i + 4], 'little')
                if record:
                    expected, native = record[i]
                    if target != expected:
                        raise ValueError(f'Unexpected Wi-Fi setup target in {names[0]} at {i:#x}')
                    pointers[i] = native
                else:
                    pointers[i] = target
            chunks.append((section, OVERLAY_BASE + start + lo, data, names, pointers))

    # Resolve the original pointer values to retained data in this image. No
    # serialized DS pointer is written into the generated native object.
    targets = {value for _, _, _, _, pointers in chunks for value in pointers.values()
               if isinstance(value, int)}
    unresolved = targets.copy()
    for _, address, data, _, pointers in chunks:
        for target in targets:
            pos = target - address
            if 0 <= pos < len(data) and pos - pos % 4 not in pointers:
                unresolved.discard(target)
    # The utility's wireless state names target a separate part of the matching
    # overlay's string pool. Their table has an ABS32 relocation for every name.
    state_names = {}
    for target in sorted(unresolved):
        start = target - OVERLAY_BASE
        end = overlay.find(b'\0', start, 0x2B700)
        if not (0x2AEB8 <= start < end) or not re.fullmatch(
                rb'(?:DWCi_MOV_WH_|WM_)[A-Z_]+|N/A', overlay[start:end]):
            raise ValueError(f'Unresolved Wi-Fi setup data pointer at {target:#x}')
        state_names[target] = overlay[start:end + 1]

    local = {target: f'Lwfc_data_{target:x}' for target in targets}
    emitted = set()
    blocks = []
    for section, address, data, names, pointers in chunks:
        if emitted.intersection(names):
            raise ValueError(f'Duplicate Wi-Fi setup labels: {emitted.intersection(names)}')
        blocks.extend(setup_record(section, address, data, names, pointers, local))
        emitted.update(names)
    for target, name in state_names.items():
        blocks.append(native_block(local[target], '__const', [('bytes', name)], public=False, segment='__TEXT'))
    # The original result and reply are two adjacent-slot records of serialized
    # data. Preserve the interior symbol positions used by the packet parser.
    donor = layouts['asm/wifi_setup_data.s']
    for first, after, expected in [('gWifiSetupResult', 'gWifiSetupReply', 232),
                                   ('gWifiSetupReply', 'gWifiSetupOwnMacAddress', 596)]:
        offsets = storage_offsets(donor.raw, donor.labels, first, expected)
        if donor.labels[after] != ('.bss', donor.labels[first][1] + expected):
            raise ValueError(f'Original Wi-Fi settings record changed: {first}')
        blocks.extend(storage_blocks(offsets, expected, section='__data', alternate_entries=True))
    symbols = set(local.values())
    if args.validate:
        validate_object(args.validate, blocks, local_symbols=symbols)
        return
    write_if_changed(args.output, emit_data(blocks, args.object_format, resettable=True,
                                            local_symbols=symbols, subsections=True))
    print(f'Wi-Fi setup data: {len(emitted)} symbols, {deferred} require function or structure layouts')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(required=True)

    def command(task, *inputs):
        sub = actions.add_parser(task.__name__)
        for name in inputs:
            sub.add_argument('--' + name, type=Path, required=True)
        sub.set_defaults(task=task)
        return sub

    driver = command(arm7, 'game', 'build', 'out', 'compiler')
    driver.add_argument('--codegen', type=Path)
    driver.add_argument('--depfile', type=Path)
    command(ack, 'readelf', 'nef', 'image', 'abi', 'native').add_argument('--layouts', type=Path)
    command(backup, 'input', 'game', 'output', 'assembly')
    common = ('checksums', 'overlay', 'output')
    nas = command(auth, *common)
    nas.add_argument('--assembly', type=Path)
    nas.add_argument('--state', type=Path)
    nas.add_argument('--source', type=Path, nargs='+', default=[])
    catalogue = nas.add_mutually_exclusive_group()
    catalogue.add_argument('--download', action='store_true')
    catalogue.add_argument('--wds', action='store_true')
    wifi = command(setup, *common, 'root', 'elf', 'readelf')
    wifi.add_argument('--validate', type=Path)
    wifi.add_argument('--object-format', choices=('macho', 'coff'), default='macho')
    args = parser.parse_args()
    if args.task == arm7:
        arm7(args.game.resolve(), args.build.resolve(), args.out.resolve(), args.compiler.resolve(), args.codegen, args.depfile)
    else:
        args.task(args)


if __name__ == '__main__':
    main()
