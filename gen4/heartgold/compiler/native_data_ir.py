"""Strict data-only assembly IR. Pointer widths require explicit ABI metadata.

Parsing never interprets a symbolic word as a native pointer automatically.
All source offsets and aliases are retained until a reviewed layout is applied.
"""
import argparse
import ast
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re
import struct
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'common/overlays'))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'common/compiler'))
from native_image_graph import read_catalogue
from nitro_wireless import (DWC_STATE, DWC_GAMESPY_BSS, DWC_LIB_BSS, WIFI_BSS, dwc_abi_source,
                            dwc_native_data_CALLBACKS, dwc_native_data_MEASURE, dwc_native_data_RODATA,
                            dwc_native_data_read_abi, wifi_bss_selected, wifi_constants_selected)
from source_rules import MI_FUNCTIONS, mi_translate, file_sha256, image_manifest, image_owners, netcheck_members, path_parser, write_if_changed
from assembly import (Field, Record, SourceLayout, compile_region, emit_data, native_block,
                      parse, pointer_record, storage_blocks, storage_offsets, validate_object,
                      abi_conflicts, abi_require_consistent, compile_blocks, storage_geometry)


# Ordered source fields. Native offsets/padding follow the ARM64 C ABI; each
# tuple is (consumer member, pointer or fixed-width integer).
ABI_SCHEMAS = {
    'OverlayManagerTemplate': [('init','pointer'),('exec','pointer'),('exit','pointer'),('ovy_id','u32')],
    'PCBoxSubApp': [('start','pointer'),('end','pointer'),('nextState','u32')],
    'PCBoxGridLayout': [('hitboxes','pointer'),('dpadBoxes','pointer'),('callbacks','pointer')],
    'BallCapsuleEditorMenuItem': [('msgId','u32'),('func','pointer')],
}


def geometry(symbol, policy):
    return storage_geometry(symbol, policy, ABI_SCHEMAS)


data_layouts_METADATA = Path(__file__).parent/'data/catalogue.json'


@lru_cache(maxsize=1)
def data_layouts_contracts():
    return read_catalogue(data_layouts_METADATA)['native_data_layouts']


def data_layouts_validate_inputs(game, contract, digest=None):
    """Share source guards without approving a different ABI representation."""
    for relative, expected in contract['inputs'].items():
        actual = (digest or file_sha256)(game / relative)
        if actual!=expected:
            raise ValueError('Data source/consumer changed: '+relative)


def data_layouts__normalize_minigame_assembly(original, source, text):
    """Normalize original assembly syntax without changing upstream sources."""

    if original == "asm/footprint_stamp_data.o":
        pattern = r"(?m)^([ \t]*\.rodata[ \t]*\n)"

        matches = list(re.finditer(pattern, text))
        if len(matches) != 1:
            raise ValueError(
                f"Expected one Footprint .rodata section, found {len(matches)}"
            )

        return re.sub(
            pattern,
            lambda m: m.group(1) + "\n__native_ovy89_anonymous_prefix:\n",
            text,
            count=1,
        )

    if original == "asm/plaza_game_swalot_plop_data.o":
        def evaluate(expr):
            node = ast.parse(expr, mode="eval").body

            def walk(n):
                if isinstance(n, ast.Constant) and type(n.value) is int:
                    return n.value
                if isinstance(n, ast.BinOp):
                    a, b = walk(n.left), walk(n.right)
                    if isinstance(n.op, ast.Mult):
                        return a * b
                    if isinstance(n.op, ast.Add):
                        return a + b
                    if isinstance(n.op, ast.Sub):
                        return a - b
                raise ValueError("Unsupported constant expression")

            value = walk(node)
            if not 0 <= value <= 1048576:
                raise ValueError("Invalid .space extent")
            return value

        pattern = r"(?m)^([ \t]*\.space[ \t]+)([0-9xXa-fA-F \t*+\-]+)$"

        return re.sub(
            pattern,
            lambda m: m.group(1) + str(evaluate(m.group(2))),
            text,
        )

    return text


