"""Strict data-only assembly IR. Pointer widths require explicit ABI metadata.

Parsing never interprets a symbolic word as a native pointer automatically.
All source offsets and aliases are retained until a reviewed layout is applied.
"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import ast
from native_image_graph import read_catalogue
from dataclasses import dataclass, field
import re


@dataclass
class Item:
    kind: str
    value: object
    width: int = 0
    line: int = 0


@dataclass
class Block:
    symbol: str
    section: str
    line: int
    items: list = field(default_factory=list)
    public: bool = False
    before_alignment: int = 1


def integer(value, names=None):
    value = value.strip()
    # Literal data dominates original assembly. Avoid constructing an AST for
    # each byte/word; expressions still use the same checked evaluator below.
    if re.fullmatch(r'[+-]?(?:0[xX][0-9a-fA-F]+|[1-9][0-9]*|0+)', value):
        return int(value, 0)
    import operator
    operators = {ast.Add:operator.add, ast.Sub:operator.sub, ast.Mult:operator.mul, ast.BitOr:operator.or_,
                 ast.BitAnd:operator.and_, ast.LShift:operator.lshift, ast.RShift:operator.rshift}
    def visit(node):
        if isinstance(node, ast.Name) and names is not None and node.id in names:
            return names[node.id]
        if isinstance(node, ast.Constant) and type(node.value) is int:
            return node.value
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd, ast.Invert)):
            return {ast.USub:operator.neg, ast.UAdd:operator.pos, ast.Invert:operator.invert}[type(node.op)](visit(node.operand))
        if isinstance(node, ast.BinOp) and type(node.op) in operators:
            return operators[type(node.op)](visit(node.left), visit(node.right))
        raise ValueError('not an integer constant expression: '+value)
    try:
        return visit(ast.parse(value, mode='eval').body)
    except SyntaxError as error:
        raise ValueError('invalid expression: '+value) from error


def expand_local_data_macros(text):
    """Expand only source-local, positional, data-directive macros.

    No includes, conditionals, recursion, token concatenation or instructions
    are interpreted here. Unsupported assembler languages remain blockers.
    """
    macros, output, current = {}, [], None
    for raw in text.splitlines():
        line=raw.split('//',1)[0].strip()
        match=re.fullmatch(r'\.macro\s+(\w+)(?:\s+(.+))?',line)
        if match:
            if current: raise ValueError('nested local macro definition')
            name,args=match.groups()
            params=[p.strip() for p in args.split(',')] if args else []
            if name in macros or len(params)!=len(set(params)) or any(not re.fullmatch(r'\w+',p) for p in params):
                raise ValueError('unsupported local macro declaration')
            current=(name,params,[])
            output.append('');continue
        if line=='.endm':
            if not current: raise ValueError('unmatched .endm')
            macros[current[0]]=current[1:];current=None
            output.append('');continue
        if current:
            if line and not re.match(r'^\.(?:word|long|byte|short|hword|space|zero|skip|balign|p2align)\b',line):
                raise ValueError('unsupported local macro body: '+line)
            current[2].append(line);output.append('');continue
        # Assembler sources can use tabs between opcode and operands.
        parts=line.split(None,1)
        name=parts[0] if parts else '';args=parts[1] if len(parts)>1 else ''
        if name not in macros:
            output.append(raw);continue
        params,body=macros[name]
        values=[v.strip() for v in args.split(',')] if args else []
        if len(values)!=len(params):raise ValueError('local macro argument count: '+name)
        mapping=dict(zip(params,values))
        def substitute(match):
            if match[1] not in mapping:raise ValueError('unknown local macro parameter')
            return mapping[match[1]]
        expanded=[re.sub(r'\\(\w+)',substitute,entry) for entry in body]
        if any('\\' in entry for entry in expanded):raise ValueError('unsupported local macro substitution')
        output.append('\n'.join(expanded))
    if current:raise ValueError('unterminated local macro')
    return '\n'.join(output)


def parse(source, text=None, constants=None):
    """Includes are declaration-only; reject macros, instructions and unknown ops."""
    source = Path(source)
    blocks, public, section = [], set(), None
    pending_alignment = {}
    widths = {'byte':1, 'short':2, 'hword':2, '2byte':2, 'word':4,
              'long':4, '4byte':4, 'quad':8, '8byte':8}
    text=source.read_text() if text is None else text
    if re.search(r'^\s*\.macro\b',text,re.M):text=expand_local_data_macros(text)
    for number, raw in enumerate(text.splitlines(), 1):
        quoted, escaped, stop = False, False, len(raw)
        for i,char in enumerate(raw):
            if escaped: escaped=False; continue
            if char=='\\' and quoted: escaped=True; continue
            if char=='"': quoted=not quoted
            if not quoted and (char==';' or raw[i:i+2]=='//'):
                stop=i;break
        line=raw[:stop].strip()
        if line.startswith('//') or not line:
            continue
        context = f'{source}:{number}: {blocks[-1].symbol if blocks else "<no label>"}: {line}'
        try:
            # ELF symbol classification is metadata, not a data record.
            # Preserve it as a recognized declaration; the Mach-O data
            # backend determines symbol export and section ownership.
            if line.startswith(".type "):
                match = re.fullmatch(
                    r"\.type\s+([A-Za-z_.$][\w.$]*),\s*"
                    r"[@%](function|object|notype|tls_object)",
                    line
                )
                if not match:
                    raise ValueError(
                        "Unsupported ELF symbol-type declaration: " + line
                    )
                continue
            if line.startswith(('.include ', '#include ')):
                continue
            if line == '.text':
                section = None
                continue
            if line in ('.rodata', '.data', '.bss'):
                section = line
                continue
            if re.fullmatch(r'[A-Za-z_.$][\w.$]*:', line):
                name = line[:-1]
                if any(b.symbol == name for b in blocks):
                    raise ValueError('duplicate label')
                if section is None:
                    raise ValueError('label outside data section; executable assembly requires translation')
                blocks.append(Block(name, section, number, before_alignment=pending_alignment.pop(section,1)))
                continue
            directive = re.fullmatch(r'\.(\w+)\s*(.*)', line)
            if not directive:
                raise ValueError('executable instruction or unsupported macro')
            op, args = directive.groups()
            if op in ('public', 'global', 'globl', 'extern'):
                if not re.fullmatch(r'[A-Za-z_.$][\w.$]*', args):
                    raise ValueError('expected one symbol declaration')
                if op != 'extern': public.add(args)
                continue
            if op in ('balign','align','p2align') and section and (not blocks or blocks[-1].section!=section):
                parts=args.split(',')
                align=integer(parts[0]);align=align if op=='balign' else 1<<align
                if len(parts)>2 or (len(parts)==2 and integer(parts[1])!=0) or align<=0 or align & (align-1):
                    raise ValueError('unsupported alignment/fill')
                pending_alignment[section]=max(pending_alignment.get(section,1),align)
                continue
            if not blocks or blocks[-1].section != section:
                raise ValueError('storage/alignment before data label')
            block = blocks[-1]
            if op == 'size':
                parts = args.split(',')
                if (len(parts)!=2 or parts[0].strip()!=block.symbol or
                        re.sub(r'\s+', '', parts[1])!='.-'+block.symbol):
                    raise ValueError('unsupported symbol size annotation')
                # ELF symbol extent metadata has no Mach-O storage effect. The
                # reviewed source_size contract still guards the original bytes.
                continue
            if op in widths:
                for arg in args.split(','):
                    arg = arg.strip()
                    try:
                        value = constants[arg] if constants and arg in constants else integer(arg)
                    except ValueError:
                        if not re.fullmatch(r'[A-Za-z_.$][\w.$]*(?:\s*[+-]\s*(?:0x[0-9A-Fa-f]+|[0-9]+))?', arg):
                            raise ValueError('unsupported relocation expression: '+arg)
                        block.items.append(Item('symbol', arg, widths[op], number))
                    else:
                        width = widths[op]
                        if not -(1 << (width*8-1)) <= value < (1 << (width*8)):
                            raise ValueError('integer does not fit directive')
                        block.items.append(Item('bytes', (value % (1 << (width*8))).to_bytes(width,'little'), width, number))
            elif op in ('ascii', 'asciz', 'string'):
                value = ast.literal_eval(args)
                if not isinstance(value, str): raise ValueError('expected string literal')
                block.items.append(Item('bytes', value.encode('latin1') + (b'' if op=='ascii' else b'\0'), line=number))
            elif op in ('space', 'skip', 'zero'):
                parts = args.split(',')
                sofar, label_offsets, _ = raw_layout(blocks)
                names = {name:offset for name,(sec,offset) in label_offsets.items() if sec==section}
                names['__location__'] = len(sofar[section])
                expression = re.sub(r'(?<![\w.])\.(?![\w.])', '__location__', parts[0])
                size = integer(expression,names); fill = integer(parts[1]) if len(parts)==2 else 0
                if len(parts)>2 or size<0 or not 0<=fill<=255:
                    raise ValueError('invalid storage extent/fill')
                if section=='.bss' and fill: raise ValueError('initialized BSS')
                block.items.append(Item('space', (size, fill), line=number))
            elif op in ('balign', 'align', 'p2align'):
                parts = args.split(',')
                align = integer(parts[0]); align = align if op=='balign' else 1<<align
                if len(parts)>2 or (len(parts)==2 and integer(parts[1])!=0) or align<=0 or align & (align-1):
                    raise ValueError('unsupported alignment/fill')
                block.items.append(Item('align', align, line=number))
            else:
                raise ValueError('unsupported data directive .'+op)
        except (ValueError, SyntaxError) as error:
            raise ValueError(context+': '+str(error)) from error
    defined = {b.symbol for b in blocks}
    # Original files often declare symbols owned by other data members as public.
    for block in blocks: block.public = block.symbol in public
    return blocks
dwc_native_data_parse = parse
storage_parse = parse
wifi_bss_safe_parse = parse
wifi_constants_parse = parse
dwc_remaining_bss_parse = parse
dwc_download_data_parse = parse
data_layouts_parse = parse


def raw_layout(blocks):
    """Original bytes/offsets and symbolic fixups; no native ABI decisions."""
    sections, labels, references = {}, {}, {}
    for block in blocks:
        if block.symbol in labels:
            raise ValueError('duplicate original data label: '+block.symbol)
        data = sections.setdefault(block.section, bytearray())
        data.extend(bytes((-len(data)) % block.before_alignment))
        labels[block.symbol] = (block.section, len(data))
        for item in block.items:
            if item.kind == 'align': data.extend(bytes((-len(data)) % item.value))
            elif item.kind == 'space': data.extend(bytes([item.value[1]])*item.value[0])
            elif item.kind == 'bytes': data.extend(item.value)
            else:
                references[(block.section,len(data))] = (item.value,item.width)
                data.extend(bytes(item.width))
    return sections, labels, references
dwc_native_data_raw_layout = raw_layout
storage_raw_layout = raw_layout
wifi_bss_safe_raw_layout = raw_layout
wifi_constants_raw_layout = raw_layout
dwc_remaining_bss_raw_layout = raw_layout
dwc_download_data_raw_layout = raw_layout
data_layouts_raw_layout = raw_layout


# Ordered source fields. Native offsets/padding follow the ARM64 C ABI; each
# tuple is (consumer member, pointer or fixed-width integer).
ABI_SCHEMAS = {
    'OverlayManagerTemplate': [('init','pointer'),('exec','pointer'),('exit','pointer'),('ovy_id','u32')],
    'PCBoxSubApp': [('start','pointer'),('end','pointer'),('nextState','u32')],
    'PCBoxGridLayout': [('hitboxes','pointer'),('dpadBoxes','pointer'),('callbacks','pointer')],
    'BallCapsuleEditorMenuItem': [('msgId','u32'),('func','pointer')],
}


def schema_layout(name):
    if name not in ABI_SCHEMAS:
        raise ValueError('Unknown native ABI structure: '+name)
    source = native = 0
    fields = []
    for member, kind in ABI_SCHEMAS[name]:
        width = 8 if kind == 'pointer' else 4
        native += (-native) % width
        fields.append((member, kind, source, native, width))
        source += 4
        native += width
    return source, native + (-native) % 8, fields


def abi_assertions(name):
    """Assertions to compile in the actual declaration's translation unit."""
    _, size, fields = schema_layout(name)
    checks = [f'sizeof({name}) == {size}', f'_Alignof({name}) == 8']
    for member, _, _, offset, width in fields:
        checks += [f'__builtin_offsetof({name}, {member}) == {offset}',
                   f'sizeof((({name} *)0)->{member}) == {width}']
    return '\n'.join(f'_Static_assert({check}, "{name} native data ABI");' for check in checks)+'\n'


def resolve_policy(policy, data, relocations):
    """Expand explicitly selected semantic policies; never infer pointer meaning."""
    if 'kind' not in policy:
        return policy
    kind = policy['kind']
    allowed = {'kind','expected_entries','expected_native_size','pointer_addends'}
    if kind == 'native_struct': allowed.add('type')
    if policy.keys() - allowed:
        raise ValueError('Unknown native policy fields')
    count = policy.get('expected_entries',1)
    if type(count) is not int or count <= 0:
        raise ValueError('Invalid native policy entry count')
    if kind == 'native_pointer_array':
        stride, native_stride = 4, 8
        fields = [('', 'pointer', 0, 0, 8)]
    elif kind == 'native_struct':
        stride, native_stride, fields = schema_layout(policy.get('type',''))
    else:
        raise ValueError('Unknown native policy: '+kind)
    if len(data) != count * stride:
        raise ValueError('Native policy source extent changed')
    pointers, padding = [], {}
    for index in range(count):
        cursor = index * native_stride
        for _, field_kind, offset, native_offset, width in fields:
            original = index * stride + offset
            target = index * native_stride + native_offset
            if target > cursor: padding[original] = target - cursor
            if field_kind == 'pointer': pointers.append(original)
            cursor = target + width
        if cursor < (index+1)*native_stride:
            padding[(index+1)*stride] = (index+1)*native_stride-cursor
    if policy.get('expected_native_size', count*native_stride) != count*native_stride:
        raise ValueError('Incorrect expected native size')
    # Zero words are permitted NULL fields; other constants cannot become pointers.
    if any(o not in pointers or w != 4 for o, (_, w) in relocations.items()):
        raise ValueError('Relocation outside native pointer field')
    return dict(source_size=len(data), alignment=8, pointers=pointers,
                padding=padding, pointer_addends=policy.get('pointer_addends',{}))


