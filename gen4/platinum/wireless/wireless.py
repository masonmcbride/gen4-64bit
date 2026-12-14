"""Build the ARM7 and Wi-Fi providers from checksum-matched DS images."""
import argparse
from bisect import bisect_left
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import re
import shlex
import struct
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'common/compiler'))
from source_rules import write_if_changed


def arm7(game, build, out, compiler):
    checksum, image_path = (game / 'platinum.us/sbins_arm7.sha1').read_text().split()
    image = build / image_path.removeprefix('*')
    if hashlib.sha1(image.read_bytes()).hexdigest() != checksum:
        raise ValueError('ARM7 wireless compilation requires the matching Ichneumon image')
    sdk_path = image.relative_to(build).parents[2]
    meson_dirs = json.loads((build / 'meson-info/meson-info.json').read_text())['directories']
    sdk = Path(meson_dirs['source']).resolve() / sdk_path
    commands = json.loads((build / 'compile_commands.json').read_text())
    rows = [row for row in commands
            if Path(row['output']).is_relative_to(sdk_path)
            and Path(row['output']).parent.name in ('libwm_arm7.a.p', 'libwl_arm7.a.p')
            and row['file'].endswith('.c')]
    originals = [(Path(row['directory']) / row['file']).resolve() for row in rows]
    if len(rows) != 62 or len({p.stem for p in originals}) != len(rows) or not all(
            Path(row['directory']).resolve() == build and source.is_relative_to(sdk)
            for row, source in zip(rows, originals)):
        raise ValueError('Platinum ARM7 wireless compiler inputs changed')

    # Only the freestanding compiler's C-library declarations are needed here.
    # Actual external runtime calls are resolved as separate guest32 providers.
    headers = out / 'headers'
    write_if_changed(headers / 'stdio.h', '#pragma once\n#include <stddef.h>\n#include <stdarg.h>\n'
                     'int printf(const char *, ...);\nint sprintf(char *, const char *, ...);\n'
                     'int snprintf(char *, size_t, const char *, ...);\n')
    write_if_changed(headers / 'string.h', '#pragma once\n#include <stddef.h>\n'
                     'void *memcpy(void *, const void *, size_t);\nvoid *memset(void *, int, size_t);\n'
                     'int memcmp(const void *, const void *, size_t);\nsize_t strlen(const char *);\n')
    write_if_changed(headers / 'stdlib.h', '#pragma once\n#include <stddef.h>\nvoid abort(void);\nint abs(int);\n')

    wl_command = sdk / 'include/nitro_wl/ARM7/WlCmd.h'
    source = wl_command.read_text()
    if source.count('union _element {') != 1:
        raise ValueError('Platinum WL anonymous union declaration changed')
    compatibility_header = headers / wl_command.name
    write_if_changed(compatibility_header, source.replace('union _element {', 'union {'))
    vfs = out / 'vfs.json'
    write_if_changed(vfs, json.dumps({'version': 0, 'use-external-names': False, 'roots': [
        {'type': 'file', 'name': str(wl_command), 'external-contents': str(compatibility_header)}]}))

    def compile_one(item):
        row, source = item
        original_options = [word for word in shlex.split(row['command'])
                            if word.startswith(('-I', '-D')) and word not in {
                                '-DSDK_ARM9', '-DSDK_CW_FORCE_EXPORT_SUPPORT',
                                '-DSP1P3_BUG_FOR_CONDITIONAL_ASM_INSTRUCTIONS'}]
        flags = ['--target=armv5te-none-eabi', '-ffreestanding', '-fno-builtin', '-fsigned-char',
                 '-std=gnu89', '-Wno-incompatible-library-redeclaration', '-g', '-O0',
                 '-Xclang', '-disable-O0-optnone', '-Xclang', '-disable-llvm-passes',
                 *original_options, '-I' + str(headers), '-ivfsoverlay', vfs,
                 '-include', 'nitro.h', '-S', '-emit-llvm']
        result = subprocess.run([compiler, *flags, source, '-o', out / (source.stem + '.ll')],
                                cwd=build, text=True, capture_output=True)
        write_if_changed(out / (source.stem + '.log'), result.stderr)
        if result.returncode:
            raise RuntimeError(f'ARM7 front end failed for {source.name}. See {out / (source.stem + ".log")}')

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(compile_one, zip(rows, originals)))
    write_if_changed(out / 'inventory.json', json.dumps({'arm7_sha1': checksum,
        'members': [str(path.relative_to(sdk)) for path in originals]}, indent=2) + '\n')


