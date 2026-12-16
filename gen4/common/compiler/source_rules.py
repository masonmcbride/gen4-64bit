#!/usr/bin/env -S uv run --managed-python --script
"""Generate the guarded native source copies used by the CMake build."""

import argparse
import configparser
import hashlib
import gzip
from functools import lru_cache
import json
import subprocess
import struct
import re
import sys
from pathlib import Path, PurePosixPath

from compilation import file_identity, file_sha256, path_parser, replace_if_changed, write_if_changed


IMAGE = re.compile(r"^(Static|Autoload|Overlay)\s+(\w+)$")
PLACEHOLDERS = {
    "address_style_symbols": re.compile(r"\b(?:sub_|ov\d{1,3}_)[0-9A-Fa-f]{8}\b"),
    "unknown_type_names": re.compile(r"\bUnk(?:Struct|Union|Enum)_[A-Za-z0-9_]+\b"),
    "unknown_data_names": re.compile(r"\bUnk_[A-Za-z0-9_]+\b"),
    "unknown_member_spellings": re.compile(r"\bunk_[0-9A-Fa-f]{2,}\b"),
}
CODE_SUFFIXES = {".c", ".cpp", ".h", ".hpp"}
ASSEMBLY_SUFFIXES = {".s", ".asm"}


def cmake_quote(value):
    value = value.as_posix() if isinstance(value, Path) else str(value)
    delimiter = '='
    while f']{delimiter}]' in value:
        delimiter += '='
    return f'[{delimiter}[{value}]{delimiter}]'


def cmake_set(name, values):
    """One literal argument per member, even when a path contains spaces."""
    return [f'set({name}', *map(cmake_quote, values), ')']


def verify_overlays():
    parser = argparse.ArgumentParser(description="Validate native image IDs and initializer tables")
    parser.add_argument("--verify", type=Path, required=True)
    parser.add_argument("--image", action="append", required=True)
    args = parser.parse_args()
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'overlays'))
    from native_overlay_link import MachO, verify_initializers
    images = dict(item.split("=", 1) for item in args.image)
    if len(images) != len(args.image):
        raise ValueError('Duplicate image ID')
    verify_initializers({i: MachO(path, MachO.DYLIB) for i, path in images.items()},
                        json.loads(args.verify.read_text()))


def arm_section(source, metadata, name, kind):
    """Read one original ARM section using the offsets from llvm-readelf -SW."""
    if kind == 'PROGBITS' and 'There are no relocations in this file.' not in metadata:
        raise ValueError(f'{source.name}: unresolved relocations:\n{metadata}')
    pattern = rf'^\s*\[\s*(\d+)\]\s+(\S+)\s+{kind}\s+\w+\s+(\w+)\s+(\w+)\s+(\w+)'
    rows = re.findall(pattern, metadata, re.M)
    if isinstance(name, str):
        rows = [row for row in rows if row[1] == name]
    else:
        # Script objects must have exactly one nonempty PROGBITS section.
        rows = [row for row in rows if int(row[3], 16)]
    if len(rows) != 1 or (isinstance(name, tuple) and rows[0][1] not in name):
        raise ValueError(f'{source.name}: expected one {kind} section matching {name}, got {rows}')
    section, name, offset, length, stride = rows[0]
    size = int(length, 16)
    with source.open('rb') as binary:
        header = binary.read(20)
        if header[:7] != b'\x7fELF\x01\x01\x01' or header[18:] != b'\x28\0':
            raise ValueError(f'Expected a little-endian ELF32 ARM image in {source}')
        binary.seek(int(offset, 16))
        data = binary.read(size)
    if len(data) != size or not size:
        raise ValueError(f'Incomplete {name} section in {source}')
    return section, int(stride, 16), data


def image_manifest(path, tracked=None, *, validate_ids=True):
    """Read a linker spec. Object manifests allow section splits only outside overlays.
    Source manifests may also list tracked source files and middleware libraries.
    """
    # Key parsing by actual text, even across rapid edits and same-size rewrites.
    # Callers may annotate the result or change their tracked files independently.
    records = _parse_images(path.read_text(), tracked is not None, validate_ids)
    if tracked is not None:
        if not records or next(iter(records.values()))['kind'] != 'Static':
            raise ValueError(f'Missing static image in {path}')
        for image in records.values():
            for obj in image['objects']:
                if obj not in tracked and Path(obj).suffix != '.o':
                    raise ValueError(f'Untracked source input in {path.name}: {obj}')
    return {name: {key: value.copy() if isinstance(value, list) else value for key, value in record.items()}
            for name, record in records.items()}


@lru_cache(maxsize=4)
def _parse_images(text, sources, validate_ids):
    images = {}
    current = None
    next_id = 0
    for raw in text.splitlines():
        line = raw.split('#', 1)[0].strip()
        if not line or line == '{':
            continue
        if line == '}':
            current = None
            continue
        declaration = IMAGE.fullmatch(line)
        if declaration:
            kind, name = declaration.groups()
            if name in images:
                raise ValueError('Duplicate image: ' + name)
            ident = None
            if kind == 'Overlay':
                ident = next_id
                next_id += 1
                if validate_ids and name.startswith('OVY_') and name != f'OVY_{ident}':
                    raise ValueError('Original numeric ID mismatch: ' + name)
            current = images[name] = dict(name=name, kind=kind, id=ident, objects=[], after=[])
            seen = set()
            if sources:
                current['libraries'] = []
            continue
        directive, *fields = line.split()
        if directive in ('Object', 'Library', 'After') and current is None:
            raise ValueError(f'{directive} outside image')
        if directive == 'After':
            current['after'].extend(fields)
            continue
        overlay = current and current['kind'] == 'Overlay'
        if directive == 'Library' and sources:
            if not fields:
                raise ValueError('Empty library directive')
            current['libraries'].append(line.split(None, 1)[1])
        elif directive == 'Object':
            if not fields or '..' in PurePosixPath(fields[0]).parts or fields[0].startswith('/'):
                raise ValueError('Unsupported object directive: ' + line)
            obj = fields[0]
            if not sources:
                if not obj.endswith('.o'):
                    raise ValueError('Unsupported object directive: ' + line)
                if len(fields) > 1:
                    if overlay:
                        raise ValueError('Unsupported overlay section selection: ' + line)
                    current.setdefault('section_directives', []).append(line)
                if obj in seen:
                    if overlay:
                        raise ValueError('Duplicate object: ' + obj)
                    continue
                seen.add(obj)
            current['objects'].append(obj)
        elif overlay:
            raise ValueError('Unsupported overlay directive: ' + line)
    for image in images.values():
        if any(name not in images for name in image['after']):
            raise ValueError('Unknown After relationship: ' + image['name'])
    return images


def cmake_overlay_index(prefix, ids):
    """Keep the original link order, including gaps in a partial native build."""
    if len(set(ids.values())) != len(ids):
        raise ValueError('Duplicate native overlay ID')
    yield from cmake_set(prefix + '_selected_overlay_ids', ids.values())
    for name, ident in ids.items():
        yield from cmake_set(f'{prefix}_overlay_{ident}_name', [name])


def overlay_definitions(ids, prefix):
    """Make FS_OVERLAY_ID a constant expression using the original linker IDs."""
    if not ids or sorted(ids.values()) != list(range(len(ids))):
        raise ValueError('Overlay identifiers must be unique and contiguous from zero')
    macro = f'{prefix}_OVERLAY_ID_'
    return ['#undef FS_OVERLAY_ID', f'#define FS_OVERLAY_ID(name) {macro}##name',
            *(f'#define {macro}{name} {index}' for name, index in ids.items())]


def read_images(path, tracked):
    return [{key: image[key] for key in ('kind', 'name', 'objects', 'libraries')}
            for image in image_manifest(path, tracked).values()]


def source_record(game, original):
    candidates = [game / (original[:-2] + suffix) for suffix in ('.c', '.cpp', '.s')]
    found = [p for p in candidates if p.is_file()]
    if len(found) != 1:
        return dict(object=original, kind='ambiguous' if found else 'missing',
                    candidates=[p.relative_to(game).as_posix() for p in found])
    path = found[0]
    kind = {'.c':'C', '.cpp':'C++', '.s':'assembly'}[path.suffix]
    return dict(object=original, source=path.relative_to(game).as_posix(), kind=kind)


def source_identity(record):
    return {key: record[key] for key in ('object', 'source', 'kind', 'candidates') if key in record}


def source_records(game, originals, model_path=None, *, model=None):
    """Consume configure's source selection instead of probing three extensions.

    Synthetic fixtures without the production graph select their own sources
    once at their entry boundary. The public single-source query stays usable
    for configuration and standalone source-audit tools.
    """
    if model is None and model_path is not None and model_path.is_file():
        model=json.loads(model_path.read_text())
    if model is not None and model.get('source_root') == str(game):
        return [source_identity(model['members'][obj]) for obj in originals]
    return [source_record(game,original) for original in originals]