def assembly_data_recipe(game, original):
    contract = data_layouts_contracts().get(original)
    if not contract:
        raise ValueError('No verified complete conversion recipe for ' + original)
    data_layouts_validate_inputs(game, contract)
    if contract.get('abi_views'):
        try:
            abi_require_consistent(contract['abi_views'])
        except ValueError as error:
            raise ValueError(contract.get('blocker','')+'\n'+str(error)) from error
    if 'blocker' in contract:
        raise ValueError(contract['blocker'])
    source=game/(original[:-2]+'.s')
    text=None
    if contract.get('cpp_headers'):
        text='\n'.join(line for line in source.read_text().splitlines() if not line.startswith('#include'))
        text=''.join('#include "'+header+'"\n' for header in contract['cpp_headers'])+text
        text=subprocess.run(['clang','-E','-P','-DPM_ASM','-x','assembler-with-cpp','-I',str(game/'include'),'-'],
                            input=text,text=True,capture_output=True,check=True).stdout
    if original in (
        'asm/footprint_stamp_data.o',
        'asm/plaza_game_swalot_plop_data.o',
    ):
        text = data_layouts__normalize_minigame_assembly(
            original, source, source.read_text() if text is None else text
        )
    constants=dict(contract.get('constants',{}))
    if contract.get('message_sources'):
        import xml.etree.ElementTree as ET
        for relative in contract['message_sources']:
            if relative not in contract['inputs']:raise ValueError('unfingerprinted message source')
            for row in ET.parse(game/relative).getroot().findall('row'):
                name,value=row.attrib['id'],int(row.attrib['index'])
                if name in constants:raise ValueError('duplicate message identifier: '+name)
                constants[name]=value
    records = parse(source,text,constants)
    if 'expected_blocks' in contract and len(records) != contract['expected_blocks']:
        raise ValueError('Original block count changed: '+original)
    blocks = compile_blocks(source, records, contract['layouts'], ABI_SCHEMAS,
                            expected_relocations=contract.get('expected_relocations'))
    # Reviewed cross-member BSS coalescing retains one image-owned allocation.
    # Only zero storage can acquire interior symbol views; no initialized bytes
    # or relocations may be redistributed by this operation.
    omitted=set(contract.get('coalesced_elsewhere',[]))
    if not omitted <= {b['symbol'] for b in blocks}:raise ValueError('Unknown coalesced storage label')
    if omitted or contract.get('coalesced_aliases'):
        owners=image_owners(image_manifest(game/'main.lsf'))
        for label,provider in contract.get('coalesced_elsewhere',{}).items():
            targets=data_layouts_contracts()[provider].get('coalesced_aliases',{})
            if sum(label in views for views in targets.values())!=1 or owners[provider]!=owners[original]:
                raise ValueError('Coalesced storage has no unique same-image provider: '+label)
        for member in contract.get('coalesced_members',[]):
            if owners[member]!=owners[original]:raise ValueError('Cross-image BSS coalescing')
    result=[]
    for block in blocks:
        if block['symbol'] in omitted:continue
        aliases=contract.get('coalesced_aliases',{}).get(block['symbol'])
        if not aliases:
            result.append(block);continue
        if block['section']!='__bss' or block['pointers'] or any(block['bytes']):
            raise ValueError('Coalescing requires zero BSS storage')
        size=sum(len(v) for k,v in block['native_items'])
        if block['symbol'] in aliases or 0 in aliases.values() or len(set(aliases.values())) != len(aliases):
            raise ValueError('Invalid coalesced alias coordinate')
        parts = storage_blocks({block['symbol']: 0, **aliases}, size)
        # The declaring label retains its original visibility and alignment.
        parts[0] = dict(block, native_items=parts[0]['native_items'], bytes=parts[0]['bytes'])
        result.extend(parts)
    return result


def cli_native_abi():
    args = path_parser(__doc__, 'game', 'out').parse_args()
    contracts=read_catalogue()['native_data_layouts']
    result={}
    for original,contract in contracts.items():
        if not contract.get('abi_views'):continue
        for source,expected in contract['inputs'].items():
            if file_sha256(args.game / source)!=expected:
                raise ValueError('ABI source/consumer changed: '+source)
        issues=abi_conflicts(contract['abi_views'])
        result[original]=dict(status='requires consumer/call lowering' if issues else
            'no conflicts in declared views; not complete ABI approval',
            views=contract['abi_views'],conflicts=issues)
    args.out.parent.mkdir(parents=True,exist_ok=True)
    args.out.write_text(json.dumps(result,indent=2,sort_keys=True)+'\n')


