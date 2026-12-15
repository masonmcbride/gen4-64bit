"""Read DS data assembly, preserving source offsets, aliases and word widths."""

import ast
import json
from collections import defaultdict
from bisect import bisect_left
import re
import struct
from dataclasses import dataclass, field
from pathlib import Path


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


def header_constants(required, headers, constants):
    """Resolve only the integer macros used by assembly, checking every definition."""
    definitions = defaultdict(list)
    for header in headers:
        for number, line in enumerate(header.read_text(errors='replace').splitlines(), 1):
            match = re.match(r'^\s*#define\s+([A-Za-z_]\w*)\s+(.+)$', line)
            if match:
                expression = match[2].split('//', 1)[0].strip()
                definitions[match[1]].append((expression, str(header), number))

    resolved = {}
    visiting = set()

    def resolve(name):
        if name in resolved:
            return resolved[name]
        if name in visiting:
            raise ValueError('cyclic original constant: ' + name)
        if name not in definitions:
            raise ValueError('missing original constant: ' + name)
        visiting.add(name)
        candidates = []
        for expression, header, number in definitions[name]:
            dependencies = set(re.findall(r'\b[A-Za-z_]\w*\b', expression))
            environment = dict(constants)
            for dependency in sorted(dependencies.intersection(definitions)):
                environment[dependency] = resolve(dependency)
            try:
                value = integer(expression, environment)
            except ValueError:
                continue
            candidates.append((value, header, number))
        visiting.remove(name)
        if not candidates:
            raise ValueError('no evaluable definition for ' + name)
        if len({item[0] for item in candidates}) != 1:
            raise ValueError(f'conflicting original definitions for {name}: {candidates[:8]}')
        resolved[name] = candidates[0][0]
        return resolved[name]

    return {name: resolve(name) for name in sorted(required)}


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


def relocation_target(expression):
    """Keep an omitted addend distinct from an explicit +0 for ABI checks."""
    match = re.fullmatch(r'([A-Za-z_.$][\w.$]*)(?:\s*([+-])\s*(0x[0-9A-Fa-f]+|[0-9]+))?', expression)
    if not match:
        raise ValueError('unsupported relocation expression: ' + expression)
    return match[1], int(match[2] + match[3], 0) if match[3] else None


def remove_comment(line, *, data=False):
    # Scripts pass // comments to the C preprocessor. Raw data is parsed here.
    if ';' not in line and (not data or '//' not in line):
        return line
    quote = None
    escaped = False
    for pos, char in enumerate(line):
        if escaped:
            escaped = False
        elif char == "\\" and quote:
            escaped = True
        elif char == '"' or (not data and char == "'"):
            if quote == char:
                quote = None
            elif quote is None:
                quote = char
        elif quote is None and (char == ';' or data and line.startswith('//', pos)):
            return line[:pos] + "\n"
    return line


def parse(source, text=None, constants=None):
    """Includes are declaration-only; reject macros, instructions and unknown ops."""
    source = Path(source)
    blocks, public, section = [], set(), None
    pending_alignment, labels = {}, set()
    widths = {'byte':1, 'short':2, 'hword':2, '2byte':2, 'word':4,
              'long':4, '4byte':4, 'quad':8, '8byte':8}
    text=source.read_text() if text is None else text
    if re.search(r'^\s*\.macro\b',text,re.M):text=expand_local_data_macros(text)
    for number, raw in enumerate(text.splitlines(), 1):
        line = remove_comment(raw, data=True).strip()
        if not line:
            continue
        context = f'{source}:{number}: {blocks[-1].symbol if blocks else "<no label>"}: {line}'
        try:
            # ELF type declarations do not change the storage layout.
            if line.startswith('.type '):
                if not re.fullmatch(r'\.type\s+([A-Za-z_.$][\w.$]*),\s*[@%](function|object|notype|tls_object)', line):
                    raise ValueError('Unsupported ELF symbol-type declaration: ' + line)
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
                if name in labels:
                    raise ValueError('duplicate label')
                if section is None:
                    raise ValueError('label outside data section; executable assembly requires translation')
                labels.add(name)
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
            if section and op in ('balign', 'align', 'p2align'):
                parts = args.split(',')
                value = integer(parts[0])
                align = value if op == 'balign' else 1 << value
                if len(parts) > 2 or (len(parts) == 2 and integer(parts[1])) or align <= 0 or align & (align-1):
                    raise ValueError('unsupported alignment/fill')
                if blocks and blocks[-1].section == section:
                    blocks[-1].items.append(Item('align', align, line=number))
                else:
                    pending_alignment[section] = max(pending_alignment.get(section, 1), align)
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
                        relocation_target(arg)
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
                # Only expressions using labels need the preceding layout.
                try:
                    size = integer(parts[0])
                except ValueError:
                    sofar, offsets, _ = raw_layout(blocks)
                    names = {name: pos for name, (sec, pos) in offsets.items() if sec == section}
                    names['__location__'] = len(sofar[section])
                    size = integer(re.sub(r'(?<![\w.])\.(?![\w.])', '__location__', parts[0]), names)
                fill = integer(parts[1]) if len(parts) == 2 else 0
                if len(parts)>2 or size<0 or not 0<=fill<=255:
                    raise ValueError('invalid storage extent/fill')
                if section=='.bss' and fill: raise ValueError('initialized BSS')
                block.items.append(Item('space', (size, fill), line=number))
            else:
                raise ValueError('unsupported data directive .'+op)
        except (ValueError, SyntaxError) as error:
            raise ValueError(context+': '+str(error)) from error
    # Original files often declare symbols owned by other data members as public.
    for block in blocks: block.public = block.symbol in public
    return blocks


