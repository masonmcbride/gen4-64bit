"""Build the ARM7 and Wi-Fi providers from the SDK sources."""
import argparse
import json
from pathlib import Path
import sys

port = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(port / 'assets'), str(port.parent / 'common/compiler'), str(port.parent / 'common/overlays')]
from assembly import (Block, SourceLayout, compile_region, emit_data, native_block,
                      pointer_record, storage_blocks, storage_offsets, validate_object)
from compilation import publish_dependencies
from nitro_wireless import compile_archive, generate_dwc_http
from source_rules import (WINDOWS_WIFI, cmake_set,
                          image_manifest, load_catalogue, write_if_changed)


def wireless_members(middleware, manifest):
    settings = image_manifest(middleware / 'main.lsf')['OVY_13']['objects']
    sources = {
        'mb': list(manifest['download_play']),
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
    yield from cmake_set('arm7_members', (name for group in manifest['arm7'].values() for name in group))
    yield from cmake_set('windows_wifi', WINDOWS_WIFI)
    yield from cmake_set('wireless_adaptations', (name for name in rules if '/' in name))


def arm7(game, build, out, compiler, codegen=None, depfile=None):
    manifest = json.loads((port / 'overlays/libraries.json').read_text())
    sdk = game / 'subprojects/NitroSDK-4.2.30001'
    defines = ['SDK_TS', 'SDK_4M', 'SDK_CW', 'SDK_FINALROM', 'SDK_CODE_ARM', 'NNS_FINALROM',
               'POKEPLATINUM_GENERATED_ENUM', '_MSL_RESTRICT=', 'POKEPLATINUM_REVISION=1',
               'SDK_ARM7', 'SDK_WIRELESS_IN_VRAM', 'SDK_NOINIT']
    commands = {}
    for directory, members in manifest['arm7'].items():
        library = sdk.joinpath(*Path(directory).parts[:2])
        extra = ([library / 'include', library / 'include/ARM7'] if library.name == 'wm'
                 else [sdk / 'include/nitro_wl/ARM7', library / 'include'])
        includes = [library, sdk / 'gen', sdk / 'include', *extra]
        for member in members:
            commands[sdk / directory / member] = (['-I' + str(p) for p in includes] + ['-D' + d for d in defines])
    if len(commands) != 62 or len({p.stem for p in commands}) != len(commands):
        raise ValueError('Unexpected ARM7 wireless archive membership')
    dependencies = compile_archive(sdk, build, out, compiler, commands, codegen)
    write_if_changed(out / 'inventory.json', json.dumps({
        'members': [path.relative_to(sdk).as_posix() for path in commands]}, indent=2) + '\n')
    publish_dependencies(depfile or out / 'arm7.d', out / 'inventory.json', dependencies)


def ack(args):
    # Guest address of the shared WMSP workspace in extended VRAM.
    size = json.loads(args.layouts.read_text())['WMSPWork']['size']
    if size != 0x1590:
        raise ValueError('ARM7 wireless callback workspace layout changed')
    abi = {'version': 1, 'calls': {}, 'exports': {}, 'globals': {'wmspW': {'offset': 0x060188A0, 'size': size}}}
    write_if_changed(args.abi, json.dumps(abi, indent=2) + '\n')
    write_if_changed(args.native, 'target datalayout = "e-p:64:64"\n')


def backup(args):
    layout = SourceLayout.read(args.assembly)
    tables = {'DWCi_SETTING_NONE': (0, 4), 'DWCi_util_wifiid_exctable': (4, 8),
              'DWCi_util_wifiid_ttable': (12, 16)}
    if {block.symbol for block in layout.blocks if block.section == '.rodata'} != tables.keys():
        raise ValueError('Unexpected DWC backup tables')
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
    for name, (offset, size) in tables.items():
        data = layout.constant(name, '.rodata', offset, size)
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
    if args.wds:
        prefix = b'!SDW'
        initializer = ', '.join(hex(byte) for byte in prefix)
        write_if_changed(args.output, f'#include <nitro/types.h>\nconst u8 platinumWdsKeyPrefix[4] = {{{initializer}}};\n')
        return

    if not (args.assembly and args.state and args.source):
        raise ValueError('DWC members require their SDK sources, constants and state layout')
    recipes = load_catalogue(Path(__file__).with_name('sources.json'))
    generate_dwc_http(args.source, args.output, args.assembly, args.state, download=args.download, recipes=recipes)


OVERLAY_BASE = 0x0221F800
# Address delta for absolute data pointers in the shared settings assembly.
SETTINGS_DATA_DELTA = 0x3DE0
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
# Native pointer fields in the shared 32-bit records, including null slots.
POINTER_RECORDS = {
    'gWifiSetupTextEntryParams': {
        16: 'WifiSetupConnections_SetSsid',
        20: 'WifiSetupConnections_SetWepKey',
    },
    'gWifiSetupAddressEntryFuncs': {
        0: 'WifiSetupConnections_SetIpAddress',
        4: 'WifiSetupConnections_SetSubnetMask',
        8: 'WifiSetupConnections_SetGateway',
        12: 'WifiSetupConnections_SetPrimaryDns',
        16: 'WifiSetupConnections_SetSecondaryDns',
    },
    'gWifiSetupConnectionTestParams': {
        0: 'WifiSetupConnectionTest_Alloc',
        4: 'WifiSetupConnectionTest_Free',
    },
    'gWifiSetupConfig': {0: 'gWifiSetupRecordBuffer + 8'},
    'gWifiSetupSocket': {
        12: 'WifiSetup_SocketAlloc',
        16: 'WifiSetup_SocketFree',
    },
    'sWifiSetupLinkSocConfig': {
        4: 'WifiSetupLink_Alloc',
        8: 'WifiSetupLink_Free',
        72: 'sStr_NINTENDO_DS_2',
    },
    'gWifiSetupTransferSessionParams': {
        0: 'sStr_DwcMoveChildSrl',
        4: None,
        8: None,
        12: 'sStr_DwcMoveBannerChar',
        16: 'sStr_DwcMoveBannerPlt',
    },
}


def wireless_states():
    # Display order used by the SDK utility, including the unused state code 1.
    for prefix, names in (
        ('DWCi_MOV_WH_SYSSTATE_', 'STOP IDLE SCANNING BUSY CONNECTED DATASHARING KEYSHARING MEASURECHANNEL CONNECT_FAIL ERROR'),
        ('WM_STATECODE_', 'PARENT_START N/A BEACON_SENT SCAN_START PARENT_NOT_FOUND PARENT_FOUND CONNECT_START '
                          'CONNECTED BEACON_LOST DISCONNECTED MP_START MPEND_IND MP_IND MPACK_IND DCF_START '
                          'DCF_IND BEACON_RECV DISASSOCIATE REASSOCIATE AUTHENTICATE PORT_SEND PORT_RECV FIFO_ERROR'),
        ('WM_ERRCODE_', 'SUCCESS FAILED OPERATING ILLEGAL_STATE WM_DISABLE NO_DATASET INVALID_PARAM NO_CHILD '
                        'FIFO_ERROR TIMEOUT SEND_QUEUE_FULL NO_ENTRY OVER_MAX_ENTRY INVALID_POLLBITMAP NO_DATA '
                        'SEND_FAILED DCF_TEST WL_INVALID_PARAM WL_LENGTH_ERR FLASH_ERROR'),
        ('DWCi_MOV_WH_ERRCODE_', 'DISCONNECTED PARENT_NOT_FOUND NO_RADIO'),
    ):
        for name in names.split():
            yield (name if name == 'N/A' else prefix + name).encode('ascii') + b'\0'


def setup_record(section, address, data, names, pointers, locals_by_address):
    """Bind verified overlay words to native functions, data and anonymous strings."""
    labels = {name: (section, 0) for name in names}
    labels.update({name: (section, pos - address) for pos, name in locals_by_address.items()
                   if address <= pos < address + len(data)})
    targets = {i: locals_by_address[t] if isinstance(t, int) else t for i, t in pointers.items()}
    functions = {t for t in targets.values() if t and t.startswith('WifiSetup')}
    refs = {(section, i): (t, 4) for i, t in targets.items() if t}
    layout = SourceLayout('wfc_settings', tuple(Block(n, section, 0, public=n in names) for n in labels),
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
    chunks = []
    deferred = 0
    sources = dict.fromkeys(source for source, _, _ in REGIONS)
    layouts = {source: SourceLayout.read(args.root / source) for source in sources}
    addresses = {label: OVERLAY_BASE + start + offset
                 for source, section, start in REGIONS
                 for label, (segment, offset) in layouts[source].labels.items() if section == segment}
    state_names = {}
    for source, section, start in REGIONS:
        layout = layouts[source]
        labels = layout.labels
        if source == 'asm/wifi_setup_data.s':
            # SocConfig is embedded in WifiSetupSocketState. Keep them in one
            # linker atom so the native pointer fields follow the socket state.
            labels = labels.copy()
            del labels['sWifiSetupSocConfig']
        raw = layout.raw[section]
        refs = {offset: name for (segment, offset), (name, width) in layout.references.items()
                if segment == section and width == 4}
        by_offset = {}
        for name, (segment, offset) in labels.items():
            if segment == section:
                by_offset.setdefault(offset, []).append(name)
        starts = sorted(by_offset)
        for lo, hi in zip(starts, starts[1:] + [len(raw)]):
            names = by_offset[lo]
            size = POINTER_ARRAYS.get(names[0], 0)
            record = POINTER_RECORDS.get(names[0], {})
            fields = record if record else dict.fromkeys(range(0, size * 4, 4))
            references = {pos - lo: symbol for pos, symbol in refs.items() if lo <= pos < hi}
            if references and not fields:
                deferred += len(names)
                continue
            if not references.keys() <= fields.keys() or lo == hi:
                raise ValueError(f'Invalid Wi-Fi setup record: {names[0]}')
            data = raw[lo:hi]
            pointers = {}
            for i, target in fields.items():
                if i + 4 > len(data):
                    raise ValueError(f'Truncated pointer array: {names[0]}')
                if record:
                    if i in references and target != references[i]:
                        raise ValueError(f'Unexpected provider for {names[0]} at {i:#x}')
                    pointers[i] = target
                elif i in references:
                    pointers[i] = addresses[references[i]]
                else:
                    pointers[i] = int.from_bytes(data[i:i + 4], 'little') + SETTINGS_DATA_DELTA
            if names[0] == 'gWifiSetupWhStateNames':
                state_names = dict(zip(pointers.values(), wireless_states(), strict=True))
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
    if unresolved != state_names.keys():
        raise ValueError('Unresolved Wi-Fi setup data pointer')

    local = {target: f'Lwfc_data_{target:x}' for target in targets}
    emitted = set()
    blocks = []
    for section, address, data, names, pointers in chunks:
        if emitted.intersection(names):
            raise ValueError(f'Duplicate Wi-Fi setup labels: {emitted.intersection(names)}')
        blocks.extend(setup_record(section, address, data, names, pointers, local))
        emitted.update(names)
    for target, name in sorted(state_names.items()):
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
    command(ack, 'layouts', 'abi', 'native')
    command(backup, 'output', 'assembly')
    nas = command(auth, 'output')
    nas.add_argument('--assembly', type=Path)
    nas.add_argument('--state', type=Path)
    nas.add_argument('--source', type=Path, nargs='+', default=[])
    catalogue = nas.add_mutually_exclusive_group()
    catalogue.add_argument('--download', action='store_true')
    catalogue.add_argument('--wds', action='store_true')
    wifi = command(setup, 'output', 'root')
    wifi.add_argument('--validate', type=Path)
    wifi.add_argument('--object-format', choices=('macho', 'coff'), default='macho')
    args = parser.parse_args()
    if args.task == arm7:
        arm7(args.game.resolve(), args.build.resolve(), args.out.resolve(), args.compiler.resolve(), args.codegen, args.depfile)
    else:
        args.task(args)


if __name__ == '__main__':
    main()