def assembly_data_classify(path):
    if not path.is_file():
        return dict(classes=['Missing source or ambiguous semantics'], reason='Original assembly source missing', convertible=False)
    text = path.read_text()
    code = re.sub(r'/\*.*?\*/', '', text, flags=re.S)
    lines = [(i, line.split(';', 1)[0].split('//', 1)[0].strip()) for i, line in enumerate(code.splitlines(), 1)]
    classes, evidence = set(), []
    section = ".text"
    for number, line in lines:
        if not line or line.startswith('#') or re.fullmatch(r'[A-Za-z_.$][\w.$]*:', line):
            continue
        directive = re.match(r'\.(\w+)(?:\s+(.*))?$', line)
        if not directive:
            if re.match(r'(?:thumb_func_start|arm_func_start|mov|ldr|str|push|pop|bx|bl|add|sub|cmp|b)(?:\s|$)', line):
                classes.add('Executable ARM/Thumb instructions')
            else:
                classes.add('Missing source or ambiguous semantics')
            evidence.append(dict(line=number, text=line))
            continue
        op, args = directive.groups()
        if op in {'text','rodata','data','bss'}:
            section = '.'+op
        elif op == 'section':
            section = args or ''
        if op in {'word', 'long', '4byte', 'quad'} and args and re.search(r'[G-Zg-z_]', re.sub(r'0x[0-9a-fA-F]+', '', args)):
            classes.add('Pointer-bearing tables/relocations')
            evidence.append(dict(line=number, text=line))
        elif op in {'byte', 'short', 'hword', 'word', 'long', 'ascii', 'asciz'}:
            classes.add('Pure constants/rodata')
        elif op in {'bss', 'comm', 'lcomm'} or (op in {'space','skip','zero'} and 'bss' in section):
            classes.add('Zero-initialized BSS')
        elif op in {'space','skip','zero'}:
            classes.add('Missing source or ambiguous semantics')
        elif op in {'arm', 'thumb', 'thumb_func', 'inst'}:
            classes.add('Executable ARM/Thumb instructions')
        elif op not in {'public', 'global', 'globl', 'extern', 'include', 'text', 'rodata', 'data', 'section', 'align', 'balign', 'type', 'size', 'end'}:
            classes.add('Missing source or ambiguous semantics')
            evidence.append(dict(line=number, text=line))
    if re.search(r'^\s*\.data\b', code, re.M):
        classes.add('Missing source or ambiguous semantics')
    if not classes:
        classes.add('Missing source or ambiguous semantics')
    return dict(classes=sorted(classes), source_sha256=file_sha256(path), evidence=evidence,
                convertible=False, reason='No complete source-verified native ABI recipe')


def assembly_data_recipe_script_dependencies(original):
    shared = [str(Path(__file__).resolve()), str(Path(__file__).parent / 'data/catalogue.json'),
              str(Path(__file__).resolve().parents[2] / 'common/compiler/assembly.py')]
    contract = data_layouts_contracts().get(original, {})
    if contract.get('coalesced_aliases') or contract.get('coalesced_elsewhere'):
        shared.append(str(Path(__file__).with_name('native_image_graph.py')))
    return shared


def assembly_data_recipe_dependencies(original):
    if original not in data_layouts_contracts():
        raise ValueError('No verified complete conversion recipe for ' + original)
    return list(data_layouts_contracts()[original]['inputs'])


def assembly_data_emit(game, original, object_format='macho', resettable=False):
    blocks = assembly_data_recipe(game, original)
    result = emit_data(blocks)
    expected = data_layouts_contracts()[original].get('native_output_sha256')
    if expected and hashlib.sha256(result.encode()).hexdigest() != expected:
        raise ValueError('Native provider output changed: ' + original)
    return emit_data(blocks, object_format, resettable) if object_format != 'macho' else result


def cli_native_assembly_data():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--game', type=Path, required=True)
    p.add_argument('--object', required=True)
    p.add_argument('--output', type=Path, required=True)
    a = p.parse_args()
    write_if_changed(a.output, assembly_data_emit(a.game, a.object))


def assembly_batch_run(manifest):
    started=time.perf_counter()
    spec=json.loads(Path(manifest).read_text())
    game=Path(spec['game']);root=Path(spec['output_root']).resolve()
    jobs=spec['jobs'];outputs=[Path(job['output']).resolve() for job in jobs]
    if len(outputs)!=len(set(outputs)) or any(not output.is_relative_to(root) for output in outputs):
        raise ValueError('Assembly batch outputs must have unique owners inside output_root')
    # One bad recipe must not publish part of a newly rendered group.
    rendered=[assembly_data_emit(game,job['object'],spec.get('object_format','macho'),
                                  spec.get('resettable',False)) for job in jobs]
    for output,text in zip(outputs,rendered):
        write_if_changed(output, text)
    print(f'Assembly data: {len(outputs)} verified recipes ({time.perf_counter()-started:.3f}s)')

def cli_native_assembly_batch():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--manifest',type=Path,required=True)
    assembly_batch_run(p.parse_args().manifest)


DOWNLOAD_STRINGS = {
    'sStr_HttpsDownload': b'https:///download\0\0\0',
    'sFmt_HttpsDownload': b'https://%s/download\0',
    'sStr_9000': b'9000\0\0\0\0',
}
DOWNLOAD_POINTERS = {'gDwcNasLoginWork': 'NetAuthWork', 'gDwcNdWork': 'NetDownloadWork'}
DOWNLOAD_CONSUMER = 'lib/NitroDWC/src/net_common.c'


def download_pointers(game, layout):
    consumer = (game / DOWNLOAD_CONSUMER).read_text()
    for name, ctype in DOWNLOAD_POINTERS.items():
        declaration = rf'\bextern\s+{ctype}\s*\*\s*{name}\s*;'
        if len(re.findall(declaration, consumer)) != 1:
            raise ValueError('Original pointer declaration changed: ' + name)
        if storage_offsets(layout.raw, layout.labels, name, 4) != {name: 0} or layout.labels[name] in layout.references:
            raise ValueError('Original pointer extent or relocation changed: ' + name)
        yield name