@dataclass
class Extent:
    start: int
    payload_end: int = 0
    end: int = 0
    relocations: dict = field(default_factory=dict)


def raw_layout(blocks, *, extents=None):
    """Original bytes/offsets and symbolic fixups; no native ABI decisions."""
    sections, labels, references, last = {}, {}, {}, {}
    for block in blocks:
        if block.symbol in labels:
            raise ValueError('duplicate original data label: '+block.symbol)
        data = sections.setdefault(block.section, bytearray())
        data.extend(bytes((-len(data)) % block.before_alignment))
        labels[block.symbol] = (block.section, len(data))
        if extents is not None:
            # Retain both the initialized extent and the following alignment gap.
            if block.section in last:
                last[block.section].end = len(data)
            span = last[block.section] = extents[block.symbol] = Extent(len(data))
        for item in block.items:
            if item.kind == 'align': data.extend(bytes((-len(data)) % item.value))
            elif item.kind == 'space': data.extend(bytes([item.value[1]])*item.value[0])
            elif item.kind == 'bytes': data.extend(item.value)
            else:
                ref = references[block.section, len(data)] = (item.value, item.width)
                if extents is not None:
                    span.relocations[len(data) - span.start] = ref
                data.extend(bytes(item.width))
        if extents is not None:
            span.payload_end = span.end = len(data)
    return sections, labels, references

def storage_offsets(sections, labels, symbol, size):
    """Find every label in a complete zero-filled DS record, relative to its start."""
    section, start = labels[symbol]
    end = start + size
    if section != '.bss' or size <= 0 or end > len(sections[section]) or any(sections[section][start:end]):
        raise ValueError(f'Invalid original BSS range for {symbol}')
    if end != len(sections[section]) and (section, end) not in labels.values():
        raise ValueError(f'Incomplete original BSS extent for {symbol}')
    return {name: offset - start for name, (owner, offset) in labels.items()
            if owner == section and start <= offset < end}


def native_block(name, section, items, *, public=True, alignment=1, original=None, **attrs):
    """Keep the scalar audit view separate when a recipe changes the original bytes."""
    if original is None:
        original = b''.join(value for kind, value in items if kind != 'pointer')
    return dict(symbol=name, public=public, section=section, alignment=alignment, native_items=items,
                bytes=original, pointers=[v for k, v in items if k == 'pointer'], **attrs)


def storage_blocks(offsets, size, *, alignment=8, section='__bss', alternate_entries=False):
    """Keep each interior symbol at its byte offset in a single native allocation."""
    members = sorted(offsets.items(), key=lambda pair: pair[1])
    if not members or members[0][1] != 0 or members[-1][1] >= size:
        raise ValueError(f'Invalid native storage layout: {offsets}')
    if alignment < 1 or alignment & (alignment - 1):
        raise ValueError(f'Invalid native storage alignment: {alignment}')
    blocks = []
    for (name, start), (_, end) in zip(members, members[1:] + [(None, size)]):
        payload = bytes(end - start)
        block = native_block(name, section, [('zero', payload)] if payload else [])
        if not blocks:
            block['alignment'] = block['explicit_alignment'] = alignment
        elif alternate_entries and start:
            block['alias_owner'] = members[0][0]
        blocks.append(block)
    return blocks


