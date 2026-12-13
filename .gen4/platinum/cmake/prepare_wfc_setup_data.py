"""Recover Wi-Fi setup data with the matching Platinum overlay and its relocations."""

import argparse
from bisect import bisect_left
import hashlib
from pathlib import Path
import re
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / '.gen4/common/cmake'))
from native_sources import write_if_changed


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


def prepare(args):
    sys.path.insert(0, str(args.reference / 'cmake'))
    from native_data_ir import parse, raw_layout

    checksums = {name.lstrip('*'): value for value, name in
                 (line.split() for line in args.checksums.read_text().splitlines())}
    overlay = args.overlay.read_bytes()
    if hashlib.sha1(overlay).hexdigest() != checksums['wfc_settings.sbin']:
        raise ValueError('Wi-Fi setup data requires the matching wfc_settings.sbin')
    original_relocations = relocations(args.readelf, args.elf)
    offsets = [offset for offset, _ in original_relocations]
    donor = args.reference / 'upstream/pokeheartgold'
    chunks = []
    deferred = 0
    for source, section, start in REGIONS:
        sections, labels, references = raw_layout(parse(donor / source))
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
    donor_data, slots, _ = raw_layout(parse(donor / 'asm/wifi_setup_data.s'))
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
    for name in ('reference', 'checksums', 'overlay', 'elf', 'readelf', 'output'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--object-format', choices=('macho', 'coff'), default='macho')
    prepare(parser.parse_args())


if __name__ == '__main__':
    main()