def verify_download_strings(blocks):
    if {b['symbol']: b['bytes'] for b in blocks if b['section'] == '__data' and not b['pointers']} != DOWNLOAD_STRINGS:
        raise ValueError('Original download strings or padding changed')


def download_data_main(pointers_only=False):
    """Standalone inspection commands use the same pinned sources as OVY_0."""
    parser = path_parser(None, 'game', 'output' if pointers_only else 'out')
    parser.add_argument('--coff', action='store_true')
    args = parser.parse_args()
    inputs = [dwc_native_data_RODATA, DOWNLOAD_CONSUMER]
    if not pointers_only:
        inputs.append(dwc_native_data_DATA)
    dwc_native_data_pin(args.game, inputs)
    fmt = 'coff' if args.coff else 'macho'
    if not pointers_only:
        layout = SourceLayout.read(args.game / dwc_native_data_DATA)
        start = layout.labels['sStr_HttpsDownload'][1]
        end = layout.labels['sFmt_CharStrCharStr'][1]
        blocks, _ = compile_region(layout, '.data', start, end, owner='OVY_0', requested_owner='OVY_0')
        verify_download_strings(blocks)
        write_if_changed(args.out / 'dwc_download_strings.S', emit_data(blocks, fmt, resettable=True))
    layout = SourceLayout.read(args.game / dwc_native_data_RODATA)
    blocks = []
    for name in download_pointers(args.game, layout):
        blocks.extend(storage_blocks({name: 0}, 8))
    path = args.output if pointers_only else args.out / 'dwc_nd_pointers.S'
    write_if_changed(path, emit_data(blocks, fmt, resettable=True))
    if pointers_only:
        print('PASS native DWC pointer allocations:', len(blocks))


wifi_constants_ALIASES = {'_02110899': ('gCpsSha1Padding', 1)}


def wifi_records(source, layout):
    if source == WIFI_BSS:
        blocks, report = wifi_bss_selected(layout)
    else:
        blocks, report = wifi_constants_selected(layout, source, wifi_constants_ALIASES)
    report.update(source=source, source_sha256=read_catalogue()['dwc_native_inputs'][source])
    return blocks, report


def wifi_main(source):
    """Generate or verify a standalone slice of the resident Wi-Fi data."""
    parser = path_parser(None, 'game', 'report')
    parser.add_argument('--output', type=Path, required=source == WIFI_BSS)
    parser.add_argument('--validate', type=Path)
    parser.add_argument('--coff', action='store_true')
    args = parser.parse_args()
    dwc_native_data_pin(args.game, [source])
    blocks, report = wifi_records(source, SourceLayout.read(args.game / source))
    text = emit_data(blocks, 'coff' if args.coff else 'macho')
    if args.validate and source == WIFI_BSS:
        if args.output.read_text() != text:
            raise ValueError('Generated Wi-Fi BSS source differs from pinned recipe')
    elif args.output:
        write_if_changed(args.output, text)
    if args.validate:
        report['object'] = str(args.validate)
        report['validation'] = validate_object(args.validate, blocks, resident=True)
    write_if_changed(args.report, json.dumps(report, indent=2) + '\n')


def mi_main():
    from native_overlay_link import symbols
    p = path_parser(__doc__, 'archive', 'source', 'out')
    p.add_argument('--nm',required=True)
    a=p.parse_args();original=a.source.read_text();mi_translate(original,a.source)
    archive=a.archive.resolve();actual=symbols(archive,nm=a.nm)
    identities={'_guest32_'+n:n for n in MI_FUNCTIONS}
    if actual!=identities.keys():raise ValueError('MI emitted provider inventory changed')
    member='lib/NitroSDK/src/mi/mi_memory.o'
    family=dict(archive=str(archive),sha256=file_sha256(archive),
        original_members={member:hashlib.sha256(original.encode()).hexdigest()},symbols={s:member for s in actual},
        original_identities=identities,abi_representation='guest32',
        signature_validation='original register widths; checked instruction memory spans',
        scope='seven original ARM routines translated instruction by instruction; not a complete replacement SDK object')
    a.out.write_text(json.dumps(dict(schema=1,families={'MI_memory':family}),indent=2)+'\n')


dwc_native_data_INPUTS = Path(__file__).parent.joinpath('data/catalogue.json')
dwc_native_data_DATA = 'lib/NitroDWC/asm/dwc_lib_data.s'
dwc_native_data_WIFI = 'lib/asm/wifi_data.s'
DWC_SERVICES = {'DWCi_Beacon_ApSearch', 'DWCi_AC_Globals', 'DWCi_GHTTPRequestList'}
DWC_STATUS = {'sStr_0000', 'sStr_Empty', 'sStr_HttpsNasDevNintendowifiNetAc',
              'sStr_HttpsNasNintendowifiNetAc_4', 'sStr_HttpsNasTestNintendowifiNetAc_2'}
