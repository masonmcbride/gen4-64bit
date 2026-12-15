"""Serialize the original NitroFS inventory for the native CARD service.

This is a source resource image, not a retail ROM: no ARM program payloads or
retail file-ID equivalence are claimed. Files are never read from checkpoints.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import struct
import sys

common = Path(__file__).resolve().parents[2] / "common"
sys.path[:0] = [str(common / "compiler"), str(common / "cartridge")]
from source_rules import path_parser, dispatch
from nitrofs import load_arm9_overlays, lz10, narc_members, require, write_cartridge


def inventory(game, generated):
    text=(game/'filesystem.mk').read_text()
    declaration=re.search(r'^NITROFS_FILES := (.*?)(?=\n\n)',text,re.M|re.S)
    if not declaration:raise ValueError('Original NitroFS declaration missing')
    names=re.findall(r'files/([^\s\\]+)',declaration[1])
    aliases={}
    for original,numeric in re.findall(r'\$\(eval \$\(call arc_strip_name,files/([^,]+),files/([^\)]+)\)\)',text):
        original=original.replace('$(shortname)','gold').replace('$(buildname)','heartgold.us')
        if '$' in original:raise ValueError('Unknown original version expression: '+original)
        aliases[numeric]=original
    if len(set(names))!=len(names):raise ValueError('Duplicate original resource path')
    entries=[]
    for name in names:
        relative=aliases.get(name,name)
        original=game/'files'/name
        # Numeric aliases are produced by original archive recipes. Original
        # committed binaries keep their original bytes; no generated directory
        # scan or opportunistic fallback changes resource selection.
        source=(original if original.is_file() else game/'files'/relative
                if (game/'files'/relative).is_file() else generated/relative)
        entries.append(dict(path=name,source=str(source.resolve())))
    return entries


def pack(entries, output, manifest, overlay_spec=None):
    return write_cartridge(entries, output, manifest, overlay_spec,
                           code=b'ADAJ01', schema='heartgold-source-cartridge-v1')


def main():
    parser = path_parser(__doc__, 'game', 'generated', 'output', 'manifest', optional=('arm9-overlay-spec',))
    action = parser.add_mutually_exclusive_group()
    action.add_argument('--plan', action='store_true', help='Print the source inventory as JSON')
    action.add_argument('--inputs', action='store_true', help='List all build dependencies, including overlays')
    args = parser.parse_args()
    entries = inventory(args.game, args.generated)
    if args.plan:
        print(json.dumps(entries, indent=2))
    elif args.inputs:
        paths = [entry['source'] for entry in entries]
        if args.arm9_overlay_spec:
            load_arm9_overlays(args.arm9_overlay_spec, len(entries), dependencies=paths)
        print(*paths, sep='\n')
    else:
        pack(entries, args.output, args.manifest, args.arm9_overlay_spec)


RECORD_SIZE = 0xC4
WATER_SLOTS = (('surf', 0x64, 5), ('rock_smash', 0x78, 2), ('old_rod', 0x80, 5),
               ('good_rod', 0x94, 5), ('super_rod', 0xA8, 5))


def expected_record(enc, version, symbols):
    """Reconstruct the serialized encounter bytes independently of the C emitter."""
    buf = bytearray(RECORD_SIZE)

    def number(value, species=False, seen=()):
        while isinstance(value, dict):
            value = value[version]
        if isinstance(value, int):
            return value
        require(isinstance(value, str), f'Unsupported constant {value!r}')
        name = value.strip().strip('()')
        try:
            return int(name.rstrip("uUlL"), 0)
        except ValueError:
            require(species and name in symbols, f'Unknown encounter constant {name}')
            require(name not in seen, f'Circular species constant {name}')
            return number(symbols[name], True, (*seen, name))

    def put(offset, fmt, *values):
        try:
            struct.pack_into('<' + fmt, buf, offset,
                             *(number(value, kind == 'H') for kind, value in zip(fmt, values, strict=True)))
        except (struct.error, OverflowError) as error:
            raise ValueError(f'Invalid record at offset {offset:#x} for {enc["map"]}') from error

    land = enc['land']['mons']
    require(len(land) <= 12, 'Too many land slots')
    put(0, 'B', enc['land']['rate'])
    for i, mon in enumerate(land):
        put(8+i, 'B', mon['level'])
        for time, offset in [('morn', 0x14), ('day', 0x2C), ('nite', 0x44)]:
            put(offset + 2*i, 'H', mon['species'][time])
    for key, offset in [('hoenn', 0x5C), ('sinnoh', 0x60)]:
        require(len(enc[key]) <= 2, f'Too many {key} sound slots')
        for i, species in enumerate(enc[key]):
            put(offset + 2*i, 'H', species)
    for rate, (key, offset, limit) in enumerate(WATER_SLOTS, 1):
        group = enc['fishing'][key] if key.endswith('rod') else enc[key]
        put(rate, 'B', group['rate'])
        require(len(group['mons']) <= limit, f'Too many {key} encounter slots')
        for i, mon in enumerate(group['mons']):
            put(offset + 4*i, 'BBH', mon['level']['min'], mon['level']['max'], mon['species'])
    for i, key in enumerate(('landSwarm', 'surfSwarm', 'nightFish', 'fishSwarm')):
        if key in enc:
            put(0xBC + 2*i, 'H', enc[key])
    return bytes(buf)


def verify_indices(path, stem, count, header_path, map_headers_path):
    text = path.read_text()
    pattern = rf"^\s*(?:#define\s+)?NARC_{stem}_{stem}_(\d{{8}})\s+(?:=\s*)?(\d+)\s*,?\s*$"
    indices = [(int(name), int(value)) for name, value in re.findall(pattern, text, re.MULTILINE)]
    require(indices == [(i, i) for i in range(count)],
            f"{stem}.naix does not enumerate members in source order")

    header = header_path.read_text()
    defs = re.findall(r"#define\s+(ENCDATA_[A-Za-z0-9_]+)\s+ENCDATA\(_(\d{8})\)", header)
    require([(name, int(idx)) for name, idx in defs] == [(name, i) for i, (name, _) in enumerate(defs)],
            "Encounter bank index definitions are out of order")
    require(len(defs) >= count,
            f"Encounter bank header has {len(defs)} entries, JSON has {count}")
    names = {name for name, _ in defs}
    referenced = set(re.findall(r"wildEncounterBank\s*=\s*(ENCDATA_[A-Za-z0-9_]+)",
                                map_headers_path.read_text()))
    # The original header declares UNUSED_142 beyond the 142 source records.
    # It must remain unused; do not fabricate a record to satisfy that declaration.
    for name, idx in defs[count:]:
        require(name.startswith("ENCDATA_UNUSED_") and name not in referenced,
                f"Out-of-range encounter bank is not unused: {name} = {idx}")
    require(referenced <= names | {"ENCDATA_NA"},
            f"Undefined wild encounter banks: {sorted(referenced - names - {'ENCDATA_NA'})}")
    return len(referenced)


def verify_encounters(args):
    source = json.loads(args.json.read_text())["encounters"]
    symbols = dict(re.findall(r"^[ \t]*#define\s+(SPECIES_[A-Za-z0-9_]+)\s+([^\s/]+)",
                              args.species.read_text(), re.MULTILINE))
    entries = list(narc_members(args.narc.read_bytes(), record_size=RECORD_SIZE))
    require(len(entries) == len(source),
            f"Archive has {len(entries)} members, JSON has {len(source)}")
    variant = "HEARTGOLD" if args.variant == "ENC_HEARTGOLD" else "SOULSILVER"
    stem = "g_enc_data" if variant == "HEARTGOLD" else "s_enc_data"
    refs = verify_indices(args.naix, stem, len(source), args.encounter_header, args.map_headers)
    for idx, (actual, enc) in enumerate(zip(entries, source)):
        expected = expected_record(enc, variant, symbols)
        if actual != expected:
            offset = next(i for i, (a, b) in enumerate(zip(actual, expected)) if a != b)
            raise ValueError(f"{variant} member {idx} ({enc['map']}): "
                             f"byte {offset:#04x}: actual {actual[offset]:#04x}, "
                             f"JSON expects {expected[offset]:#04x}")
    print(f"PASS {variant}: {len(entries)} original-order members × "
          f"{RECORD_SIZE} bytes; {refs} distinct mapped encounter bank references; "
          "all record bytes match JSON")

def cli_validate_heartgold_encounters():
    parser = path_parser(__doc__, 'json', 'species', 'encounter-header', 'map-headers', 'narc', 'naix')
    parser.add_argument("--variant", choices=("ENC_HEARTGOLD", "ENC_SOULSILVER"), required=True)
    options = parser.parse_args()
    try:
        verify_encounters(options)
    except (OSError, KeyError, ValueError, IndexError) as error:
        parser.exit(1, f"FAIL encounter validation: {error}\n")


FORMATS = {b'RGCN':'NCGR',b'RLCN':'NCLR',b'RCSN':'NSCR',b'RECN':'NCER',
         b'RNAN':'NANR',b'RCMN':'NMCR',b'RAMN':'NMAR',b'RTFN':'NFTR',
         b'BTX0':'NSBTX',b'BMD0':'NSBMD',b'BCA0':'NSBCA',b'BTA0':'NSBTA',
         b'BTP0':'NSBTP',b'BMA0':'NSBMA',b'BVA0':'NSBVA'}


def scan(root, output):
    """Inventory original resources and select ABI fixtures in source order."""
    output.mkdir(parents=True, exist_ok=True)
    counts = dict.fromkeys(FORMATS.values(), 0)
    fixtures, errors = [], []

    def inspect(data, source, member=None):
        compressed = len(data) > 4 and data[0] == 0x10
        if compressed:
            try:
                data = lz10(data)
            except ValueError:
                return
        fmt = FORMATS.get(data[:4])
        if not fmt or len(data) < 16:
            return
        size = struct.unpack_from('<I', data, 8)[0]
        if not 16 <= size <= len(data):
            return
        counts[fmt] += 1
        required = source == 'a/1/0/9' and member in (161, 164)
        number = sum(item['format'] == fmt for item in fixtures)
        if number >= 4 and not required:
            return
        data = data[:size]
        filename = f'{fmt}-{number}.bin'
        (output / filename).write_bytes(data)
        fixtures.append(dict(format=fmt, file=filename, source=source, member=member,
                             compressed=compressed, size=size, sha256=hashlib.sha256(data).hexdigest(),
                             wild_transition=required))

    for path in sorted(root.rglob('*')):
        if not path.is_file() or path.suffix in ('.png', '.json', '.txt', '.mk', '.csv', '.key'):
            continue
        data = path.read_bytes()
        relative = path.relative_to(root).as_posix()
        try:
            if data[:4] == b'NARC':
                for index, payload in enumerate(narc_members(data)):
                    inspect(payload, relative, index)
            else:
                inspect(data, relative)
        except (ValueError, IndexError, struct.error) as error:
            errors.append(dict(source=relative, error=str(error)))
    source = (root.parent / 'src/field/encounter_effect_wild.c').read_text()
    start = source.index('static void WildEffectBgLoader_VBlankTask(SysTask *task, void *data) {')
    end = source.index('\nstatic void WildEffectBgLoader_Task', start)
    (output / 'wild_vblank.inc').write_text(source[start:end])
    result = dict(counts=counts, fixtures=fixtures, archive_errors=errors)
    (output / 'manifest.json').write_text(json.dumps(result, indent=2) + '\n')
    return result


def audit_resources():
    parser = argparse.ArgumentParser(description='Collect original Nitro ABI fixtures')
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[3] / 'upstream/pokeheartgold/files')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.output.resolve().is_relative_to(args.root.resolve()):
        parser.error('Do not write inside pinned resources')
    result = scan(args.root, args.output)
    print(json.dumps({**result, 'fixtures': len(result['fixtures'])}, indent=2))


if __name__ == "__main__":
    dispatch('source_cartridge', source_cartridge=main,
             validate_heartgold_encounters=cli_validate_heartgold_encounters,
             audit_nitro_resources=audit_resources)
