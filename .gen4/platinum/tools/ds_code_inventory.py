#!/usr/bin/env -S uv run --managed-python --script
"""Count linked function symbols and overlay records for a matching DS build."""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
from struct import iter_unpack, unpack_from
import subprocess


ADDRESS_NAME = re.compile(r"(?:sub_|ov\d{1,3}_)[0-9A-Fa-f]{8}$")


def matching_sha1(path, expected):
    with path.open("rb") as binary:
        actual = hashlib.file_digest(binary, "sha1").hexdigest()
    if actual != expected:
        raise ValueError(f"{path}: SHA-1 {actual}, expected {expected}")
    return actual


def function_symbols(nef, readelf):
    output = subprocess.check_output([readelf, "--symbols", "--wide", nef], text=True)
    for line in output.splitlines():
        fields = line.split(maxsplit=7)
        if len(fields) == 8 and fields[3] == "FUNC" and fields[6].isdigit():
            address, size, section, name = fields[1], fields[2], fields[6], fields[7]
            if not name.startswith("$"):
                yield int(section), int(address, 16), int(size, 0), name


def code_inventory(nef, readelf):
    symbols = list(function_symbols(nef, readelf))
    by_extent = {}
    for section, address, size, name in symbols:
        if size:
            by_extent.setdefault((section, address & ~1, size), set()).add(name)
    return {
        "sized_function_symbols": sum(size > 0 for _, _, size, _ in symbols),
        "zero_size_function_symbols_excluding_mapping_symbols": sum(size == 0 for _, _, size, _ in symbols),
        "distinct_nonzero_function_extents": len(by_extent),
        "extents_with_address_style_names": sum(
            any(ADDRESS_NAME.fullmatch(name) for name in names) for names in by_extent.values()
        ),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("build", type=Path)
    parser.add_argument("--readelf", default="arm-none-eabi-readelf")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    rom = args.build / "pokeplatinum.us.nds"
    with rom.open("rb") as f:
        header = f.read(0x58)
    if len(header) != 0x58 or header[0xC:0x10] != b"CPUE" or header[0x1E] not in (0, 1):
        raise ValueError(f"{rom}: expected a US Platinum ROM header")
    revision = header[0x1E]
    expected = (args.source / f"platinum.us/rom_rev{revision}.sha1").read_text().split()[0]
    digest = matching_sha1(rom, expected)
    arm7, = args.build.glob("subprojects/*/components/ichneumon/ichneumon_sub.nef")
    fnt_offset, fnt_size, fat_offset, fat_size, overlay_offset, overlay_size = unpack_from("<6I", header, 0x40)
    with rom.open("rb") as f:
        f.seek(overlay_offset)
        overlay_table = f.read(overlay_size)
    records = list(iter_unpack("<8I", overlay_table))
    ids = [record[0] for record in records]
    if len(set(ids)) != len(ids):
        raise ValueError("ARM9 overlay table has duplicate IDs")
    inventory = {
        "rom_revision": revision,
        "rom_sha1": digest,
        "arm9": code_inventory(args.build / "main.nef", args.readelf),
        "arm7": code_inventory(arm7, args.readelf),
        "nitrofs": {"fnt_offset": fnt_offset, "fnt_bytes": fnt_size, "fat_offset": fat_offset, "fat_bytes": fat_size},
        "arm9_overlay_ids": ids,
        "arm9_overlay_flags": dict(Counter(record[-1] >> 24 for record in records)),
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(inventory, indent=2) + "\n")


if __name__ == "__main__":
    main()