DWC_QUERY = {'sStr_final', 'sStr_queryid', 'sStr_QueryError', 'sbQueryErrorPrefix', 'sbInvalidServerIp'}


def dwc_native_data_pin(game, selected=None):
    pins = read_catalogue(dwc_native_data_INPUTS)['dwc_native_inputs']
    for source in pins if selected is None else selected:
        if file_sha256(game / source) != pins[source]:
            raise ValueError('Original data/consumer source drift: '+source)


def dwc_native_data_abi_source(game):
    from native_sources import native_socket_state
    dwc_native_data_pin(game)
    socket = native_socket_state((game / 'lib/NitroDWC/src/gs_platform.c').read_text())[1]
    return dwc_abi_source(game, socket)


def dwc_native_data_make(game, abi):
    dwc_native_data_pin(game)
    @lru_cache(maxsize=None)
    def source_layout(relative):
        return SourceLayout.read(game / relative)

    owners = image_owners(image_manifest(game/'main.lsf'))
    result = {'OVY_0': [], 'main': []}
    reports, blocked = [], []
    layout = source_layout(dwc_native_data_DATA)
    labels, raw, refs = layout.labels, layout.raw, layout.references

    def pointer_array(layout, name, count, type_name=None):
        section, start = layout.labels[name]
        targets = {i: layout.references[section, start + i][0] for i in range(0, 4 * count, 4)}
        return pointer_record(type_name or name, start, 4 * count, targets)

    records = [pointer_array(layout, name, count) for name, count in (
        ('gDwcRootCaList', 12), ('gDwcConnTestUrl', 1), ('gDwcMonthNames', 12),
        ('gDwcBase64Alphabet', 1), ('DWCi_AC_SsidKeyTable', 4))]
    source_roots = [f.target for f in records[0].fields]
    if len(set(source_roots)) != 12:
        raise ValueError('Root CA table order/identity drift')
    for name in source_roots:
        start=labels[name][1]; fields=[]
        for i,field in enumerate(dwc_native_data_MEASURE['Ca'][1]):
            kind='data' if i%2==0 else 'scalar'
            fields.append(Field(i*4,abi['Ca']['fields'][field],4,kind,
                                refs[('.data',start+i*4)][0] if kind=='data' else ''))
        records.append(Record(start,20,abi['Ca']['size'],abi['Ca']['alignment'],tuple(fields),'CpsRootCa:'+name))
    start=labels['ov00_022198D8'][1]
    fields=[Field(0,abi['Persist']['fields']['socket'],4), Field(4,abi['Persist']['fields']['port'],4),
            Field(8,abi['Persist']['fields']['key'],4,'data',refs[('.data',start+8)][0])]
    for i,name in enumerate(dwc_native_data_CALLBACKS):
        if refs[('.data',start+12+4*i)] != (name,4):
            raise ValueError('Wrong callback target type/order')
        fields.append(Field(12+4*i,abi['PersistBlock']['fields']['callback'+str(i)],4,'function',name))
    records.append(Record(start,76,abi['PersistBlock']['size'],8,tuple(fields),
                          'PersistSocket followed by separate callback slots'))
    def region(relative, section, start, end, records=(), exports=None, owner='OVY_0'):
        if owners[relative[:-2]+'.o'] != [owner]:
            raise ValueError('Original source owner conflict: ' + relative)
        blocks, report = compile_region(source_layout(relative), section, start, end, records,
            owner=owner, requested_owner=owner, exports=exports, function_targets=dwc_native_data_CALLBACKS)
        result[owner].extend(blocks)
        reports.append(report)

    # All scalar/certificate/string bytes through the start of the QR aggregate
    # are retained, including gaps. No pointer gaps are replaced with zeros.
    current = labels['current_rec'][1]
    region(dwc_native_data_DATA, '.data', 0, current, records)

    static = labels['static_qr2_rec'][1]
    keys = labels['qr2_registered_key_list'][1]
    data = raw['.data']
    if static != current + 4 or data[static:static+272] != b'\xff' * 4 + bytes(268):
        raise ValueError('QR current/static record changed')
    if data[keys+120:keys+1016] != bytes(896):
        raise ValueError('QR key table has nonzero tail')
    # The host has a trailing null slot after the original 254 words.
    targets = {i: refs['.data', keys+i][0] if i < 120 else None for i in range(0, 1016, 4)}
    key_table = pointer_record('char *[255]', keys, 1016, targets)
    qr_records = {
        'current_rec': pointer_record('QRRecord *', current, 4, {0: 'static_qr2_rec'}),
        'static_qr2_rec': Record(static, 272, 320, 8, tuple(Field(i, i, 4) for i in range(0, 272, 4)), 'QRRecord'),
        'qr2_registered_key_list': Record(keys, 1016, 2040, 8, key_table.fields, key_table.type_name),
        'sbQueryErrorPrefix': pointer_record('char *', labels['sbQueryErrorPrefix'][1], 4, {0: 'sStr_QueryError'}),
    }
    # Admit complete known records and scalar strings. Unknown aggregates stay blocked.
    starts = [(name, pos) for name, (sec, pos) in labels.items() if sec == '.data' and pos >= current]
    for (name, lo), (_, hi) in zip(starts, starts[1:] + [(None, len(data))]):
        if name in qr_records:
            record = qr_records[name]
            if record.start != lo or lo + record.guest_size > hi:
                raise ValueError('QR label or extent changed: ' + name)
            region(dwc_native_data_DATA, '.data', lo, hi, (record,))
        elif name == 'sbInvalidServerIp':
            if data[lo:hi] != bytes.fromhex('ffffffff00000000'):
                raise ValueError('Invalid server address sentinel changed')
            region(dwc_native_data_DATA, '.data', lo, hi, exports={name})
        elif name.startswith(('sStr_', 'sFmt_', 'sKey_')) and not any(s == '.data' and lo <= p < hi for s, p in refs):
            region(dwc_native_data_DATA, '.data', lo, hi, exports={name})
        else:
            blocked.append(dict(source=dwc_native_data_DATA, symbol=name, start=lo, end=hi,
                                reason='Unverified QR/server native aggregate'))

    const = source_layout(dwc_native_data_RODATA)
    region(dwc_native_data_RODATA, '.rodata', 0, const.labels['ov00_022160F0'][1])
    blocked.append(dict(source=dwc_native_data_RODATA,symbol='ov00_022160F0',start=176,end=195,
                        reason='No verified native consumer type for 19-byte pointer-bearing record'))
    skipped = pointer_array(const, 'sbSkippedKeys', 2, 'char *[2]')
    region(dwc_native_data_RODATA, '.rodata', 195, len(const.raw['.rodata']), (skipped,))
    # Middleware has legal leading version-section alignment that the ordinary
    # storage parser intentionally rejects. Handle only this pinned grammar.
    metadata=(game/'asm/middleware.s').read_text()
    if owners['asm/middleware.o'] != ['main']:
        raise ValueError('Middleware owner drift')
    grammar=r'\.balign 4, 0\s+(_version_\w+):\s+\.asciz "([^"\n]+)"'
    entries=re.findall(grammar,metadata)
    if len(entries)!=7: raise ValueError('Middleware metadata grammar drift')
    for name,text in entries:
        data=text.encode('ascii')+b'\0'
        result['main'].append(native_block(name, '__const', [('bytes', data)], alignment=4, explicit_alignment=4))
        if name == '_version_NINTENDO_DWC_LOBBY':
            result['main'][-1]['segment'] = '__TEXT'

    # Export each constant once, keeping original offsets in the pointer-bearing spans.
    wifi = source_layout(dwc_native_data_WIFI)
    existing_wifi, constants = wifi_records(dwc_native_data_WIFI, wifi)
    exports = {b.symbol for b in wifi.blocks if b.public} - {b['symbol'] for b in existing_wifi}
    lo = wifi.labels['gSoclUdpSocketParam'][1]
    oids = pointer_array(wifi, 'gCpsCertOids', 6, 'const char *[6]')
    region(dwc_native_data_WIFI, '.data', lo, len(wifi.raw['.data']), (oids,), exports, 'main')
    region(dwc_native_data_WIFI, '.rodata', 0, len(wifi.raw['.rodata']), (), exports, 'main')
    # Only the leading null pointer widens. The adjacent error stays a word.
    config = pointer_record('SoclConfig *', 0, 4, {0: None})
    region(dwc_native_data_WIFI, '.data', 0, lo, (config,), exports, 'main')

    def zero(source, name, guest_size, native=None, **fields):
        # Named types and member offsets come from the target C compiler.
        layout = source_layout(source)
        if isinstance(native, str):
            fields = {label: abi[native]['fields'][field] for label, field in fields.items()}
            native = abi[native]['size']
        size = guest_size if native is None else native
        aliases = {name: 0, **fields}
        original = storage_offsets(layout.raw, layout.labels, name, guest_size)
        if name == 'gDwcMatchKeys':
            # The DS labels name fields in the first of 154 entries. The native
            # array uses typed member access at the measured stride.
            if original != {name: 0, 'ov00_0221A949': 1, 'ov00_0221A94A': 2,
                            'ov00_0221A94C': 4, 'ov00_0221A950': 8}:
                raise ValueError('Original match key fields changed')
        elif set(original) != set(aliases) or aliases.get(name) != 0:
            raise ValueError('BSS aliases incomplete: ' + name)
        owner = owners[source[:-2] + '.o'][0]
        if owner not in result:
            raise ValueError('Unverified BSS owner')
        # Keep the member labels in one Mach-O atom for resettable overlay storage.
        blocks = storage_blocks(aliases, size, alternate_entries=name in ('gDwcNetCheckState', 'gDwcAuthState'))
        result[owner].extend(blocks)
        reports.append(dict(source=source,owner=owner,bss=name,original_size=guest_size,native_size=size,
                            original_aliases=original,native_aliases=aliases))
    zero(dwc_native_data_WIFI, 'gSoclState', 64, 'SoclState', gSoclLastIp='lastIp',
         gSoclAddressState='addressState', gSoclCtrlSocket='ctrlSocket', gSoclCpsConfig='cpsConfig')
    zero(dwc_native_data_WIFI, 'gSoclCommandPackets', 36, 'Pool', gSoclCommandPacketQueue='queue')
    zero(dwc_native_data_WIFI, 'gSoclUdpDropCount', 8)
    for name in ('gSoclSockets', 'gSoclTrash'):
        zero(dwc_native_data_WIFI, name, 4, 8)
    zero(WIFI_BSS, 'gCpsRstSocket', 100, 'CpsSocket')
    zero(WIFI_BSS, 'gCpsDhcpSocket', 100, 'CpsSocket', _021D4720='boundRemoteIp')
    zero(WIFI_BSS, 'gCpsScavengerThread', 192, 'Thread')
    zero(WIFI_BSS, 'gCpsFragments', 448, 8 * abi['Fragment']['size'])
    zero(WIFI_BSS, 'gCpsDhcpSendBuffer', 384, gCpsDhcpPacket=42)
    for name, size in [('gCpsDhcpRecvBuffer', 0x994), ('gCpsTcpipStack', 0x800), ('gWcmRssiCount', 4), ('gWcmRssi', 32)]:
        zero(WIFI_BSS, name, size)
    gamespy = DWC_GAMESPY_BSS
    socket=abi['SocketState']['fields']
    # Original +0 is the null alias pointer; +4 is lastError; +8 starts
    # hostent; +24 is IPv4 scratch; +44 is the two-pointer address list.
    # The next 16 original bytes precede the bucket scratch aggregate.
    bucket=socket['addrList']+2*8+16
    zero(gamespy, 'ov00_0221B1AC', 84, bucket + abi['BucketGlobals']['size'], ov00_0221B1B4=socket['hName'],
         ov00_0221B1C4=socket['addr'], ov00_0221B1D8=socket['addrList'], ov00_0221B1F0=bucket,
         ov00_0221B1F8=bucket + abi['BucketGlobals']['fields']['doubleValue'])
    zero(gamespy, 'gPersistWork', 560, 'PersistWork', ov00_0221B230='values')
    for name,size in [('GSIACHostname',64),('__GSIACGamename',64),('gDwcGameName',256),
                      ('gDwcSecretKey',256),('gti2ClosingSocket',4),('gti2AddressStringIndex',4),
                      ('gti2AddressStrings',44),('nnRecvBuffer',512),('num_local_ips',4),
                      ('local_ip_list',20),('qr2_hostname',64),('qr2_query_buffer',256)]:
        zero(gamespy, name, size)
    zero(DWC_LIB_BSS, 'gDwcLogin', 12, 'Login')
    auth = abi['Auth']['fields']
    zero(dwc_native_data_RODATA, 'gDwcAuthState', 32, auth['userId'] + abi['AuthInfo']['size'],
         ov00_0221A69C=auth['work'], ov00_0221A6A0=auth['userId'])
    zero(dwc_native_data_RODATA, 'gDwcNetCheckState', 124, 'NetCheck', **netcheck_members(const))
    zero(dwc_native_data_RODATA, 'gDwcHttpTestServer', 4)
    zero(dwc_native_data_RODATA, 'gDwcSvcLocWork', 4, 8)
    for name in download_pointers(game, const):
        zero(dwc_native_data_RODATA, name, 4, 8)
    for source, members in DWC_STATE.items():
        for name, (guest_size, ty) in members.items():
            zero(source, name, guest_size, ty)
    storage, bss = wifi_records(WIFI_BSS, source_layout(WIFI_BSS))
    result['main'].extend(existing_wifi)
    result['main'].extend(storage)
    return result,dict(regions=reports,blocked=blocked,root_ca_order=source_roots,
                       wifi_constants=constants, wifi_bss=bss,
                       callbacks=list(dwc_native_data_CALLBACKS),native_abi=abi,
                       source_hashes=read_catalogue(dwc_native_data_INPUTS)['dwc_native_inputs'])


