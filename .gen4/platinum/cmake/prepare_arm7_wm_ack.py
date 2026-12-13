"""Derive the guest32 WM callback work address from the matched ARM7 image."""

import argparse
import json
from pathlib import Path
import re
import struct
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / '.gen4/common/cmake'))
from native_sources import write_if_changed


def prepare(args):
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('readelf', 'nef', 'image', 'abi', 'native'):
        parser.add_argument('--' + name, type=Path, required=True)
    prepare(parser.parse_args())


if __name__ == '__main__':
    main()