@dataclass(frozen=True)
class SourceLayout:
    """One operation's parsed source; shared across its independent regions."""
    source: Path
    blocks: tuple
    raw: dict
    labels: dict
    references: dict

    @classmethod
    def read(cls, source, *, text=None, constants=None):
        source = Path(source)
        blocks = tuple(parse(source, text=text, constants=constants))
        return cls(source, blocks, *raw_layout(blocks))

    def constant(self, name, section, start, size, aliases=None):
        """Read a complete, word-aligned SDK constant including any interior labels."""
        end = start + size
        if self.labels[name] != (section, start) or start % 4 or size <= 0:
            raise ValueError('Original constant placement/alignment changed: ' + name)
        if end != len(self.raw[section]) and (section, end) not in self.labels.values():
            raise ValueError('Incomplete constant extent: ' + name)
        offsets = {symbol: pos - start for symbol, (seg, pos) in self.labels.items()
                   if seg == section and start <= pos < end}
        if offsets != {name: 0, **(aliases or {})}:
            raise ValueError('Unexpected interior label: ' + name)
        for block in self.blocks:
            if block.symbol in offsets and (not block.public or
                    any(item.kind not in ('bytes', 'align') for item in block.items)):
                raise ValueError('Nonconstant or private SDK record: ' + block.symbol)
        return bytes(self.raw[section][start:end])

    def storage_members(self, symbol, size, fields):
        """Resolve the DS labels of interior fields before host pointer widening."""
        offsets = storage_offsets(self.raw, self.labels, symbol, size)
        del offsets[symbol]
        if len(offsets) != len(fields) or set(offsets.values()) != fields.keys():
            raise ValueError(f'Unexpected {symbol} member offsets: {offsets}')
        return {name: fields[start] for name, start in offsets.items()}


@dataclass(frozen=True)
class Field:
    guest: int
    native: int
    width: int
    kind: str = 'scalar'
    target: str = ''


@dataclass(frozen=True)
class Record:
    start: int
    guest_size: int
    native_size: int
    alignment: int
    fields: tuple
    type_name: str

    def native_fields(self):
        """Yield padding and the next field in host order, including trailing padding."""
        if (self.alignment <= 0 or self.alignment & (self.alignment - 1)
                or self.native_size % self.alignment):
            raise ValueError('Incorrect native record stride/alignment')
        covered = 0
        for f in sorted(self.fields, key=lambda f: f.guest):
            if f.width <= 0 or f.guest != covered:
                raise ValueError('Overlapping or missing original field')
            covered += f.width
        if covered != self.guest_size:
            raise ValueError('Unaccounted original scalar/padding field')

        cursor = 0
        for f in sorted(self.fields, key=lambda f: f.native):
            pointer = f.kind in ('data', 'function', 'null')
            if pointer and (f.width != 4 or self.alignment < 8 or f.native % 8):
                raise ValueError('Relocation width/alignment mismatch')
            end = f.native + (8 if pointer else f.width)
            if f.native < cursor or end > self.native_size:
                raise ValueError('Incorrect native record stride/field offset')
            yield f.native - cursor, f
            cursor = end
        if cursor < self.native_size:
            yield self.native_size - cursor, None


def pointer_record(name, start, size, targets, *, functions=()):
    """Describe a naturally aligned native record with 32-bit DS pointer slots."""
    fields = []
    guest = native = 0
    for offset, target in sorted(targets.items()):
        if offset % 4 or offset < guest or offset + 4 > size:
            raise ValueError(f'Invalid pointer slot in {name} at {offset}')
        if guest < offset:
            fields.append(Field(guest, native, offset - guest))
            native += offset - guest
        native += -native % 8
        kind = 'null' if target is None else 'function' if target in functions else 'data'
        fields.append(Field(offset, native, 4, kind, target or ''))
        guest, native = offset + 4, native + 8
    if guest < size:
        fields.append(Field(guest, native, size - guest))
        native += size - guest
    return Record(start, size, native + (-native % 8), 8, tuple(fields), name)