dwc_native_data_QR_STORAGE_SYMBOLS = frozenset((
    "current_rec",
    "static_qr2_rec",
    "qr2_registered_key_list",
))


def dwc_storage_groups(result, coff):
    """Keep the original owner and order, even for independently linked subsets."""
    catalogue = read_catalogue()
    frontier = catalogue['dwc_ovy0_frontier_symbols']
    if frontier['owner'] != 'OVY_0' or frontier['expected_count'] != 637:
        raise ValueError('Invalid frontier ownership or record count')
    groups = dict(result)
    admitted = set()
    state = {name for members in DWC_STATE.values() for name in members}
    for name, names, count in (
        ('status', DWC_STATUS, 5),
        ('wireless', DWC_QUERY | (state - DWC_SERVICES), 20),
        ('services', DWC_SERVICES, 3),
        ('download', [*DOWNLOAD_STRINGS, *DOWNLOAD_POINTERS], 5),
        ('qr', dwc_native_data_QR_STORAGE_SYMBOLS, 3),
        ('bulk', catalogue['dwc_ovy0_bulk_symbols'], 209),
        ('frontier', frontier['symbols'], 637),
    ):
        wanted = set(names)
        if len(names) != count or len(wanted) != count or admitted & wanted:
            raise ValueError(f'Invalid or overlapping {name} storage manifest')
        selected = [block for block in result['OVY_0'] if block['symbol'] in wanted]
        found = {block['symbol'] for block in selected}
        if len(selected) != count or found != wanted:
            raise ValueError(f'{name} storage mismatch, missing {sorted(wanted - found)}')
        if not all(block['public'] for block in selected):
            raise ValueError(f'{name} storage includes a private provider')
        if name == 'status' and hashlib.sha256(emit_data(selected).encode()).hexdigest() != (
                '39bf3ae43a9f301e047a3d9cd7f611d14e3d10ac6f8e13686dff89315bf1befa'):
            raise ValueError('DWC status data changed')
        if name == 'wireless':
            lookup = {block['symbol']: block for block in selected}
            for key, size in [('sStr_final', 6), ('sStr_queryid', 8), ('sStr_QueryError', 14)]:
                if lookup[key]['bytes'].find(b'\0') + 1 != size:
                    raise ValueError('Query string length changed: ' + key)
            if lookup['sbQueryErrorPrefix']['pointers'] != ['sStr_QueryError']:
                raise ValueError('Query error prefix target changed')
        if name == 'download':
            verify_download_strings(selected)
        if name == 'services':
            # These three service queues survive logical OVY_0 reloads.
            groups['main'] = [*groups['main'], *selected]
        else:
            groups['OVY_0_' + name] = selected
        admitted.update(wanted)
    if coff:
        ssid = [block for block in result['OVY_0'] if block['symbol'] == 'sStr_NINTENDO_DS']
        if len(ssid) != 1 or ssid[0]['pointers'] or ssid[0]['symbol'] in admitted:
            raise ValueError('Original access-point SSID storage changed')
        groups['OVY_0_ssid'] = ssid
    return groups


