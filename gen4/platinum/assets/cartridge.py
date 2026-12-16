"""Build Platinum's runtime filesystem and native overlay descriptors from source."""
import csv
import hashlib
import json
from pathlib import Path
import struct
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'common/cartridge'))
from nitrofs import filename_table, write_cartridge


def package(game, assets, directory):
    source = game / 'platinum.us'
    checksums = {name.removeprefix('*'): checksum for checksum, name in
                 map(str.split, (source / 'filesys.sha1').read_text().splitlines())}
    entries = []
    with (source / 'filesys.csv').open(newline='') as stream:
        for row in csv.DictReader(stream):
            name = row['Source File']
            path = assets / name
            with path.open('rb') as binary:
                if hashlib.file_digest(binary, 'sha1').hexdigest() != checksums.pop(name):
                    raise ValueError(f'Platinum resource checksum mismatch: {path}')
            entries.append(dict(path=row['Target File'].lstrip('/'), source=str(path)))
    if checksums or len(entries) != 340 or len({e['path'] for e in entries}) != len(entries):
        raise ValueError('Platinum NitroFS manifest changed')
    # The US filesystem assigns IDs after the overlay slots, traversing each
    # directory case-insensitively with files before subdirectories.
    def file_order(entry):
        parts = entry['path'].lower().split('/')
        return [(1, part) for part in parts[:-1]] + [(0, parts[-1])]

    entries.sort(key=file_order)
    layout = Path(__file__).resolve().parents[1] / 'overlays/libraries.json'
    overlays = [(int(row['base'], 16), row['size'], row['bss'])
                for row in json.loads(layout.read_text())['overlays'].values()]
    fnt, _, _ = filename_table(entries, len(overlays))
    if hashlib.sha256(fnt).hexdigest() != '1feb147ff9e45f3d9786a29c15a94e070da4341c04ba9d8157d8699e8a36cb86':
        raise ValueError('Platinum NitroFS paths or file IDs changed')
    contract = hashlib.sha256(json.dumps(overlays).encode() + (source / 'filesys.sha1').read_bytes()).hexdigest()
    output = directory / 'platinum-source-cartridge.nds'
    manifest = output.with_suffix('.json')
    if manifest.is_file() and output.is_file():
        try:
            report = json.loads(manifest.read_text())
        except json.JSONDecodeError:
            report = {}
        with output.open('rb') as stream:
            if (report.get('schema') == 'platinum-resources-v2'
                    and report.get('input_sha256') == contract
                    and [(r['path'], r['source']) for r in report['entries']] ==
                        [(r['path'], r['source']) for r in entries]
                    and hashlib.file_digest(stream, 'sha256').hexdigest() == report['image_sha256']):
                return output
    write_cartridge(entries, output, manifest, None, code=b'CPUE01', revision=1,
                    schema='platinum-resources-v2', native_overlays=overlays, input_sha256=contract)
    return output


def trainer_ai_data(assets):
    data = (assets / 'trainer_ai.bin').read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    if digest != '29d224e059fc7a59f11a69046fe7cef602e18d5cb5afee5bfab41d2207f147f8':
        raise ValueError('Trainer AI script bytecode changed')
    words = [f'0x{value:08x}' for (value,) in struct.iter_unpack('<I', data)]
    lines = [', '.join(words[i:i + 8]) for i in range(0, len(words), 8)]
    source = ('#include <nitro/types.h>\n\nu32 gTrainerAITable[] = {\n    '
              + ',\n    '.join(lines) + ',\n};\n')
    return source, len(data), digest