def compile_region(layout, section, start, end, records=(), *, owner,
                   requested_owner, exports=None, function_targets=()):
    """Widen only verified pointer fields. Map each original label to the same backing span."""
    if requested_owner != owner:
        raise ValueError('Cross-owner storage admission: '+owner+' -> '+requested_owner)
    data = layout.raw[section]
    if not 0 <= start < end <= len(data):
        raise ValueError('Invalid complete storage region')
    # A bound word must belong entirely to one region and to one typed field.
    expected = {}
    for (seg, pos), (target, width) in layout.references.items():
        if seg == section and pos < end and start < pos + width:
            if not start <= pos < pos + width <= end:
                raise ValueError('Partial relocation in storage region')
            expected[pos] = (target, width)
    private = {b.symbol for b in layout.blocks if not b.public}
    labels = sorted((pos, name in private, name) for name, (seg, pos) in layout.labels.items()
                    if seg == section and start <= pos < end)
    native_section = '__data' if section == '.data' else '__const'
    size, items, result = 0, [], []
    selected, placements, alignments, transformations = {}, {}, {}, []
    symbol = f'Lnative_storage_{start}_0'

    def flush():
        nonlocal items
        block = native_block(symbol, native_section, items, public=symbol in selected and symbol not in private)
        offset = selected.get(symbol, 0)
        if offset in alignments:
            block['alignment'] = block['explicit_alignment'] = alignments[offset]
        result.append(block)
        items = []

    def numeric(payload):
        nonlocal size
        if payload:
            items.append(('bytes', bytes(payload)))
            size += len(payload)

    def field(at, width, kind='scalar', target=''):
        # Emit labels as we traverse the native fields. Equal-address labels
        # share storage and only the last can own the following bytes.
        nonlocal size, symbol
        cursor = at
        for pos, hidden, name in labels[bisect_left(labels, (at,)):bisect_left(labels, (at+width,))]:
            if pos != at and kind != 'scalar':
                raise ValueError('Alias points inside widened pointer')
            if not hidden and exports is not None and name not in exports:
                continue
            numeric(data[cursor:pos])
            cursor = pos
            if items or selected:
                flush()
            selected[name] = size
            symbol = name
        if kind == 'scalar':
            numeric(data[cursor:at+width])
        elif kind == 'null':
            if any(data[at:at+width]):
                raise ValueError('Nonzero original pointer represented as null')
            numeric(bytes(8))
        elif kind in ('data', 'function'):
            if (kind == 'function') != (target in function_targets):
                raise ValueError('Wrong callback target type')
            placements[at] = (target, width)
            items.append(('pointer', target))
            size += 8
        else:
            raise ValueError('Unknown field representation')

    cursor = start
    for record in sorted(records, key=lambda r: r.start):
        if record.guest_size <= 0 or record.start < cursor or record.start + record.guest_size > end:
            raise ValueError('Overlapping or incomplete typed record')
        spans = tuple(record.native_fields())
        field(cursor, record.start - cursor)
        numeric(bytes(-size % record.alignment))
        base = size
        alignments[base] = record.alignment
        for padding, f in spans:
            numeric(bytes(padding))
            if f is not None:
                field(record.start + f.guest, f.width, f.kind, f.target)
        transformations.append(dict(type=record.type_name, original_start=record.start,
                                    original_size=record.guest_size, native_start=base,
                                    native_size=record.native_size, fields=[f.__dict__ for f in record.fields]))
        cursor = record.start + record.guest_size
    field(cursor, end-cursor)
    if placements != expected:
        raise ValueError('Unclassified relocation or target/width mismatch in storage region')
    if not selected:
        return [], dict(owner=owner, omitted=True)
    flush()
    result[0]['explicit_alignment'] = result[0]['alignment'] = max(8 if records else 4, result[0]['alignment'])
    return result, dict(owner=owner, source=str(layout.source), section=section,
                        original_range=[start,end], native_size=size, labels=selected,
                        transformations=transformations, pointer_count=len(placements),
                        scalar_bytes=size - 8 * len(placements))


def resolve_policy(policy, schemas, data=None, relocations=None):
    """Compute one source-to-host layout for assembly output and guest access."""
    if 'kind' not in policy:
        return policy
    kind = policy['kind']
    allowed = {'kind', 'expected_entries', 'expected_native_size', 'pointer_addends'}
    if kind == 'native_struct':
        allowed.add('type')
        schema = schemas.get(policy.get('type'))
        if not schema:
            raise ValueError('Unknown native ABI structure: ' + str(policy.get('type')))
    elif kind == 'native_pointer_array':
        schema = [('', 'pointer')]
    else:
        raise ValueError('Unknown native policy: ' + kind)
    if policy.keys() - allowed:
        raise ValueError('Unknown native policy fields')
    count = policy.get('expected_entries', 1)
    if type(count) is not int or count <= 0:
        raise ValueError('Invalid native policy entry count')

    # Layout depends on the declared slots. Actual targets are checked below.
    slots = {4*i: None for i, (_, field) in enumerate(schema) if field == 'pointer'}
    row = pointer_record(kind, 0, len(schema)*4, slots)
    if data is not None and len(data) != count * row.guest_size:
        raise ValueError('Native policy source extent changed')
    if policy.get('expected_native_size', count*row.native_size) != count*row.native_size:
        raise ValueError('Incorrect expected native size')
    if any(not 0 <= o < count * row.guest_size or o % row.guest_size not in slots or w != 4
           for o, (_, w) in (relocations or {}).items()):
        raise ValueError('Relocation outside native pointer field')
    pointers, padding = [], {}
    fields = tuple(row.native_fields())
    for base in range(0, count * row.guest_size, row.guest_size):
        for gap, field in fields:
            offset = base + (field.guest if field else row.guest_size)
            if gap:
                padding[offset] = gap
            if field and field.guest in slots:
                pointers.append(offset)
    return dict(source_size=count * row.guest_size, alignment=row.alignment, pointers=pointers,
                padding=padding, pointer_addends=policy.get('pointer_addends', {}))