def native_blocks(source, layouts=None, text=None, constants=None, *, records=None):
    """Apply explicit record fields to parsed bytes, using the shared validator IR.

    A layout lists pointer offsets (including NULL), padding before source offsets,
    and optional zero-storage growth. No symbolic word is widened without a field.
    """
    layouts = layouts or {}
    if records is None:
        records = parse(source, text, constants)
    unknown = layouts.keys() - {r.symbol for r in records}
    if unknown: raise ValueError(f'{source}: layout has unknown labels: {sorted(unknown)}')
    sections, labels, refs = raw_layout(records)
    # Labels in each section follow emission order. Compute extents backwards,
    # then consume relocations forwards, rather than rescanning every suffix
    # and the complete relocation table for every record.
    ends=[0]*len(records)
    next_offset={section:len(data) for section,data in sections.items()}
    for index in range(len(records)-1,-1,-1):
        section,start=labels[records[index].symbol]
        ends[index]=next_offset[section]
        next_offset[section]=start
    section_refs={section:[] for section in sections}
    for (section,offset),value in refs.items():
        section_refs[section].append((offset,value))
    positions={section:0 for section in sections}
    result = []
    for index, record in enumerate(records):
        section, start = labels[record.symbol]
        end=ends[index]
        entries=section_refs[section];position=positions[section]
        relocations={}
        while position<len(entries) and entries[position][0]<end:
            offset,value=entries[position]
            if offset>=start:relocations[offset-start]=value
            position+=1
        positions[section]=position
        data = bytes(sections[section][start:end])
        if section == '.bss' and any(data):
            raise ValueError('Nonzero initializer in BSS: '+record.symbol)
        layout = resolve_policy(layouts.get(record.symbol,{}), data, relocations)
        unknown = layout.keys()-{'source_size','pointers','member_pointers','pointer_addends','padding','native_size','alignment','edits','public','section','label_alignment','segment'}
        align = layout.get('alignment',record.before_alignment)
        if unknown or not isinstance(align,int) or align<=0 or align & (align-1):
            raise ValueError(f'{source}:{record.line}: {record.symbol}: invalid ABI layout metadata')
        if 'source_size' in layout and len(data)!=layout['source_size']:
            raise ValueError(f'{source}:{record.line}: {record.symbol}: source extent changed')
        pointers = set(layout.get('pointers',[]))
        members = set(layout.get('member_pointers',[]))
        if (len(members)!=len(layout.get('member_pointers',[])) or pointers & members or
                any(type(o) is not int or o<0 or o+8>len(data) for o in members)):
            raise ValueError(f'{source}:{record.line}: {record.symbol}: invalid member pointer fields')
        if members and 'alignment' in layout and align<8:
            raise ValueError(f'{source}:{record.line}: {record.symbol}: native member pointer requires eight-byte alignment')
        addends = {int(k): v for k, v in layout.get('pointer_addends', {}).items()}
        if any(o not in pointers or type(v) is not int for o, v in addends.items()):
            raise ValueError(f'{source}:{record.line}: {record.symbol}: invalid pointer addend contract')
        padding = layout.get('padding',{})
        context=f'{source}:{record.line}: {record.symbol}: '
        if len(pointers)!=len(layout.get('pointers',[])):
            raise ValueError(context+'duplicate pointer field')
        pointers |= members
        label_align=layout.get('label_alignment',1)
        if not isinstance(label_align,int) or label_align<=0 or label_align & (label_align-1):
            raise ValueError(context+'invalid label alignment')
        if any(not isinstance(o,int) or not 0<=o<=len(data) or
               not isinstance(n,int) or n<0 or any(p<o<p+(8 if p in members else 4) for p in pointers)
               for o,n in padding.items()):
            raise ValueError(context+'invalid padding offset/extent')
        if layout.get('segment','__DATA') not in ('__TEXT','__DATA'):
            raise ValueError(context+'unsupported native segment')
        edits=layout.get('edits',[])
        previous=-1
        for edit in sorted(edits,key=lambda e:e['offset']):
            begin=edit['offset'];expected=edit['expected'];replacement=edit['replacement']
            if (begin<=previous or begin<0 or begin+len(expected)>len(data) or
                any(type(v) is not int or not 0<=v<=255 for v in expected+replacement)):
                raise ValueError(context+'overlapping or invalid ABI edits')
            previous=max(begin,begin+len(expected)-1)
        if not addends.keys() <= relocations.keys():
            raise ValueError(context+'pointer addend lacks relocation')
        if any(width!=4 or offset not in pointers for offset,(value,width) in relocations.items()):
            raise ValueError(f'{source}:{record.line}: {record.symbol}: symbolic field lacks reviewed pointer/offset ABI')
        if any(offset<0 or offset+4>len(data) for offset in pointers) or any(
                a<b<a+(8 if a in members else 4) for a in pointers for b in pointers):
            raise ValueError(f'{source}:{record.line}: {record.symbol}: invalid/overlapping pointer fields')
        for member in members:
            # Original direct member constants contain a code relocation and a
            # zero this adjustment. Apple ARM64 uses a native code pointer and
            # an eight-byte encoded adjustment. Nonzero/virtual encodings need
            # separate call-ABI lowering and must never be guessed from words.
            if data[member+4:member+8]!=bytes(4) or member+4 in relocations:
                raise ValueError(context+'nonzero/virtual member pointer requires call-ABI lowering')
            if member in relocations and not re.fullmatch(r'[A-Za-z_.$][\w.$]*',relocations[member][0]):
                raise ValueError(context+'member code address requires an unmodified function relocation')
        native, numeric, targets = [], [], []
        offset = 0
        while offset<len(data):
            if offset in padding:
                native.append(('bytes',[0]*padding[offset]))
            if offset in members and sum(8 if k=='pointer' else len(v) for k,v in native)%8:
                raise ValueError(context+'native member pointer field must be eight-byte aligned')
            if offset in pointers:
                if data[offset:offset+4]!=bytes(4):
                    raise ValueError(f'{source}:{record.line}: {record.symbol}: nonzero pointer initializer requires relocation')
                if offset in relocations:
                    target = relocations[offset][0]
                    match = re.fullmatch(r'([A-Za-z_.$][\w.$]*)(?:\s*([+-])\s*(0x[0-9A-Fa-f]+|[0-9]+))?', target)
                    addend = (int(match[3], 0) * (-1 if match[2]=='-' else 1)) if match and match[3] else 0
                    if not match or (match[3] and addends.get(offset) != addend) or (offset in addends and addends[offset] != addend):
                        raise ValueError(f'{source}:{record.line}: {record.symbol}: pointer addend requires ABI review: {target}')
                    native.append(('pointer',target));targets.append(target)
                else: native.append(('bytes',[0]*8))
                if offset in members:
                    native.append(('bytes',[0]*8))
                    offset += 8
                else:
                    offset += 4
            else:
                native.append(('bytes',[data[offset]]));numeric.append(data[offset]);offset+=1
        if len(data) in padding: native.append(('bytes',[0]*padding[len(data)]))
        if 'native_size' in layout:
            size=sum(8 if k=='pointer' else len(v) for k,v in native)
            if any(data) or relocations or pointers or size>layout['native_size']:
                raise ValueError(f'{source}:{record.line}: {record.symbol}: growth only supports verified zero storage')
            native.append(('bytes',[0]*(layout['native_size']-size)))
        if layout.get('edits'):
            # Edits address the original byte layout. Symbolic fields remain typed
            # tokens; an edit may neither split nor remove a relocation.
            # Metadata edits are applied before pointer widening; offsets are
            # represented in original source bytes, not native token indices.
            original_tokens=[]; locations=[]; cursor=0
            for item in record.items:
                if item.kind=='bytes':
                    for value in item.value: locations.append(cursor);original_tokens.append(('byte',value));cursor+=1
                elif item.kind=='symbol':
                    locations.append(cursor);original_tokens.append(('pointer',item.value));cursor+=item.width
                elif item.kind=='space':
                    for value in bytes([item.value[1]])*item.value[0]: locations.append(cursor);original_tokens.append(('byte',value));cursor+=1
                elif item.kind=='align':
                    section_start=labels[record.symbol][1]
                    for _ in range((-(section_start+cursor))%item.value): locations.append(cursor);original_tokens.append(('byte',0));cursor+=1
            locations.append(cursor)
            if members or pointers != {offset for offset in relocations} or padding or 'native_size' in layout:
                raise ValueError(f'{source}:{record.line}: {record.symbol}: edits cannot mix implicit layout operations')
            for edit in sorted(layout['edits'],key=lambda e:e['offset'],reverse=True):
                begin=edit['offset'];stop=begin+len(edit['expected'])
                if begin not in locations or stop not in locations:
                    raise ValueError(f'{source}:{record.line}: {record.symbol}: edit splits a relocation')
                left,right=locations.index(begin),locations.index(stop)
                if original_tokens[left:right]!=[('byte',v) for v in edit['expected']]:
                    raise ValueError(f'{source}:{record.line}: {record.symbol}: ABI edit source bytes changed')
                original_tokens[left:right]=[('byte',v) for v in edit['replacement']]
            native=[('pointer',v) if k=='pointer' else ('bytes',[v]) for k,v in original_tokens]
        # Coalesce adjacent byte fragments to keep generated assembly readable.
        merged=[]
        for kind,value in native:
            if kind=='bytes' and merged and merged[-1][0]=='bytes': merged[-1][1].extend(value)
            else: merged.append((kind,list(value) if kind=='bytes' else value))
        key = {'.rodata':'__const','.data':'__data','.bss':'__bss'}[section]
        result.append(dict(symbol=record.symbol, section=layout.get('section',key), public=layout.get('public',record.public),
                           alignment=max(record.before_alignment,layout.get('alignment',8 if pointers else 4)),
                           native_items=merged, bytes=numeric, pointers=targets,
                           **({'segment':layout['segment']} if 'segment' in layout else {}),
                           **({'explicit_alignment':layout.get('label_alignment',record.before_alignment)} if layout.get('label_alignment',record.before_alignment)>1 else {})))
    return result
data_layouts_native_blocks = native_blocks

from functools import lru_cache
import hashlib
import json

data_layouts_METADATA = Path(__file__).parent/'data/catalogue.json.gz'


@lru_cache(maxsize=1)
def data_layouts_contracts():
    return read_catalogue(data_layouts_METADATA)['native_data_layouts']
assembly_data_contracts = data_layouts_contracts


def data_layouts_validate_inputs(game, contract, digest=None):
    """Share source guards without approving a different ABI representation."""
    for relative, expected in contract['inputs'].items():
        actual = digest(game/relative) if digest else hashlib.sha256((game/relative).read_bytes()).hexdigest()
        if actual!=expected:
            raise ValueError('Data source/consumer changed: '+relative)




def data_layouts__normalize_minigame_assembly(original, source, text):
    """Normalize original assembly syntax without changing upstream sources."""
    import ast
    import re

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


def data_layouts_recipe(game, original, digest=None):
    contract = data_layouts_contracts()[original]
    data_layouts_validate_inputs(game, contract, digest)
    layouts = contract['layouts']
    for layout in layouts.values():
        if 'padding' in layout: layout['padding']={int(k):v for k,v in layout['padding'].items()}
    if contract.get('abi_views'):
        require_consistent = abi_require_consistent
        try:
            require_consistent(contract['abi_views'])
        except ValueError as error:
            raise ValueError(contract.get('blocker','')+'\n'+str(error)) from error
    if 'blocker' in contract:
        raise ValueError(contract['blocker'])
    source=game/(original[:-2]+'.s')
    text=None
    if contract.get('cpp_headers'):
        import subprocess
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
    records = data_layouts_parse(source,text,constants)
    if 'expected_blocks' in contract and len(records) != contract['expected_blocks']:
        raise ValueError('Original block count changed: '+original)
    if 'expected_relocations' in contract and len(data_layouts_raw_layout(records)[2]) != contract['expected_relocations']:
        raise ValueError('Original relocation count changed: '+original)
    blocks=data_layouts_native_blocks(source,layouts,records=records)
    # Reviewed cross-member BSS coalescing retains one image-owned allocation.
    # Only zero storage can acquire interior symbol views; no initialized bytes
    # or relocations may be redistributed by this operation.
    omitted=set(contract.get('coalesced_elsewhere',[]))
    if not omitted <= {b['symbol'] for b in blocks}:raise ValueError('Unknown coalesced storage label')
    if omitted or contract.get('coalesced_aliases'):
        from native_image_graph import ownership, parse_manifest
        owners=ownership(parse_manifest(game/'main.lsf'))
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
        previous=0
        for name,offset in sorted(aliases.items(),key=lambda v:v[1]):
            if not previous<offset<size:raise ValueError('Invalid coalesced alias coordinate')
            part=dict(block,symbol=block['symbol'] if previous==0 else prior,
                      native_items=[('bytes',bytes(offset-previous))],bytes=bytes(offset-previous))
            if previous:part.update(alignment=1,public=True);part.pop('explicit_alignment',None)
            result.append(part);previous=offset;prior=name
        result.append(dict(symbol=prior,section='__bss',alignment=1,public=True,
                           native_items=[('bytes',bytes(size-previous))],bytes=bytes(size-previous),pointers=[]))
    return result

from collections import defaultdict


def abi_conflicts(views):
    coordinates=defaultdict(list)
    strides=defaultdict(list)
    for view in views:
        obj=view['object'];consumer=view['consumer']
        if 'stride' in view:
            guest,native=view['stride']
            if type(guest) is not int or type(native) is not int or guest<=0 or native<=0:
                raise ValueError('Invalid ABI record stride: '+consumer)
            strides[(obj,guest)].append((consumer,native))
        seen=set()
        for field in view.get('fields',[]):
            guest,width=field['guest']
            offset,native_width=field['native']
            if (any(type(v) is not int for v in (guest,width,offset,native_width)) or
                    guest<0 or offset<0 or width<=0 or native_width<=0 or
                    (guest,width) in seen or field['kind'] not in
                    ('integer','pointer','member-pointer','bytes')):
                raise ValueError('Invalid ABI field coordinates: '+consumer)
            seen.add((guest,width))
            coordinates[(obj,guest,width)].append((consumer,offset,native_width,field['kind']))
    errors=[]
    for (obj,guest),measurements in sorted(strides.items()):
        if len({m[1] for m in measurements})>1:
            errors.append(dict(object=obj,guest_stride=guest,reason='inconsistent native stride',
                               consumers=[dict(consumer=c,native_stride=n) for c,n in measurements]))
    for (obj,guest,width),measurements in sorted(coordinates.items()):
        if len({m[1:] for m in measurements})>1:
            errors.append(dict(object=obj,guest_offset=guest,guest_width=width,
                reason='inconsistent native field coordinates or interpretation',
                consumers=[dict(consumer=c,native_offset=o,native_width=w,kind=k)
                           for c,o,w,k in measurements]))
    return errors


def abi_require_consistent(views):
    errors=abi_conflicts(views)
    if errors:
        import json
        raise ValueError('Shared ABI views require consumer/call lowering: '+json.dumps(errors,sort_keys=True))

def cli_native_abi():
    import argparse
    import hashlib
    import json
    from pathlib import Path
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--game',type=Path,required=True)
    parser.add_argument('--out',type=Path,required=True)
    args=parser.parse_args()
    contracts=read_catalogue()['native_data_layouts']
    result={}
    for original,contract in contracts.items():
        if not contract.get('abi_views'):continue
        for source,expected in contract['inputs'].items():
            if hashlib.sha256((args.game/source).read_bytes()).hexdigest()!=expected:
                raise ValueError('ABI source/consumer changed: '+source)
        issues=abi_conflicts(contract['abi_views'])
        result[original]=dict(status='requires consumer/call lowering' if issues else
            'no conflicts in declared views; not complete ABI approval',
            views=contract['abi_views'],conflicts=issues)
    args.out.parent.mkdir(parents=True,exist_ok=True)
    args.out.write_text(json.dumps(result,indent=2,sort_keys=True)+'\n')