def dwc_native_data_main():
    parser = path_parser(__doc__, 'game', 'out', optional=('abi-object',))
    parser.add_argument('--validate', type=Path, nargs='+', default=[])
    parser.add_argument('--coff', action='store_true')
    parser.add_argument('--owner', nargs='+', default=[])
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    if not args.abi_object:
        if args.validate or args.owner:
            parser.error('Validation requires an ABI object')
        write_if_changed(args.out / 'abi.c', dwc_native_data_abi_source(args.game))
        return

    abi = dwc_native_data_read_abi(args.abi_object, coff=args.coff)
    result, report = dwc_native_data_make(args.game, abi)
    groups = dwc_storage_groups(result, args.coff)
    def source(name):
        return emit_data(groups[name], 'coff' if args.coff else 'macho', resettable=name != 'main')

    if len(args.owner) != len(args.validate) or len(set(args.owner)) != len(args.owner) or set(args.owner) - groups.keys():
        parser.error('Each validation object requires a distinct storage owner')
    if not args.validate:
        for name in groups:
            write_if_changed(args.out / f'{name}.S', source(name))
        write_if_changed(args.out / 'manifest.json', json.dumps(report, indent=2) + '\n')
    for name, path in zip(args.owner, args.validate):
        if (args.out / f'{name}.S').read_text() != source(name):
            raise ValueError('Generated data differs from the pinned recipe: ' + name)
        report['validation'] = validate_object(path, groups[name], resident=name == 'main')
        write_if_changed(args.out / f'{name}-validated.json', json.dumps(report, indent=2) + '\n')


if __name__ == "__main__":
    from source_rules import dispatch
    dispatch(None,
             native_abi=cli_native_abi,
             native_assembly_data=cli_native_assembly_data,
             native_assembly_batch=cli_native_assembly_batch,
             native_dwc_download_data=download_data_main,
             native_dwc_remaining_bss=lambda: download_data_main(pointers_only=True),
             native_wifi_constants=lambda: wifi_main(dwc_native_data_WIFI),
             native_wifi_bss_safe=lambda: wifi_main(WIFI_BSS),
             native_mi=mi_main,
             dwc_native_data=dwc_native_data_main)