def layout_operations(layout, context):
    pointers = set(layout.get('pointers', ()))
    padding = {int(k): n for k, n in layout.get('padding', {}).items()}
    edits = {e['offset']: e for e in layout.get('edits', ())}
    if len(pointers) != len(layout.get('pointers', ())):
        raise ValueError(context + 'duplicate pointer field')
    if len(padding) != len(layout.get('padding', {})) or any(type(n) is not int or n < 0 for n in padding.values()):
        raise ValueError(context + 'invalid padding offset/extent')
    if len(edits) != len(layout.get('edits', ())):
        raise ValueError(context + 'overlapping or invalid ABI edits')
    return pointers, padding, edits


def widened_offsets(limit, pointers, padding, edits, members, context):
    """Map source boundaries to native offsets after edits, padding and pointer widening."""
    if type(limit) is not int:
        raise ValueError(context + 'invalid original storage size')
    boundaries = pointers | padding.keys() | edits.keys() | {limit}
    if any(type(pos) is not int or not 0 <= pos <= limit for pos in boundaries):
        raise ValueError(context + 'field outside original storage')
    cursor = growth = 0
    for pos in sorted(boundaries):
        if pos < cursor:
            raise ValueError(context + 'overlapping edit, padding or pointer fields')
        cursor = pos
        if pos in edits:
            edit = edits[pos]
            cursor += len(edit['expected'])
            if cursor > limit or (cursor > pos and pos in pointers):
                raise ValueError(context + 'ABI edit source bytes changed')
            growth += len(edit['replacement']) - len(edit['expected'])
        growth += padding.get(pos, 0)
        native = pos + growth
        if pos in pointers:
            width = 8 if pos in members else 4
            cursor += width
            growth += width
            if cursor > limit:
                raise ValueError(context + 'pointer outside original storage')
        yield pos, native


def storage_geometry(symbol, policy, schemas):
    """Prove the guest-to-native offsets before allowing access to widened storage."""
    policy = resolve_policy(policy, schemas)
    if 'source_size' not in policy:
        raise ValueError('no explicit original storage extent')
    if policy.get('member_pointers') or policy.get('native_size'):
        raise ValueError('member-pointer or resized zero-storage ABI requires a separate view proof')
    pointers, padding, edits = layout_operations(policy, symbol + ': ')
    if any(e['expected'] or any(e['replacement']) for e in edits.values()):
        raise ValueError('non-padding edits require a field correspondence proof')
    size = policy['source_size']
    offsets = dict(widened_offsets(size, pointers, padding, edits, (), symbol + ': '))
    insertions = [dict(offset=o, bytes=n) for o,n in padding.items()]
    insertions.extend(dict(offset=o, bytes=len(e['replacement'])) for o,e in edits.items())
    order = sorted(pointers)
    return dict(symbol=symbol, source_size=size, native_size=offsets[size],
                source_pointers=order, native_pointers=[offsets[o] for o in order],
                insertions=sorted(insertions, key=lambda e:e['offset']))


def compile_blocks(source, records, layouts, schemas, *, expected_relocations=None):
    """Widen only the declared pointers and retain an audit of the scalar bytes."""
    unknown = layouts.keys() - {r.symbol for r in records}
    if unknown:
        raise ValueError(f'{source}: layout has unknown labels: {sorted(unknown)}')
    extents = {}
    sections, _, refs = raw_layout(records, extents=extents)
    if expected_relocations is not None and len(refs) != expected_relocations:
        raise ValueError('Original relocation count changed: ' + str(source))
    return [compile_block(record, source, sections[record.section], extents[record.symbol],
                          layouts.get(record.symbol, {}), schemas) for record in records]