def image_owners(images, members='objects'):
    if isinstance(images, dict):
        images = images.values()
    result = {}
    for image in images:
        for member in image[members]:
            result.setdefault(member, []).append(image['name'])
    return result


def census(root):
    def git(*args):
        return subprocess.check_output(["git", "--no-optional-locks", "-C", str(root), *args], text=True)

    if git("status", "--porcelain", "--untracked-files=all"):
        raise ValueError(f"Use a clean source checkout for the baseline: {root}")
    tracked = set(git("ls-tree", "-r", "-z", "--name-only", "HEAD").rstrip("\0").split("\0"))
    manifest = "main.lsf" if "main.lsf" in tracked else "platinum.us/main.lsf.in"
    images = read_images(root / manifest, tracked)
    tokens = {name: set() for name in PLACEHOLDERS}
    occurrences = dict.fromkeys(PLACEHOLDERS, 0)
    assembly = []
    resource_assembly_count = 0
    for name in sorted(tracked):
        path = Path(name)
        suffix = path.suffix.lower()
        if suffix in ASSEMBLY_SUFFIXES:
            if path.parts[0] == "res":
                resource_assembly_count += 1
            else:
                assembly.append(name)
        if suffix in CODE_SUFFIXES and path.parts[0] in {"src", "include", "lib"}:
            source = (root / name).read_text(encoding="utf-8", errors="replace")
            for category, pattern in PLACEHOLDERS.items():
                found = pattern.findall(source)
                tokens[category].update(found)
                occurrences[category] += len(found)

    wraps = {}
    for name in sorted(tracked):
        if not (name.startswith("subprojects/") and name.endswith(".wrap")):
            continue
        wrap = configparser.ConfigParser(interpolation=None)
        wrap.read(root / name)
        for kind in ("wrap-git", "wrap-file"):
            if kind in wrap:
                wraps[Path(name).stem] = {"kind": kind, **dict(wrap[kind])}
                break

    return {
        "revision": git("rev-parse", "HEAD").strip(),
        "images": images,
        "library_names": sorted({item.split()[0] for image in images for item in image["libraries"]}),
        "source_inventory": {
            "c_members_in_link_spec": sum(
                Path(name).suffix == ".c" for image in images for name in image["objects"]
            ),
            "assembly_outside_res": assembly,
            "assembly_under_res": resource_assembly_count,
            "generated_object_members": [
                name for image in images for name in image["objects"] if Path(name).suffix == ".o"
            ],
        },
        "placeholder_spellings": {
            category: {"unique_spellings": len(spellings), "text_occurrences": occurrences[category]}
            for category, spellings in tokens.items()
        },
        "wraps": wraps,
    }


@lru_cache(maxsize=16)
def _catalogue(path, identity):
    raw = path.read_bytes()
    if file_identity(path) != identity:
        raise ValueError(f'Catalogue changed while reading: {path}')
    return json.loads(gzip.decompress(raw) if path.suffix == '.gz' else raw)


def load_catalogue(path):
    """Return a read-only recipe snapshot for this file identity."""
    path = Path(path).absolute()
    return _catalogue(path, file_identity(path))


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


SDK_RECIPES = Path(__file__).parent / 'data/sdk.json'


def lower_rc4(text, *, native=False):
    """Finite instruction elaboration of the original unrolled RC4 routine.

    Registers, flags, shifted indexing and store/load order stay explicit. This
    is not a replacement RC4 algorithm or a general guest instruction engine.
    """
    if digest(text) != '21c109973cd24847da150c828b013c28e261bbc9ecf6c8e660c89f35f6a115f2':
        raise ValueError('Original RC4 ARM source changed')
    match=re.search(r'asm void CRYPTO_RC4FastEncrypt\([^\n]*\) \{\n(.*?)\n\}',text,re.S)
    if not match:raise ValueError('Original RC4 function missing')
    registers = ('u8 *r0=context,*r3=out; const u8 *r1=in; u32 r2=length,r4=0,r5=0,r6=0,r7=0,r8=0,r9=0,lr=0;'
                 if native else 'u32 r0=(u32)context,r1=(u32)in,r2=length,r3=(u32)out,r4=0,r5=0,r6=0,r7=0,r8=0,r9=0,lr=0;')
    body=['void CRYPTO_RC4FastEncrypt(void *context,const void *in,u32 length,void *out) {',
          registers,
          'u32 x,y,z; int negative=0,zero=0,overflow=0;']
    def value(v):
        v=v.strip()
        if re.fullmatch(r'r[0-9]|lr',v):return v
        if re.fullmatch(r'#(?:0x[0-9a-f]+|[0-9]+)',v):return v[1:]+'u'
        if re.fullmatch(r'#-\d+',v):return '(-'+v[2:]+'u)'
        raise ValueError('Unsupported RC4 operand: '+v)
    def shifted(parts):
        if len(parts)==1:return value(parts[0])
        if len(parts)!=2:raise ValueError('RC4 shifted operand')
        m=re.fullmatch(r'(lsr|lsl) #(\d+)',parts[1])
        if not m or not 0<int(m[2])<32:raise ValueError('RC4 shift')
        return '('+value(parts[0])+(' >> ' if m[1]=='lsr' else ' << ')+m[2]+')'
    for raw in match[1].splitlines():
        line=raw.strip()
        if line.startswith('@') and line.endswith(':'):body.append(line[1:]);continue
        op,_,args=line.partition(' ')
        if (op,args)==('stmdb','sp!, {r4, r5, r6, r7, r8, r9, lr}'):
            statement='/* Native ABI preserves the original callee-save/return contract. */'
        elif (op,args)==('ldmia','sp!, {r4, r5, r6, r7, r8, r9, pc}'):statement='return;'
        elif op in ('bmi','bpl','ble','bgt'):
            if not re.fullmatch(r'@L[0-9A-F]+',args):raise ValueError('RC4 branch target')
            condition={'bmi':'negative','bpl':'!negative','ble':'zero || (negative!=overflow)','bgt':'!zero && (negative==overflow)'}[op]
            statement='if('+condition+')goto '+args[1:]+';'
        elif op in ('ldr','ldrb','str','strb'):
            m=re.fullmatch(r'(r\d+), \[(r\d+)(?:, (.*?))?\](?:, #(\d+))?',args)
            if not m:raise ValueError('RC4 memory instruction: '+line)
            reg,base,offset,post=m.groups();address=base+('+'+shifted(offset.split(', ')) if offset else '')
            if native and offset and re.fullmatch(r'#-\d+',offset):
                address=base+offset[1:]
            pointer='((u8 *)('+address+'))' if op.endswith('b') else '((u32 *)('+address+'))'
            statement=reg+'=*'+pointer+';' if op.startswith('ldr') else '*'+pointer+'='+reg+';'
            if native and not op.endswith('b'):
                # The native caller declares its stack context as u8[0x408].
                # memcpy preserves word access without a stronger C alignment
                # or effective-type requirement than the original byte storage.
                statement=('memcpy(&'+reg+','+address+',4);' if op=='ldr'
                           else 'memcpy('+address+',&'+reg+',4);')
            if post:statement+=base+'+='+post+'u;'
        else:
            parts=args.split(', ')
            if op=='mov':statement=value(parts[0])+'='+shifted(parts[1:])+';'
            elif op in ('add','adds','sub','subs','eor','and'):
                dest=value(parts[0]);lhs=value(parts[1]);rhs=shifted(parts[2:]);symbol={'add':'+','adds':'+','sub':'-','subs':'-','eor':'^','and':'&'}[op]
                if op.endswith('s'):
                    statement='x='+lhs+';y='+rhs+';z=x'+symbol+'y;'+dest+'=z;zero=(z==0);negative=((int)z<0);'
                    statement+='overflow=((~(x^y)&(x^z))>>31)!=0;' if op=='adds' else 'overflow=(((x^y)&(x^z))>>31)!=0;'
                else:statement=dest+'='+lhs+symbol+rhs+';'
            else:raise ValueError('Unsupported original RC4 instruction: '+line)
        body.append(statement+' /* '+line+' */')
    body.append('}')
    return ('#include <string.h>\n' if native else '')+text[:match.start()]+'\n'.join(body)+text[match.end():]

def geometry_commands(text):
    """Preserve FIFO word order. Address-taking DMA calls still target the register."""
    commands = {'MODE': 'MtxMode', 'PUSH': 'PushMtx', 'POP': 'PopMtx',
                'STORE': 'StoreMtx', 'RESTORE': 'RestoreMtx', 'IDENTITY': 'Identity'}

    def emit(match):
        command, operand = match.groups()
        if command is None:
            return f'G3Native_FifoWrite({operand});'
        if command in ('PUSH', 'IDENTITY'):
            if operand != '0':
                raise ValueError('Unexpected matrix command operand: ' + operand)
            operand = ''
        return f'G3_{commands[command]}({operand});'

    return re.sub(r'\breg_G3(?:X_GXFIFO|_MTX_(\w+)) = ([^;\n]+);', emit, text)