import argparse
from collections import Counter

assembly_data_AI_OBJECT = 'asm/trainer_ai_data.o'
assembly_data_FOLLOW_OBJECT = 'asm/field_follow_mon_data.o'


def assembly_data_digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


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
    return dict(classes=sorted(classes), source_sha256=assembly_data_digest(path), evidence=evidence,
                convertible=False, reason='No complete source-verified native ABI recipe')


# Compatibility inventory; ABI contracts live only in the declarative registry.
assembly_data_REVIEWED_INPUTS = {obj:c['inputs'] for obj,c in assembly_data_contracts().items() if c.get('reviewed')}


def assembly_data_recipe_script_dependencies(original):
    shared = [str(Path(__file__).parent/p) for p in ('native_data_ir.py','native_data_ir.py','data/catalogue.json.gz','native_data_ir.py')]
    contracts = data_layouts_contracts
    contract=contracts().get(original,{})
    if contract.get('coalesced_aliases') or contract.get('coalesced_elsewhere'):
        shared.append(str(Path(__file__).with_name('native_image_graph.py')))
    return shared


def assembly_data_recipe_dependencies(original):
    contracts = data_layouts_contracts
    if original not in contracts():
        raise ValueError('No verified complete conversion recipe for '+original)
    return list(contracts()[original]['inputs'])


def assembly_data_recipe(game, original):
    contracts = data_layouts_contracts
    layout_recipe = data_layouts_recipe
    if original not in contracts():
        raise ValueError('No verified complete conversion recipe for '+original)
    return layout_recipe(game, original, digest=assembly_data_digest)


def assembly_data_emit(game, original, object_format='macho', resettable=False):
    blocks = assembly_data_recipe(game, original)
    result = assembly_data_emit_reviewed(blocks)
    expected = assembly_data_contracts()[original].get('native_output_sha256')
    if expected and hashlib.sha256(result.encode()).hexdigest() != expected:
        raise ValueError('Native provider output changed: ' + original)
    return assembly_data_emit_reviewed(blocks, object_format, resettable) if object_format != 'macho' else result
assembly_batch_emit = assembly_data_emit






def assembly_data_read_object(path):
    """Read native data sections and nlists for independent layout validators."""
    import struct
    data = path.read_bytes()
    header = struct.unpack_from('<8I', data)
    if header[:4] != (0xfeedfacf, 0x0100000c, 0, 1):
        raise ValueError('Expected little-endian ARM64 Mach-O relocatable object')
    sections = []
    symbols = []
    cursor = 32
    symtab = None
    for _ in range(header[4]):
        command, size = struct.unpack_from('<II', data, cursor)
        if command == 0x19:
            count = struct.unpack_from('<I', data, cursor+64)[0]
            for i in range(count):
                fields = struct.unpack_from('<16s16sQQ8I', data, cursor+72+i*80)
                name, segment = (v.rstrip(b'\0').decode() for v in fields[:2])
                sections.append(dict(name=name, segment=segment, address=fields[2], size=fields[3],
                                     offset=fields[4], align=fields[5], reloc=fields[6], nreloc=fields[7], flags=fields[8]))
        elif command == 2:
            symtab = struct.unpack_from('<4I', data, cursor+8)
        cursor += size
    if any(s['name']=='__text' and s['size'] for s in sections):
        raise ValueError('Executable instructions in data object')
    if not symtab:
        raise ValueError('Object has no symbol table')
    symoff, count, stroff, _ = symtab
    for i in range(count):
        index, kind, section, desc, value = struct.unpack_from('<IBBHQ', data, symoff+i*16)
        end = data.index(b'\0', stroff+index)
        symbols.append(dict(name=data[stroff+index:end].decode(), kind=kind, section=section, value=value))
    return data, sections, symbols
dwc_native_data_read_object = assembly_data_read_object


def assembly_data_validate_object(path, blocks):
    return assembly_data_validate_reviewed(*assembly_data_read_object(path), blocks)
dwc_native_data_validate_object = assembly_data_validate_object
wifi_constants_validate_object = assembly_data_validate_object




def assembly_data_numeric_expression(value):
    return integer(value)


def assembly_data_reviewed_layout(blocks):
    """Expected section bytes, relocation offsets and aliases, independently checked below."""
    sections, labels = {}, {}
    for b in blocks:
        key = (b['segment']+',' if 'segment' in b else '')+b['section']
        section = sections.setdefault(key, dict(data=bytearray(), relocations={}, align=2))
        section['align'] = max(section['align'], b['alignment'].bit_length()-1)
        # Preserve all original numeric adjacency. Only pointer tables/records get
        # native alignment; no per-label padding is invented inside packed DS data.
        alignment=max(b.get('explicit_alignment',1),8 if b['alignment']==8 else 1)
        section['data'].extend(bytes((-len(section['data'])) % alignment))
        labels['_'+b['symbol']] = (key,len(section['data']))
        for kind,value in b['native_items']:
            if kind=='pointer':
                match=re.fullmatch(r'([A-Za-z_.$][\w.$]*)(?:\s*([+-])\s*(0x[0-9A-Fa-f]+|[0-9]+))?',value)
                if not match: raise ValueError('Invalid reviewed pointer expression: '+value)
                addend=int(match[3],0)*(-1 if match[2]=='-' else 1) if match[3] else 0
                section['relocations'][len(section['data'])]='_'+match[1]
                section['data'].extend((addend % (1<<64)).to_bytes(8,'little'))
            else: section['data'].extend(value)
    return sections,labels


def assembly_data_emit_reviewed(blocks, object_format='macho', resettable=False):
    if object_format not in ('macho', 'coff'):
        raise ValueError('Unsupported native data object format: '+object_format)
    prefix = '_' if object_format == 'macho' else ''
    lines=['// Source-verified data records; DS numeric widths are unchanged.']
    seen_sections = set()
    for b in blocks:
        # Layout metadata selects the native segment; mutable source .data
        # remains resettable, and serialized integer widths remain unchanged.
        if object_format == 'coff':
            sections = {
                '__data': '.section .ntrdata,"dw"' if resettable else '.data',
                '__bss': '.section .ntrbss,"bw"' if resettable else '.bss',
                '__const': '.section .rdata,"dr"',
            }
            lines.append(sections[b['section']])
        else:
            lines.append('.section '+b.get('segment','__DATA')+','+b['section']+(',zerofill' if b['section']=='__bss' else ''))
        if b['alignment']==8: lines.append('.p2align 3')
        elif b.get('explicit_alignment'): lines.append('.p2align '+str(b['explicit_alignment'].bit_length()-1))
        elif b['section'] not in seen_sections: lines.append('.p2align 2')
        seen_sections.add(b['section'])
        if b['public']: lines.append('.globl '+prefix+b['symbol'])
        if b.get('alias_owner') and object_format == 'macho': lines.append('.alt_entry _'+b['symbol'])
        lines.append(prefix+b['symbol']+':')
        for kind,value in b['native_items']:
            if b['section']=='__bss': lines.append('.space '+str(len(value)))
            else: lines.append('.quad '+prefix+value if kind=='pointer' else '.byte '+','.join(map(str,value)))
    return '\n'.join(lines)+'\n'
dwc_native_data_emit_reviewed = assembly_data_emit_reviewed
wifi_constants_emit_reviewed = assembly_data_emit_reviewed


def assembly_data_validate_reviewed(data, sections, symbols, blocks):
    import struct
    expected,labels=assembly_data_reviewed_layout(blocks)
    actual={s['name']:s for s in symbols if s['kind'] & 1 and s['kind'] & 0xe == 0xe}
    public={'_'+b['symbol'] for b in blocks if b['public']}
    if public!=set(actual): raise ValueError('Original/global symbol identity mismatch')
    all_symbols={s['name']:s for s in symbols if s['kind'] & 0xe == 0xe}
    if len(all_symbols) != sum(s['kind'] & 0xe == 0xe for s in symbols):
        raise ValueError('Duplicate symbol ownership in native object')
    def find_section(key):
        segment,name=key.split(',',1) if ',' in key else ('__DATA',key)
        return next(s for s in sections if s['segment']==segment and s['name']==name)
    section_by_key={key:find_section(key) for key in expected}
    relocations={}
    for key,want in expected.items():
        section=find_section(key)
        if section['size']!=len(want['data']) or section['align']!=want['align']:
            raise ValueError('Native record size/alignment mismatch: '+key)
        zero_fill=section['name']=='__bss'
        if 'flags' in section and (section['flags'] & 0xff) != int(zero_fill):
            raise ValueError('Native storage section type mismatch: '+key)
        expected_bytes=bytearray(want['data'])
        relocs={}
        for i in range(section['nreloc']):
            offset,bits=struct.unpack_from('<II',data,section['reloc']+i*8)
            if offset in relocs:
                raise ValueError('Duplicate native relocation')
            if bits>>24 == 0x0e:
                relocs[offset]=symbols[bits&0xffffff]['name']
            elif bits>>24 == 0x06 and offset in want['relocations']:
                # Original member-local tables retain local linkage. Mach-O
                # encodes their section ordinal plus a section-address addend.
                name=want['relocations'][offset]
                if name in public or name not in labels:
                    raise ValueError('Unexpected local relocation: '+name)
                target_key,target_offset=labels[name]
                target_section=section_by_key[target_key]
                if bits&0xffffff != sections.index(target_section)+1:
                    raise ValueError('Original local relocation section changed')
                addend=int.from_bytes(want['data'][offset:offset+8],'little',signed=True)
                expected_bytes[offset:offset+8]=((target_section['address']+target_offset+addend) % (1<<64)).to_bytes(8,'little')
                relocs[offset]=name
            else: raise ValueError('Expected 64-bit ARM64_RELOC_UNSIGNED')
        if not zero_fill and data[section['offset']:section['offset']+section['size']]!=expected_bytes:
            raise ValueError('Original numeric data changed or pointer addend changed: '+key)
        if relocs!=want['relocations']: raise ValueError('Original relocation target/order mismatch: '+key)
        relocations[key]=relocs
    for name,(key,offset) in labels.items():
        section=find_section(key)
        if name not in all_symbols or all_symbols[name]['value']!=section['address']+offset:
            raise ValueError('Original label/alias changed: '+name)
    return dict(validated=True,symbols=sorted(public),local_symbols=sorted(set(labels)-public), native_relocations=relocations,
                numeric_bytes=sum(len(b['bytes']) for b in blocks),
                pointer_count=sum(len(b['pointers']) for b in blocks),
                pointer_bytes=8*sum(len(b['pointers']) for b in blocks),sections=sections)

def cli_native_assembly_data():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--game', type=Path, required=True)
    p.add_argument('--object', required=True)
    p.add_argument('--output', type=Path, required=True)
    a = p.parse_args()
    result = assembly_data_emit(a.game, a.object)
    a.output.parent.mkdir(parents=True, exist_ok=True)
    if not a.output.exists() or a.output.read_text() != result:
        a.output.write_text(result)


import time


def assembly_batch_run(manifest):
    started=time.perf_counter()
    spec=json.loads(Path(manifest).read_text())
    game=Path(spec['game']);root=Path(spec['output_root']).resolve()
    jobs=spec['jobs'];outputs=[Path(job['output']).resolve() for job in jobs]
    if len(outputs)!=len(set(outputs)) or any(not output.is_relative_to(root) for output in outputs):
        raise ValueError('Assembly batch outputs must have unique owners inside output_root')
    # One bad recipe must not publish part of a newly rendered group.
    rendered=[assembly_batch_emit(game,job['object'],spec.get('object_format','macho'),
                                  spec.get('resettable',False)) for job in jobs]
    for output,text in zip(outputs,rendered):
        output.parent.mkdir(parents=True,exist_ok=True)
        if not output.exists() or output.read_text()!=text:
            pending=output.with_suffix(output.suffix+'.pending')
            pending.write_text(text);pending.replace(output)
    print(f'Assembly data: {len(outputs)} verified recipes ({time.perf_counter()-started:.3f}s)')

def cli_native_assembly_batch():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--manifest',type=Path,required=True)
    assembly_batch_run(p.parse_args().manifest)



dwc_download_data_DATA_PIN = "e0c88d06b1d65fce3ded518163146af0699bbe74fa6480930ba3a17b7dcec810"
dwc_download_data_STRINGS = {
    "sStr_HttpsDownload": b"https:///download\0",
    "sFmt_HttpsDownload": b"https://%s/download\0",
    "sStr_9000": b"9000\0",
}

def dwc_download_data_generate(game, out, coff=False):
    source = game / "lib/NitroDWC/asm/dwc_lib_data.s"
    if hashlib.sha256(source.read_bytes()).hexdigest() != dwc_download_data_DATA_PIN:
        raise ValueError("Original DWC data source fingerprint changed")

    sections, labels, refs = dwc_download_data_raw_layout(dwc_download_data_parse(source))
    lines = ["// Original, source-verified DWC download strings"]
    for name, expected in dwc_download_data_STRINGS.items():
        section, start = labels[name]
        if section != ".data":
            raise ValueError(f"Unexpected section for {name}")
        following = min(
            pos for sec, pos in labels.values()
            if sec == section and pos > start
        )
        if any(sec == section and start <= pos < following
               for sec, pos in refs):
            raise ValueError(f"Unexpected relocation in {name}")
        data = bytes(sections[section][start:following])
        if not data.startswith(expected):
            raise ValueError(f"Original bytes changed: {name}")
        if any(data[len(expected):]):
            raise ValueError(f"Unexpected trailing bytes: {name}")
        lines.extend([
            '.section .ntrdata,"dw"' if coff else ".section __DATA,__data",
            ".p2align 2",
            ".globl " + ("" if coff else "_") + name,
            ("" if coff else "_") + name + ":",
            ".byte " + ",".join(map(str, data)),
        ])

    out.mkdir(parents=True, exist_ok=True)
    (out / "dwc_download_strings.S").write_text(
        "\n".join(lines) + "\n"
    )
    dwc_download_data_generate_bss(game, out / "dwc_nd_pointers.S", coff=coff)