def compile_block(record, source, section_bytes, span, policy, schemas):
    section, relocations = record.section, span.relocations
    data = bytes(section_bytes[span.start:span.end])
    if section == '.bss' and any(data):
        raise ValueError('Nonzero initializer in BSS: '+record.symbol)
    layout = resolve_policy(policy, schemas, data, relocations)
    unknown = layout.keys() - {
        'source_size', 'pointers', 'member_pointers', 'pointer_addends', 'padding', 'native_size',
        'alignment', 'edits', 'public', 'section', 'label_alignment', 'segment'
    }
    context = f'{source}:{record.line}: {record.symbol}: '
    members = set(layout.get('member_pointers', ()))
    pointers, padding, edits = layout_operations(layout, context)
    if len(members) != len(layout.get('member_pointers', ())) or members & pointers:
        raise ValueError(context + 'invalid member pointer fields')
    alignment = layout.get('alignment', 8 if pointers or members else 4)
    label_align = layout.get('label_alignment', record.before_alignment)
    if unknown or any(type(n) is not int or n <= 0 or n & (n-1) for n in (alignment, label_align)):
        raise ValueError(context + 'invalid ABI layout metadata')
    if layout.get('source_size', len(data)) != len(data):
        raise ValueError(context + 'source extent changed')
    if members and alignment < 8:
        raise ValueError(context + 'native member pointer requires eight-byte alignment')
    addends = {int(k): v for k, v in layout.get('pointer_addends', {}).items()}
    if any(o not in pointers or type(v) is not int for o, v in addends.items()):
        raise ValueError(context + 'invalid pointer addend contract')
    pointers |= members
    if layout.get('segment', '__DATA') not in ('__TEXT', '__DATA'):
        raise ValueError(context + 'unsupported native segment')
    if not addends.keys() <= relocations.keys():
        raise ValueError(context + 'pointer addend lacks relocation')
    if any(width != 4 or pos not in pointers for pos, (_, width) in relocations.items()):
        raise ValueError(context + 'symbolic field lacks reviewed pointer/offset ABI')

    # Preserve original scalar bytes as the audit view. Only the emitted
    # spans grow, and no edit can consume part of a relocated field.
    if edits and (members or pointers != relocations.keys() or padding or 'native_size' in layout):
        raise ValueError(context + 'edits cannot mix implicit layout operations')
    # Edits describe just this record. The next label owns its alignment.
    limit = span.payload_end - span.start if edits else len(data)
    merged, numeric = [], []
    pending = bytearray()
    cursor = 0
    for pos, native in widened_offsets(limit, pointers, padding, edits, members, context):
        numeric.extend(data[cursor:pos])
        pending.extend(data[cursor:pos])
        cursor = pos
        if pos in edits:
            edit = edits[pos]
            expected, replacement = edit['expected'], edit['replacement']
            if any(type(v) is not int or not 0 <= v <= 255 for v in expected + replacement):
                raise ValueError(context + 'invalid ABI edit')
            cursor += len(expected)
            if data[pos:cursor] != bytes(expected):
                raise ValueError(context + 'ABI edit source bytes changed')
            numeric.extend(expected)
            pending.extend(replacement)
        pending.extend(bytes(padding.get(pos, 0)))
        if pos not in pointers:
            continue

        if data[pos:pos+4] != bytes(4):
            raise ValueError(context + 'nonzero pointer initializer requires relocation')
        if pos in members:
            if native % 8:
                raise ValueError(context + 'unaligned native member pointer')
            if data[pos+4:pos+8] != bytes(4):
                raise ValueError(context + 'nonzero/virtual member pointer requires call-ABI lowering')
        if pos in relocations:
            target = relocations[pos][0]
            _, delta = relocation_target(target)
            if pos in members and delta is not None:
                raise ValueError(context + 'invalid code or data relocation: ' + target)
            if (delta is not None or pos in addends) and addends.get(pos) != (delta or 0):
                raise ValueError(context + 'pointer addend requires ABI review: ' + target)
            if pending:
                merged.append(('bytes', list(pending)))
                pending.clear()
            merged.append(('pointer', target))
        else:
            pending.extend(bytes(8))
        if pos in members:
            pending.extend(bytes(8))  # Native this adjustment.
        cursor += 8 if pos in members else 4

    numeric.extend(data[limit:])
    if 'native_size' in layout:
        if any(data) or pointers or len(pending) > layout['native_size']:
            raise ValueError(context + 'growth only supports verified zero storage')
        pending.extend(bytes(layout['native_size'] - len(pending)))
    if pending:
        merged.append(('bytes', list(pending)))
    key = {'.rodata':'__const','.data':'__data','.bss':'__bss'}[section]
    block = native_block(record.symbol, layout.get('section', key), merged, original=numeric,
                         public=layout.get('public', record.public),
                         alignment=max(record.before_alignment, alignment))
    if 'segment' in layout:
        block['segment'] = layout['segment']
    if label_align > 1:
        block['explicit_alignment'] = label_align
    return block