def resource_getters(text):
    """Decode DS resources through the native view, preserving each SDK's public signature."""
    tags = {'AnimBankImpl_': 'ABNK', 'AnimBank': 'ABNK', 'MCAnimBank': 'ABNK',
            'CharacterData': 'CHAR', 'BGCharacterData': 'CHAR', 'CellBank': 'CEBK',
            'MultiCellBank': 'MCBK', 'Font': 'FINF', 'ScreenData': 'SCRN',
            'PaletteData': 'PLTT', 'PaletteCompressInfo': 'PCMP'}

    def decode(match):
        signature, resource, source, output, body = match.groups()
        # The combined loader already forwards both animation APIs to one implementation.
        if resource not in tags or body.strip().startswith('return GetUnpackedAnimBankImpl_'):
            return match[0]
        return (signature + f"    *{output} = HG_ResourceView({source}, (u32)'{tags[resource]}');\n"
                f"    return *{output} != NULL;\n")

    return re.sub(r'^(BOOL (?:NNSi?_G2d)?GetUnpacked(\w+)\s*\(void \* *(\w+),'
                  r' \w+ \*\* *(\w+)\)\s*\{\n)(.*?)(?=^})', decode, text, flags=re.M | re.S)


def native_callback_words(name, source):
    """Preserve pointer-valued callback arguments in the native SDK ABI."""
    text = source
    sound_sdk = name.startswith('sdk/NitroSystem-') and '/snd/' in name
    if sound_sdk or name.startswith(('lib/include/nnsys/snd_', 'lib/NitroSystem/src/snd_')):
        # Sound heap callbacks carry an archive or wave table through data1.
        # data2 may hold a pointer as well. The file IDs and sizes stay u32.
        text = re.sub(r'\bu32 (data[12])\b', r'uintptr_t \1', text)
        text = re.sub(r'(\b(?:NNS_SndHeapAlloc|NNSi_SndArcLoadFile)\([^;\n]*)\(u32\)(arc|table)\b',
                      r'\1(uintptr_t)\2', text)
        if sound_sdk:
            # Some SDK implementations omit names on the unused disposal arguments.
            text = re.sub(r'(DisposeCallback \(void \* mem, u32, )(?:u32|uintptr_t( data1)), u32\)',
                          r'\1uintptr_t\2, uintptr_t)', text)
            text = re.sub(r'\(u32\)(NNS_SndArcGetCurrent\(\)|waveArc\b|player\b)', r'(uintptr_t)\1', text)
            # The heap header defines the callback type for all sound clients.
            return '#include <stdint.h>\n\n' + text if name.endswith('/snd/heap.h') else text
    if name.startswith('lib/NitroDWC/src/auth_'):
        # NAS passes a string label through the allocator's heap argument.
        text = re.sub(r'\((sStr_(?:ALLOC|FREE)_\w+),', r'((uintptr_t)\1,', text)
        text = text.replace('((u32)block + 31) & ~31u', '((uintptr_t)block + 31) & ~(uintptr_t)31')
    if name.startswith(('src/', 'lib/', 'include/')):
        text = re.sub(r'\b(DWC_(?:Alloc|Realloc|Free)(?:Ex)?)\(int\b', r'\1(uintptr_t', text)
    if name.startswith(('lib/NitroDWC/', 'lib/include/dwc/')):
        text = re.sub(r'(\(\*(?:alloc|free)\)\()int\b', r'\1uintptr_t', text)
    if text != source and '#include <stdint.h>' not in text:
        text = '#include <stdint.h>\n' + text
    return text


def native_vram(text):
    """G2 returns a host address. Sprite offsets relative to it are still DS words."""
    if 'GetOBJCharPtr(' not in text:
        return text
    source = text
    text = re.sub(r'\(u32\)(?=\w+ \+ [^;\n]*vramLocation\.baseAddrOfVram)', '(uintptr_t)', text)
    text = re.sub(r'\(u32\)(?=G2S?_GetOBJCharPtr\(\))', '(uintptr_t)', text)
    if text != source:
        text = text.replace('u32 vramAddr;', 'uintptr_t vramAddr;')
        if '#include <stdint.h>' not in text:
            text = '#include <stdint.h>\n' + text
    return text


def particle_commands(text):
    """Lower complete graphics FIFO writes while keeping original operands and order."""
    def matrix(match):
        indent, command, x, y, z = match.groups()
        return f'{indent}G3_Direct3(G3OP_{command}, {x}, {y}, {z});'

    def scalar(match):
        command, operand = match.groups()
        if command in ('MTX_IDENTITY', 'END_VTXS'):
            if operand != '0':
                raise ValueError('Unexpected zero-parameter graphics write: ' + match[0])
            return f'G3_Direct0(G3OP_{command.removesuffix("_VTXS")});'
        return f'G3_Direct1(G3OP_{command.removesuffix("_VTXS")}, {operand});'

    text = re.sub(r'(?m)^([ \t]*)reg_G3_(MTX_TRANS|MTX_SCALE) = (.+);\n'
                  r'\1reg_G3_\2 = (.+);\n\1reg_G3_\2 = (.+);', matrix, text)
    return re.sub(r'reg_G3_(MTX_IDENTITY|BEGIN_VTXS|END_VTXS|TEXCOORD|VTX_10|POLYGON_ATTR|COLOR) = ([^;\n]+);',
                  scalar, text)


def multiboot_references(relative, text):
    """Resolve the original four-byte fields through the owning MB work area."""
    if 'extern u8 *mbc;' in text:
        text = text.replace('extern u8 *mbc;', '')
        text = text.replace('#include "global.h"', '#include "global.h"\nextern u8 gMbGlobalState[];\n'
                            '#include "mb_native.h"\n#define mbc ((u8 *)MB_PTR(&gMbGlobalState, 12))')
    else:
        text = text.replace('#include "global.h"', '#include "global.h"\n#include "mb_native.h"')
    # Task signatures are owned by mb_native.h. Cache buffer addresses are host pointers.
    text = re.sub(r'(?m)^(?:extern )?void MBi_(?:SetTask|EndTaskThread)\([^\n]*\);$', '', text)
    text = text.replace('MBi_AttachCacheBuffer(void *p, u32 a, u32 b, u32 c,',
                        'MBi_AttachCacheBuffer(void *p, u32 a, u32 b, void *data,')
    if relative.endswith('/mb_wm_callbacks.c'):
        base = 'gMbGlobalState.work.parentControl'
        text = text.replace(base + '->callback', 'MB_WM(MB_PTR(&gMbGlobalState, 8))')
        text = text.replace(base, '((MbParentControl *)MB_PTR(&gMbGlobalState, 8))')
    elif relative.endswith('/mb_parent_start_end.c'):
        text = re.sub(r'sMbGlobalWords\[([23])\]', lambda m: f'MB_PTR(gMbGlobalState, {4 * int(m[1])})', text)
    elif relative.endswith('/mb_comm_params.c'):
        text = text.replace('gMbGlobalState.parent', '((Parent *)MB_PTR(&gMbGlobalState, 8))')
    elif relative.endswith(('/mb_beacon_fixed.c', '/mb_beacon_volat.c')):
        text = text.replace('S.gameInfo', '((BeaconGameInfo *)MB_PTR(&S, 0x1c))')
        text = text.replace('S.callback', 'MB_NativeReference(&S, 0x14)->beacon')
    return text


# The original SDK sometimes declares libc locally with 32-bit size arguments.
# Keep the source's line positions when substituting the host prototypes.
LIBC_DECL = re.compile(
    r'^(?:extern (?:"C" )?)?(?:int |char \*|void \*|size_t |unsigned )'
    r'(?:printf|sprintf|vsprintf|snprintf|mem(?:cpy|set|move|cmp)|str(?:n?cmp|n?cpy|chr|str))'
    r'\([^;\n]+\);$', re.MULTILINE)


def host_declarations(text, *, libc=True, stdint=True):
    if libc:
        text, removed = LIBC_DECL.subn('', text)
        if removed:
            text = '#include <stdio.h>\n#include <string.h>\n' + text
    if stdint and 'uintptr_t' in text and '#include <stdint.h>' not in text:
        text = '#include <stdint.h>\n' + text
    return text


def allocator_signatures(text):
    # The first argument of each registered allocator carries the DWC tag.
    # Widen both its declaration and definition, leaving sizes and alignment alone.
    for alloc, release in re.findall(r'\bDWC_SetMemFunc\((\w+), (\w+)\);', text):
        signature = rf'(^static void (?:\*{alloc}|{release})\()int\b'
        text = re.sub(signature, r'\1uintptr_t', text, flags=re.M)
    return text


def library_declarations(relative, text):
    text = allocator_signatures(text)
    if relative.startswith('lib/NitroSDK/src/mb/'):
        text = multiboot_references(relative, text)
    elif relative == 'lib/src/spl_draw_ptcl.c':
        text = particle_commands(text)
    return host_declarations(text)