def cli_native_dwc_download_data():
    p = argparse.ArgumentParser()
    p.add_argument("--game", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--coff", action="store_true")
    a = p.parse_args()
    dwc_download_data_generate(a.game, a.out, coff=a.coff)



dwc_remaining_bss_BSS_SOURCE = "lib/NitroDWC/asm/dwc_lib_rodata.s"
dwc_remaining_bss_CONSUMER = "lib/NitroDWC/src/net_common.c"
dwc_remaining_bss_BSS_PIN = "005b06c27607825c74e17a436136ed908881b3de9f96142503f92ed2662fd75c"
dwc_remaining_bss_CONSUMER_PIN = "631147aedf6251e31f534556d38d916b8e2c04bf11a2f7caefe65aedd6823942"

dwc_remaining_bss_GLOBALS = {
    "gDwcNasLoginWork": "NetAuthWork",
    "gDwcNdWork": "NetDownloadWork",
}

def dwc_remaining_bss_generate(game, output, *, coff=False):
    bss = game / dwc_remaining_bss_BSS_SOURCE
    consumer = game / dwc_remaining_bss_CONSUMER

    for path, pin in ((bss, dwc_remaining_bss_BSS_PIN), (consumer, dwc_remaining_bss_CONSUMER_PIN)):
        if hashlib.sha256(path.read_bytes()).hexdigest() != pin:
            raise ValueError("Original DWC source changed: " + str(path))

    original = consumer.read_text()
    blocks = dwc_remaining_bss_parse(bss)
    sections, labels, refs = dwc_remaining_bss_raw_layout(blocks)

    lines = [
        "// Original DWC pointer globals, widened for ARM64",
        '.section .ntrbss,"bw"' if coff else ".section __DATA,__bss,zerofill",
        ".p2align 3",
    ]

    for name, ctype in dwc_remaining_bss_GLOBALS.items():
        declaration = (
            r"\bextern\s+" + re.escape(ctype)
            + r"\s*\*\s*" + re.escape(name) + r"\s*;"
        )
        if len(re.findall(declaration, original)) != 1:
            raise ValueError("Original pointer declaration changed: " + name)

        section, start = labels[name]
        if section != ".bss":
            raise ValueError("Original storage section changed: " + name)

        following = sorted(
            pos for symbol, (sec, pos) in labels.items()
            if sec == section and pos > start
        )
        end = following[0] if following else len(sections[section])
        if end - start != 4:
            raise ValueError("Original DS pointer extent changed: " + name)
        if (section, start) in refs:
            raise ValueError("Original BSS unexpectedly relocated: " + name)

        # PE keeps this existing definition in the DWC common-state object.
        if not coff or name != "gDwcNasLoginWork":
            prefix = "" if coff else "_"
            lines += [".globl " + prefix + name, prefix + name + ":", ".space 8"]

    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text("\n".join(lines) + "\n")
    return len(dwc_remaining_bss_GLOBALS)
dwc_download_data_generate_bss = dwc_remaining_bss_generate

def dwc_remaining_bss_main():
    p = argparse.ArgumentParser()
    p.add_argument("--game", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    a = p.parse_args()
    print("PASS native DWC pointer allocations:", dwc_remaining_bss_generate(a.game, a.output))

def cli_native_dwc_remaining_bss():
    dwc_remaining_bss_main()




wifi_constants_SOURCE = 'lib/asm/wifi_data.s'
wifi_constants_SHA256 = '2ee08c18042c4b4d4e99208af2ac512f59541f2aeadbdc59612e1a8880920bf0'
# Complete original extents, including original trailing alignment bytes.
wifi_constants_RECORDS = {
    'gCpsBroadcastMac': (0x60, 8),
    'gCpsLlcSnapHeader': (0x68, 12),
    'gCpsSslLabelA': (0xd4, 4),
    'gCpsSslLabelBB': (0xd8, 4),
    'gCpsSslLabelCCC': (0xdc, 4),
    'gCpsSslSenderServer': (0xe0, 8),
    'gCpsSslSenderClient': (0xe8, 8),
    'gCpsMd5WordIndex': (0xf0, 64),
    'gCpsMd5Padding': (0x130, 64),
    'gCpsMd5Constants': (0x170, 256),
    'gCpsSha1Padding': (0x270, 64),
}
wifi_constants_ALIASES = {'_02110899': ('gCpsSha1Padding', 1)}


def wifi_constants_selected(game):
    source = Path(game)/wifi_constants_SOURCE
    if hashlib.sha256(source.read_bytes()).hexdigest() != wifi_constants_SHA256:
        raise ValueError('Pinned Wi-Fi data source drift')
    parsed = wifi_constants_parse(source)
    raw, labels, refs = wifi_constants_raw_layout(parsed)
    chosen, evidence = [], []
    for name, (start, size) in wifi_constants_RECORDS.items():
        if labels[name] != ('.data', start) or start % 4:
            raise ValueError('Original Wi-Fi source placement/alignment changed: '+name)
        if any(section == '.data' and start <= offset < start+size
               for section, offset in refs):
            raise ValueError('Pointer-bearing Wi-Fi candidate: '+name)
        # Every byte is accounted for by original numeric/string/alignment
        # directives; only the reviewed interior alias may share an extent.
        members = [b for b in parsed if b.section == '.data'
                   and start <= labels[b.symbol][1] < start+size]
        if {b.symbol for b in members} != {name} | {
                alias for alias, (owner, _) in wifi_constants_ALIASES.items() if owner == name}:
            raise ValueError('Unexpected Wi-Fi interior label: '+name)
        next_offsets = [off for sec, off in labels.values() if sec == '.data' and off >= start+size]
        if min(next_offsets, default=len(raw['.data'])) != start+size:
            raise ValueError('Incomplete Wi-Fi record extent: '+name)
        for i, b in enumerate(members):
            if not b.public or any(item.kind not in ('bytes', 'align') for item in b.items):
                raise ValueError('Nonconstant/ambiguous Wi-Fi record: '+b.symbol)
            offset = labels[b.symbol][1]
            end = labels[members[i+1].symbol][1] if i+1 < len(members) else start+size
            data = bytes(raw['.data'][offset:end])
            block = dict(symbol=b.symbol, public=True, alignment=4 if i == 0 else 1,
                         section='__data', segment='__DATA', bytes=data, pointers=[],
                         native_items=[('bytes', data)])
            if i == 0:
                block['explicit_alignment'] = 4
            chosen.append(block)
        data = bytes(raw['.data'][start:start+size])
        evidence.append(dict(symbol=name, source=wifi_constants_SOURCE, line=members[0].line,
                             original_owner='resident', original_offset=start,
                             size=size, alignment=4, bytes_hex=data.hex(),
                             sha256=hashlib.sha256(data).hexdigest(), pointer_count=0,
                             aliases={alias: off for alias, (owner, off) in wifi_constants_ALIASES.items() if owner == name}))

    # BEGIN VERIFIED EXTRA WIFI LITERALS
    # Exact source positions and byte sequences were independently
    # preflighted before installing these pinned conversion records.
    extra_literals = {'sFmt_IntDotIntDotIntDotInt': (80, '25642e25642e25642e256400', 4, 142)}

    for name, (start, hex_data, alignment, source_line) in extra_literals.items():
        data = bytes.fromhex(hex_data)
        section, actual_start = labels[name]

        if section != ".data" or actual_start != start:
            raise ValueError("Original Wi-Fi literal moved: " + name)

        next_positions = sorted({
            off for sec, off in labels.values()
            if sec == ".data" and off > start
        })
        end = next_positions[0] if next_positions else len(raw[".data"])

        if end != start + len(data):
            raise ValueError("Wi-Fi literal extent changed: " + name)

        if bytes(raw[".data"][start:end]) != data:
            raise ValueError("Wi-Fi literal bytes changed: " + name)

        members = [
            b for b in parsed
            if b.section == ".data"
            and start <= labels[b.symbol][1] < end
        ]

        if len(members) != 1 or members[0].symbol != name:
            raise ValueError("Wi-Fi literal labels changed: " + name)

        b = members[0]
        if not b.public or any(
            item.kind not in ("bytes", "align") for item in b.items
        ):
            raise ValueError("Wi-Fi literal directives changed: " + name)

        if any(sec == ".data" and start <= off < end
               for sec, off in refs):
            raise ValueError("Wi-Fi literal gained relocations: " + name)

        chosen.append(dict(
            symbol=name,
            public=True,
            alignment=alignment,
            explicit_alignment=alignment,
            section="__data",
            segment="__DATA",
            bytes=data,
            pointers=[],
            native_items=[("bytes", data)],
        ))

        evidence.append(dict(
            symbol=name,
            source=wifi_constants_SOURCE,
            line=source_line,
            original_owner="resident",
            original_offset=start,
            size=len(data),
            alignment=alignment,
            bytes_hex=data.hex(),
            sha256=hashlib.sha256(data).hexdigest(),
            pointer_count=0,
            aliases={},
        ))

    # BEGIN VERIFIED TLS RODATA
    tls_name = "gCpsSslNoCertificateAlert"
    tls_bytes = bytes.fromhex("1503000002012900")
    tls_section, tls_offset = labels[tls_name]

    if tls_section != ".rodata" or tls_offset != 0:
        raise ValueError("Original TLS section or offset changed")

    tls_next = min(
        (off for sec, off in labels.values()
         if sec == tls_section and off > tls_offset),
        default=len(raw[tls_section])
    )

    if tls_next != tls_offset + len(tls_bytes):
        raise ValueError("Original TLS record extent changed")

    if bytes(raw[tls_section][tls_offset:tls_next]) != tls_bytes:
        raise ValueError("Original TLS bytes changed")

    tls_members = [
        b for b in parsed
        if b.section == tls_section
        and tls_offset <= labels[b.symbol][1] < tls_next
    ]

    if (len(tls_members) != 1
        or tls_members[0].symbol != tls_name
        or not tls_members[0].public
        or any(item.kind not in ("bytes", "align")
               for item in tls_members[0].items)):
        raise ValueError("Original TLS label/directives changed")

    if any(sec == tls_section and tls_offset <= off < tls_next
           for sec, off in refs):
        raise ValueError("TLS record contains pointer relocations")

    chosen.append(dict(
        symbol=tls_name,
        public=True,
        alignment=4,
        explicit_alignment=4,
        section="__const",
        segment="__TEXT",
        bytes=tls_bytes,
        pointers=[],
        native_items=[("bytes", tls_bytes)],
    ))

    evidence.append(dict(
        symbol=tls_name,
        source=wifi_constants_SOURCE,
        line=tls_members[0].line,
        original_owner="resident",
        original_offset=tls_offset,
        size=len(tls_bytes),
        alignment=4,
        bytes_hex=tls_bytes.hex(),
        sha256=hashlib.sha256(tls_bytes).hexdigest(),
        pointer_count=0,
        aliases={},
    ))
    # END VERIFIED TLS RODATA

    # END VERIFIED EXTRA WIFI LITERALS

    for alias, (owner, offset) in wifi_constants_ALIASES.items():
        if labels[alias] != ('.data', labels[owner][1]+offset):
            raise ValueError('Wi-Fi alias position changed')
    return chosen, evidence


def wifi_constants_main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--game', required=True, type=Path)
    p.add_argument('--output', type=Path)
    p.add_argument('--report', required=True, type=Path)
    p.add_argument('--validate', type=Path)
    p.add_argument('--coff', action='store_true')
    a = p.parse_args()
    blocks, records = wifi_constants_selected(a.game)
    result = dict(source=wifi_constants_SOURCE, source_sha256=wifi_constants_SHA256, owner='resident',
                  partial_member=True, records=records, public_aliases=wifi_constants_ALIASES)
    if a.output:
        a.output.parent.mkdir(parents=True, exist_ok=True)
        text = wifi_constants_emit_reviewed(blocks, 'coff' if a.coff else 'macho')
        if not a.output.exists() or a.output.read_text() != text:
            a.output.write_text(text)
    if a.validate:
        result['object'] = str(a.validate)
        result['validation'] = wifi_constants_validate_object(a.validate, blocks)
    a.report.parent.mkdir(parents=True, exist_ok=True)
    a.report.write_text(json.dumps(result, indent=2)+'\n')

def cli_native_wifi_constants():
    wifi_constants_main()


import subprocess


wifi_bss_safe_SOURCE = "lib/asm/wifi_bss.s"
wifi_bss_safe_PIN = 'f26f411ea93acd16047869cbf07e5ddb7c0b359e050d37cdebf4f8b48736442b'

# Original extents, including any trailing storage padding.
wifi_bss_safe_GROUPS = {
    "gSocHostName": (260, {}),
    "gSocInetNtoABuffer": (16, {}),
    "gCpsTcpSendHeader": (26, {}),
    "gCpsSslRandomPool": (
        20, {"gCpsSslRandomPoolLast": 19}
    ),
    "gCpsArpCache": (96, {"gCpsArpCacheTick": 10}),
    "gCpsSslRandomState": (8, {}),
    "gCpsSslSessionCache": (368, {}),
    "gCpsMacAddress": (42, {}),
}

def wifi_bss_safe_generate(game, output, report, validate_source=False, coff=False):
    path = game / wifi_bss_safe_SOURCE
    if hashlib.sha256(path.read_bytes()).hexdigest() != wifi_bss_safe_PIN:
        raise ValueError("Original Wi-Fi BSS source drift")

    blocks = wifi_bss_safe_parse(path)
    raw, labels, refs = wifi_bss_safe_raw_layout(blocks)
    records = []
    asm = ["// Source-pinned Nintendo resident BSS storage"]

    for name, (size, aliases) in wifi_bss_safe_GROUPS.items():
        section, start = labels[name]
        if section != ".bss":
            raise ValueError("Unexpected BSS section: " + name)

        next_offsets = [
            off for sec, off in labels.values()
            if sec == section and off > start + max(
                aliases.values(), default=0
            )
        ]
        end = min(
            next_offsets, default=len(raw[section])
        )

        if end - start != size:
            raise ValueError(
                "Original record extent mismatch: "
                + name + " expected " + str(size)
                + " observed " + str(end-start)
            )

        interior = {
            label: off-start
            for label, (sec, off) in labels.items()
            if sec == section and start <= off < end
        }

        expected = {name: 0, **aliases}
        if interior != expected:
            raise ValueError(
                "Original aliases changed: " + name
                + " " + repr(interior)
            )

        if any(
            b.symbol == name and not b.public
            for b in blocks
        ):
            raise ValueError("Original symbol not public: " + name)

        asm += [
            ".section __DATA,__bss,zerofill",
            ".p2align 2",
            ".globl _" + name,
            "_" + name + ":",
        ]

        position = 0
        for alias, offset in sorted(
            aliases.items(), key=lambda x: x[1]
        ):
            if offset < position or offset >= size:
                raise ValueError("Invalid interior alias")
            if offset > position:
                asm.append(".space " + str(offset-position))
            asm += [".globl _"+alias, "_"+alias+":"]
            position = offset

        if position < size:
            asm.append(".space " + str(size-position))

        records.append({
            "symbol": name,
            "original_offset": start,
            "size": size,
            "aliases": aliases,
            "original_owner": "resident",
        })


    # NATIVE_CPS_STATE_CONTRACT
    # Original guest offsets are verified above by the
    # source-pinned generator; native layout is ABI-specific.
    cps_section, cps_start = labels["gCpsState"]
    if cps_section != ".bss":
        raise ValueError("CPS storage moved")

    original_offsets = {'gCpsState': 0, 'gCpsAlloc': 20, 'gCpsFree': 64, 'gSoclNetmask': 28, 'gSoclGateway': 44, 'gSoclHostAddress': 80, 'gCpsDnsServers': 96, 'gCpsRandom': 104}
    native_offsets = {'gCpsState': 0, 'gCpsAlloc': 24, 'gCpsFree': 80, 'gSoclNetmask': 40, 'gSoclGateway': 56, 'gSoclHostAddress': 108, 'gCpsDnsServers': 132, 'gCpsRandom': 144}

    for symbol, expected in original_offsets.items():
        sec, off = labels[symbol]
        if sec != cps_section or off-cps_start != expected:
            raise ValueError("CPS original alias drift: " + symbol)

    next_labels = [
        off for sec,off in labels.values()
        if sec == cps_section and
        off > labels["gCpsRandom"][1]
    ]
    if min(next_labels)-cps_start != 128:
        raise ValueError("Original CPS extent drift")

    asm += [
        ".section __DATA,__bss,zerofill",
        ".p2align 3",
    ]

    position = 0
    for symbol, offset in sorted(
        native_offsets.items(), key=lambda pair: pair[1]
    ):
        if offset < position or offset >= 168:
            raise ValueError("Invalid native CPS offset")
        if offset > position:
            asm.append(".space " + str(offset-position))
        asm += [
            ".globl _" + symbol,
            "_" + symbol + ":"
        ]
        position = offset

    asm.append(".space " + str(168-position))
    records.append({
        "symbol":"gCpsState",
        "original_offset":cps_start,
        "original_size":128,
        "native_size":168,
        "original_aliases":original_offsets,
        "native_aliases":native_offsets,
        "original_owner":"resident",
    })


    # NATIVE_WCM_THREAD_CONTRACT
    # Original guest offsets and compiler-derived native sizes.
    expected_guest = {'gCpsTcpipThread': 948, 'gWcmWork': 6936, 'gWcmCpsif': 6940, 'gWcmCpsifSendQueue': 6944, 'gWcmCpsifMutex': 6952}
    base_offset = labels["gCpsState"][1]
    for symbol, absolute in expected_guest.items():
        sec, off = labels[symbol]
        if sec != ".bss" or off-base_offset != absolute-0x014c:
            raise ValueError("Original Wi-Fi BSS drift: " + symbol)

    # Distinct typed native objects, each with 8-byte alignment.
    # WCM subobjects are aliases into one WcmCpsif allocation.
    asm += [
        ".section __DATA,__bss,zerofill",
        ".p2align 3",
        ".globl _gCpsTcpipThread",
        "_gCpsTcpipThread:",
        ".space 424",
        ".p2align 3",
        ".globl _gWcmWork",
        "_gWcmWork:",
        ".space 8",
        ".p2align 3",
        ".globl _gWcmCpsif",
        "_gWcmCpsif:",
        ".space 8",
        ".globl _gWcmCpsifSendQueue",
        "_gWcmCpsifSendQueue:",
        ".space 16",
        ".globl _gWcmCpsifMutex",
        "_gWcmCpsifMutex:",
        ".space 72",
    ]
    records.extend([
        dict(symbol="gCpsTcpipThread",native_size=424),
        dict(symbol="gWcmWork",native_size=8),
        dict(
            symbol="gWcmCpsif",native_size=96,
            native_aliases={
                "gWcmCpsifSendQueue":8,
                "gWcmCpsifMutex":24,
            },
        ),
    ])

    output.parent.mkdir(parents=True, exist_ok=True)
    content = "\n".join(asm)+"\n"
    if coff:
        content = content.replace(".section __DATA,__bss,zerofill", ".bss")
        content = re.sub(r"^(\.globl )?_(\w+)(:?)$", r"\1\2\3", content, flags=re.M)
    if validate_source:
        if output.read_text() != content:
            raise ValueError("Generated Wi-Fi BSS source differs from pinned recipe")
    else:
        output.write_text(content)
    report.write_text(json.dumps({
        "source": wifi_bss_safe_SOURCE,
        "source_sha256": wifi_bss_safe_PIN,
        "records": records,
    }, indent=2)+"\n")

def wifi_bss_safe_validate(obj):
    p = subprocess.run(
        ["nm", "-g", "-P", str(obj)],
        capture_output=True, text=True, check=True
    )

    found = {}
    for line in p.stdout.splitlines():
        fields = line.split()
        if len(fields) >= 3 and fields[0].startswith("_"):
            if fields[1].upper() == "U":
                raise ValueError("Unexpected undefined import")
            found[fields[0]] = int(fields[2], 16)

    expected = {
        "_" + name
        for name, (_, aliases) in wifi_bss_safe_GROUPS.items()
        for name in [name, *aliases]
    }

    expected.update({
        "_gCpsState", "_gCpsAlloc", "_gCpsFree",
        "_gCpsDnsServers", "_gCpsRandom"
    })


    expected.update({
        "_gSoclNetmask", "_gSoclGateway", "_gSoclHostAddress",
        "_gCpsTcpipThread", "_gWcmWork",
        "_gWcmCpsif", "_gWcmCpsifSendQueue",
        "_gWcmCpsifMutex",
    })

    if set(found) != expected:
        raise ValueError(
            "Unexpected native exports: "
            + repr(sorted(set(found)^expected))
        )

    if found["_gCpsSslRandomPoolLast"] - \
       found["_gCpsSslRandomPool"] != 19:
        raise ValueError("Random pool alias offset changed")

    if found["_gCpsArpCacheTick"] - \
       found["_gCpsArpCache"] != 10:
        raise ValueError("ARP cache tick alias offset changed")


    for symbol, offset in {'gCpsState': 0, 'gCpsAlloc': 24, 'gCpsFree': 80, 'gSoclNetmask': 40, 'gSoclGateway': 56, 'gSoclHostAddress': 108, 'gCpsDnsServers': 132, 'gCpsRandom': 144}.items():
        actual = found["_" + symbol] - found["_gCpsState"]
        if actual != offset:
            raise ValueError(
                "Native CPS alias offset mismatch: "
                + symbol + " observed=" + str(actual)
            )


    wcm = found["_gWcmCpsif"]
    if found["_gWcmCpsifSendQueue"] - wcm != 8:
        raise ValueError("WCM native queue offset mismatch")
    if found["_gWcmCpsifMutex"] - wcm != 24:
        raise ValueError("WCM native mutex offset mismatch")

    return found

def wifi_bss_safe_main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--game", type=Path, required=True)
    ap.add_argument("--output", type=Path, required=True)
    ap.add_argument("--report", type=Path, required=True)
    ap.add_argument("--validate", type=Path)
    ap.add_argument("--coff", action="store_true")
    a = ap.parse_args()
    wifi_bss_safe_generate(a.game, a.output, a.report, validate_source=bool(a.validate), coff=a.coff)
    if a.validate:
        exports = wifi_bss_safe_validate(a.validate)
        print("VERIFIED:",len(exports),"strong BSS definitions")

def cli_native_wifi_bss_safe():
    wifi_bss_safe_main()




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


def hash1_main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--asm", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    output = hash1_generate(args.source.read_text(), args.asm.read_text())
    args.output.parent.mkdir(parents=True, exist_ok=True)
    if not args.output.exists() or args.output.read_text() != output:
        args.output.write_text(output)

def cli_native_hash1():
    hash1_main()



mi_FUNCTIONS={
    'MIi_CpuClear16':['uint16_t','uint32_t','uint32_t'],
    'MIi_CpuClear32':['uint32_t']*3,
    'MIi_CpuClearFast':['uint32_t']*3,
    'MIi_CpuCopy16':['uint32_t']*3,
    'MIi_CpuCopy32':['uint32_t']*3,
    'MI_CpuFill8':['uint32_t','uint8_t','uint32_t'],
    'MI_CpuCopy8':['uint32_t']*3,
}


def mi_translate(text,source):
    if source.name!='mi_memory.c' or hashlib.sha256(text.encode()).hexdigest()!='7bfc34240ca43ec5c45773a7dad14547b0bb38fe7638c055a0f735e0aa0eb592':
        raise ValueError('original MI source changed')
    output=['/* Direct original MI instruction translation. Generated; MIT. */', '#include "guest32/guest32_mi.h"']
    for name,types in mi_FUNCTIONS.items():
        body=re.search(r'asm void '+name+r'\([^\n]*\) \{\n(.*?)\n\}',text,re.S)
        if not body:raise ValueError('original MI function missing: '+name)
        output.append('void guest32_'+name+'(void *ram,'+','.join(t+' a'+str(i) for i,t in enumerate(types))+'){')
        output.append('uint32_t '+','.join('r'+str(i)+'='+('a'+str(i) if i<3 else '0') for i in range(13))+';')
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
                    statements.append(reg+'=g32_mi_read(ram,'+address+',4);' if op=='ldmia' else 'g32_mi_write(ram,'+address+','+reg+',4);')
                statement=''.join(statements)+base+'+='+str(4*len(registers))+'u;'
            elif op in ('ldr','ldrh','str','strh'):
                m=re.fullmatch(r'(r\d+), \[(r\d+)(?:, (#[^-\]]+|#-\d+|r\d+))?\](?:, #(\d+))?',args)
                if not m:raise ValueError('MI memory operand: '+line)
                reg,base,offset,post=m.groups();address=base
                if offset:address+='-'+offset[2:]+'u' if offset.startswith('#-') else '+'+value(offset)
                width=2 if op.endswith('h') else 4
                statement=reg+'=g32_mi_read(ram,'+address+','+str(width)+');' if op.startswith('ldr') else 'g32_mi_write(ram,'+address+','+reg+','+str(width)+');'
                if post:statement+=base+'+='+post+'u;'
            else:
                parts=args.split(', ')
                if op=='cmp':
                    if len(parts)!=2:raise ValueError('MI compare')
                    x,y=map(value,parts)
                    statement='zero=('+x+'=='+y+');carry=('+x+'>='+y+');less=((int32_t)'+x+'<(int32_t)'+y+');'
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


def mi_main():
    import argparse
    import json
    from pathlib import Path
    from native_overlay_link import symbols
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--archive',type=Path,required=True);p.add_argument('--source',type=Path,required=True);p.add_argument('--out',type=Path,required=True);p.add_argument('--nm',required=True)
    a=p.parse_args();original=a.source.read_text();mi_translate(original,a.source)
    archive=a.archive.resolve();actual=symbols(archive,nm=a.nm)
    identities={'_guest32_'+n:n for n in mi_FUNCTIONS}
    if actual!=identities.keys():raise ValueError('MI emitted provider inventory changed')
    member='lib/NitroSDK/src/mi/mi_memory.o'
    family=dict(archive=str(archive),sha256=hashlib.sha256(archive.read_bytes()).hexdigest(),
        original_members={member:hashlib.sha256(original.encode()).hexdigest()},symbols={s:member for s in actual},
        original_identities=identities,abi_representation='guest32',
        signature_validation='original register widths; checked instruction memory spans',
        scope='seven original ARM routines translated instruction by instruction; not a complete replacement SDK object')
    a.out.write_text(json.dumps(dict(schema=1,families={'MI_memory':family}),indent=2)+'\n')

def cli_native_mi():
    mi_main()


from dataclasses import dataclass


@dataclass(frozen=True)
class storage_SourceLayout:
    """One operation's parsed source; shared across its independent regions."""
    source: Path
    blocks: tuple
    raw: dict
    labels: dict
    references: dict

    @classmethod
    def read(cls, source):
        source = Path(source)
        blocks = tuple(storage_parse(source))
        return cls(source, blocks, *storage_raw_layout(blocks))
dwc_native_data_SourceLayout = storage_SourceLayout


@dataclass(frozen=True)
class storage_Field:
    guest: int
    native: int
    width: int
    kind: str = 'scalar'
    target: str = ''
dwc_native_data_Field = storage_Field


@dataclass(frozen=True)
class storage_Record:
    start: int
    guest_size: int
    native_size: int
    alignment: int
    fields: tuple
    type_name: str
dwc_native_data_Record = storage_Record


def storage_compile_region(source, section, start, end, records=(), *, owner,
                   requested_owner, exports=None, function_targets=()):
    if requested_owner != owner:
        raise ValueError('Cross-owner storage admission: '+owner+' -> '+requested_owner)
    layout = source if isinstance(source, storage_SourceLayout) else storage_SourceLayout.read(source)
    source, blocks = layout.source, layout.blocks
    raw, labels, references = layout.raw, layout.labels, layout.references
    if not 0 <= start < end <= len(raw[section]):
        raise ValueError('Invalid complete storage region')
    records = sorted(records, key=lambda r: r.start)
    prior = start
    for record in records:
        if record.alignment <= 0 or record.alignment & (record.alignment-1) or record.native_size % record.alignment:
            raise ValueError('Incorrect native record stride/alignment')
        if record.start < prior or record.start+record.guest_size > end:
            raise ValueError('Overlapping or incomplete typed record')
        prior = record.start+record.guest_size
    consumed, address_map, output, items = set(), {}, bytearray(), []
    transformations = []

    def numeric(data):
        if data:
            items.append(('bytes', bytes(data)))
            output.extend(data)

    def raw_span(lo, hi):
        if any(sec == section and lo <= pos < hi for sec, pos in references):
            raise ValueError('Unverified pointer-bearing data cannot be supplied as zeros')
        for label, (sec, pos) in labels.items():
            if sec == section and lo <= pos < hi:
                address_map[label] = len(output)+pos-lo
        numeric(raw[section][lo:hi])

    cursor = start
    for record in records:
        raw_span(cursor, record.start)
        numeric(bytes((-len(output)) % record.alignment))
        base = len(output)
        native_cursor = 0
        coverage = set()
        for f in sorted(record.fields, key=lambda f: f.native):
            width = 8 if f.kind in ('data', 'function') else f.width
            if f.native < native_cursor or f.native+width > record.native_size:
                raise ValueError('Incorrect native record stride/field offset')
            if f.guest < 0 or f.guest+f.width > record.guest_size:
                raise ValueError('Field outside original record')
            if coverage & set(range(f.guest, f.guest+f.width)):
                raise ValueError('Overlapping original field')
            coverage.update(range(f.guest, f.guest+f.width))
            numeric(bytes(f.native-native_cursor))
            at = record.start+f.guest
            if f.kind in ('data','function'):
                if f.width != 4 or record.alignment < 8 or f.native % 8:
                    raise ValueError('Relocation width/alignment mismatch')
                original = references.get((section, at))
                if original != (f.target, 4):
                    raise ValueError('Missing original pointer target or relocation width mismatch')
                if (f.kind == 'function') != (f.target in function_targets):
                    raise ValueError('Wrong callback target type')
                items.append(('pointer', f.target))
                output.extend(bytes(8))
                consumed.add((section, at))
            elif f.kind == 'null':
                if f.width != 4 or record.alignment < 8 or f.native % 8:
                    raise ValueError('Invalid native null pointer alignment')
                if raw[section][at:at+4] != bytes(4):
                    raise ValueError('Nonzero original pointer represented as null')
                if any(sec == section and at <= pos < at+4 for sec, pos in references):
                    raise ValueError('Relocated pointer represented as null')
                numeric(bytes(8))
            elif f.kind == 'scalar':
                if any(sec == section and at <= pos < at+f.width for sec, pos in references):
                    raise ValueError('Pointer treated as scalar')
                numeric(raw[section][at:at+f.width])
            else:
                raise ValueError('Unknown field representation')
            for label, (sec, pos) in labels.items():
                if sec == section and at <= pos < at+f.width:
                    if pos != at and f.kind != 'scalar':
                        raise ValueError('Alias points inside widened pointer')
                    address_map[label] = base+f.native+pos-at
            native_cursor = f.native+width
        if coverage != set(range(record.guest_size)):
            raise ValueError('Unaccounted original scalar/padding field')
        numeric(bytes(record.native_size-native_cursor))
        transformations.append(dict(type=record.type_name, original_start=record.start,
                                    original_size=record.guest_size, native_start=base,
                                    native_size=record.native_size,
                                    fields=[f.__dict__ for f in record.fields]))
        cursor = record.start+record.guest_size
    raw_span(cursor, end)
    expected = {key for key in references if key[0] == section and start <= key[1] < end}
    if consumed != expected:
        raise ValueError('Unclassified relocation in storage region')
    private = {b.symbol for b in blocks if not b.public}
    selected = {name: pos for name, pos in address_map.items()
                if exports is None or name in exports or name in private}
    if not selected:
        return [], dict(owner=owner, omitted=True)
    # Split the single region's storage at label coordinates. This retains one
    # backing span and genuine interior aliases, rather than allocating labels.
    events = {}
    for name, offset in selected.items():
        events.setdefault(offset, []).append(name)
    segments, position = [], 0
    native_section = '__data' if section == '.data' else '__const'
    for kind, value in items:
        if kind == 'pointer':
            segments.append((position, position+8, kind, value)); position += 8
        else:
            segments.append((position, position+len(value), kind, value)); position += len(value)
    result = []
    boundaries = sorted(set(events) | {0, len(output)})
    for i, lo in enumerate(boundaries[:-1]):
        hi = boundaries[i+1]
        names = sorted(events.get(lo, []))
        if not names:
            # A local backing label is not a fabricated public provider.
            names = ['Lnative_storage_'+str(start)+'_'+str(lo)]
        for j, name in enumerate(names):
            part = []
            if j == len(names)-1:
                for a,b,kind,value in segments:
                    if a < hi and b > lo:
                        if kind == 'pointer':
                            if a < lo or b > hi:
                                raise ValueError('Alias offset mismatch in native relocation')
                            part.append((kind,value))
                        else:
                            part.append((kind,value[max(lo-a,0):min(hi-a,b-a)]))
            result.append(dict(symbol=name, public=name in selected and name not in private, section=native_section,
                               alignment=1,
                               native_items=part,
                               bytes=b''.join(v for k,v in part if k=='bytes'),
                               pointers=[v for k,v in part if k=='pointer']))
    result[0]['explicit_alignment'] = 8 if records else 4
    result[0]['alignment'] = 8 if records else 4
    return result, dict(owner=owner, source=str(source), section=section,
                        original_range=[start,end], native_size=len(output),
                        labels=selected, transformations=transformations,
                        pointer_count=len(consumed),
                        scalar_bytes=sum(len(v) for k,v in items if k=='bytes'))
dwc_native_data_compile_region = storage_compile_region


gamespy_b0_native_NSOCK = 'typedef struct NSockAddr {\n    u8 len;\n    u8 family;\n    u16 port;\n    u32 addr;\n} NSockAddr;'
gamespy_b0_native_ISTATE = 'typedef struct IState {\n    int state;      // 0x00\n    int sock;       // 0x04\n    NSockAddr addr; // 0x08\n    u8 buf[0x40];   // 0x10\n    int len;        // 0x50\n    u32 time;       // 0x54\n    int retries;    // 0x58\n} IState;'


import struct
from native_image_graph import parse_manifest as dwc_native_data_parse_manifest, ownership as dwc_native_data_ownership

dwc_native_data_INPUTS = Path(__file__).parent.joinpath('data/catalogue.json.gz')
dwc_native_data_DATA = 'lib/NitroDWC/asm/dwc_lib_data.s'
dwc_native_data_RODATA = 'lib/NitroDWC/asm/dwc_lib_rodata.s'
dwc_native_data_WIFI = 'lib/asm/wifi_data.s'
dwc_native_data_CALLBACKS = ('BucketSetValue','BucketAdd','BucketSub','BucketMult','BucketDiv','BucketConcat','BucketAvg',
             'BucketIntOp','BucketDoubleOp','BucketStringOp','TeamBucketIntOp','TeamBucketDoubleOp',
             'TeamBucketStringOp','PlayerBucketIntOp','PlayerBucketDoubleOp','PlayerBucketStringOp')
dwc_native_data_MEASURE = {
    'SocketState': ('Ov00SocketState', ('lastError','hName','hAliases','hAddrType','hLength','hAddrList','addr','addrList')),
    'Ca': ('CpsRootCa', ('name','modulusLength','modulus','exponentLength','exponent')),
    'Key': ('KeyTable', ('keys',)),
    'Persist': ('PersistSocket', ('socket','port','key')),
    'PersistBlock': ('NativePersistBlock', tuple('callback'+str(i) for i in range(16))),
    'BucketGlobals': ('BucketGlobals', ('intValue','defaultSet','doubleValue')),
    'PersistWork': ('PersistWork', ('values',)),
    'SoclState': ('SoclState', ('lastIp','addressState','ctrlSocket','cpsConfig')),
    'Pool': ('SoclCommandPacketPool', ('queue',)),
    'SocketParam': ('SoclSocketParam', ()),
    'SslConfig': ('CpsSslConfig', ()),
    'CpsSocket': ('CpsSocket', ('boundRemoteIp','localPort','remotePort','remoteIp')),
    'Fragment': ('CpsFragment', ()),
    'CpsState': ('CpsState', ('alloc','free','netmask','gateway','hostIp','dns','random')),
    'Thread': ('OSThread', ()),
    'Login': ('LoginGlobal', ()),
    'Auth': ('AuthState', ('work','userId')),
    'AuthInfo': ('AuthWiFiInfo', ()),
    'NetCheck': ('NetCheckState', ('redirected','httpParams','authParams')),
}


def dwc_native_data_pin(game):
    for source, expected in read_catalogue(dwc_native_data_INPUTS)['dwc_native_inputs'].items():
        if hashlib.sha256((game/source).read_bytes()).hexdigest() != expected:
            raise ValueError('Original data/consumer source drift: '+source)


def dwc_native_data_abi_source(game):
    dwc_native_data_pin(game)
    key = re.search(r'typedef struct KeyTable \{.*?\} KeyTable;',
                    (game/'lib/NitroDWC/src/ap_connect.c').read_text(), re.S)[0]
    s = '#include <stddef.h>\n#include <stdint.h>\n#include <cps/cps_ssl_internal.h>\n#include <dwc/persist_internal.h>\n#include <dwc/dwc_main_internal.h>\n#include <dwc/auth_internal.h>\n#include <nitrowifi/socl_internal.h>\n'+key+'\n'
    from native_sources import native_socket_state
    s += native_socket_state((game/'lib/NitroDWC/src/gs_platform.c').read_text())[1]+'\n'
    s += 'typedef struct NativePersistBlock { PersistSocket socket;\n'
    s += ''.join('__typeof__(&'+name+') callback'+str(i)+';\n' for i,name in enumerate(dwc_native_data_CALLBACKS))
    s += ('} NativePersistBlock;\n'
          '#ifdef _WIN32\n__attribute__((section(".dwcabi")))\n#endif\n'
          'const uint32_t HG_DwcNativeLayout[] = {\n')
    for _, (ty, fields) in dwc_native_data_MEASURE.items():
        s += 'sizeof('+ty+'), _Alignof('+ty+'),'
        s += ''.join('offsetof('+ty+','+f+'),' for f in fields)+'\n'
    return s+'};\n'


def dwc_native_data_read_abi(path, coff=False):
    if coff:
        data = path.read_bytes()
        machine, count = struct.unpack_from('<HH', data)
        if machine not in (0x8664, 0xaa64):
            raise ValueError('Unexpected native DWC COFF machine')
        sections = (struct.unpack_from('<8sIIIIIIHHI', data, 20 + index * 40)
                    for index in range(count))
        _, _, _, length, start, *_ = next(row for row in sections if row[0] == b'.dwcabi\0')
    else:
        data, sections, symbols = dwc_native_data_read_object(path)
        symbol = next(s for s in symbols if s['name']=='_HG_DwcNativeLayout')
        section = sections[symbol['section']-1]
        start = section['offset']+symbol['value']-section['address']
    count = sum(2+len(fields) for _,fields in dwc_native_data_MEASURE.values())
    if coff and length != count * 4:
        raise ValueError('Unexpected native DWC layout table extent')
    values = iter(struct.unpack_from('<'+str(count)+'I',data,start))
    result = {}
    for name, (_,fields) in dwc_native_data_MEASURE.items():
        result[name] = dict(size=next(values), alignment=next(values),
                            fields={f:next(values) for f in fields})
    if result['Ca']['size']!=40 or result['Key']['size']!=32 or result['Persist']['size']!=16:
        raise ValueError('Incorrect native record stride')
    return result


def dwc_native_data_view(game, relative):
    blocks = dwc_native_data_parse(game/relative)
    raw, labels, refs = dwc_native_data_raw_layout(blocks)
    return blocks, raw, labels, refs


def dwc_native_data_make(game, abi):
    dwc_native_data_pin(game)
    # All regions consume the same source bytes during this invocation. Do not
    # reparse a complete assembly file for every label or typed record.
    sources = {}
    def source_layout(relative):
        if relative not in sources:
            sources[relative] = dwc_native_data_SourceLayout.read(game/relative)
        return sources[relative]
    def source_view(relative):
        layout = source_layout(relative)
        return layout.blocks, layout.raw, layout.labels, layout.references
    owners = dwc_native_data_ownership(dwc_native_data_parse_manifest(game/'main.lsf'))
    result = {'OVY_0': [], 'main': []}
    reports, blocked = [], []
    roots, raw, labels, refs = source_view(dwc_native_data_DATA)
    source_roots = [refs[('.data',labels['gDwcRootCaList'][1]+4*i)][0] for i in range(12)]
    if len(set(source_roots)) != 12:
        raise ValueError('Root CA table order/identity drift')
    records = []
    def ptr_array(name, count, section='.data'):
        start=labels[name][1]
        fields=tuple(dwc_native_data_Field(4*i,8*i,4,'data',refs[(section,start+4*i)][0]) for i in range(count))
        return dwc_native_data_Record(start,4*count,8*count,8,fields,name)
    for name,count in [('gDwcRootCaList',12),('gDwcConnTestUrl',1),('gDwcMonthNames',12),
                       ('gDwcBase64Alphabet',1),('DWCi_AC_SsidKeyTable',4)]:
        records.append(ptr_array(name,count))
    for name in source_roots:
        start=labels[name][1]; fields=[]
        for i,field in enumerate(dwc_native_data_MEASURE['Ca'][1]):
            kind='data' if i%2==0 else 'scalar'
            fields.append(dwc_native_data_Field(i*4,abi['Ca']['fields'][field],4,kind,
                                refs[('.data',start+i*4)][0] if kind=='data' else ''))
        records.append(dwc_native_data_Record(start,20,abi['Ca']['size'],abi['Ca']['alignment'],tuple(fields),'CpsRootCa:'+name))
    start=labels['ov00_022198D8'][1]
    fields=[dwc_native_data_Field(0,abi['Persist']['fields']['socket'],4), dwc_native_data_Field(4,abi['Persist']['fields']['port'],4),
            dwc_native_data_Field(8,abi['Persist']['fields']['key'],4,'data',refs[('.data',start+8)][0])]
    for i,name in enumerate(dwc_native_data_CALLBACKS):
        if refs[('.data',start+12+4*i)] != (name,4):
            raise ValueError('Wrong callback target type/order')
        fields.append(dwc_native_data_Field(12+4*i,abi['PersistBlock']['fields']['callback'+str(i)],4,'function',name))
    records.append(dwc_native_data_Record(start,76,abi['PersistBlock']['size'],8,tuple(fields),
                          'PersistSocket followed by separate callback slots'))
    # Existing original-source providers retain their symbols and allocations.
    existing = {'sStr_0000','sStr_Empty','sStr_HttpsNasDevNintendowifiNetAc',
                'sStr_HttpsNasNintendowifiNetAc_4','sStr_HttpsNasTestNintendowifiNetAc_2'}
    exports={b.symbol for b in roots if b.public}-existing
    def region(relative,sec,lo,hi,typed,exports,owner):
        if owners[relative[:-2]+'.o'] != [owner]:
            raise ValueError('Original source owner conflict: '+relative)
        blocks,report=dwc_native_data_compile_region(source_layout(relative),sec,lo,hi,typed,owner=owner,
                                     requested_owner=owner,exports=exports,function_targets=dwc_native_data_CALLBACKS)
        result[owner].extend(blocks);reports.append(report)
    # All scalar/certificate/string bytes through the start of the QR aggregate
    # are retained, including gaps. No pointer gaps are replaced with zeros.
    region(dwc_native_data_DATA,'.data',0,labels['current_rec'][1],records,exports,'OVY_0')
    # Original QR storage, widened only at verified pointer/record boundaries.
    current = labels['current_rec'][1]
    static = labels['static_qr2_rec'][1]
    keys = labels['qr2_registered_key_list'][1]

    assert static == current + 4, 'QR current/static adjacency drift'
    assert raw['.data'][static:static+4] == bytes([255])*4
    assert raw['.data'][static+4:static+272] == bytes(268)

    current_record = dwc_native_data_Record(
        current, 4, 8, 8,
        (dwc_native_data_Field(0,0,4,'data','static_qr2_rec'),),
        'QRRecord *'
    )

    static_fields = (
        dwc_native_data_Field(0,0,4,'scalar'),
        *(dwc_native_data_Field(i,i,4,'scalar') for i in range(4,272,4)),
    )
    static_record = dwc_native_data_Record(
        static, 272, 320, 8, tuple(static_fields), 'QRRecord'
    )

    assert raw['.data'][keys+120:keys+1016] == bytes(896)
    key_fields = tuple(
        dwc_native_data_Field(4*i,8*i,4,'data',refs[('.data',keys+4*i)][0])
        if i < 30 else dwc_native_data_Field(4*i,8*i,4,'null')
        for i in range(254)
    )
    key_record = dwc_native_data_Record(
        keys, 1016, 2040, 8, key_fields, 'char *[255]'
    )

    # These are independent original labels; admit their complete native
    # regions while leaving all other unknown QR/server data blocked.
    qr_records = {
        'current_rec': current_record,
        'static_qr2_rec': static_record,
        'qr2_registered_key_list': key_record,
    }

    # Later source strings are complete fixed-byte objects; unknown QR records
    # and pointer tables remain blocked rather than receiving raw zero storage.
    for i,b in enumerate(roots):
        sec,lo=labels[b.symbol]
        if sec!='.data' or lo<labels['current_rec'][1]: continue
        hi=labels[roots[i+1].symbol][1] if i+1<len(roots) else len(raw[sec])
        if b.symbol in qr_records:
            record = qr_records[b.symbol]
            assert lo == record.start, 'QR label location drift'
            assert hi >= lo + record.guest_size, 'QR region truncated'
            region(dwc_native_data_DATA,sec,lo,hi,(record,),exports,'OVY_0')
        elif b.symbol.startswith(('sStr_','sFmt_','sKey_')) and not any(s==sec and lo<=p<hi for s,p in refs):
            region(dwc_native_data_DATA,sec,lo,hi,(),{b.symbol},'OVY_0')
        else:
            blocked.append(dict(source=dwc_native_data_DATA,symbol=b.symbol,start=lo,end=hi,
                                reason='Unverified QR/server native aggregate'))
    rb,rr,rl,rrefs=source_view(dwc_native_data_RODATA)
    exp={b.symbol for b in rb if b.public}
    region(dwc_native_data_RODATA,'.rodata',0,rl['ov00_022160F0'][1],(),exp,'OVY_0')
    blocked.append(dict(source=dwc_native_data_RODATA,symbol='ov00_022160F0',start=176,end=195,
                        reason='No verified native consumer type for 19-byte pointer-bearing record'))
    sb=rl['sbSkippedKeys'][1]
    region(dwc_native_data_RODATA,'.rodata',195,len(rr['.rodata']),
           (dwc_native_data_Record(sb,8,16,8,tuple(dwc_native_data_Field(4*i,8*i,4,'data',rrefs[('.rodata',sb+4*i)][0]) for i in range(2)),'char *[2]'),),exp,'OVY_0')
    # Middleware has legal leading version-section alignment that the ordinary
    # storage parser intentionally rejects. Handle only this pinned grammar.
    metadata=(game/'asm/middleware.s').read_text()
    if owners['asm/middleware.o'] != ['main']:
        raise ValueError('Middleware owner drift')
    grammar=r'\.balign 4, 0\s+(_version_\w+):\s+\.asciz "([^"\n]+)"'
    entries=re.findall(grammar,metadata)
    if len(entries)!=7: raise ValueError('Middleware metadata grammar drift')
    for name,text in entries:
        if name=='_version_NINTENDO_DWC_LOBBY': continue # existing provider
        data=text.encode('ascii')+b'\0'
        result['main'].append(dict(symbol=name,public=True,section='__const',
                                  alignment=4,explicit_alignment=4,native_items=[('bytes',data)],bytes=data,pointers=[]))

    # Resident initialized data. Existing admitted constant definitions are
    # preserved; their bytes may occur in this backing span without re-export.
    wifi_selected = wifi_constants_selected
    wb,wr,wl,wrefs=source_view(dwc_native_data_WIFI)
    existing_wifi,_=wifi_selected(game)
    wexp={b.symbol for b in wb if b.public}-{b['symbol'] for b in existing_wifi}
    # The first pointer is initialized to NULL, with an adjacent s32. The
    # explicit pointer type is provided by socl_internal.h, not inferred zeros.
    # Compile this pair separately below; remaining scalar bytes remain exact.
    lo=wl['gSoclUdpSocketParam'][1]
    ptr=wl['gCpsCertOids'][1]
    record=dwc_native_data_Record(ptr,24,48,8,tuple(dwc_native_data_Field(4*i,8*i,4,'data',wrefs[('.data',ptr+4*i)][0]) for i in range(6)), 'const char *[6]')
    region(dwc_native_data_WIFI,'.data',lo,len(wr['.data']),(record,),wexp,'main')
    region(dwc_native_data_WIFI,'.rodata',0,len(wr['.rodata']),(),wexp,'main')
    # gSoclConfig's null native pointer is represented by a typed zero object,
    # and _0211062C remains the neighboring signed scalar with native alignment.
    result['main'].append(dict(symbol='gSoclConfig',public=True,section='__data',alignment=8,
                               native_items=[('bytes',bytes(8))],bytes=bytes(8),pointers=[]))
    result['main'].append(dict(symbol='_0211062C',public=True,section='__data',alignment=1,
                               native_items=[('bytes',bytes(wr['.data'][4:8]))],bytes=bytes(wr['.data'][4:8]),pointers=[]))
    # Source-verified native BSS aggregates: aliases share a single allocation.
    def zero(name,size,aliases,source,guest_size):
        bs,br,bl,_=source_view(source);sec,start=bl[name]
        after=[p for s,p in bl.values() if s==sec and p>=start+guest_size]
        if min(after,default=len(br[sec]))!=start+guest_size:
            raise ValueError('Original BSS aggregate extent drift: '+name)
        original={n:p-start for n,(s,p) in bl.items() if s==sec and start<=p<start+guest_size}
        if set(original)!=set(aliases): raise ValueError('BSS aliases incomplete: '+name)
        position=0; blocks=[]
        for n,off in sorted(aliases.items(),key=lambda pair:pair[1]):
            if off<position or off>=size: raise ValueError('Alias offset mismatch')
            if blocks: blocks[-1]['native_items']=[('bytes',bytes(off-position))];blocks[-1]['bytes']=bytes(off-position)
            blocks.append(dict(symbol=n,public=True,section='__bss',alignment=1,
                               native_items=[],bytes=b'',pointers=[]));position=off
        blocks[-1]['native_items']=[('bytes',bytes(size-position))];blocks[-1]['bytes']=bytes(size-position)
        owner=owners[source[:-2]+'.o'][0]
        if owner not in result: raise ValueError('Unverified BSS owner')
        if name in ('gDwcNetCheckState', 'gDwcAuthState'):
            # Member labels must stay in the owner's Mach-O atom. Otherwise
            # ld may reorder them independently even within one source object.
            for block in blocks[1:]: block['alias_owner'] = name
        blocks[0]['alignment']=8; result[owner].extend(blocks)
        reports.append(dict(source=source,owner=owner,bss=name,original_size=guest_size,native_size=size,
                            original_aliases=original,native_aliases=aliases))
    a=abi['SoclState'];zero('gSoclState',a['size'],{'gSoclState':0,'gSoclLastIp':a['fields']['lastIp'],
        'gSoclAddressState':a['fields']['addressState'],'gSoclCtrlSocket':a['fields']['ctrlSocket'],
        'gSoclCpsConfig':a['fields']['cpsConfig']},dwc_native_data_WIFI,64)
    zero('gSoclCommandPackets',abi['Pool']['size'],{'gSoclCommandPackets':0,
         'gSoclCommandPacketQueue':abi['Pool']['fields']['queue']},dwc_native_data_WIFI,36)
    zero('gSoclUdpDropCount',8,{'gSoclUdpDropCount':0},dwc_native_data_WIFI,8)
    for n in ('gSoclSockets','gSoclTrash'): zero(n,8,{n:0},dwc_native_data_WIFI,4)
    wifi_bss='lib/asm/wifi_bss.s'
    zero('gCpsRstSocket',abi['CpsSocket']['size'],{'gCpsRstSocket':0},wifi_bss,100)
    zero('gCpsDhcpSocket',abi['CpsSocket']['size'],{'gCpsDhcpSocket':0,
         '_021D4720':abi['CpsSocket']['fields']['boundRemoteIp']},wifi_bss,100)
    zero('gCpsScavengerThread',abi['Thread']['size'],{'gCpsScavengerThread':0},wifi_bss,192)
    zero('gCpsFragments',8*abi['Fragment']['size'],{'gCpsFragments':0},wifi_bss,448)
    zero('gCpsDhcpSendBuffer',384,{'gCpsDhcpSendBuffer':0,'gCpsDhcpPacket':42},wifi_bss,384)
    for name,size in [('gCpsDhcpRecvBuffer',0x994),('gCpsTcpipStack',0x800),('gWcmRssiCount',4),('gWcmRssi',32)]:
        zero(name,size,{name:0},wifi_bss,size)
    gamespy='lib/NitroDWC/asm/dwc_gamespy_bss.s'
    socket=abi['SocketState']['fields']
    # Original +0 is the null alias pointer; +4 is lastError; +8 starts
    # hostent; +24 is IPv4 scratch; +44 is the two-pointer address list.
    # The next 16 original bytes precede the bucket scratch aggregate.
    bucket=socket['addrList']+2*8+16
    zero('ov00_0221B1AC',bucket+abi['BucketGlobals']['size'],
         {'ov00_0221B1AC':0,'ov00_0221B1B4':socket['hName'],
          'ov00_0221B1C4':socket['addr'],'ov00_0221B1D8':socket['addrList'],
          'ov00_0221B1F0':bucket,
          'ov00_0221B1F8':bucket+abi['BucketGlobals']['fields']['doubleValue']},gamespy,84)
    zero('gPersistWork',abi['PersistWork']['size'],
         {'gPersistWork':0,'ov00_0221B230':abi['PersistWork']['fields']['values']},gamespy,560)
    for name,size in [('GSIACHostname',64),('__GSIACGamename',64),('gDwcGameName',256),
                      ('gDwcSecretKey',256),('gti2ClosingSocket',4),('gti2AddressStringIndex',4),
                      ('gti2AddressStrings',44),('nnRecvBuffer',512),('num_local_ips',4),
                      ('local_ip_list',20),('qr2_hostname',64),('qr2_query_buffer',256)]:
        zero(name,size,{name:0},gamespy,size)
    zero('gDwcLogin',abi['Login']['size'],{'gDwcLogin':0},'lib/NitroDWC/asm/dwc_lib_bss.s',12)
    zero('gDwcAuthState',abi['Auth']['fields']['userId']+abi['AuthInfo']['size'],
         {'gDwcAuthState':0,'ov00_0221A69C':abi['Auth']['fields']['work'],
          'ov00_0221A6A0':abi['Auth']['fields']['userId']},dwc_native_data_RODATA,32)
    a=abi['NetCheck'];zero('gDwcNetCheckState',a['size'],
         {'gDwcNetCheckState':0,'ov00_0221A6BC':a['fields']['redirected'],
          'ov00_0221A6D0':a['fields']['httpParams'],'ov00_0221A6EC':a['fields']['authParams']},dwc_native_data_RODATA,124)
    zero('gDwcHttpTestServer',4,{'gDwcHttpTestServer':0},dwc_native_data_RODATA,4)
    zero('gDwcSvcLocWork',8,{'gDwcSvcLocWork':0},dwc_native_data_RODATA,4)
    return result,dict(regions=reports,blocked=blocked,root_ca_order=source_roots,
                       callbacks=list(dwc_native_data_CALLBACKS),native_abi=abi,
                       source_hashes=read_catalogue(dwc_native_data_INPUTS)['dwc_native_inputs'])



dwc_native_data_QR_STORAGE_SYMBOLS = frozenset((
    "current_rec",
    "static_qr2_rec",
    "qr2_registered_key_list",
))


def dwc_native_data_qr_storage_blocks(result):
    blocks = [
        block for block in result["OVY_0"]
        if block["symbol"] in dwc_native_data_QR_STORAGE_SYMBOLS
    ]
    names = [block["symbol"] for block in blocks]
    if len(blocks) != 3 or set(names) != dwc_native_data_QR_STORAGE_SYMBOLS:
        raise ValueError(
            "QR-only admission requires exactly three original "
            "OVY_0 storage records; found " + repr(names)
        )
    if not all(block["public"] for block in blocks):
        raise ValueError("QR-only records must have public original identities")
    return blocks



dwc_native_data_BULK_STORAGE_MANIFEST = (
    Path(__file__).resolve().parent / "data/catalogue.json.gz"
)


def dwc_native_data_bulk_storage_blocks(result):
    names = read_catalogue(dwc_native_data_BULK_STORAGE_MANIFEST)['dwc_ovy0_bulk_symbols']
    if len(names) != 209 or len(set(names)) != 209:
        raise ValueError("Bulk admission manifest must contain 209 unique symbols")

    wanted = set(names)
    selected = [
        block for block in result["OVY_0"]
        if block["symbol"] in wanted
    ]

    found = [block["symbol"] for block in selected]
    if len(found) != 209 or set(found) != wanted:
        raise ValueError(
            "Bulk admission does not match original OVY_0 records: "
            + repr(sorted(wanted - set(found)))
        )

    if not all(block["public"] for block in selected):
        raise ValueError("Bulk admission contains a private provider")

    qr = dwc_native_data_QR_STORAGE_SYMBOLS
    if wanted & qr:
        raise ValueError("Bulk admission overlaps QR-only storage")

    return selected



dwc_native_data_FRONTIER_STORAGE_MANIFEST = (
    Path(__file__).resolve().parent / "data/catalogue.json.gz"
)


def dwc_native_data_frontier_storage_blocks(result):
    manifest = read_catalogue(dwc_native_data_FRONTIER_STORAGE_MANIFEST)['dwc_ovy0_frontier_symbols']
    if manifest.get("owner") != "OVY_0":
        raise ValueError("Frontier owner must be OVY_0")

    names = manifest["symbols"]
    expected = manifest["expected_count"]

    if expected != 637 or len(names) != expected or len(set(names)) != expected:
        raise ValueError("Invalid frontier manifest cardinality")

    wanted = set(names)
    bulk = set(read_catalogue(dwc_native_data_BULK_STORAGE_MANIFEST)['dwc_ovy0_bulk_symbols'])

    if wanted & (bulk | dwc_native_data_QR_STORAGE_SYMBOLS):
        raise ValueError("Frontier overlaps admitted storage")

    selected = [
        block for block in result["OVY_0"]
        if block["symbol"] in wanted
    ]
    found = [block["symbol"] for block in selected]

    if len(found) != expected or set(found) != wanted:
        raise ValueError(
            "Frontier does not match original storage: "
            + repr(sorted(wanted - set(found)))
        )

    if not all(block["public"] for block in selected):
        raise ValueError("Frontier contains private storage")

    return selected


def dwc_native_data_main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--game',type=Path,required=True);p.add_argument('--out',type=Path,required=True)
    p.add_argument('--abi-object',type=Path);p.add_argument('--validate',type=Path)
    p.add_argument('--coff',action='store_true')
    p.add_argument('--owner',choices=['main','OVY_0','OVY_0_qr','OVY_0_bulk','OVY_0_frontier'])
    a=p.parse_args();a.out.mkdir(parents=True,exist_ok=True)
    if not a.abi_object:
        text=dwc_native_data_abi_source(a.game);path=a.out/'abi.c'
        if not path.exists() or path.read_text()!=text:path.write_text(text)
        return
    result,report=dwc_native_data_make(a.game,dwc_native_data_read_abi(a.abi_object, coff=a.coff))
    if a.validate:
        if a.owner == 'OVY_0_qr':
            selected = dwc_native_data_qr_storage_blocks(result)
        elif a.owner == 'OVY_0_bulk':
            selected = dwc_native_data_bulk_storage_blocks(result)
        elif a.owner == 'OVY_0_frontier':
            selected = dwc_native_data_frontier_storage_blocks(result)
        else:
            selected = result[a.owner]
        report['validation']=dwc_native_data_validate_object(a.validate,selected)
        (a.out/(a.owner+'-validated.json')).write_text(json.dumps(report,indent=2)+'\n')
    else:
        def emit(blocks, owner):
            return dwc_native_data_emit_reviewed(blocks, 'coff' if a.coff else 'macho',
                                                resettable=owner != 'main')
        for owner,blocks in result.items():
            text=emit(blocks, owner);path=a.out/(owner+'.S')
            if not path.exists() or path.read_text()!=text:path.write_text(text)
        qr_text = emit(dwc_native_data_qr_storage_blocks(result), 'OVY_0')
        qr_path = a.out/'OVY_0_qr.S'
        if not qr_path.exists() or qr_path.read_text()!=qr_text:
            qr_path.write_text(qr_text)
        bulk_text = emit(dwc_native_data_bulk_storage_blocks(result), 'OVY_0')
        bulk_path = a.out/'OVY_0_bulk.S'
        if not bulk_path.exists() or bulk_path.read_text()!=bulk_text:
            bulk_path.write_text(bulk_text)
        frontier_text = emit(dwc_native_data_frontier_storage_blocks(result), 'OVY_0')
        frontier_path = a.out/'OVY_0_frontier.S'
        if not frontier_path.exists() or frontier_path.read_text()!=frontier_text:
            frontier_path.write_text(frontier_text)
        if a.coff:
            ssid = [block for block in result['OVY_0'] if block['symbol'] == 'sStr_NINTENDO_DS']
            if len(ssid) != 1 or ssid[0]['pointers']:
                raise ValueError('Original access-point SSID storage changed')
            (a.out/'OVY_0_ssid.S').write_text(emit(ssid, 'OVY_0'))
        (a.out/'manifest.json').write_text(json.dumps(report,indent=2)+'\n')

def cli_dwc_native_data():
    dwc_native_data_main()


def cli_native_wvr_arm7():
    """Adapt the pinned ARM7 WVR loader, without advertising an absent WM backend."""
    import hashlib
    import pathlib
    import re
    import sys

    wvr_arm7_source, wvr_arm7_output = map(pathlib.Path, sys.argv[1:])
    wvr_arm7_text = wvr_arm7_source.read_text()
    assert hashlib.sha256(wvr_arm7_source.read_bytes()).hexdigest() == "a075af29fcf7e0eced4f1b62ac1a3475849f2d0050e67d20dd046a4fa9b62175", "review changed ARM7 WVR source"


    def wvr_arm7_change(old, new):
        nonlocal wvr_arm7_text
        assert wvr_arm7_text.count(old) == 1, old
        wvr_arm7_text = wvr_arm7_text.replace(old, new)


    wvr_arm7_change('#include <nitro/types.h>', '#include <nitro.h>\n#include <stdint.h>\n#include <stdio.h>\n#include <pthread.h>\n#include <ntr_host.h>\nextern pthread_mutex_t osiThreadMutex;')
    wvr_arm7_change('#include <nitro/pxi/fifo_shared.h>', '#include <nitro/pxi/common/fifo.h>')
    wvr_arm7_change('#define REG_POWCNT2  (*(volatile u16 *)0x04000304)', '#define REG_POWCNT2 s_reg_SND_POWCNT')
    # The native OS thread record and pointers cannot inhabit the DS byte-sized BSS.
    wvr_arm7_change('extern u8 WVR_BSS_START[]; // +0 initialized flag, +8 heap handle, +16 0xA4 bytes cleared by WVR_Init', '')
    wvr_arm7_change('extern u8 wvrWlStack[0x600];', 'static struct { u8 thread[0x400]; u8 wl[0x600]; } wvrStacks;\n#define wvrWlStack wvrStacks.wl')
    wvr_arm7_change('    *(s32 *)(WVR_BSS_START + 8) = heapHandle;\n    *WVR_BSS_START = 1;\n    MI_CpuFill8(WVR_BSS_START + 16, 0, 0xA4);',
           '    wvrStatus.callback = (void *)(intptr_t)heapHandle;\n    wvrStatus.state = WVR_STATE_IDLE;\n    MI_CpuFill8(&wvrThread, 0, sizeof(wvrThread));')
    # Use the existing, separate ARM7 simulator transport. WM payloads are pointers;
    # WVR payloads remain 32-bit protocol words.
    wvr_arm7_change('void PXI_SetFifoRecvCallback(int tag, void *callback);', '')
    wvr_arm7_change('int PXI_SendWordByFifo(int tag, u32 data, int error);', '')
    wvr_arm7_change('void PMi_SetLED(int led);', '')
    wvr_arm7_text = wvr_arm7_text.replace('PM_SetLEDPattern(', 'HG_WvrArm7SetLEDPattern(')
    wvr_arm7_text = wvr_arm7_text.replace('PMi_SetLED(', 'HG_WvrArm7SetLED(')
    wvr_arm7_text = wvr_arm7_text.replace('PXI_SetFifoRecvCallback(', 'PXI_SetFifoRecvCallback7(')
    wvr_arm7_text = wvr_arm7_text.replace('PXI_SendWordByFifo(', 'PXI_SendWordByFifo7(')
    wvr_arm7_text = wvr_arm7_text.replace('void WvrPxiReceiveCallback(int tag, u32 word, int error)', 'void WvrPxiReceiveCallback(PXIFifoTag tag, uPtr word, BOOL error)')
    wvr_arm7_text = wvr_arm7_text.replace('void WvrPxiWmSubstituteCallback(int tag, void *buf, int error)', 'void WvrPxiWmSubstituteCallback(PXIFifoTag tag, uPtr data, BOOL error)')
    wvr_arm7_change('    u16 *p = buf;\n    u16 command = *p;\n    if (p) {', '    u16 *p = (u16 *)data;\n    if (p) {\n        u16 command = *p;')
    wvr_arm7_change('(u32)p, FALSE', '(uPtr)p, FALSE')
    wvr_arm7_change('    WvrInitParam param;', '    WvrInitParam param = {0};')
    # Use the actual WL declaration. The ARM32 WVR spelling uses integer slots
    # for queue pointers/heap unions and is not an LP64 ABI for WL_InitDriver.
    wvr_arm7_wl_header = (wvr_arm7_source.parents[2] / 'include/wl_internal.h').read_text()
    wvr_arm7_wl_records = []
    for name in ('WlHeapParam', 'WlInitParam'):
        match = re.search(r'typedef struct ' + name + r' \{.*?\} ' + name + r';', wvr_arm7_wl_header, re.S)
        assert match, name
        wvr_arm7_wl_records.append(match[0])
    wvr_arm7_old_param = re.search(r'typedef struct WvrInitParam \{.*?\} WvrInitParam;', wvr_arm7_text, re.S)
    assert wvr_arm7_old_param
    wvr_arm7_change(wvr_arm7_old_param[0], '#include "wl_init_layout.h"\ntypedef WlInitParam WvrInitParam;')
    for old, new in (('param.unk_0c', 'param.priority'), ('param.unk_20', 'param.heap.mode'),
                     ('param.unk_24', 'param.heap.source.arena'), ('param.staElement', 'param.camTable'),
                     ('param.unk_30', 'param.camTableSize')):
        assert old in wvr_arm7_text, old
        wvr_arm7_text = wvr_arm7_text.replace(old, new)
    wvr_arm7_change('    param.callback = callback;', '    param.heap.sink.heap = (u32)(intptr_t)callback;')
    # SDK_PORT starts its host worker at OS_CreateThread rather than wakeup, and
    # its worker wrapper calls OS_ExitThread when the entry returns. Preserve the
    # original WAITING -> READY -> TERMINATED sequence and exit exactly once.
    for name in ('WvrStartUpThread', 'WvrTerminateThread'):
        wvr_arm7_change(f'void {name}(void *arg) {{', f'void {name}(void *arg) {{\n    while (wvrThread.state == OS_THREAD_STATE_WAITING) HG_Delay(1);')
    assert wvr_arm7_text.count('    OS_ExitThread();') == 2
    wvr_arm7_text = wvr_arm7_text.replace('    OS_ExitThread();', '    return; /* Native SDK worker performs OS_ExitThread exactly once. */')
    # Host IRQ masking is thread-local; use the SDK's thread-list mutex while
    # reading membership, matching its insertion/removal synchronization.
    wvr_arm7_start = wvr_arm7_text.index('int WvrCheckThreadRunning(OSThread *thread) {')
    wvr_arm7_end = wvr_arm7_text.index('\nvoid WvrPxiReceiveCallback(', wvr_arm7_start)
    wvr_arm7_block = wvr_arm7_text[wvr_arm7_start:wvr_arm7_end]
    wvr_arm7_block = wvr_arm7_block.replace('    for (p =', '    pthread_mutex_lock(&osiThreadMutex);\n    for (p =')
    wvr_arm7_block = wvr_arm7_block.replace('                return 1;', '                pthread_mutex_unlock(&osiThreadMutex);\n                return 1;')
    wvr_arm7_block = wvr_arm7_block.replace('                return 0;', '                pthread_mutex_unlock(&osiThreadMutex);\n                return 0;')
    wvr_arm7_block = wvr_arm7_block.replace('    }\n    return 0;', '    }\n    pthread_mutex_unlock(&osiThreadMutex);\n    return 0;')
    wvr_arm7_text = wvr_arm7_text[:wvr_arm7_start] + wvr_arm7_block + wvr_arm7_text[wvr_arm7_end:]
    # Native VRAM is a host allocation, not an executable ARM7 image. No driver
    # shelter image is installed by this bootstrap; reject such an image explicitly.
    wvr_arm7_change('        MIi_CpuCopyFast(wvrStatus.image, (u32 *)0x06000000, wvrStatus.imageSize);', '        __builtin_trap(); /* ARM7 executable images require native providers. */')
    wvr_arm7_change('        MIi_CpuClearFast(0, (u32 *)0x06000000, wvrStatus.imageSize);', '        __builtin_trap(); /* See startup image admission above. */')


    def wvr_arm7_veneer(match):
        result, name, args, target = match.groups()
        callargs = {'__VENEER_WMSP_Init': 'param, config'}.get(name, '')
        return f'{result} {name}({args}) {{ ' + ('return ' if result.strip() != 'void' else '') + f'{target}({callargs}); }}'


    wvr_arm7_text, wvr_arm7_count = re.subn(r'asm (void|OSThread \*)\s*(__VENEER_\w+)\(([^)]*)\)\s*\{\s*ldr pc, =(\w+)\s*\}', wvr_arm7_veneer, wvr_arm7_text)
    assert wvr_arm7_count == 6, wvr_arm7_count
    # Do not link a different SDK's WMSPWork under the original WmspWork ABI.
    # This port can advertise readiness only once a complete original backend has
    # native implementations, admitted through one explicit typed contract.
    wvr_arm7_imports = dict(WMSP_Init='init', WMSP_CancelVAlarm='cancelVAlarm', WMSP_CancelAllAlarms='cancelAllAlarms',
                   WMSP_GetRequestThread='requestThread', WMSP_GetIndicateThread='indicateThread',
                   WL_Terminate='terminate', WMSP_GetBuffer4Callback2Wm9='callbackBuffer',
                   WMSP_ReturnResult2Wm9='returnResult', HG_WvrArm7SetLEDPattern='setLEDPattern', HG_WvrArm7SetLED='setLED')
    wvr_arm7_prefix = '''#include "wvr_arm7.h"
    #include <stddef.h>
    _Static_assert(__builtin_types_compatible_p(__typeof__(&WvrPxiReceiveCallback), PXIFifoCallback), "native WVR PXI ABI");
    _Static_assert(__builtin_types_compatible_p(__typeof__(&WvrPxiWmSubstituteCallback), PXIFifoCallback), "native WM PXI ABI");
    _Static_assert(offsetof(WvrStatus, image) == 8 && sizeof(WvrStatus) == 32, "native WVR status");
    _Static_assert(offsetof(WvrInitParam, requestQueue) == 24 && offsetof(WvrInitParam, indicateQueue) == 32, "native WL queue pointers");
    _Static_assert(offsetof(WvrInitParam, heap) == 48 && offsetof(WvrInitParam, camTable) == 72 && sizeof(WvrInitParam) == 88, "native original WL init block");
    static const HG_WvrArm7Backend *HG_wvrBackend;
    '''
    wvr_arm7_prefix += '\n'.join(f'#define {name} HG_wvrBackend->{field}' for name, field in wvr_arm7_imports.items())
    wvr_arm7_prefix += '\n#define wmspW (*HG_wvrBackend->work)'
    wvr_arm7_change('#pragma force_active on', wvr_arm7_prefix + '\n#pragma force_active on')
    wvr_arm7_text += '''
    WvrStatus wvrStatus;
    OSThread wvrThread;
    u8 wvrWlWork[0x700];
    u8 wvrWlStaElement[0x1c0];

    BOOL HG_WvrArm7Initialize(const HG_WvrArm7Backend *backend, s32 heapHandle) {
        if (HG_wvrBackend) return FALSE; /* Initialization owns live callbacks/BSS. */
        if (!backend || !backend->init || !backend->cancelVAlarm || !backend->cancelAllAlarms ||
            !backend->requestThread || !backend->indicateThread || !backend->terminate ||
            !backend->callbackBuffer || !backend->returnResult || !backend->work ||
            !backend->setLEDPattern || !backend->setLED) {
            fputs("ARM7 WVR unavailable: original native WMSP/WL backend is not linked; readiness withheld\\n", stderr);
            return FALSE;
        }
        HG_wvrBackend = backend;
        WVR_Init(heapHandle);
        return TRUE;
    }
    '''
    wvr_arm7_output.parent.mkdir(parents=True, exist_ok=True)
    wvr_arm7_internal = wvr_arm7_source.parents[2] / 'include/wmsp_internal.h'
    wvr_arm7_header = wvr_arm7_internal.read_text().replace('#include "WM.h"', '#include <nitro/wm.h>')
    wvr_arm7_header = re.sub(r'#include <nitro/(?:os|mi)/[^>]+>', '#include <nitro.h>', wvr_arm7_header)
    wvr_arm7_header = wvr_arm7_header.replace('u32 MATH_CountPopulation(u32 value);', '')
    wvr_arm7_header = wvr_arm7_header.replace('void PM_SetLEDPattern(int pattern);', '')
    wvr_arm7_header = wvr_arm7_header.replace('void WMSP_Init(u8 *driver, u32 *config);',
                            'void WMSP_Init(struct WlInitParam *driver, u32 *config);')
    wvr_arm7_header = '#include "wl_init_layout.h"\n' + wvr_arm7_header
    (wvr_arm7_output.parent / 'wmsp_internal.h').write_text(wvr_arm7_header)
    (wvr_arm7_output.parent / 'wl_init_layout.h').write_text(
        '#ifndef HG_WL_INIT_LAYOUT_H\n#define HG_WL_INIT_LAYOUT_H\n#include <nitro.h>\n' +
        '\n'.join(wvr_arm7_wl_records) + '\n#endif\n')
    wvr_arm7_output.write_text(wvr_arm7_text)



if __name__ == "__main__":
    import sys
    tasks = {'native_abi': 'cli_native_abi', 'native_assembly_data': 'cli_native_assembly_data', 'native_assembly_batch': 'cli_native_assembly_batch', 'native_dwc_download_data': 'cli_native_dwc_download_data', 'native_dwc_remaining_bss': 'cli_native_dwc_remaining_bss', 'native_wifi_constants': 'cli_native_wifi_constants', 'native_wifi_bss_safe': 'cli_native_wifi_bss_safe', 'native_hash1': 'cli_native_hash1', 'native_mi': 'cli_native_mi', 'dwc_native_data': 'cli_dwc_native_data', 'native_wvr_arm7': 'cli_native_wvr_arm7'}
    if len(sys.argv)>2 and sys.argv[1]=="--task":
        task=sys.argv[2]
        del sys.argv[1:3]
    else:
        raise SystemExit("Expected --task followed by: " + ", ".join(tasks))
    globals()[tasks[task]]()