def storage_fields(guest, native, go=0, no=0, path=()):
    """Map guest scalar and pointer slots to the corresponding native field offsets."""
    if guest['kind']!=native['kind']:raise ValueError('Guest/native field kinds differ')
    kind=guest['kind']
    if kind=='pointer':return [dict(guest_offset=go,native_offset=no,width=4,kind=3,path=path)]
    if kind in ('integer','float'):
        if guest!=native:raise ValueError('Scalar width requires a separate semantic proof')
        return [dict(guest_offset=go,native_offset=no,width=guest['size'],kind=0,path=path)]
    if kind=='array':
        if guest['count']!=native['count']:raise ValueError('Array element counts differ')
        if guest['element']==native['element'] and pointer_free(guest):
            return [dict(guest_offset=go,native_offset=no,width=guest['size'],kind=0,path=path)]
        left, right = guest['element'], native['element']
        return [field for i in range(guest['count'])
                for field in storage_fields(left, right, go + i * left['size'], no + i * right['size'], path + (i,))]
    if kind=='struct':
        if len(guest['fields'])!=len(native['fields']):raise ValueError('Native record has different fields')
        return [field for i,(g,n) in enumerate(zip(guest['fields'],native['fields']))
                for field in storage_fields(g['type'],n['type'],go+g['offset'],no+n['offset'],path+(i,))]
    raise ValueError('Unverified aggregate representation')


def pointer_free(shape):
    if shape['kind'] in ('integer','float'):return True
    if shape['kind']=='array':return pointer_free(shape['element'])
    if shape['kind']=='struct':return all(pointer_free(f['type']) for f in shape['fields'])
    return False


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
        raise ValueError('Shared ABI views require consumer/call lowering: '+json.dumps(errors,sort_keys=True))


def reviewed_layout(blocks, local_symbols=()):
    """Compute expected object offsets independently of the assembler."""
    sections, labels, anchors, aliases = {}, {}, {}, {}
    for block in blocks:
        key = (block['segment'] + ',' if 'segment' in block else '') + block['section']
        section = sections.setdefault(key, dict(data=bytearray(), relocations={}, align=2))
        section['align'] = max(section['align'], block['alignment'].bit_length() - 1)
        alignment = max(block.get('explicit_alignment', 1), 8 if block['alignment'] == 8 else 1)
        data = section['data']
        data.extend(bytes(-len(data) % alignment))
        name = '_' + block['symbol']
        if block['symbol'] in local_symbols:
            # Temporary labels within a Mach-O atom leave no symbol table entry.
            # Its relocations name the atom and carry a byte displacement instead.
            anchor = anchors[key]
            aliases[name] = (anchor, len(data) - labels[anchor][1])
        else:
            anchors[key] = name
            labels[name] = (key, len(data))
        for kind, value in block['native_items']:
            if kind == 'pointer':
                target, delta = relocation_target(value)
                section['relocations'][len(data)] = '_' + target
                data.extend(((delta or 0) % (1 << 64)).to_bytes(8, 'little'))
            else:
                data.extend(value)
    for section in sections.values():
        for offset, name in section['relocations'].items():
            if name in aliases:
                target, delta = aliases[name]
                section['relocations'][offset] = target
                adjust_pointer(section['data'], offset, delta)
    return sections, labels


def adjust_pointer(data, offset, delta):
    value = int.from_bytes(data[offset:offset + 8], 'little')
    data[offset:offset + 8] = ((value + delta) % (1 << 64)).to_bytes(8, 'little')