def prepare_sdk(name, text, record):
    if record.get('host_declarations'):
        text = library_declarations(name, text)
    text = native_callback_words(name, text)
    if name.startswith("src/"):
        text = native_vram(text)
    if Path(name).name.startswith("g2d_") and name.endswith("_load.c"):
        return resource_getters(text)
    if name == 'lib/src/nitrocrypto_rc4_fast.c':
        return lower_rc4(text, native=True)
    if name.endswith(('/g3d_gecom.c', '/g3d_sbc.c', '/g3d/src/sbc.c', '/g3d/src/gecom.c')):
        return geometry_commands(text)
    return text


def middleware_source(name, text):
    return apply_patch_record(name, text, load_catalogue(SDK_RECIPES)['middleware'][name])


def apply_patch_record(name, text, record, prepare=None):
    # A port can specialize the common SDK output. Check both boundaries.
    if 'base' in record:
        text = middleware_source(record['base'], text)
    if digest(text) != record['sha256']:
        raise ValueError(f'Native adaptation source drift: {name}')
    if prepare:
        text = prepare(name, text)
    text = prepare_sdk(name, text, record)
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


def clang_overlay(files, *, global_names=False):
    """Map original paths to generated files, preserving source and debug identities."""
    roots = []
    for original, generated in files.items():
        entry = {'type': 'file', 'name': str(original), 'external-contents': str(generated)}
        if not global_names:
            entry['use-external-name'] = False
        roots.append(entry)
    if global_names:
        return {'version': 0, 'use-external-names': False, 'roots': roots}
    return {'version': 0, 'roots': roots}


def netcheck_members(layout):
    """The same DS labels identify C members and native storage aliases."""
    return layout.storage_members('gDwcNetCheckState', 124, {
        4: 'redirected', 24: 'httpParams', 52: 'authParams',
    })


def dwc_storage(mode, root, output):
    """Reconstruct the two native DWC work areas from the same DS assembly."""
    asm = root / 'lib/NitroDWC/asm'

    def bss(path):
        section = path.read_text().split('.bss', 1)[1]
        fields = re.findall(r'^(\w+):[^\n]*\n\s*\.space (\w+)', section, re.M)
        return {name: int(size, 0) for name, size in fields}

    # Timestamps keep their interior symbols. Only the control pointer widens.
    if mode == 'control':
        sizes = bss(asm / 'dwc_lib_rodata.s')
        start = list(sizes).index('gDwcServerTime')
        group = list(sizes.items())[start:start + 3]
        if [size for _, size in group] != [4, 8, 8] or bss(asm / 'dwc_lib_bss.s')['gDwcControl'] != 8:
            raise ValueError('DWC control or timestamp layout changed')
        lines = ['#include <nitro/rtc.h>', '#include <dwc/dwc_main_internal.h>', '#include <stddef.h>',
                 '__typeof__(gDwcControl) gDwcControl;', 'int gDwcGt2SocketError;',
                 '_Static_assert(sizeof(gDwcControl) == sizeof(void *), "native DWC pointer width");',
                 '_Static_assert(sizeof(gDwcGt2SocketError) == 4, "original socket-error word width");']
        for target, section, prefix in [('#ifdef _WIN32', '.ntrdata,"dw"', ''), ('#else', '__DATA,__data', '_')]:
            labels = [f'.section {section}', '.p2align 2']
            for name, size in group:
                labels += [f'.globl {prefix}{name}', f'{prefix}{name}: .space {size}']
            lines.extend([target, '__asm__(' + json.dumps('\n'.join(labels) + '\n') + ');'])
        lines.append('#endif')
    else:
        sizes = bss(root / 'asm/wifi_setup_data.s')
        # Result and reply live in the serialized packet records emitted by the
        # overlay adapter. Five other members are fields of native structures.
        names = list(sizes)
        embedded = set(names[names.index('gWifiSetupResult'):names.index('gWifiSetupOwnMacAddress')])
        embedded.update(('gWifiSetupWep64Record', 'gWifiSetupWep128Record', 'gWifiSetupFreeHook',
                         'gWifiSetupConnectApInfo', 'gWifiSetupConnectSetting'))
        for table in sorted(asm.glob('wifi_setup_*_bss.s')):
            sizes.update(bss(table))
        # The original headers leave these array bounds open. The DS element
        # width determines the count even when the native element is a pointer.
        arrays = dict.fromkeys(('ApSsid', 'CipherKey', 'CipherSeed', 'InputHoldFrames', 'JoinReply',
                                'LocalizedPath', 'TransferConfirm', 'TransferFailed'), 1)
        arrays.update(ExtendedRequest=4, OamTemplateFiles=4)
        lines = []
        for name, size in sorted(sizes.items()):
            if not name.startswith('gWifiSetup') or name in embedded:
                continue
            width = arrays.get(name.removeprefix('gWifiSetup'))
            if width:
                if size % width:
                    raise ValueError(f'Misaligned original array: {name}')
                lines.append(f'__typeof__({name}[0]) {name}[{size // width}];')
            else:
                lines.append(f'__typeof__({name}) {name};')
        if len(lines) != 87:
            raise ValueError('Unexpected number of Wi-Fi settings variables')
    write_if_changed(output, '\n'.join(lines) + '\n')


def record_archive():
    parser = path_parser(__doc__, 'game', 'include', 'generated-files', 'json',
                         'template', 'output', 'work', 'depfile')
    for name in ('clang', 'jsonproc', 'o2narc', 'sha1'):
        parser.add_argument('--' + name, required=True)
    parser.add_argument('--assembly', action='store_true')
    parser.add_argument('--padding')
    args = parser.parse_args(sys.argv[2:])

    args.work.mkdir(parents=True, exist_ok=True)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    translated = args.work / ('records.S' if args.assembly else 'records.c')
    obj = args.work / 'records.o'
    archive = args.work / 'records.narc'
    subprocess.run([args.jsonproc, args.json, args.template, translated], check=True)
    if args.assembly:
        # GNU-style ARM assemblers use @ for comments and % for symbol types.
        text = re.sub(r'(?m)^(\s*\.type\s+[^,\n]+,)\s*@object\b', r'\1%object', translated.read_text())
        translated.write_text(text)
        mode = ['-x', 'assembler-with-cpp', '-DPM_ASM', '-DSDK_ASM']
    else:
        # One pinned SDK header contains a declaration with implicit int.
        mode = ['-include', 'global.h', '-funsigned-char', '-fno-common', '-Wno-implicit-int']
    includes = [args.include, args.game / 'include', args.game / 'lib/include',
                args.game / 'lib/NitroSDK/include', args.game / 'files', args.generated_files]
    compiler = [args.clang, '--target=armv5te-none-eabi', '-DHEARTGOLD', '-DENGLISH',
                '-DSDK_ARM9', '-DSDK_4M', '-DSDK_TS']
    for path in includes:
        compiler.extend(['-I', str(path)])
    subprocess.run([*compiler, *mode, '-MMD', '-MF', args.depfile, '-MQ', args.output,
                    '-c', translated, '-o', obj], check=True)
    padding = ['-p', args.padding] if args.padding is not None else []
    subprocess.run([args.o2narc, obj, archive, '-n', *padding], check=True)
    digest = hashlib.sha1(archive.read_bytes()).hexdigest()
    if digest != args.sha1:
        raise ValueError(f'{args.output.name} produced {digest}, expected {args.sha1}')
    archive.replace(args.output)


def hash1_function(source, signature):
    token = signature + " {"
    if source.count(token) != 1:
        raise ValueError(f"Original Hash1 signature changed: {signature}")
    start = source.index(token)
    opening = source.index("{", start)
    depth = 0
    for pos in range(opening, len(source)):
        if source[pos] == "{":
            depth += 1
        elif source[pos] == "}":
            depth -= 1
            if depth == 0:
                return source[start:pos + 1]
    raise ValueError(f"Unterminated original function: {signature}")


def hash1_data_bytes(asm, first, following):
    a = first + ":\n"
    b = following + ":"
    if asm.count(a) != 1:
        raise ValueError(f"Missing or duplicate original symbol: {first}")
    chunk = asm.split(a, 1)[1].split(b, 1)[0]
    data = []
    for line in chunk.splitlines():
        if ".byte" in line:
            data.extend(int(x.strip(), 0)
                        for x in line.split(".byte", 1)[1].split(","))
    if any(not 0 <= x <= 255 for x in data):
        raise ValueError(f"Invalid original byte data: {first}")
    return data


def hash1_words(asm, first, following, count):
    raw = hash1_data_bytes(asm, first, following)
    if len(raw) != count * 4:
        raise ValueError(f"Unexpected original table size: {first}")
    return [
        int.from_bytes(bytes(raw[i:i+4]), "little")
        for i in range(0, len(raw), 4)
    ]


