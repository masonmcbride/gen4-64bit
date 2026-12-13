#!/usr/bin/env -S uv run --managed-python --script
"""Generate the guarded native source copies used by the CMake build."""

import argparse
import gzip
import hashlib
import json
from pathlib import Path


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def apply_patch_record(name, text, record):
    if digest(text) != record['sha256']:
        raise ValueError(f'Native adaptation source drift: {name}')
    lines = text.splitlines(keepends=True)
    cursor, result = 0, []
    for start, count, replacement in record['edits']:
        if (type(start) is not int or type(count) is not int or start < cursor
                or count < 0 or start + count > len(lines) or not isinstance(replacement, str)):
            raise ValueError(f'Invalid native adaptation patch: {name}')
        result.extend(lines[cursor:start])
        result.append(replacement)
        cursor = start + count
    result.extend(lines[cursor:])
    output = ''.join(result)
    if digest(output) != record['output_sha256']:
        raise ValueError(f'Native adaptation output drift: {name}')
    return output


def write_if_changed(path, text):
    if path.exists() and path.read_text() == text:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--kind', required=True)
    parser.add_argument('--input', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.input.resolve() == args.output.resolve():
        parser.error('Generated output must not overwrite source')
    if args.kind == 'embed-metal':
        values = ''.join(f'0x{byte:02x},' for byte in args.input.read_bytes())
        write_if_changed(args.output, '#pragma once\nstatic const unsigned char hg_metal_library[] = {'
                         + values + '};\n')
        return
    if args.kind == 'heartgold-cell-view':
        with gzip.open(args.input, 'rt') as catalogue:
            source = json.load(catalogue)['cell_view_template']
        source = source.replace('NNSG2dCharacterDataMapingType', 'NNSG2dCharacterDataMappingType')
        write_if_changed(args.output, source)
        return
    catalogue = json.loads((Path(__file__).parent / 'data/sdk_patches.json').read_text())
    write_if_changed(args.output, apply_patch_record(args.kind, args.input.read_text(), catalogue[args.kind]))


if __name__ == '__main__':
    main()
