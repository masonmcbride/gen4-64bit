"""Recover HTTP protocol data shared by the two matched SDKs."""

import argparse
import hashlib
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / '.gen4/common/cmake'))
from native_sources import write_if_changed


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


def prepare(args):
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

    sys.path.insert(0, str(args.reference / 'cmake'))
    from native_data_ir import dwc_native_data_DATA, dwc_native_data_view

    donor = args.reference / 'upstream/pokeheartgold'
    data = 'lib/NitroDWC/asm/http_data.s' if args.download else dwc_native_data_DATA
    _, raw, labels, _ = dwc_native_data_view(donor, data)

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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('reference', 'checksums', 'overlay', 'output'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--source', type=Path, nargs='+', default=[])
    catalogue = parser.add_mutually_exclusive_group()
    catalogue.add_argument('--download', action='store_true')
    catalogue.add_argument('--wds', action='store_true')
    prepare(parser.parse_args())


if __name__ == '__main__':
    main()