def hash1_generate(source, asm):
    macros_start = source.index("#define ROTATE_LEFT(")
    macros_end = source.index("// HmacCalc's view", macros_start)
    macros = source[macros_start:macros_end].rstrip()

    order = hash1_words(asm, "gDgtHash1MessageOrder", "gDgtHash1Constants", 48)
    constants = hash1_words(asm, "gDgtHash1Constants", "_02110E6C", 64)
    padding = hash1_data_bytes(asm, "gDgtHash1Padding", "gDgtHash1MessageOrder")

    if not padding or padding[0] != 0x80:
        raise ValueError("Original MD5 padding changed")
    if constants[0] != 0xD76AA478 or constants[-1] != 0xEB86D391:
        raise ValueError("Original MD5 constants changed")

    reset_sig = "void DGT_Hash1Reset(struct DGTHash1Context *context)"
    update_sig = (
        "void DGT_Hash1SetSource("
        "struct DGTHash1Context *context, u8 *input, u32 length)"
    )
    digest_sig = (
        "void DGT_Hash1GetDigest_R("
        "u8 *digest, struct DGTHash1Context *context)"
    )
    block_sig = "void ProcessBlock(struct DGTHash1Context *context)"

    reset = hash1_function(source, reset_sig)
    update = hash1_function(source, update_sig).replace(
        update_sig,
        "static void HG_DGT_Hash1SetSource32("
        "struct DGTHash1Context *context, const void *input, u32 length)",
        1,
    )
    digest = hash1_function(source, digest_sig).replace(
        digest_sig,
        "void DGT_Hash1GetDigest_R("
        "void *digest, struct DGTHash1Context *context)",
        1,
    )
    block = hash1_function(source, block_sig).replace(
        block_sig, "static " + block_sig, 1
    )

    def table(name, values):
        entries = ",\n    ".join(
            ", ".join(f"0x{x:08x}" for x in values[i:i+8])
            for i in range(0, len(values), 8)
        )
        return f"static const u32 {name}[] = {{\n    {entries}\n}};"

    wrapper = """
void DGT_Hash1SetSource(
    DGTHash1Context *context, const void *input, unsigned long length)
{
    const u8 *bytes = input;
    while (length > 0xffffffffUL) {
        HG_DGT_Hash1SetSource32(context, bytes, 0xffffffffU);
        bytes += 0xffffffffU;
        length -= 0xffffffffUL;
    }
    HG_DGT_Hash1SetSource32(context, bytes, (u32)length);
}
""".strip()

    parts = [
        "/* Generated from pinned original HeartGold sources. */",
        "#include <nitro.h>",
        '#include <nitro/dgt/dgt.h>',
        "_Static_assert(sizeof(DGTHash1Context) == 88, "
        '"Original Hash1 context layout");',
        macros,
        "static const u8 gDgtHash1Padding[] = {0x80};",
        table("gDgtHash1MessageOrder", order),
        table("gDgtHash1Constants", constants),
        "static void ProcessBlock(struct DGTHash1Context *context);",
        reset, update, wrapper, digest, block,
    ]
    return "\n\n".join(parts) + "\n"


MI_FUNCTIONS={
    'MIi_CpuClear16':['uint16_t','uint32_t','uint32_t'],
    'MIi_CpuClear32':['uint32_t']*3,
    'MIi_CpuClearFast':['uint32_t']*3,
    'MIi_CpuCopy16':['uint32_t']*3,
    'MIi_CpuCopy32':['uint32_t']*3,
    'MI_CpuFill8':['uint32_t','uint8_t','uint32_t'],
    'MI_CpuCopy8':['uint32_t']*3,
}


def mi_translate(text, source, *, native=False):
    """Lower the pinned Nitro MI routines with either guest or native memory.

    A native fill keeps r1 as an offset from the full-width destination.
    Widen the cursor and end comparisons so a trailing partial word and a
    carry across the 32-bit boundary follow the SDK's word-store semantics.
    """
    if source.name!='mi_memory.c' or hashlib.sha256(text.encode()).hexdigest()!='7bfc34240ca43ec5c45773a7dad14547b0bb38fe7638c055a0f735e0aa0eb592':
        raise ValueError('original MI source changed')
    output = [] if native else ['/* Direct original MI instruction translation. Generated; MIT. */', '#include "guest32/guest32.h"']
    def transfer(load, reg, address, width):
        if native:
            if load or width != 4:
                raise ValueError('Expected a word store in native MI clear')
            return f'dest[({address}) / 4] = (uint32_t){reg};'
        if load:
            return f'{reg} = g32_load_ram(ram, {address}, {width}, 1);'
        return f'g32_store_ram(ram, {address}, {reg}, {width}, 1);'

    for name, types in MI_FUNCTIONS.items():
        if native and name != 'MIi_CpuClearFast':
            continue
        body=re.search(r'asm void '+name+r'\([^\n]*\) \{\n(.*?)\n\}',text,re.S)
        if not body:raise ValueError('original MI function missing: '+name)
        if native:
            output.extend(['#include <stdint.h>',
                           'void MIi_CpuClearFast(uint32_t a0, void *destination, uint32_t a2) {',
                           'uint32_t *dest = destination;', 'uint64_t a1 = 0;'])
        else:
            args = ','.join(f'{ty} a{i}' for i, ty in enumerate(types))
            output.append('void guest32_' + name + '(void *ram,' + args + '){')
        registers = ','.join(f'r{i}=' + (f'a{i}' if i < 3 else '0') for i in range(13))
        output.append(('uint64_t ' if native else 'uint32_t ') + registers + ';')
        output.append('int zero=0,carry=0,less=0; (void)zero;(void)carry;(void)less;')
        def value(s):
            s=s.strip()
            if re.fullmatch(r'r(?:[0-9]|1[0-2])',s):return s
            if re.fullmatch(r'#(?:0x[0-9a-f]+|[0-9]+)',s):return s[1:]+'u'
            raise ValueError('unsupported MI operand: '+s)
        def operand(parts):
            if len(parts)==1:return value(parts[0])
            if len(parts)!=2:raise ValueError('MI shifted operand')
            m=re.fullmatch(r'(lsl|lsr) #(0x[0-9a-f]+|[0-9]+)',parts[1])
            if not m or not 0<int(m[2],0)<32:raise ValueError('MI shift')
            return '('+value(parts[0])+(' << ' if m[1]=='lsl' else ' >> ')+m[2]+')'
        for raw in body[1].splitlines():
            line=raw.strip()
            if not line:continue
            if line.startswith('@') and line.endswith(':'):
                output.append(line[1:]);continue
            op,_,args=line.partition(' ')
            if op in ('b','beq','bne','bcc','bcs','blt'):
                if not re.fullmatch(r'@L[0-9A-F]+',args):raise ValueError('MI branch target')
                condition={'b':'1','beq':'zero','bne':'!zero','bcc':'!carry','bcs':'carry','blt':'less'}[op]
                statement='if('+condition+')goto '+args[1:]+';'
            elif op=='bx' and args=='lr':statement='return;'
            elif (op,args) in [('stmdb','sp!, {r4, r5, r6, r7, r8, r9}'),('ldmia','sp!, {r4, r5, r6, r7, r8, r9}')]:
                statement='/* Native C ABI preserves the original callee-saved registers. */'
            elif op in ('ldmia','stmia'):
                m=re.fullmatch(r'(r\d+)!, \{(r\d+(?:, r\d+)*)\}',args)
                if not m:raise ValueError('MI multiple transfer')
                base,registers=m[1],m[2].split(', ')
                if base in registers:raise ValueError('MI transfer base in list')
                statements=[]
                for i,reg in enumerate(registers):
                    address=base+'+'+str(4*i)+'u'
                    statements.append(transfer(op == 'ldmia', reg, address, 4))
                statement=('\n' if native else '').join(statements)+base+'+='+str(4*len(registers))+'u;'
            elif op in ('ldr','ldrh','str','strh'):
                m=re.fullmatch(r'(r\d+), \[(r\d+)(?:, (#[^-\]]+|#-\d+|r\d+))?\](?:, #(\d+))?',args)
                if not m:raise ValueError('MI memory operand: '+line)
                reg,base,offset,post=m.groups();address=base
                if offset:address+='-'+offset[2:]+'u' if offset.startswith('#-') else '+'+value(offset)
                width=2 if op.endswith('h') else 4
                statement = transfer(op.startswith('ldr'), reg, address, width)
                if post:statement+=base+'+='+post+'u;'
            else:
                parts=args.split(', ')
                if op=='cmp':
                    if len(parts)!=2:raise ValueError('MI compare')
                    x,y=map(value,parts)
                    signed = 'int64_t' if native else 'int32_t'
                    statement = f'zero=({x}=={y});carry=({x}>={y});less=(({signed}){x}<({signed}){y});'
                elif op=='tst':statement='zero=(('+value(parts[0])+'&'+operand(parts[1:])+')==0);'
                elif op=='mov':statement=value(parts[0])+'='+operand(parts[1:])+';'
                elif op in ('add','sub','subs','and','orr','eor','bic','bics'):
                    dest,x=value(parts[0]),value(parts[1]);y=operand(parts[2:])
                    symbol={'add':'+','sub':'-','subs':'-','and':'&','orr':'|','eor':'^','bic':'&~','bics':'&~'}[op]
                    statement=('carry=('+x+'>=('+y+'));' if op=='subs' else '')+dest+'='+x+symbol+'('+y+');'
                    if op in ('subs','bics'):statement+='zero=('+dest+'==0);'
                else:raise ValueError('unsupported original MI instruction: '+line)
            output.append(statement+' /* '+line.replace('*/','')+' */')
        output.append('}')
    return '\n'.join(output)+'\n'


