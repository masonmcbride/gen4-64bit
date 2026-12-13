"""Extract the fixed DWC firmware tables from Platinum's matching ARM9 image."""

import argparse
import hashlib
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / '.gen4/common/cmake'))
from native_sources import write_if_changed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', required=True, type=Path)
    parser.add_argument('--game', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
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


if __name__ == '__main__':
    main()
