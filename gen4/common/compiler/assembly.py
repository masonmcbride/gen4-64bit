"""Read DS data assembly, preserving source offsets, aliases and word widths."""

import ast
import re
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