def coordinated_runtime_source(relative, original):
    """One deterministic native output for each original MSL input."""
    from assembly import parse
    if hashlib.sha256(original.encode()).hexdigest() != load_catalogue(SDK_RECIPES)['runtime_inputs'][relative]:
        raise ValueError("Original MSL source changed: " + relative)
    prefix = '#define HG_MSL_INTERNAL\n#include "ntr_native.h"\n#include <errno.h>\n'
    if relative.endswith("msl_assert_data.s"):
        # The .text suffix describes an ARM exception entry, not string data.
        block, = parse(relative, original.split('.text', 1)[0])
        literal, alignment = block.items
        if not block.public or literal.kind != 'bytes' or literal.value[-1] or alignment.kind != 'align':
            raise ValueError('Original MSL assertion literal changed')
        return f'_Alignas({alignment.value}) const char {block.symbol}[] = {json.dumps(literal.value[:-1].decode("ascii"))};\n'
    if relative.endswith("MSL_Common_ctype.s"):
        tables = {b.symbol: b.items for b in parse(relative, original)}
        code = prefix
        for name, width in (("__msl_digit", 2), ("__upper_mapC", 1), ("__lower_mapC", 1)):
            items = tables[name]
            if len(items) != 128 or any(i.kind != 'bytes' or i.width != width for i in items):
                raise ValueError("MSL ctype table layout changed")
            values = ','.join(str(int.from_bytes(i.value, 'little')) for i in items)
            code += f'const u{width * 8} {name}[128] = {{{values}}};\n'
    elif relative.endswith("msl_strtoul_core.c"):
        core = original[original.index("u32 __strtoul(int base"):]
        # Define the original invalid-base path's otherwise uninitialized c.
        code = prefix + core.replace("    int c;", "    int c = -1;")
    elif relative.endswith("msl_scanf_string_read.c"):
        code = prefix + original[original.index("#define CURSOR"):]
    elif relative.endswith("msl_strtoul.c"):
        code = prefix + original[original.index("u32 strtoul(const char *str"):]
        code = code.replace("u32 strtoul(", "u32 NTR_StrToU32(")
    elif relative.endswith("msl_qsort.c"):
        code = prefix + original[original.index("void qsort("):].replace("qsort(", "NTR_QSort(")
    else:
        raise ValueError("Unknown MSL input: " + relative)
    for old, new in (("__strtoul", "NTR_ParseCore"), ("__StringRead", "NTR_StringRead"),
                     ("__msl_digit", "NTR_Digit")):
        code = code.replace(old, new)
    if relative.endswith("MSL_Common_ctype.s"):
        # One source-derived table, two ABI names at the same address.
        # The resident native runtime uses NTR_Digit, while original
        # HTTP overlay members still import __msl_digit.
        code += ('\n#ifdef _WIN32\n__asm__(".globl __msl_digit\\n.set __msl_digit, NTR_Digit");\n'
                 '#else\n__asm__(".globl ___msl_digit\\n.set ___msl_digit, _NTR_Digit");\n#endif\n')
    return code


def native_storage(text, source, coff=False):
    storage = load_catalogue(SDK_RECIPES)['storage']
    if hashlib.sha256(text.encode()).hexdigest() != storage['STORAGE_HASHES'][source.name]:
        raise ValueError("Original BSS ownership changed: " + source.name)
    images = image_manifest(source.parents[2] / 'main.lsf')
    member = f'lib/asm/{source.stem}.o'
    membership = [(image['kind'], image['name']) for image in images.values()
                  for obj in image['objects'] if obj == member]
    if membership != [("Static", "main")]:
        raise ValueError("Storage object absent from original static main image")
    owners = storage['STORAGE'][source.name].split()
    labels = set(re.findall(r"^(\w+):(?:[ \t]*;[^\n]*)?\n\s*\.space 0x[0-9A-Fa-f]+", text, re.M))
    voice = source.name.startswith('vct_')
    if voice:
        directory = 'vct'
        includes = ('vct_decoder_internal', 'vct_ssp_internal')
        headers = (*includes, 'vct_session')
    else:
        directory = 'nnsys'
        includes = ('snd_arc_strm_internal', 'g2d_renderer_internal', 'g3d_anm_mat_internal')
        headers = (*includes, 'snd_internal', 'snd_arc_internal', 'g2d_internal', 'g3d_render_internal', 'g3d_util_internal')
    root = source.parents[1] / 'include' / directory
    declarations = '\n'.join((root / (name + '.h')).read_text() for name in headers)
    result = '#include <stddef.h>\n' + ''.join(f'#include <{directory}/{name}.h>\n' for name in includes)
    for name in owners:
        if name not in labels:
            raise ValueError("Missing original storage label: " + name)
        matches = re.findall(r"^extern ([^;\n]*\b" + re.escape(name)
                             + r"(?:\[[^\]]*\])?);", declarations, re.M)
        if name == 'gRendererWork': matches = ['G2dRendererWork gRendererWork']
        if len(matches) != 1:
            raise ValueError("Ambiguous original storage declaration: " + name)
        result += matches[0] + ";\n"
    aliases = [(name, spec) for name, spec in storage['STORAGE_ALIASES'].items() if spec[0] in owners]
    if '__vct' in labels:
        aliases.append(('hg_vct_arena_end', ('gVctControl', 'Control', None)))
    # Clang substitutes the compiler's offsetof constant into assembly. No ARM32
    # or hand-maintained numerical offsets enter Mach-O .set expressions.
    result += '__attribute__((used)) static void hg_storage_aliases(void) {\n'
    for name, (owner, ctype, member) in aliases:
        if member is not None and name not in labels:
            raise ValueError("Missing original member label: " + name)
        offset = (f'sizeof({ctype})' if member is None else
                  f'offsetof({ctype}, {member})' if not member.startswith('[') else
                  f'(sizeof(OamManagerBuffer) * {member[1]} + offsetof(OamManagerBuffer, {member[4:]}))')
        if name=='gRendererWorkB00': offset += ' - offsetof(G2dRendererWorkB00, cellAnimIndex)'
        prefix = '' if coff else '_'
        result += (f'    __asm__ volatile(".globl {prefix}{name}\\n.set {prefix}{name}, {prefix}{owner} + %c0"'
                   f' : : "i"({offset}));\n')
    result += '}\n'
    if voice:
        return result
    for view in ("U16", "U32", "U8"):
        result += (f'_Static_assert(sizeof(SndPlayerInfo{view}View) == sizeof(SndPlayerInfo), '
                   '"Native player alias stride");\n')
    return result

