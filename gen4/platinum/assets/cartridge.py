"""Build Platinum's runtime filesystem and native overlay descriptors from source."""
import csv
import hashlib
import json
from pathlib import Path
import struct
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'common/cartridge'))
from nitrofs import filename_table, write_cartridge
from compilation import file_sha256, replace_if_changed, write_if_changed


def outputs(assets, cartridge):
    yield assets / 'trainer_ai.bin'
    yield assets / 'res/prebuilt/dwc/utility.bin'
    for root in ('generated', 'res'):
        yield from (p for p in (assets / root).rglob('*') if p.suffix in ('.h', '.naix'))
    yield cartridge / 'platinum-source-cartridge.nds'
    yield cartridge / 'platinum-source-cartridge.json'


def inventory(assets):
    digest = hashlib.sha256()
    for path in sorted(outputs(assets, assets.parent / 'cartridge')):
        digest.update(path.relative_to(assets.parent).as_posix().encode() + b'\0')
        digest.update(bytes.fromhex(file_sha256(path)))
    return digest.hexdigest()


def current(assets, signature):
    """Only reuse a complete conversion, including every generated header."""
    try:
        info = json.loads((assets / '.resources').read_bytes())
        return info['inputs'] == signature and info['outputs'] == inventory(assets)
    except (OSError, ValueError, KeyError, TypeError):
        return False


def publish(game, work, assets, signature):
    """Validate the staged files, then leave unchanged Ninja inputs untouched."""
    trainer_ai_data(work)
    package(game, work)
    for path in outputs(work, work / 'cartridge'):
        name = path.relative_to(work)
        target = (assets.parent if name.parts[0] == 'cartridge' else assets) / name
        target.parent.mkdir(parents=True, exist_ok=True)
        replace_if_changed(path, target)
    receipt = dict(inputs=signature, outputs=inventory(assets))
    write_if_changed(assets / '.resources', json.dumps(receipt, sort_keys=True))


def package(game, assets):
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
    output = assets / 'cartridge/platinum-source-cartridge.nds'
    inputs = json.dumps(overlays).encode() + (source / 'filesys.sha1').read_bytes()
    write_cartridge(entries, output, output.with_suffix('.json'), None, code=b'CPUE01', revision=1,
                    schema='platinum-resources-v2', native_overlays=overlays, source_root=assets,
                    input_sha256=hashlib.sha256(inputs).hexdigest())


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