def validate_object(path, blocks, *, resident=False, local_symbols=()):
    """Verify storage bytes, exported and private labels and every native relocation."""
    from native_overlay_link import MachO
    obj = MachO.storage(path)
    symbols = list(obj.symbols())
    if resident and any(s['kind'] & 0xf == 1 for s in symbols):
        raise ValueError('Unexpected undefined import in resident Wi-Fi storage')
    expected, labels = reviewed_layout(blocks, local_symbols)
    public = {'_' + b['symbol'] for b in blocks if b['public']}
    defined = [s for s in symbols if s['kind'] & 0xe == 0xe]
    if public != {s['name'] for s in defined if s['kind'] & 1}:
        raise ValueError('Original/global symbol identity mismatch')
    actual = {s['name']: s for s in defined}
    if len(actual) != len(defined):
        raise ValueError('Duplicate symbol ownership in native object')
    by_name = {(s['segment'], s['name']): (i, s) for i, s in enumerate(obj.sections, 1)}
    sections = {k: by_name[tuple(k.split(',', 1)) if ',' in k else ('__DATA', k)] for k in expected}
    for name, (key, offset) in labels.items():
        index, section = sections[key]
        symbol = actual.get(name)
        if not symbol or symbol['section'] != index or symbol['value'] != section['address'] + offset:
            raise ValueError('Original label/alias changed: ' + name)
    relocations = {}
    for key, want in expected.items():
        _, section = sections[key]
        payload = want['data']
        if section['size'] != len(payload) or section['align'] != want['align']:
            raise ValueError('Native record size/alignment mismatch: ' + key)
        zero_fill = section['name'] == '__bss'
        if section['flags'] & 0xff != int(zero_fill):
            raise ValueError('Native storage section type mismatch: ' + key)
        relocs = relocations[key] = {}
        for i in range(section['nreloc']):
            offset, bits = struct.unpack_from('<II', obj.data, section['reloc'] + i * 8)
            index = bits & 0xffffff
            if offset in relocs:
                raise ValueError('Duplicate native relocation')
            if bits >> 24 == 0x0e and index < len(symbols):
                relocs[offset] = symbols[index]['name']
            elif bits >> 24 == 0x06 and offset in want['relocations']:
                name = want['relocations'][offset]
                if name in public or name not in labels:
                    raise ValueError('Unexpected local relocation: ' + name)
                target_key, displacement = labels[name]
                ordinal, target = sections[target_key]
                if index != ordinal:
                    raise ValueError('Original local relocation section changed')
                adjust_pointer(payload, offset, target['address'] + displacement)
                relocs[offset] = name
            else:
                raise ValueError('Expected 64-bit ARM64_RELOC_UNSIGNED')
        start = section['offset']
        if not zero_fill and obj.data[start:start + len(payload)] != payload:
            raise ValueError('Original numeric data changed or pointer addend changed: ' + key)
        if relocs != want['relocations']:
            raise ValueError('Original relocation target/order mismatch: ' + key)
    count = sum(len(b['pointers']) for b in blocks)
    return dict(validated=True, symbols=sorted(public), local_symbols=sorted(set(labels) - public),
                native_relocations=relocations, numeric_bytes=sum(len(b['bytes']) for b in blocks),
                pointer_count=count, pointer_bytes=8 * count, sections=obj.sections)


def data_section(section, segment='__DATA', *, coff=False, resettable=False):
    if coff:
        return {
            '__data': '.section .ntrdata,"dw"' if resettable else '.data',
            '__bss': '.section .ntrbss,"bw"' if resettable else '.bss',
            '__const': '.section .rdata,"dr"',
        }[section]
    suffix = ',zerofill' if section == '__bss' else ''
    return f'.section {segment},{section}{suffix}'


def emit_data(blocks, object_format='macho', resettable=False, *, local_symbols=(), subsections=False):
    '''Emit validated native records, preserving serialized widths and private assembler labels.'''
    if object_format not in ('macho', 'coff'):
        raise ValueError('Unsupported native data object format: '+object_format)
    prefix = '_' if object_format == 'macho' else ''
    lines=['// Source-verified data records; DS numeric widths are unchanged.']
    if subsections and object_format == 'macho':
        lines.append('.subsections_via_symbols')

    def symbol(name):
        return name if name in local_symbols else prefix + name

    seen_sections = set()
    for b in blocks:
        # Layout metadata selects the native segment; mutable source .data
        # remains resettable, and serialized integer widths remain unchanged.
        section = b['section']
        lines.append(data_section(section, b.get('segment', '__DATA'), coff=object_format == 'coff',
                                  resettable=resettable))
        alignment = b.get('explicit_alignment', 4 if section not in seen_sections else 1)
        if b['alignment'] == 8:
            alignment = max(8, alignment)
        if alignment > 1:
            lines.append(f'.p2align {alignment.bit_length() - 1}')
        seen_sections.add(b['section'])
        if b['public']: lines.append('.globl '+symbol(b['symbol']))
        if b.get('alias_owner') and object_format == 'macho': lines.append('.alt_entry _'+b['symbol'])
        lines.append(symbol(b['symbol'])+':')
        for kind,value in b['native_items']:
            if section == '__bss' or kind == 'zero': lines.append('.space ' + str(len(value)))
            else: lines.append('.quad '+symbol(value) if kind=='pointer' else '.byte '+','.join(map(str,value)))
    return '\n'.join(lines)+'\n'