def nnsys_remaining_data(text, coff=False):
    """Original main-owned scalar bytes and typed native dispatch/state records."""
    if hashlib.sha256(text.encode()).hexdigest() != '3976c18c03c1220c664dfc2a8ee353cbf9966252ef82efe76e9a7cc28c9983f7':
        raise ValueError('Original NitroSystem initializer data changed')
    blocks = {}
    current = None
    for line in text.splitlines():
        label = re.fullmatch(r'(\w+):', line)
        if label:
            current = label[1]; blocks[current] = []
        elif current and re.match(r'\s*\.(byte|word) ', line):
            blocks[current].append(line.strip())
    def words(name):
        return [v.strip() for line in blocks[name] for v in line.removeprefix('.word ').split(',')
                if line.startswith('.word ')]
    result = ('#include <stddef.h>\n#include <nnsys/fnd_internal.h>\n'
              '#include <nnsys/g2d_renderer_internal.h>\n#include <nnsys/g3d_internal.h>\n'
              '#include <nnsys/g3d_anm_internal.h>\n')
    def table(name, declaration, entries=None):
        nonlocal result
        values = words(name) if entries is None else entries
        result += declaration + ' = {' + ','.join('NULL' if v in ('0','0x00000000') else v for v in values) + '};\n'
    # All of these records contain only fixed-width numeric values. Preserve
    # their entire original bytes and member-label adjacency, including unused
    # tails and the billboard command blocks spanning labelled submatrices.
    numeric = '''gLnkTexVramSlotTable gG2dSoftSpriteCameraUp gG2dSoftSpriteCameraTarget
gObjHeights gObjWidths gCellTransferDstTypes gObjColorModeTexFmts gTexSizeInChars
gObjTexSizeS gObjTexSizeT gRndCoreIdentityMtx gCharShiftTable gObjShapeSizeAttrs
gMatColorMasks gPivotMtxIndices gJntAnmPivotMtxIndices gFrmTexVramRegions
gFrmTexVramRegion1 gFrmTexVramRegion2 _02110998 _021109B0
gRendererContext gRendererTranslationMtx gOamSoftEmuAutoZOffsetStep gAnmObjInitFuncCount
gTexGenTexImageCmds gPrjMapTexImageParam gEnvMapTexImageParam gPrjMapTexMtx
gBillboardCmd gBillboardCmdParams gBillboardMtx gBillboardTrans gBillboardScale
gBillboardYCmd gBillboardYCmdParams gBillboardYMtx gBillboardYTrans gBillboardYScale'''.split()
    public = set(re.findall(r'\.public\s+(\w+)', text))
    readonly = '.section .rdata,"dr"' if coff else '.section __DATA,__const'
    writable = '.data' if coff else '.section __DATA,__data'
    prefix = '' if coff else '_'
    assembly = [readonly, '.p2align 2']
    member_labels = set('''gFrmTexVramRegion1 gFrmTexVramRegion2 _02110998 _021109B0
gRendererTranslationMtx gPrjMapTexImageParam gEnvMapTexImageParam
gBillboardCmdParams gBillboardMtx gBillboardTrans gBillboardScale
gBillboardYCmdParams gBillboardYMtx gBillboardYTrans gBillboardYScale'''.split())
    for name in numeric:
        if any(not line.startswith('.byte ') for line in blocks[name]):
            raise ValueError('Numeric record gained a pointer: '+name)
        if name in {'gFrmTexVramRegions','gRendererContext','gTexGenTexImageCmds','gBillboardCmd','gBillboardYCmd'}:
            assembly += [writable, '.p2align 2']
        if name in public: assembly.append('.globl '+prefix+name)
        if name in member_labels and not coff: assembly.append('.alt_entry '+prefix+name)
        assembly += [prefix+name+':',*blocks[name]]
    import json
    result += '__asm__('+json.dumps('\n'.join(assembly)+'\n')+');\n'
    result += 'u16 gFrmTexVramSlotCount;\nFrmPlttVramManager gFrmPlttVramManager;\n'
    # Original four callbacks are two consecutive allocator records.
    allocators = words('gFndExpHeapAllocatorFunc')
    if len(allocators)!=4: raise ValueError('Allocator records changed')
    result += ('const NNSFndAllocatorFunc gFndExpHeapAllocatorFunc[2] = {{'+
               ','.join(allocators[:2])+'},{'+','.join(allocators[2:])+'}};\n')
    table('gVramTransferFuncTable', 'void (*const gVramTransferFuncTable[NNS_GFD_DST_MAX])(void *,u32,u32)')
    table('gOamLoadFuncs', 'OamLoadFunc gOamLoadFuncs[5]')
    for name,ctype in [('gAnmCalcFuncNsBva','G3dFuncAnmVis'),('gAnmCalcFuncNsBca','G3dFuncAnmJnt'),
                       ('gAnmCalcFuncNsBtp','G3dFuncAnmMat'),('gAnmCalcFuncNsBma','G3dFuncAnmMat'),
                       ('gAnmBlendVisDefault','NNSG3dFuncAnmBlendVis'),
                       ('gAnmBlendJntDefault','NNSG3dFuncAnmBlendJnt'),
                       ('gAnmBlendMatDefault','NNSG3dFuncAnmBlendMat')]:
        result += ctype+' '+name+' = '+words(name)[0]+';\n'
    for name,decl in [('gSendJointSRTFuncs','G3dFuncSendJointSRT gSendJointSRTFuncs[3]'),
                       ('gGetJointScaleFuncs','G3dFuncGetJointScale gGetJointScaleFuncs[3]'),
                       ('gSbcFuncs','void (*gSbcFuncs[32])(G3dRS *,u32)'),
                       ('gSbcMatFuncs','void (*gSbcMatFuncs[4])(G3dRS *,u32,const G3dResMatData *,u32)'),
                       ('gSbcShpFuncs','void (*gSbcShpFuncs[4])(G3dRS *,u32,const G3dResShpData *,u32)')]:
        if name in {'gSbcMatFuncs','gSbcShpFuncs'}:
            if blocks[name][1] != '.byte '+', '.join(['0x00']*12):
                raise ValueError('SBC NULL callbacks changed')
            table(name,decl,words(name)+['0']*3)
        else: table(name,decl)
    entries = []
    # The first category label and first-function label alias one table. Recover
    # all category bytes and authentic callbacks; ten original slots, five used.
    category = blocks['gAnmObjInitFuncs'][0]
    lines = blocks['gAnmObjInitFuncsFirstFunc']
    for i in range(5):
        raw = [int(v.strip(),0) for v in category.removeprefix('.byte ').split(',')]
        target = lines[i*2].removeprefix('.word ')
        entries.append('{%d,%d,%d,%s}' % (raw[0],raw[1],raw[2]|raw[3]<<8,target))
        if i<4: category = lines[i*2+1]
    result += 'G3dAnmObjInitEntry gAnmObjInitFuncs[10] = {'+','.join(entries)+'};\n'
    # SearchNormal aliases the final five elements of one seven-pointer array.
    # The original setter intentionally indexes through Search4x4[2..6].
    result += ('extern FrmTexVramRegion gFrmTexVramRegions[5];\n'
               'extern FrmTexVramRegion gFrmTexVramRegion1,gFrmTexVramRegion2;\n'
               'FrmTexVramRegion *gFrmTexVramSearch4x4[7] = {\n')
    indices = {'gFrmTexVramRegions':0,'gFrmTexVramRegion1':1,'gFrmTexVramRegion2':2,'_02110998':3,'_021109B0':4}
    result += ','.join('&gFrmTexVramRegions[%d]' % indices[n] for n in
                       words('gFrmTexVramSearch4x4')+words('gFrmTexVramSearchNormal'))+'};\n'
    result += '''__attribute__((used)) static void hg_nnsys_data_aliases(void) {
    __asm__ volatile(".globl _gAnmObjInitFuncsFirstFunc\\n.set _gAnmObjInitFuncsFirstFunc,_gAnmObjInitFuncs+%c0" : : "i"(offsetof(G3dAnmObjInitEntry,func)));
    __asm__ volatile(".globl _gFrmTexVramSearchNormal\\n.set _gFrmTexVramSearchNormal,_gFrmTexVramSearch4x4+%c0" : : "i"(2*sizeof(void *)));
}
_Static_assert(sizeof(G3dAnmObjInitEntry)==16,"native animation init stride");
_Static_assert(sizeof(FrmTexVramRegion)==24,"fixed VRAM numeric record");
_Static_assert(sizeof(G2dRendererContext)==32,"numeric renderer context and matrix");
'''
    if coff:
        result = re.sub(r'(?<=[ ,])_(?=g(?:AnmObjInitFuncs|FrmTexVramSearch))', '', result)
    return result