def ack(args):
    symbols = subprocess.check_output([args.readelf, '--wide', '--symbols', args.nef], text=True)
    global_record, = re.findall(r'^\s*\d+:\s+(\w+)\s+(\d+)\s+OBJECT\s+GLOBAL\s+DEFAULT\s+\d+\s+wmspW$', symbols, re.M)
    function_record, = re.findall(r'^\s*\d+:\s+(\w+)\s+(\d+)\s+FUNC\s+GLOBAL\s+DEFAULT\s+\d+\s+WMSP_GetBuffer4Callback2Wm9$', symbols, re.M)
    address, size = int(global_record[0], 16), int(global_record[1])
    entry, function_size = int(function_record[0], 16), int(function_record[1])
    image = args.image.read_bytes()
    sections = struct.unpack('<9I', image[-36:])
    main, main_size, _, wram, wram_size, _, ext, ext_size, ext_bss = sections
    if (main, wram, ext) != (0x027e0000, 0x037f8000, 0x06000000) or not (
            wram <= entry < entry + function_size <= wram + wram_size and
            ext + ext_size <= address < address + size <= ext + ext_size + ext_bss):
        raise ValueError('original ARM7 wireless coordinates changed')
    wram_start = 0x1e8 + main_size
    start = wram_start + (entry - wram)
    # The matched code loads this address to read and set the callback flag.
    routine = image[start:start + function_size + 8]
    if struct.pack('<I', 0x027fff96) not in routine:
        raise ValueError('ARM7 WM acknowledgement word changed')
    abi = {'version': 1, 'calls': {}, 'exports': {}, 'globals': {'wmspW': {'offset': address, 'size': size}}}
    write_if_changed(args.abi, json.dumps(abi, indent=2) + '\n')
    write_if_changed(args.native, 'target datalayout = "e-p:64:64"\n')


def backup(args):
    image = args.input.read_bytes()
    expected = next(line.split()[0] for line in
                    (args.game / 'platinum.us/sbins_shared.sha1').read_text().splitlines()
                    if line.endswith(' *main.sbin'))
    if hashlib.sha1(image).hexdigest() != expected:
        raise ValueError('DWC firmware tables require the matching DS main.sbin')

    # Locations from the matching Rev 1 DS link map. These three regions also
    # match the shared DWC backup provider's tables in the HeartGold reference.
    tables = {
        'DWCi_SETTING_NONE': (0x020F9534, bytes.fromhex('00 00 00 00')),
        'DWCi_util_wifiid_exctable': (0x020F9538, bytes.fromhex('01 02 00 04 03 05 06 07')),
        'DWCi_util_wifiid_ttable': (0x020F9540, bytes.fromhex('05 09 01 0e 0c 02 0a 00 0b 0d 03 04 08 06 0f 07')),
    }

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
    for name, (address, original) in tables.items():
        offset = address - 0x02000000
        data = image[offset:offset + len(original)]
        if data != original:
            raise ValueError(f'DWC table differs from the shared provider: {name}')
        source.append(f'const u8 {name}[{len(data)}] = {{' + ', '.join(f'0x{byte:02x}' for byte in data) + '};')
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