def sdk_data(kind, text, source):
    if kind in ('native-card-spi-storage', 'coff-card-spi-storage'):
        if hashlib.sha256(text.encode()).hexdigest() != '5677a289072e2d843d96b1707a892efb0b78c0ea079585db9a996fd2193df9c7':
            raise ValueError('Original CARD SPI storage changed')
        result = '''#include <nitro.h>
#include <nitro/card/card_spi_wait_internal.h>
CardSpiWait gCardSpiWait;
u8 gCardSpiCommand[0xBC];
u8 gCardSpiWriteCommand[0xC8];
u16 gCardSpiLockId = 0xFFFD;
_Static_assert(__builtin_offsetof(CardSpiWait,transfer.active) == 8, "native transfer alias");
_Static_assert(__builtin_offsetof(CardSpiWait,transfer.input) == 8 + __builtin_offsetof(CardSpiTransfer,input), "shared input");
_Static_assert(__builtin_offsetof(CardSpiWait,transfer.output) == 8 + __builtin_offsetof(CardSpiTransfer,output), "shared output");
_Static_assert(sizeof(CardSpiWait) == 8 + sizeof(CardSpiTransfer), "shared transfer extent");
__attribute__((used)) static void hg_card_spi_transfer_alias(void) {
    __asm__ volatile(".globl _gCardSpiTransfer\\n.set _gCardSpiTransfer,_gCardSpiWait+%c0" : : "i"(__builtin_offsetof(CardSpiWait,transfer.active)));
}
'''
        return result.replace('_gCardSpi', 'gCardSpi') if kind.startswith('coff') else result

    if kind == "guest-mi-memory":
        return mi_translate(text, source)
    if kind in ("native-storage", "coff-storage"):
        return native_storage(text, source, coff=kind == "coff-storage")
    if kind in ("g3-probe-tables", "g3-coff-tables"):
        # Native callback storage, not a widening of any serialized DS format.
        if source.name != "nnsys_data.s":
            raise ValueError("Unexpected G3 table source")
        checks = {
            "gSendTexSRTFuncs": "e5cc7f1c10901b32348b14127d509b202d65c7dc799480fa4a8280f86e95c726",
            "gTexMtxCalcFuncsMaya": "2406a076c144afc0a12a542f4f4e616d9f79e41e97903b9ab65a4f63f98188b1",
            "gTexMtxCalcFuncs3dsMax": "99d53c421528208c37ef65047a3e027b089f34d2f186fe256963a731f6da9803",
            "gTexMtxCalcFuncsXsi": "ad2a7a3edc79bed31c808428e684825cc3c83e43b11d01c66b2a49a7893f1ad6",
        }
        result = '#include <nnsys/g3d_anm_mat_internal.h>\n#include <nnsys/gfd_internal.h>\n'
        # Original main-owned runtime callback storage. Preserve Nintendo's
        # initial failure providers until an original VRAM manager installs its
        # own callbacks; these are native pointers, not serialized DS words.
        for name, ctype, provider in (
            ("NNS_GfdDefaultFuncAllocTexVram", "NNSGfdFuncAllocTexVram", "AllocTexVram_"),
            ("NNS_GfdDefaultFuncFreeTexVram", "NNSGfdFuncFreeTexVram", "FreeTexVram_"),
            ("NNS_GfdDefaultFuncAllocPlttVram", "NNSGfdFuncAllocPlttVram", "AllocPlttVram_"),
            ("NNS_GfdDefaultFuncFreePlttVram", "NNSGfdFuncFreePlttVram", "FreePlttVram_"),
        ):
            original = name + ':\n\t.word ' + provider + '\n'
            if text.count(original) != 1:
                raise ValueError("Original GFD callback initializer changed: " + name)
            result += f'{ctype} {name} = {provider};\n'
        # The original table declares const input, but XSI fills unused fields.
        # Its caller supplies mutable stack storage. Keep that behavior through
        # a type-correct native thunk rather than an incompatible indirect call.
        result += ('static void send_xsi(const G3dMatAnmResult *p) {\n'
                   '    NNSi_G3dSendTexSRTXsi((G3dMatAnmResult *)p);\n}\n')
        for name, digest in checks.items():
            matches = re.findall(r"^" + name + r":\n((?:\s*\.word [A-Za-z0-9_]+\n)+)", text, re.M)
            if len(matches) != 1 or hashlib.sha256(matches[0].encode()).hexdigest() != digest:
                raise ValueError("Original G3 dispatch table changed: " + name)
            entries = re.findall(r"\.word (\w+)", matches[0])
            ctype = "G3dFuncSendTexSRT" if name == "gSendTexSRTFuncs" else "G3dFuncTexMtxCalc"
            result += f'{ctype} {name}[{len(entries)}] = {{\n'
            result += ''.join('    ' + ('send_xsi' if e == 'NNSi_G3dSendTexSRTXsi' else e) + ',\n' for e in entries)
            result += '};\n'
        return (result + '\n#ifdef HG_NATIVE_NNSYS_DATA\n'
                + nnsys_remaining_data(text, coff=kind == "g3-coff-tables") + '\n#endif\n')
    raise ValueError('Unknown SDK adaptation kind: ' + kind)


def generate(root, name):
    source = (root / name).resolve()
    source.relative_to(root.resolve())
    text = source.read_text()
    if name == 'lib/NitroSDK/src/dgt_hash.c':
        return hash1_generate(text, (root / 'lib/asm/nitro_sdk_data.s').read_text())
    result = (mi_translate(text, source, native=True) if name == 'lib/NitroSDK/src/mi/mi_memory.c'
              else middleware_source(name, text))
    return f'#line 1 {json.dumps(str(source), ensure_ascii=False)}\n' + result


def catalogue_source(catalogue_path, kind, path):
    catalogue = load_catalogue(catalogue_path)
    if kind in catalogue.get('dwc', {}):
        catalogue = catalogue['dwc']
    else:
        catalogue = catalogue.get('nitro', catalogue)
    source = path.read_text()
    if kind == 'fs-overlay':
        # The cartridge variant builds on the resident loader's record decoder.
        source = apply_patch_record('fs-overlay-resident', source, catalogue['fs-overlay-resident'])
    return apply_patch_record(kind, source, catalogue[kind])


WINDOWS_WIFI = (
    'src/wifi_setup/wifi_setup_screens.c',
    'src/wifi_setup/wifi_setup_settings.c',
    'src/wifi_setup/wifi_setup_error_screen.c',
)


def windows_wifi(relative, text):
    # Win64 swprintf takes a size_t count, unlike the original 32-bit declaration.
    if relative not in WINDOWS_WIFI:
        raise ValueError(f'Unexpected Wi-Fi setup source: {relative}')
    text, count = re.subn(r'^extern int swprintf\([^\n]+\);$', '#include <wchar.h>', text, flags=re.M)
    if count != 1:
        raise ValueError(f'Expected one swprintf declaration in {relative}, found {count}')
    return text


def sdk_source(root, path, job):
    kind = job['kind']
    if 'catalogue' not in job and kind != 'middleware' and not kind.startswith('windows-wifi:'):
        text = path.read_text()
        data = (coordinated_runtime_source(path.relative_to(root).as_posix(), text)
                if kind == 'coordinated-msl' else sdk_data(kind, text, path))
        return f'#line 1 {json.dumps(str(path), ensure_ascii=False)}\n' + data
    if kind == 'middleware':
        return generate(root, path.relative_to(root).as_posix())
    if kind.startswith('windows-wifi:'):
        name = kind.removeprefix('windows-wifi:')
        text = catalogue_source(Path(job['catalogue']), name, path) if name else path.read_text()
        return windows_wifi(path.relative_to(root).as_posix(), text)
    return catalogue_source(Path(job['catalogue']), kind, path)


def generate_middleware():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('name')
    parser.add_argument('output', type=Path)
    args = parser.parse_args(sys.argv[2:])
    if args.output.resolve().is_relative_to(args.root.resolve()):
        parser.error('Generated files must stay outside the original source tree')
    write_if_changed(args.output, generate(args.root, args.name))


def dispatch(default=None, **commands):
    """Route existing --task commands while preserving each command's arguments."""
    name = default
    if sys.argv[1:2] == ['--task']:
        name = sys.argv[2] if len(sys.argv) > 2 else None
        del sys.argv[1:3]
    if name not in commands:
        raise SystemExit('Expected --task followed by one of ' + ', '.join(commands))
    commands[name]()


def shader_header(output, *binaries):
    """Embed whole Metal libraries and little-endian SPIR-V words with native alignment."""
    rows = ['#pragma once', '#include <stdint.h>']
    for path in binaries:
        data = path.read_bytes()
        if path.suffix == '.metallib' and data.startswith(b'MTLB'):
            rows.append('static const unsigned char hg_metal_library[] = {')
            rows.extend(','.join(f'0x{x:02x}' for x in data[i:i+16]) + ',' for i in range(0, len(data), 16))
        elif path.suffix == '.spv' and data[:4] == b'\x03\x02\x23\x07' and len(data) % 4 == 0:
            rows.append(f'static const uint32_t {path.stem}[] = {{')
            words = struct.unpack(f'<{len(data)//4}I', data)
            rows.extend(','.join(f'0x{x:08x}' for x in words[i:i+8]) + ',' for i in range(0, len(words), 8))
        else:
            raise ValueError(f'Invalid shader binary: {path}')
        rows.append('};')
    write_if_changed(output, '\n'.join(rows) + '\n')


def main():
    if sys.argv[1:2] == ['--batch']:
        from compilation import source_batch
        del sys.argv[1]
        return source_batch(sdk_source)
    if sys.argv[1:2] == ["--shaders"]:
        return shader_header(*map(Path, sys.argv[2:]))
    if sys.argv[1:2] == ["--middleware"]:
        return generate_middleware()
    if sys.argv[1:2] == ["--verify"]:
        return verify_overlays()
    if sys.argv[1:2] == ["--storage"]:
        return dwc_storage(sys.argv[2], Path(sys.argv[3]), Path(sys.argv[4]))
    if sys.argv[1:2] == ["--audit"]:
        parser = argparse.ArgumentParser(description="Inventory the pinned DS link manifest and source files")
        parser.add_argument("--audit", type=Path, required=True)
        parser.add_argument("--output", type=Path, required=True)
        args = parser.parse_args()
        write_if_changed(args.output, json.dumps(census(args.audit), indent=2) + "\n")
        return
    if sys.argv[1:2] == ["--archive"]:
        return record_archive()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--catalogue', type=Path, default=SDK_RECIPES)
    parser.add_argument('--kind', required=True)
    parser.add_argument('--input', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.input.resolve() == args.output.resolve():
        parser.error('Generated output must not overwrite source')
    write_if_changed(args.output, catalogue_source(args.catalogue, args.kind, args.input))


if __name__ == '__main__':
    main()