DOWNLOAD_ARRAYS = {
    'gNdBase64Alphabet': ('char', 65, 1),
    'gNdApInfoTemplate': ('char', 13, 1),
    'gNdActionList': ('char', 9, 1),
    'gNdActionCount': ('char', 9, 1),
    'gNdActionContents': ('char', 13, 1),
    'gNdPowersOfTen': ('u64', 16, 8),
    'gNhttpDefaultBoundary': ('char', 20, 1),
    'gNhttpFormDataHeader': ('char', 38, 1),
    'gNhttpOctetStreamHeader': ('char', 75, 1),
    'gNhttpDecimalDivisors': ('u32', 9, 4),
}


def auth(args):
    checksums = {name.removeprefix('*'): value for value, name in
                 (line.split() for line in args.checksums.read_text().splitlines())}
    binary = args.overlay.read_bytes()
    if hashlib.sha1(binary).hexdigest() != checksums[args.overlay.name]:
        raise ValueError(f'DWC data requires the matching {args.overlay.name} overlay')

    if args.wds:
        # The original scan callback addresses these four bytes directly.
        start = 0x0221597c - 0x021d0d80
        prefix = binary[start:start + 4]
        if args.overlay.name != 'nintendo_wfc.sbin' or len(prefix) != 4:
            raise ValueError('WDS data requires the matching nintendo_wfc overlay')
        initializer = ', '.join(hex(byte) for byte in prefix)
        write_if_changed(args.output, f'#include <nitro/types.h>\nconst u8 platinumWdsKeyPrefix[4] = {{{initializer}}};\n')
        return

    from assembly import parse, raw_layout
    if not args.assembly:
        raise ValueError('DWC strings require a matching assembly input')
    raw, labels, _ = raw_layout(parse(args.assembly))

    symbols = set()
    for path in args.source:
        source = re.sub(r'^extern char [^\n]+\n', '', path.read_text(), flags=re.M)
        symbols.update(re.findall(r'\b(?:sStr|sFmt)_\w+\b', source))
    const_arrays = DOWNLOAD_ARRAYS if args.download else {}
    symbols.update(const_arrays)
    lines = ['/* HTTP constants checked against the original Platinum overlay. */', '#include <nitro/types.h>']
    for name in sorted(symbols):
        section, start = labels[name]
        if name in const_arrays:
            item_type, count, width = const_arrays[name]
            end = start + count * width
        else:
            item_type, width = 'char', 1
            end = raw[section].index(b'\x00', start) + 1
        values = raw[section][start:end]
        if not values or values not in binary:
            raise ValueError(f'HeartGold HTTP data absent from matching Platinum overlay: {name}')
        initializer = ', '.join(hex(int.from_bytes(values[i:i + width], 'little'))
                                for i in range(0, len(values), width))
        qualifier = 'const ' if args.download else ''
        lines.append(f'{qualifier}{item_type} {name}[] = {{{initializer}}};')
    write_if_changed(args.output, '\n'.join(lines) + '\n')


OVERLAY_BASE = 0x0221F800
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
        16: (0x0223DE08, '_WifiSetupConnections_SetSsid'),
        20: (0x0223DE38, '_WifiSetupConnections_SetWepKey'),
    },
    'gWifiSetupAddressEntryFuncs': {
        0: (0x0223DFD0, '_WifiSetupConnections_SetIpAddress'),
        4: (0x0223DFEC, '_WifiSetupConnections_SetSubnetMask'),
        8: (0x0223E008, '_WifiSetupConnections_SetGateway'),
        12: (0x0223E028, '_WifiSetupConnections_SetPrimaryDns'),
        16: (0x0223E048, '_WifiSetupConnections_SetSecondaryDns'),
    },
    'gWifiSetupConnectionTestParams': {
        0: (0x0223BF84, '_WifiSetupConnectionTest_Alloc'),
        4: (0x0223BF98, '_WifiSetupConnectionTest_Free'),
    },
    'gWifiSetupConfig': {0: (0x0225224C, '_gWifiSetupRecordBuffer + 8')},
    'gWifiSetupSocket': {
        12: (0x02226681, '_WifiSetup_SocketAlloc'),
        16: (0x02226699, '_WifiSetup_SocketFree'),
    },
    'sWifiSetupLinkSocConfig': {
        4: (0x02227BC9, '_WifiSetupLink_Alloc'),
        8: (0x02227BF9, '_WifiSetupLink_Free'),
        72: (0x022498AC, '_sStr_NINTENDO_DS_2'),
    },
    'gWifiSetupTransferSessionParams': {
        0: (0x02249D28, '_sStr_DwcMoveChildSrl'),
        4: (0, '0'),
        8: (0, '0'),
        12: (0x02249D54, '_sStr_DwcMoveBannerChar'),
        16: (0x02249D3C, '_sStr_DwcMoveBannerPlt'),
    },
}


def relocations(readelf, elf):
    output = subprocess.check_output([readelf, '-Wr', elf], text=True)
    member = output.split("Relocation section '.relawfc_settings'", 1)[1].split('Relocation section', 1)[0]
    return sorted((int(offset, 16) - OVERLAY_BASE, kind) for offset, kind in
                  re.findall(r'^([0-9a-f]+)\s+\S+\s+(R_ARM_\w+)', member, re.M))


def setup(args):
    from assembly import parse, raw_layout

    checksums = {name.lstrip('*'): value for value, name in
                 (line.split() for line in args.checksums.read_text().splitlines())}
    overlay = args.overlay.read_bytes()
    if hashlib.sha1(overlay).hexdigest() != checksums['wfc_settings.sbin']:
        raise ValueError('Wi-Fi setup data requires the matching wfc_settings.sbin')
    original_relocations = relocations(args.readelf, args.elf)
    offsets = [offset for offset, _ in original_relocations]
    chunks = []
    deferred = 0
    for source, section, start in REGIONS:
        sections, labels, references = raw_layout(parse(args.root / source))
        if source == 'asm/wifi_setup_data.s':
            # SocConfig is embedded in WifiSetupSocketState. Keep them in one
            # linker atom so the native pointer fields follow the socket state.
            del labels['sWifiSetupSocConfig']
        raw = sections[section]
        end = start + len(raw)
        native_bytes = overlay[start:end]
        first = bisect_left(offsets, start)
        last = bisect_left(offsets, end)
        words = {offset - start for offset, kind in original_relocations[first:last]
                 if kind == 'R_ARM_ABS32' and offset % 4 == 0 and offset + 4 <= end}
        if len(words) != last - first or any(offset not in words or width != 4
                for (seg, offset), (_, width) in references.items() if seg == section):
            raise ValueError(f'Unexpected Wi-Fi setup relocations in {source} {section}')
        pointer_bytes = {byte for word in words for byte in range(word, word + 4)}
        if len(native_bytes) != len(raw) or any(a != b and i not in pointer_bytes
                for i, (a, b) in enumerate(zip(raw, native_bytes))):
            raise ValueError(f'Wi-Fi setup data differs between ROMs in {source} {section}')

        starts = sorted({offset for segment, offset in labels.values() if segment == section})
        limits = dict(zip(starts, starts[1:] + [len(raw)]))
        for lo in starts:
            hi = limits[lo]
            names = [name for name, position in labels.items() if position == (section, lo)]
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
    valid_targets = {byte for _, address, data, _, pointers in chunks
                     for byte in range(address, address + len(data))
                     if all(not address + i <= byte < address + i + 4 for i in pointers)}
    # The utility's wireless state names target a separate part of the matching
    # overlay's string pool. Their table has an ABS32 relocation for every name.
    state_names = {}
    for target in sorted(targets - valid_targets):
        start = target - OVERLAY_BASE
        end = overlay.find(b'\0', start, 0x2B700)
        if not (0x2AEB8 <= start < end) or not re.fullmatch(
                rb'(?:DWCi_MOV_WH_|WM_)[A-Z_]+|N/A', overlay[start:end]):
            raise ValueError(f'Unresolved Wi-Fi setup data pointer at {target:#x}')
        state_names[target] = overlay[start:end + 1]

    coff = args.object_format == 'coff'
    prefix = '' if coff else '_'
    assembly = ['// Generated from verified Platinum Wi-Fi settings data.']
    if not coff:
        assembly.append('.subsections_via_symbols')
    mutable = '.section .ntrdata,"dw"' if coff else '.data'
    readonly = '.section .rdata,"dr"' if coff else '.section __TEXT,__const'
    emitted = set()
    for section, address, data, names, pointers in chunks:
        if emitted.intersection(names):
            raise ValueError(f'Duplicate Wi-Fi setup labels: {emitted.intersection(names)}')
        if section == '.rodata':
            assembly.append('.section __DATA_CONST,__const' if pointers and not coff else readonly)
        else:
            assembly.append(mutable)
        alignment = max(8 if pointers else 1, min(address & -address, 32))
        assembly.append(f'.balign {alignment}')
        for name in names:
            assembly.extend((f'.globl {prefix}{name}', f'{prefix}{name}:'))
        labels = {target - address for target in targets if address <= target < address + len(data)}
        start = 0
        for end in sorted(labels | pointers.keys() | {len(data)}):
            for index in range(start, end, 16):
                values = ', '.join(f'{byte:#04x}' for byte in data[index:min(index + 16, end)])
                assembly.append(f'.byte {values}')
            if end in labels:
                assembly.append(f'Lwfc_data_{address + end:x}:')
            start = end
            if end in pointers:
                pointer = pointers[end]
                target = f'Lwfc_data_{pointer:x}' if isinstance(pointer, int) else pointer.removeprefix('_') if coff else pointer
                assembly.extend(('.balign 8', f'.quad {target}'))
                start += 4
        if names[0] in POINTER_RECORDS:
            assembly.append('.balign 8')
        emitted.update(names)
    assembly.append(readonly)
    for target, name in state_names.items():
        values = ', '.join(f'{byte:#04x}' for byte in name)
        assembly.extend((f'Lwfc_data_{target:x}:', f'.byte {values}'))

    # The original result and reply are two adjacent-slot records of serialized
    # data. Preserve the interior symbol positions used by the packet parser.
    donor_data, slots, _ = raw_layout(parse(args.root / 'asm/wifi_setup_data.s'))
    for first, after, expected in [('gWifiSetupResult', 'gWifiSetupReply', 232),
                                   ('gWifiSetupReply', 'gWifiSetupOwnMacAddress', 596)]:
        section, start = slots[first]
        _, end = slots[after]
        if section != '.bss' or end - start != expected or any(donor_data[section][start:end]):
            raise ValueError(f'Original Wi-Fi settings record changed: {first}')
        assembly.extend((mutable, '.balign 8'))
        members = sorted((offset, name) for name, (owner, offset) in slots.items()
                         if owner == section and start <= offset < end)
        for (offset, name), (next_offset, _) in zip(members, members[1:] + [(end, '')]):
            assembly.append(f'.globl {prefix}{name}')
            if offset != start and not coff:
                assembly.append(f'.alt_entry _{name}')
            assembly.extend((f'{prefix}{name}:', f'.space {next_offset - offset}'))
    write_if_changed(args.output, '\n'.join(assembly) + '\n')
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

    command(arm7, 'game', 'build', 'out', 'compiler')
    command(ack, 'readelf', 'nef', 'image', 'abi', 'native')
    command(backup, 'input', 'game', 'output')
    common = ('checksums', 'overlay', 'output')
    nas = command(auth, *common)
    nas.add_argument('--assembly', type=Path)
    nas.add_argument('--source', type=Path, nargs='+', default=[])
    catalogue = nas.add_mutually_exclusive_group()
    catalogue.add_argument('--download', action='store_true')
    catalogue.add_argument('--wds', action='store_true')
    wifi = command(setup, *common, 'root', 'elf', 'readelf')
    wifi.add_argument('--object-format', choices=('macho', 'coff'), default='macho')
    args = parser.parse_args()
    if args.task == arm7:
        arm7(args.game.resolve(), args.build.resolve(), args.out.resolve(), args.compiler.resolve())
    else:
        args.task(args)


if __name__ == '__main__':
    main()
