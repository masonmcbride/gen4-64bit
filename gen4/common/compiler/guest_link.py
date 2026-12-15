"""Guest32 linker for ARM7 and ARM9 images.

Assign stable guest addresses to code and storage, validate aliases and
relocations, then lower and archive the approved modules. Each title supplies
its own source membership, register evidence and pinned layout contracts.
"""
from collections import defaultdict, deque
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor, as_completed
import copy
import shutil
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import sys
import subprocess
import tempfile
import time

from assembly import SourceLayout, integer, pointer_free
from compilation import (Frontend, PrefixSession, compile_frontends, compiler_workers, map_jobs,
                         snapshot_tools, InputEpoch, compiler_arguments, compiler_output, dependency_paths,
                         digest as file_digest, file_sha256, frontend_inputs, publish_dependencies, verify_tools,
                         Pending, artifact_statistics, compiler_contract, copy_artifact,
                         dependency_parts, depfile_escape, finish_job, prepare, run_batch, run_incremental)
from source_rules import clang_overlay, image_manifest, image_owners, replace_if_changed, write_if_changed


MAIN_BASE = 0x02000000
MAIN_SIZE = 0x00400000
MAIN_RAM = ((MAIN_BASE, MAIN_BASE + MAIN_SIZE),)


def place_sections(raw, labels, addresses, regions=MAIN_RAM):
    """All original addresses for a section must prove the same in-bounds base."""
    anchors = defaultdict(list)
    for name, address in addresses:
        if name in labels:
            section, offset = labels[name]
            anchors[section].append((name, address - offset))
    result = {}
    for section, entries in anchors.items():
        bases = {base for _, base in entries}
        if len(bases) != 1:
            raise ValueError('inconsistent original address anchors: '+repr(entries))
        base = bases.pop()
        size = len(raw[section])
        if not any(start <= base and base + size <= end for start, end in regions):
            raise ValueError(f'original section {section} outside valid memory at {base:#x}')
        result[section] = dict(address=base, size=size, anchors=[name for name, _ in entries])
    return result


def annotated_sections(text, raw, labels, *, arm7=False):
    # ARM7 wireless assembly uses local labels and two separate memory windows.
    # Only the ARM9 main image also encodes addresses in numeric symbol names.
    label = r'[A-Za-z_.$][\w.$]*' if arm7 else r'[A-Za-z_][A-Za-z_0-9]*'
    annotations = re.findall(r'^('+label+r'):\s*;\s*0x([0-9A-Fa-f]{8})', text, re.M)
    addresses = [(name, int(address, 16)) for name, address in annotations]
    if arm7:
        return place_sections(raw, labels, addresses, ((0x03800000, 0x03810000), (0x06000000, 0x06020000)))
    addresses.extend((name, int(name[1:], 16)) for name in labels if re.fullmatch(r'_[0-9A-Fa-f]{8}', name))
    return place_sections(raw, labels, addresses)


def resident_layout(source, *, proof=None, arm7=False):
    """Read the original bytes and their coordinate annotations together."""
    data = source.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    text = data.decode()
    layout = SourceLayout.read(source, text=text)
    sections = annotated_sections(text, layout.raw, layout.labels, arm7=arm7)
    if proof is not None:
        if digest != proof['source_sha256']:
            raise ValueError('historical source changed')
        sections.update(verified_sections(layout.raw, layout.labels, layout.references, proof))
    return layout, sections, digest


def relocate_section(layout, section, names):
    data = bytearray(layout.raw[section])
    relocations = []
    for (owner, offset), (expression, width) in layout.references.items():
        if owner != section:
            continue
        # ARM7 symbols may contain '$' and cannot always be parsed as expressions.
        value = names[expression] if expression in names else integer(expression, names)
        data[offset:offset + width] = value.to_bytes(width, 'little')
        relocations.append(dict(offset=offset, expression=expression, width=width, value=value))
    return data, relocations


def data_source(labels, addresses):
    """Start an assembly member with its original public guest addresses."""
    return ['#include <stdint.h>', '#include <string.h>',
            'extern void *g32_resolve(void*,uint32_t,uint32_t,uint32_t);',
            *(f'const uint32_t guest32_address_{name}={addresses[name]};' for name in labels)]


def emit_data_block(lines, name, base, data, *, references=None, known=None, unresolved=None):
    """Resident blocks arrive fully resolved. Overlay imports are bound at load time."""
    size = len(data)
    lines.append(f'static const unsigned char {name}[]={{' + ','.join(map(str, data)) + '};')
    resolve = f'g32_resolve(ram,{base},{size},0)'
    loader = f'void {name}_load(void *ram){{'
    if references is None:
        lines.append(loader + f'memcpy({resolve},{name},{size});' + '}')
        return

    body = [loader + f'unsigned char *p={resolve};memcpy(p,{name},{size});']
    for ref in references:
        width, expr, offset = ref['width'], ref['expression'], ref['offset']
        if width not in (1, 2, 4):
            raise ValueError('unsupported assembly relocation width: ' + repr(ref))
        if offset < 0 or offset + width > size:
            raise ValueError('assembly relocation outside section: ' + repr(ref))
        try:
            resolved = integer(expr, known)
        except ValueError as error:
            if not expr.isidentifier():
                raise ValueError('unresolved assembly expression: ' + expr) from error
            if width != 4:
                raise ValueError('unresolved narrow assembly relocation: ' + expr) from error
            value = 'guest32_address_' + expr
            unresolved.add(expr)
            lines.append(f'extern const uint32_t {value};')
        else:
            minimum, maximum = -(1 << (8 * width - 1)), (1 << (8 * width)) - 1
            if not minimum <= resolved <= maximum:
                raise ValueError(f'assembly relocation overflows {width} bytes: {expr} = {resolved}')
            value = str(resolved & maximum)
        body.append(f'{{uint{8 * width}_t v={value};memcpy(p+{offset},&v,{width});}}')
    lines.append(''.join(body) + '}')


def overlay_section_address(section, plan, placements):
    if plan is None:
        return section['offset']
    key = section['object'] + '|' + section['section']
    shared = plan.get('assembly_sections', {}).get(key)
    if shared is None:
        raise ValueError('missing shared assembly section: ' + key)
    base, size = shared['offset'], len(section['data'])
    if shared['size'] != size:
        raise ValueError('shared assembly section extent mismatch: ' + key)
    original = section['original_placement']
    if original is not None:
        if base != original['address']:
            raise ValueError('original assembly section moved: ' + key)
    elif not MAIN_BASE <= base <= MAIN_BASE + MAIN_SIZE - size:
        raise ValueError('relocatable assembly outside DS RAM: ' + key)
    if not shared['labels']:
        raise ValueError('shared assembly section has no labels: ' + key)
    for label, offset in shared['labels'].items():
        if placements.get(label) != dict(offset=base + offset, size=size - offset):
            raise ValueError('shared assembly label mismatch: ' + label)
    return base


def overlay_data_sources(out, image_id, members, sections, placements, plan, known):
    addresses = {key: view['offset'] for key, view in placements.items()}
    sources = {r['object']: data_source(r.get('public_labels', []), addresses)
               for r in members if r['kind'] == 'assembly'}
    prefix = f'guest32_image_{image_id}_data_' if image_id else 'guest32_data_'
    unresolved = set()
    for index, section in enumerate(sections):
        member, data = section['object'], section['data']
        section['offset'] = overlay_section_address(section, plan, placements)
        (out / member / (section['section'].lstrip('.') + '.bin')).write_bytes(data)
        emit_data_block(sources[member], prefix + str(index), section['offset'], data,
                        references=section['references'], known=known, unresolved=unresolved)
    return sources, unresolved


def anchored_sections(raw, labels, image_id):
    addresses = [(name, int(match[2], 16)) for name in labels
                 if (match := re.fullmatch(r'ov(\d+)_([0-9A-Fa-f]{8})', name)) and int(match[1]) == image_id]
    proofs = place_sections(raw, labels, addresses)
    return {section: proofs[section] for section in raw if section in proofs}


def verified_sections(raw, labels, references, proof):
    """Validate historical numeric placement against every byte and relocation."""
    result = {}
    for section, record in proof['sections'].items():
        data = raw[section]; base = record['address']
        if (len(data) != record['size'] or hashlib.sha256(data).hexdigest() != record['bytes_sha256'] or
                base < MAIN_BASE or len(data) > MAIN_BASE+MAIN_SIZE-base):
            raise ValueError('historical original section bytes/extent changed: '+section)
        known = {name:base+off for name,(owner,off) in labels.items() if owner==section}
        actual = {}
        for (owner,off),(expr,width) in references.items():
            if owner!=section:continue
            try:value=integer(expr,known)
            except ValueError:value=expr
            actual[off]=(value,width)
        expected = {r['offset']:(r.get('address',r.get('expression')),r['width']) for r in record['relocations']}
        if actual != expected:raise ValueError('historical original section relocations changed: '+section)
        result[section] = dict(address=base,size=len(data),provenance=proof['provenance'])
    return result


def recover_sections(current, historical, historical_text, image_id):
    """Prove retained sections against an anchored original source snapshot.

    Whole identical sections may retain renamed labels. A smaller retained range
    requires agreeing common labels; content similarity alone never places it.
    Every relocation must preserve its target, including interior aliases.
    """
    raw,labels,refs=current
    old,old_labels,old_refs=historical
    anchors=anchored_sections(old,old_labels,image_id)
    for section,proof in annotated_sections(historical_text,old,old_labels).items():
        if section in anchors and anchors[section]['address']!=proof['address']:
            raise ValueError('historical anchor disagreement: '+section)
        anchors[section]=proof
    result={}
    for section,data in raw.items():
        if section not in anchors:continue
        candidates={old_labels[n][1]-offset for n,(s,offset) in labels.items()
                    if s==section and n in old_labels and old_labels[n][0]==section}
        if not candidates and data==old[section]:candidates={0}
        if len(candidates)!=1:continue
        delta=candidates.pop()
        if delta<0 or delta+len(data)>len(old[section]):continue
        if data!=old[section][delta:delta+len(data)]:continue
        base=anchors[section]['address']+delta
        known={n:base+o for n,(s,o) in labels.items() if s==section}
        old_known={n:anchors[section]['address']+o for n,(s,o) in old_labels.items() if s==section}
        def target(expr,names):
            try:return integer(expr,names)
            except ValueError:return expr
        before={off-delta:(target(expr,old_known),width) for (s,off),(expr,width) in old_refs.items()
                if s==section and delta<=off<delta+len(data)}
        after={off:(target(expr,known),width) for (s,off),(expr,width) in refs.items() if s==section}
        if before!=after:continue
        if any(off<0 or off+width>len(data) for off,(_,width) in after.items()):
            raise ValueError('relocation straddles retained source range')
        result[section]=dict(address=base,size=len(data),historical_offset=delta,
            bytes_sha256=hashlib.sha256(data).hexdigest(),relocations=[
                dict(offset=off,width=width,**({'address':value} if isinstance(value,int) else {'expression':value}))
                for off,(value,width) in sorted(after.items())])
    spans=sorted((r['address'],r['address']+r['size']) for r in result.values())
    if any(end>next_start for (_,end),(next_start,_) in zip(spans,spans[1:])):
        raise ValueError('overlapping recovered original sections')
    return result


CODE_START = 0x20000000
CODE_END = 0x80000000
CODE_SLOTS = (CODE_END - CODE_START) // 4


def address_candidate(key):
    if not isinstance(key, str) or not key:
        raise ValueError('empty guest code key')
    # A local identity is relative to its upstream source checkout.
    key = re.split(r'/upstream/[^/]+/', key, maxsplit=1)[-1]
    n = int.from_bytes(hashlib.sha256(key.encode()).digest()[:8], 'big') % CODE_SLOTS
    return CODE_START + 4 * n


def allocate_code_addresses(functions, previous=()):
    """Pin past addresses; deterministically probe new handles on hash collision."""
    prior, occupied = {}, {}
    for f in previous:
        k, addr = f['key'], f['address']
        if k in prior or not isinstance(addr, int) or not (0 < addr < CODE_END) or addr % 4:
            raise ValueError('invalid previous guest identity: ' + k)
        if addr in occupied and occupied[addr] != k:
            raise ValueError('previous code identity collision: ' + k)
        prior[k], occupied[addr] = f, k

    result = {}
    for k in sorted(functions):
        f = functions[k]
        if k in prior:
            old = prior[k]
            if any(old.get(field) != f.get(field)
                   for field in ('params', 'return', 'local', 'varargs')):
                # A declaration has no implementation ABI to preserve.
                # An original definition may refine its provisional signature,
                # but its existing guest code handle must remain pinned.
                # Never permit definition drift, declaration-only drift,
                # or a change in linkage identity.
                promotion = (
                    not old.get('definition')
                    and bool(f.get('definition'))
                    and old.get('local') == f.get('local')
                )
                if not promotion:
                    raise ValueError('changed guest code ABI for pinned identity: ' + k)
            addr = old['address']
        else:
            addr = address_candidate(k)
            # Only unpublished identities may move. Reserve every prior handle,
            # including identities absent from this generation, before probing.
            initial = addr
            while addr in occupied and occupied[addr] != k:
                addr = CODE_START + (addr - CODE_START + 4) % (CODE_END - CODE_START)
                if addr == initial:
                    raise ValueError('guest code address space exhausted')

        if addr in occupied and occupied[addr] != k:
            raise ValueError(
                f'guest code address collision 0x{addr:08x}: '
                f'{k} / {occupied[addr]}'
            )
        occupied[addr] = k
        result[k] = addr
    return result


def dispatch_type(t):
    if t=='ptr':return 'i32'
    if isinstance(t,str):return t
    if 'array' in t:return '['+str(t['array'])+':'+dispatch_type(t['element'])+']'
    if 'struct' in t:return '{'+','.join(map(dispatch_type,t['struct']))+'}'
    raise ValueError('unsupported indirect dispatch type: '+repr(t))

def dispatch_owners(members):
    def flatten(t):
        if isinstance(t,dict) and 'array' in t:
            return [v for _ in range(t['array']) for v in flatten(t['element'])]
        return [dispatch_type(t)]
    owners={}
    for member in members:
        for call in member.get('description',{}).get('calls',[]):
            if call['target'] or not shared_dispatch_call(call):continue
            key='|'.join([dispatch_type(call['return']),'ptr',
                          *[v for t in call['args'] for v in flatten(t)]])
            owners.setdefault(key,call['source'])
    return owners

def shared_dispatch_call(call):
    def scalar(t):
        return isinstance(t,str) or ('array' in t and scalar(t['element']))
    return isinstance(call['return'],str) and all(scalar(t) for t in call['args'])


def argument_liveness(functions):
    """Shared catalog argument observability, flattened into guest ABI slots."""
    used={key:[bool(u['observed']) for u in f['argument_uses']] for key,f in functions.items() if f['definition']}
    # Reverse edges allow each argument to become live once. Cycles without
    # an observed/unknown seed remain dead, as in the least fixed point.
    dependents=defaultdict(list)
    for key,f in functions.items():
        if not f['definition']:continue
        for j,u in enumerate(f['argument_uses']):
            for dependency in u['dependencies']:
                target=used.get(dependency['function'])
                if target is None:
                    used[key][j]=True
                elif dependency['argument']<len(target):
                    dependents[(dependency['function'],dependency['argument'])].append((key,j))
    pending=deque((key,j) for key,args in used.items() for j,live in enumerate(args) if live)
    while pending:
        for key,j in dependents.get(pending.popleft(),()):
            if not used[key][j]:
                used[key][j]=True
                pending.append((key,j))
    def flat_used(t,live):
        if isinstance(t,dict) and 'array' in t:
            return flat_used(t['element'],live)*t['array']
        return [live]
    result={}
    for key,f in functions.items():
        slots=[]
        for t,live in zip(f['params'],used.get(key,[True]*len(f['params']))):
            slots.extend(flat_used(t,live))
        result[key]=slots
    return result

def private_inline_plan(members):
    names={f['name'] for r in members for f in r.get('description',{}).get('functions',[])
           if f.get('private_inline_eligible')}
    unsafe={f['name'] for r in members for f in r.get('description',{}).get('functions',[])
            if f['name'] in names and not f.get('private_inline_eligible') and
               ((not f['definition'] and f.get('referenced',True)) or
                (f['definition'] and (not f.get('inline_definition') or f['address_taken'])))}
    # Inline callers from headers must follow their TU-private callees. Select
    # the complete closed inline region, then propagate rejection backwards to
    # every callee reachable from a caller that cannot receive a private body.
    dependents=defaultdict(list)
    for r in members:
        functions={f['name']:f for f in r.get('description',{}).get('functions',[])}
        for call in r.get('description',{}).get('calls',[]):
            target=call['target']
            if target not in names:continue
            caller=functions.get(call['function'],{})
            callee=functions.get(target,{})
            if caller.get('origin')!=callee.get('source'):
                dependents[call['function']].append(target)
                if not caller.get('private_inline_eligible'):unsafe.add(target)
        for ref in r.get('relocations',[]):
            symbol=re.match(r'[A-Za-z_.$][\w.$]*',ref['expression'])
            if symbol and symbol[0] in names:unsafe.add(symbol[0])
    # Each identity is rejected once; visit only its outgoing dependencies.
    # A reverse-ordered chain must not rescan the entire graph per identity.
    pending=deque(unsafe)
    while pending:
        for callee in dependents.get(pending.popleft(),()):
            if callee not in unsafe:
                unsafe.add(callee)
                pending.append(callee)
    return {r['object']:[x for name in sorted(f['name'] for f in r.get('description',{}).get('functions',[])
        if f.get('private_inline_eligible') and f['name'] not in unsafe) for x in ('--private-inline',name)]
        for r in members},unsafe

def overlay_functions(root, out, members, sections):
    """Verify external definitions before giving each function an image-local ID."""
    functions = {}
    definitions = defaultdict(list)
    referenced = {ref['expression'] for section in sections for ref in section['references']}
    for r in members:
        for f in r.get('description',{}).get('functions',[]):
            if f['definition'] and not f['local']:
                definitions[f['key']].append(f)
            old=functions.get(f['key'])
            if not old or f['definition']:
                functions[f['key']]=dict(f,address_taken=f['address_taken'] or bool(old and old['address_taken']))
            else:old['address_taken'] |= f['address_taken']
    ownership_conflicts=[]
    for key,duplicates in sorted(definitions.items()):
        if len(duplicates)<2:continue
        if not all(same_definition(duplicates[0], f, origin=True) for f in duplicates[1:]):
            ownership_conflicts.append(dict(identity=key,cause='nonidentical-original-definitions',
                definitions=[{k:f[k] for k in ('source','origin','origin_line','body_hash','params','return')} for f in duplicates]))
    (out / 'ownership-conflicts.json').write_text(json.dumps(ownership_conflicts,indent=2)+'\n')
    if ownership_conflicts:
        raise ValueError('original code ownership conflicts: '+', '.join(r['identity'] for r in ownership_conflicts))
    liveness=argument_liveness(functions)
    codes=[]
    for i,key in enumerate(sorted(functions)):
        f=dict(functions[key],address=0x10000000+i*4)
        duplicates=definitions.get(key,[])
        f['coalesce']=False
        if len(duplicates)>1:
            # The ownership pass already proved identical source coordinates,
            # body and signature. Check the declaration itself before coalescing.
            origin, line = Path(f['origin']).resolve(), f['origin_line']
            if not Path(origin).is_file() or not line:raise ValueError('unproved compiler-generated ODR/ABI helper: '+key)
            text=Path(origin).read_text().splitlines()[line-1]
            assert Path(origin).suffix in ('.h','.hpp') and (re.search(r'\binline\b',text) or
                all(x.get('inline_definition') for x in duplicates)),('unreviewed duplicate definition',key,origin,line)
            f['coalesce']=True
        if f['local']:
            identity=str(Path(f['source']).relative_to(root))+'|'+f['name']
            f['native']='guest32_local_'+hashlib.sha256(identity.encode()).hexdigest()[:16]+'_'+f['name']
        else:f['native']='guest32_'+f['name']
        f['address_taken'] |= f['name'] in referenced
        f['used_flat']=liveness[key]
        codes.append(f)
    return codes


def call_mismatches(call, target):
    """Compare a call to its ARM ABI, including unused trailing arguments."""
    def flatten(params):
        for param in params:
            if isinstance(param, dict) and 'array' in param:
                yield from flatten([param['element']] * param['array'])
            else:
                yield 'i32' if param == 'ptr' else param

    def register_word(value):
        return isinstance(value, str) and value.startswith('i') and int(value[1:]) <= 32

    actual = list(flatten(call['args']))
    expected = list(flatten(target['params']))
    for index in range(len(actual), len(expected)):
        if target['used_flat'][index]:
            yield f'observable argument {index} is absent at callsite'
    for index, (given, formal) in enumerate(zip(actual, expected)):
        if given != formal and not (register_word(given) and register_word(formal)):
            yield f'argument {index} has incompatible ABI classes {given} / {formal}'
    if call['result_used'] and target['return'] == 'void' and call['return'] != 'void':
        yield 'caller observes a result from a void implementation'


def validate_calls(out, members, codes, implicit_r0, register_edges):
    for f in codes:
        if f['key'] in implicit_r0:
            assert not f['params'],('implicit register conflicts with explicit formal',f['key'])
            f.update(params=['i32'], used_flat=[True], implicit_registers=['r0'])
    code_by_key = {c['key']: c for c in codes}
    constraints, external_calls = [], []
    def edge_key(edge):
        return tuple(edge[k] for k in ('source', 'function', 'target', 'line'))

    proven = {edge_key(edge) for edge in register_edges}
    for r in members:
        r['observed_operations']=r['issues']
        if r['kind'] in ('C','C++'):
            r['issues']=[i for i in r['issues'] if i['kind']=='frontend']
        for call in r.get('description',{}).get('calls',[]):
            target=code_by_key.get(call['target'])
            if not target or not target['definition']:
                if target:external_calls.append(dict(call,kind='external-guest-provider',requirement='guest ABI provider or explicit typed native bridge'))
                continue
            # For explicit register edges, the lowerer separately verifies
            # the SSA producer and argument identity.
            if proven and edge_key(call) in proven:
                continue
            reasons = call_mismatches(call, target)
            for reason in reasons:
                issue=dict(call,kind='call-register-state',reason=reason,requirement='original argument/return register semantics; no invented values',
                    provider_source=target['source'],provider_params=target['params'],provider_return=target['return'])
                constraints.append(issue)
                r['issues'].append(issue)
    (out / 'cross-unit-abi.json').write_text(json.dumps(dict(unsupported=constraints,external_providers=external_calls),indent=2)+'\n')
    return constraints


def plan_overlay(root, out, owner, members, layouts, verified, implicit_r0, register_edges, groups):
    """Plan an image from validated source membership and original layout evidence."""
    position = 4096
    placements, original_placements = {}, {}
    sections, section_plans = [], []
    for r in members:
        if r['kind'] != 'assembly' or not r.get('parsed'):
            continue
        layout = layouts[r['source']]
        raw, labels, refs = layout.raw, layout.labels, layout.references
        original_sections = verified[r['source']]
        for section, data in raw.items():
            base = (position + 15) & ~15
            position = base + len(data)
            section_labels = {name: off for name, (s, off) in labels.items() if s == section}
            for name, off in section_labels.items():
                if name in placements:
                    raise ValueError('duplicate original data definition: ' + name)
                placements[name] = dict(offset=base + off, size=len(data) - off)
                if section in original_sections:
                    original_placements[name] = dict(offset=original_sections[section]['address'] + off,
                                                     size=len(data) - off)
            section_refs=[dict(offset=off,expression=expr,width=width)
                          for (s,off),(expr,width) in refs.items() if s==section]
            identity = dict(object=r['object'], section=section, offset=base,
                            original_placement=original_sections.get(section))
            section_plans.append(dict(identity, source=r['source'], source_sha256=r['sha256'],
                                      size=len(data), labels=section_labels, relocation_count=len(section_refs),
                                      relocations=section_refs, bytes_sha256=hashlib.sha256(data).hexdigest()))
            sections.append(dict(identity, data=data, references=section_refs))
        r['public_labels'] = [block.symbol for block in layout.blocks if block.public]
    codes = overlay_functions(root, out, members, sections)
    constraints = validate_calls(out, members, codes, implicit_r0, register_edges)
    own_globals={}
    for r in members:
        for g in r.get('description',{}).get('globals',[]):
            if not g['definition']:continue
            if g['key'] in own_globals:
                if own_globals[g['key']]['size']!=g['size']:raise ValueError('inconsistent global definition: '+g['key'])
                continue
            if g['name'] in placements:raise ValueError('C/assembly duplicate global: '+g['name'])
            position=(position+g['alignment']-1)&~(g['alignment']-1)
            own_globals[g['key']]=dict(offset=position,size=g['size'])
            position += g['size']
    for group in groups:
        keys=[str(root / m['unit'])+'|'+m['name'] if 'unit' in m else m['name'] for m in group['members']]
        base=min(own_globals[k]['offset'] for k in keys)
        assert sum(own_globals[k]['size'] for k in keys)==group['extent']
        assert max(own_globals[k]['offset']+own_globals[k]['size'] for k in keys)==base+group['extent']
        for k,m in zip(keys,group['members']):own_globals[k]=dict(offset=base+m['offset'],size=m['view_size'])
        for name,off in group['aliases'].items():placements[name]=dict(offset=base+off,size=group['extent']-off)
    record=dict(codes=codes,register_edges=register_edges,static_end=position,
                assembly_globals=placements,c_globals=own_globals,
                original_assembly_globals=original_placements,
                assembly_sections=section_plans)
    record.update(dispatch_owners=dispatch_owners(members),dispatcher_image=owner)
    return record, sections, constraints


def storage_groups(views):
    """Group aliases by overlapping original extents, preserving equal-address order."""
    groups = []
    for name, view in sorted(views.items(), key=lambda item: item[1]['offset']):
        start = view['offset']
        end = start + view['size']
        if not groups or start >= groups[-1]['end']:
            groups.append(dict(start=start, end=end, views={}))
        group = groups[-1]
        group['end'] = max(end, group['end'])
        group['views'][name] = view
    return groups


def project_group(destination, group, base):
    for name, view in group['views'].items():
        destination[name] = dict(offset=base + view['offset'] - group['start'], size=view['size'])


def shared_plan(catalogs, previous=None):
    """Resolve pinned symbols before allocating relocatable sections and aliases."""
    result = dict(images={}, globals={}, codes=[], register_edges=[])
    previous = previous or {}
    occupied = []
    pending = []
    pending_aliases = []
    pending_sections = []
    functions = {}
    seen_register_edges = set()
    for owner, original in sorted(catalogs.items()):
        c = copy.deepcopy(original)
        # Repeated identical original registration metadata is one edge.
        # Distinct records remain visible to the lowerer's conflict checks.
        for edge in c['register_edges']:
            fingerprint = json.dumps(
                edge, sort_keys=True, separators=(',', ':')
            )
            if fingerprint in seen_register_edges:
                continue
            seen_register_edges.add(fingerprint)
            result['register_edges'].append(edge)
        assembly = c['original_assembly_globals']
        projected = {}
        prior_views = previous.get('images', {}).get(owner, {}).get('c_globals', {})
        for group in storage_groups(c['c_globals']):
            anchors = set()
            pinned = set()
            for key, view in group['views'].items():
                m = re.fullmatch(r'ov\d+_([0-9A-Fa-f]{8})', key)
                if m:anchors.add(int(m[1],16) - (view['offset']-group['start']))
                old = prior_views.get(key)
                if old is not None:
                    if old['size'] != view['size']:
                        raise ValueError('changed guest C object extent: '+owner+' / '+key)
                    pinned.add(old['offset'] - (view['offset']-group['start']))
            if len(anchors)>1:raise ValueError('inconsistent C address anchors: '+owner)
            if len(pinned)>1:raise ValueError('inconsistent pinned C coordinates: '+owner)
            if anchors and pinned and anchors != pinned:
                raise ValueError('original anchor conflicts with pinned C storage: '+owner)
            if anchors or pinned:
                base=next(iter(anchors or pinned))
                project_group(projected, group, base)
                occupied.append((base,base+group['end']-group['start'],owner))
            else:pending.append((owner,group))
        # An original section is one allocation, not one allocation per label.
        # Missing historical coordinates do not imply permission to relocate.
        section_plans = {}
        for section in c.get('assembly_sections', []):
            identity = (section['object'], section['section'])
            if identity in section_plans:
                raise ValueError('duplicate assembly section: '+repr(identity))
            section_plans[identity] = section

        section_coordinates = {}
        for identity, section in sorted(section_plans.items()):
            labels = section['labels']
            size = section['size']
            provisional = section['offset']
            if size < 0:
                raise ValueError('negative assembly section extent: '+repr(identity))
            for name, off in labels.items():
                view = c['assembly_globals'].get(name)
                if view != dict(offset=provisional+off, size=size-off):
                    raise ValueError('inconsistent assembly section view: '+name)
            historical = section['original_placement']
            if historical is not None:
                base = historical['address']
                if historical['size'] != size:
                    raise ValueError('historical section extent mismatch: '+repr(identity))
                for name, off in labels.items():
                    if assembly.get(name) != dict(offset=base+off,size=size-off):
                        raise ValueError('historical section coordinate mismatch: '+name)
                section_coordinates[identity] = base
                continue

            # A section already represented by C storage is not allocated twice.
            # Such aliases are resolved after all C groups have been assigned.
            if labels and all(any(
                    v['offset'] <= provisional+off and
                    provisional+size <= v['offset']+v['size']
                    for v in c['c_globals'].values())
                    for off in labels.values()):
                continue

            # Admit sections described by the original assembly parser.
            # Historical address verification remains mandatory above.
            # New sections receive relocatable Guest32 coordinates below.
            if not re.fullmatch(r"[0-9a-f]{64}", section.get("source_sha256", "")):
                raise ValueError("invalid original assembly source hash: "+repr(identity))
            if not re.fullmatch(r"[0-9a-f]{64}", section.get("bytes_sha256", "")):
                raise ValueError("missing original assembly bytes certificate: "+repr(identity))
            if section["size"] <= 0 or not labels:
                raise ValueError("invalid original assembly section extent or labels: "+repr(identity))
            if any(not isinstance(off,int) or not 0 <= off < size for off in labels.values()):
                raise ValueError("assembly label outside section: "+repr(identity))
            relocations = section.get("relocations")
            if not isinstance(relocations,list) or len(relocations) != section["relocation_count"]:
                raise ValueError("missing original assembly relocation records: "+repr(identity))
            spans = []
            for ref in relocations:
                off, width = ref["offset"], ref["width"]
                if not isinstance(off,int) or width not in (1,2,4) or not 0 <= off <= size-width:
                    raise ValueError("invalid assembly relocation span: "+repr(identity))
                if not isinstance(ref.get("expression"),str) or not ref["expression"]:
                    raise ValueError("invalid assembly relocation expression: "+repr(identity))
                spans.append((off,off+width))
            spans.sort()
            if any(a[1] > b[0] for a,b in zip(spans,spans[1:])):
                raise ValueError("overlapping assembly relocations: "+repr(identity))
            prior_sections = previous.get('images',{}).get(owner,{}).get('assembly_sections',{})
            stable_key = identity[0]+'|'+identity[1]
            prior = prior_sections.get(stable_key)
            if prior is not None:
                if (prior['size'] != size or
                        prior['source_sha256'] != section['source_sha256'] or
                        prior['labels'] != labels):
                    raise ValueError('changed pinned assembly section: '+stable_key)
                base = prior['offset']
                occupied.append((base,base+size,owner))
                section_coordinates[identity] = base
                for name,off in labels.items():
                    assembly[name] = dict(offset=base+off,size=size-off)
            else:
                pending_sections.append((owner,identity,section))
        # Legacy C-owned aliases are resolved after pending C allocations.
        pending_aliases.append((owner, c['assembly_globals'], c['c_globals'], assembly))
        for group in storage_groups(assembly):
            if group['end'] > group['start']:
                occupied.append((group['start'], group['end'], owner))
        result['images'][owner]=dict(assembly_globals=assembly,c_globals=projected,
                                     assembly_sections={
                                         obj+'|'+sec:dict(offset=base,
                                             size=section_plans[(obj,sec)]['size'],
                                             source_sha256=section_plans[(obj,sec)]['source_sha256'],
                                             labels=section_plans[(obj,sec)]['labels'])
                                         for (obj,sec),base in section_coordinates.items()})
        for f in c['codes']:
            old=functions.get(f['key'])
            if old and old['definition'] and f['definition']:
                signature=('origin','origin_line','body_hash','params',
                           'return','local','native','varargs')
                identical=all(old.get(k)==f.get(k) for k in signature)
                shared_header=(
                    old.get('origin') and
                    Path(old['origin']).suffix=='.h' and
                    not old.get('local') and not f.get('local')
                )
                explicit=bool(old.get('coalesce') and f.get('coalesce'))
                if not (identical and (explicit or shared_header)):
                    raise ValueError('multiple guest code owners: '+f['key'])
                # Preserve canonical provenance; subsequent identical header
                # definitions reuse the same synthetic guest code identity.
                chosen=dict(old)
                chosen['coalesce']=True
            else:
                chosen=dict(f if not old or f['definition'] else old)
            chosen['address_taken']=f['address_taken'] or bool(old and old['address_taken'])
            functions[f['key']]=chosen
    for start,end,owner in occupied:
        if start<MAIN_BASE or end>MAIN_BASE+MAIN_SIZE:raise ValueError('storage outside DS RAM')
        for other_start,other_end,peer in occupied:
            if peer!=owner and start<other_end and other_start<end:
                raise ValueError('overlapping image storage: '+owner+' / '+peer)
    # Allocation always moves forward from the last occupied byte. Check the
    # range at allocation time, including alignment and the unaligned final end.
    cursor = max(MAIN_BASE, previous.get('static_end', MAIN_BASE),
                 max((end for _, end, _ in occupied), default=MAIN_BASE))
    cursor = (cursor + 15) & ~15

    def allocate(owner, size):
        nonlocal cursor
        base = (cursor + 15) & ~15
        cursor = base + size
        if size < 0 or cursor > MAIN_BASE + MAIN_SIZE:
            raise ValueError('relocatable storage outside DS RAM: ' + owner)
        return base

    for owner, group in pending:
        base = allocate(owner, group['end'] - group['start'])
        project_group(result['images'][owner]['c_globals'], group, base)
        cursor = (cursor + 15) & ~15

    for owner, identity, section in pending_sections:
        image = result['images'][owner]
        size = section['size']
        base = allocate(owner, size)
        key = '|'.join(identity)
        if key in image['assembly_sections']:
            raise ValueError('duplicate mapped section: ' + key)
        image['assembly_sections'][key] = dict(
            offset=base, size=size, source_sha256=section['source_sha256'], labels=section['labels'])
        for name, off in section['labels'].items():
            image['assembly_globals'][name] = dict(offset=base + off, size=size - off)

    # Resolve original C aliases only after every C group is placed.
    for owner, original_assembly, original_c, assembly in pending_aliases:
        final_c=result['images'][owner]['c_globals']
        for name,view in original_assembly.items():
            if name in assembly:
                continue
            matches=[(key,v) for key,v in original_c.items()
                     if v['offset']<=view['offset'] and
                     view['offset']+view['size']<=v['offset']+v['size']
                     and key in final_c]
            if not matches:
                raise ValueError('unplaced original alias: '+name)
            values={final_c[key]['offset']+view['offset']-v['offset']
                    for key,v in matches}
            if len(values)!=1:
                raise ValueError('inconsistent alias coordinates: '+name)
            assembly[name]=dict(offset=values.pop(),size=view['size'])

    if cursor >= MAIN_BASE + MAIN_SIZE:
        raise ValueError('guest static storage exhausted')
    for owner,c in result['images'].items():
        for name,view in [*c['assembly_globals'].items(),*c['c_globals'].items()]:
            if '|' in name:continue
            if name in result['globals']:raise ValueError('multiple storage owners: '+name)
            result['globals'][name]=view
    code_addresses=allocate_code_addresses(functions, previous.get('codes', []))
    for key in sorted(functions):
        f=functions[key];f['address']=code_addresses[key]
        result['codes'].append(f)
    result['static_end']=cursor
    result['scope']='joint original data coordinates and relocatable C constants; separate explicit initializers; residency and native boundaries require admission'
    return result


def resident_functions(descriptions, overlays, selected, earlier):
    """Resolve main and overlay definitions, retaining addresses from both inventories."""
    functions = {f['key']: dict(f) for f in overlays}
    overlay_definitions = {f['key']: f for f in overlays if f['definition']}
    definitions = defaultdict(list)
    for member, desc in descriptions.items():
        for f in desc['functions']:
            if f['definition']:
                definitions[f['key']].append((member, f))

    conflicts = []
    for member, desc in descriptions.items():
        for f in desc['functions']:
            key = f['key']
            if f['definition']:
                peer = overlay_definitions.get(key)
                header = Path(f.get('origin', '')).suffix == '.h'
                if peer and not (header and peer.get('coalesce') and same_definition(peer, f)):
                    conflicts.append(dict(key=key, reason='definition owned by original overlay as well as main',
                                          member=member))
                    continue
                candidates = definitions[key]
                if len(candidates) > 1 and not (header and all(
                        same_definition(g, f, origin=True) for _, g in candidates)):
                    conflicts.append(dict(key=key, reason='multiple original definitions require ownership resolution',
                                          members=[m for m, _ in candidates]))
                    continue
            if key not in functions or f['definition']:
                functions[key] = dict(f, address=0)
    if conflicts:
        raise ValueError('original provider ownership conflicts: ' + str(conflicts[:8]))

    pinned = merge_main_overlay_pins(earlier, overlays)
    addresses = allocate_code_addresses(functions, pinned.values())
    # Only admitted members and overlay addresses belong to the dispatch domain.
    taken = {f['key'] for f in overlays if f['address_taken']}
    for member in selected:
        taken.update(f['key'] for f in descriptions.get(member, {}).get('functions', []) if f['address_taken'])
    for key, f in functions.items():
        f['address'] = addresses[key]
        if 'native' not in f:
            prefix = hashlib.sha256(key.encode()).hexdigest()[:16] + '_' if f['local'] else ''
            f['native'] = 'guest32_' + prefix + f['name']
        f['coalesce'] = f['definition'] and not f['local'] and Path(f.get('origin', '')).suffix == '.h'
        f['address_taken'] = key in taken
    for key, live in argument_liveness(functions).items():
        functions[key]['used_flat'] = live
    return functions


def resident_storage(game, shared, members, selected, descriptions, historical, data_members):
    """Prefer pinned assembly bytes, then allocate relocatable C data above them."""
    placements = dict(shared['globals'])
    unplaced, main_data = [], {}
    for r in members:
        if r['kind']!='assembly':continue
        try:
            layout, sections, digest = resident_layout(game / r['source'], proof=historical.get(r['source']))
            missing = [s for s in layout.raw if s not in sections]
            for s in missing:unplaced.append(dict(member=r['object'],section=s,reason='no verified original numeric coordinate'))
            # Every section is required for whole-member admission.
            if missing:continue
            for n, (s, off) in layout.labels.items():
                view = dict(offset=sections[s]['address'] + off, size=len(layout.raw[s]) - off)
                if n in placements and placements[n]!=view:raise ValueError('conflicting original storage coordinate: '+n)
                placements[n]=view
            if r['object'] in data_members:
                main_data[r['object']] = layout, sections, digest
        except ValueError as e:unplaced.append(dict(member=r['object'],reason=str(e)))
    cursor = max([shared['static_end'], *[v['offset'] + v['size'] for v in placements.values()]])
    c_globals = {}
    for member in sorted(selected):
        for g in descriptions.get(member, {}).get('globals', []):
            key = g['key']
            if not g['definition'] or key in c_globals:
                continue
            if key in placements:
                if g['size'] > placements[key]['size']:
                    unplaced.append(dict(member=member, symbol=key, reason='C object exceeds original section extent'))
                    continue
                c_globals[key] = placements[key]
            else:
                cursor = (cursor + g['alignment'] - 1) & -g['alignment']
                c_globals[key] = dict(offset=cursor, size=g['size'])
                cursor += g['size']
    if cursor >= MAIN_BASE + MAIN_SIZE:
        raise ValueError('whole-provider static guest storage exceeds DS RAM')
    return placements, c_globals, cursor, unplaced, main_data


def same_definition(left, right, *, origin=False):
    fields = ('params', 'return', 'body_hash')
    if origin:
        fields += ('origin', 'origin_line')
    return all(left[k] == right[k] for k in fields)


def merge_main_overlay_pins(main_codes, overlay_codes):
    """Prefer definitions over imports, always preserving existing addresses."""
    pinned = {entry['key']: dict(entry) for entry in main_codes}
    for entry in overlay_codes:
        key = entry['key']
        previous = pinned.get(key)
        if previous is not None:
            if previous['address'] != entry['address']:
                raise ValueError('shared code address changed: ' + key)
            if bool(previous.get('definition')) == bool(entry.get('definition')):
                if any(previous.get(k) != entry.get(k) for k in ('params', 'return', 'local', 'varargs')):
                    raise ValueError('conflicting same-kind guest ABI: ' + key)
            elif previous.get('definition'):
                continue
        pinned[key] = dict(entry)
    return pinned


def shared_extend(base, owner, original, *, borrow_base=False):
    """Retain existing DS storage/identities; never guess assembly placement.

    Image compilation only reads inherited rows. With borrow_base=True those
    rows share the input catalog; all containers edited here remain private.
    Other clients retain the independent deep-copy result by default.
    """
    # A caller's old-style declaration is not a new provider signature. Keep
    # the existing actual definition; lower.cpp checks the actual call operands
    # against it, including missing observable arguments. Never repin an ABI to
    # the declaration seen in this newly participating caller.
    request = copy.deepcopy(original)
    known = {f['key']:f for f in base['codes']}
    private={f['name'] for f in request['codes'] if f.get('private_inline')}
    for f in base['codes']:
        if f['name'] in private and not f['local'] and (f['definition'] or f.get('referenced',True)):
            raise ValueError('unproved cross-image use of TU-private inline: '+f['name'])
    request['codes'] = [f for f in request['codes'] if f['definition'] or f['key'] not in known]
    for f in request['codes']:
        old = known.get(f['key'])
        if old and old.get('coalesce') and f['definition']:
            origin = Path(f.get('origin',''))
            if (origin.suffix == '.h' and
                    all(old.get(k) == f.get(k) for k in ('origin','origin_line','body_hash','params','return')) and
                    re.search(r'\binline\b', origin.read_text().splitlines()[f['origin_line']-1])):
                f['coalesce'] = True
    # Reuse the closure's definition-over-declaration rule. An unresolved old
    # declaration never established a callable ABI; retain its handle while
    # taking the actual original provider's signature. Actual call operands
    # must still pass lowering. Established definitions cannot be refined.
    refinements=[dict(f,address=known[f['key']]['address']) for f in request['codes']
                 if f['definition'] and f['key'] in known and not known[f['key']]['definition']]
    pins=dict(base,codes=list(merge_main_overlay_pins(base['codes'],refinements).values()))
    extra = shared_plan({owner: request}, pins)
    result = (dict(base, globals=dict(base['globals']), images=dict(base['images']),
                   register_edges=list(base['register_edges']))
              if borrow_base else copy.deepcopy(base))
    codes = {f['key']:f for f in result['codes']}
    for f in extra['codes']:
        old = codes.get(f['key'])
        if old and old['definition'] and f['definition']:
            if not (old.get('coalesce') and f.get('coalesce') and
                    all(old.get(k) == f.get(k) for k in ('origin','origin_line','body_hash','params','return'))):
                raise ValueError('competing original code owners: '+f['key'])
        if old:
            if old['definition'] and any(old.get(k) != f.get(k) for k in ('params','return','varargs')):
                raise ValueError('changed original call ABI: '+f['key'])
            assert old['address'] == f['address']
        if not old or f['definition']:
            codes[f['key']] = f
    for name, view in extra['globals'].items():
        if name in result['globals']:
            raise ValueError('competing original storage owners: '+name)
        result['globals'][name] = view
    result['codes'] = list(codes.values())
    result['images'].update(extra['images'])
    result['static_end'] = extra['static_end']
    result['register_edges'] += [e for e in extra['register_edges'] if e not in result['register_edges']]
    return result


def whole_program_memory_constraints(catalog):
    """Check existing coordinates; alias views are not separate allocations."""
    intervals = []
    images = dict(catalog.get('images', {}))
    image_symbols = {symbol for image in images.values()
                     for field in ('assembly_globals', 'c_globals')
                     for symbol in image.get(field, {})}
    images['main'] = dict(c_globals=catalog.get('c_globals', {}),
                          assembly_globals={k: v for k, v in catalog.get('globals', {}).items()
                                            if k not in image_symbols})
    for owner, image in sorted(images.items()):
        spans = []
        for field in ('assembly_globals', 'c_globals'):
            for symbol, view in image.get(field, {}).items():
                start, size = view['offset'], view['size']
                if start < 0 or size < 0 or start + size > 2**32:
                    raise ValueError('invalid guest extent: ' + owner + '/' + symbol)
                if size:
                    spans.append((start, start + size, field, symbol))
        views = {}
        for start, end, field, symbol in sorted(spans):
            ref = (f'/images/{owner}/{field}/{symbol}' if owner != 'main' else
                   f'/{"c_globals" if field == "c_globals" else "globals"}/{symbol}')
            views[ref] = dict(offset=start, size=end-start)
        intervals.extend(dict(owner=owner, start=g['start'], end=g['end'], views=list(g['views']))
                         for g in storage_groups(views))
    reuse = []
    for i, a in enumerate(intervals):
        for b in intervals[i+1:]:
            if a['owner'] != b['owner'] and a['start'] < b['end'] and b['start'] < a['end']:
                reuse.append(dict(owners=[a['owner'], b['owner']],
                                  start=max(a['start'], b['start']), end=min(a['end'], b['end']),
                                  requirement=('conflict with permanently resident main storage'
                                               if 'main' in (a['owner'], b['owner']) else
                                               'prove exclusive original lifetimes before admission')))
    return dict(intervals=intervals, overlap_constraints=reuse,
                original_pc_placement='not established by synthetic code handles',
                relocations='existing per-member data-relocations.json; no reallocation here')


def whole_program_project(manifest, units, catalog):
    from native_overlay_link import strong_components
    owners = image_owners(manifest)
    graph = {m: set() for m in owners}
    functions, globals_ = defaultdict(list), defaultdict(list)
    obligations, edges = [], []
    described = set()
    for ref, member, desc in units:
        if member not in owners:
            raise ValueError('description outside original manifest: ' + member)
        described.add(member)
        for field, index in (('functions', functions), ('globals', globals_)):
            for i, definition in enumerate(desc[field]):
                if definition['definition']:
                    index[definition['key']].append(dict(
                        member=member, reference=f'{ref}/{field}/{i}'))
    for key, definitions in sorted(globals_.items()):
        members = sorted({d['member'] for d in definitions})
        if len(members) > 1:
            obligations.append(dict(kind='storage-ownership', identity=key, members=members))
    for ref, member, desc in units:
        local = {f['name']: f['key'] for f in desc['functions'] if f['local']}
        for i, call in enumerate(desc['calls']):
            target = call.get('target')
            providers = functions.get(local.get(target, target), [])
            edges.append(dict(member=member, reference=f'{ref}/calls/{i}',
                              providers=providers))
            for provider in providers:
                graph[member].add(provider['member'])
            if not providers:
                obligations.append(dict(kind='unresolved-call' if target else 'dynamic-call',
                                        reference=f'{ref}/calls/{i}', target=target))
        for i, g in enumerate(desc['globals']):
            if g['definition']:
                continue
            providers = globals_.get(g['key'], [])
            for provider in providers:
                graph[member].add(provider['member'])
            if not providers:
                obligations.append(dict(kind='external-data', reference=f'{ref}/globals/{i}',
                                        identity=g['key']))
    for member in sorted(set(owners) - described):
        obligations.append(dict(kind='missing-original-description', member=member))
    # Coordinates and code identities are references into the ONE compiler
    # catalog, never allocated again by this topology analysis.
    code_refs = {f['key']: f'/codes/{i}' for i, f in enumerate(catalog['codes'])}
    for identity in sorted(functions):
        if identity not in code_refs:
            obligations.append(dict(kind='missing-code-placement', identity=identity))
    return dict(schema=1, architecture='B', admitted=False,
                representation='guest32 for original code; typed evidenced host services',
                original_members=owners, function_definitions=dict(sorted(functions.items())),
                global_definitions=dict(sorted(globals_.items())), code_catalog=code_refs,
                dependency_edges=edges, strongly_connected_regions=strong_components(graph),
                memory_constraints=whole_program_memory_constraints(catalog),
                obligations=obligations,
                lifecycle=dict(native_code='permanently resident',
                               visibility='original logical load/start/unload',
                               entries='explicit per-original-image entry ownership',
                               memory='original ranges may overlap only while mutually inactive',
                               unresolved=['original instruction PC identity and executable writes',
                                           'callback/task invalidation across reload',
                                           'original constructors/destructors and full startup']),
                soundness='Observed edges only. SCC separation does not establish an ABI boundary; '
                          'unknown indirect targets can join any compatible address-taken domain.')


def dispatcher(codes, admitted):
    """Only resident main definitions are callable from bootstrap.

    Overlay entries deliberately fail closed: this project has no production
    guest overlay residency loader yet. Source-local identities stay distinct.
    """
    entries=[f for f in codes if f['key'] in admitted and f['definition'] and f.get('executable',True) and f['address_taken'] and f['return']=='void' and f['params'] in ([],['ptr'],['i32']) and not f.get('varargs')]
    text=['#include "guest32/guest32.h"']
    for f in entries:text.append('extern void '+f['native']+'(void*'+(',unsigned' if f['params'] else '')+');')
    text.append('void guest32_thread_entry(void *ram,unsigned code,unsigned arg){switch(code){')
    for f in sorted(entries,key=lambda f:f['address']):text.append('case '+str(f['address'])+':'+f['native']+'(ram'+(',arg' if f['params'] else '')+');return;')
    text.append('default:g32_bad_code(ram,code);}}')
    return '\n'.join(text)+'\n',entries


def hardware_identities(game, codes, manifest=None):
    """Check current consumer ABI against pinned, main-owned SDK definitions."""
    if manifest is None:manifest = image_manifest(game / 'main.lsf')
    original_root = game / 'lib/NitroSDK/src/os'
    hardware_contract={
        'os_system.c':(
            '1a7a0943c47895f84168d6718fdf9a75ccdd4e8e612367d2850659b33eeaef28',
            {
                '_guest32_OS_DisableInterrupts':((), 'i32'),
                '_guest32_OS_RestoreInterrupts':(('i32',), 'i32'),
            },
        ),
        'os_cache.c':(
            '2cebb06f7ac51377299cac72bbeb29e0f1d624e1854905314ac993d123d29ccc',
            {'_guest32_DC_InvalidateRange':(('ptr','i32'), 'void')},
        ),
    }
    required = set()
    for filename, (digest, identities) in hardware_contract.items():
        source = original_root / filename
        member = 'lib/NitroSDK/src/os/' + Path(filename).with_suffix('.o').name
        owners = [name for name, image in manifest.items() if member in image['objects']]
        if owners != ['main']:
            raise ValueError('hardware original ownership drift: ' + member)
        if file_digest(source) != digest:
            raise ValueError('hardware original source drift: ' + str(source))
        for symbol, (params, result) in identities.items():
            name = symbol.removeprefix('_guest32_')
            entries = [f for f in codes if f['key'] == name]
            if not entries:
                raise ValueError('hardware identity absent from current catalog: ' + symbol)
            if any((tuple(f['params']), f['return'], f['varargs']) != (params, result, False)
                   or f.get('local') or f.get('native') != symbol[1:] for f in entries):
                raise ValueError('hardware signature drift: ' + symbol)
            required.add(symbol)
    return required


def recover_sdk(build, resident, names, out, parent):
    out.mkdir(parents=True, exist_ok=True)
    out = out.resolve()
    providers = {r['original_identity']: Path(r['artifact']) for r in resident
                 if r['original_identity'] in names and '/libntr/' in r['artifact']}
    epoch = parent.fork()
    db = build/'compile_commands.json'
    epoch.fingerprint(db)
    database = json.loads(db.read_text())
    groups = {}
    for archive in sorted(set(providers.values())):
        epoch.fingerprint(archive)
        r=subprocess.run(['nm','-A','-gU','-P',str(archive)],check=True,capture_output=True,text=True)
        for line in r.stdout.splitlines():
            m=re.match(r'^.*\[([^]]+)\]: _([^ ]+) ([A-Za-z]) ',line)
            if m and providers.get(m[2])==archive:
                groups.setdefault((archive,m[1]),[]).append(m[2])
    rows = []
    commands={}
    for row in database:
        obj = compiler_output(row)
        if not obj:
            continue
        for owner in {part[:-4] for part in Path(obj).parts if part.endswith('.dir')}:
            commands.setdefault((owner,Path(obj).name),[]).append(row)
    for (archive,member),identities in groups.items():
        target=archive.stem.removeprefix('lib')
        matches=commands.get((target,member),[])
        if len(matches)!=1:raise ValueError('Nonunique actual SDK compilation owner: '+str((archive,member)))
        row = matches[0]
        args = compiler_arguments(row)
        actual=args[args.index('-o')+1] if '-o' in args else ''
        if Path(actual).name!=member or '/'+target+'.dir/' not in '/'+actual:
            raise ValueError('SDK command/output ownership differs: '+str((archive,member)))
        source = epoch.resolve(row['file'])
        epoch.fingerprint(source)
        ir = out/(target+'-'+member+'.bc')
        command, _ = frontend_inputs(args)
        depfile=ir.with_suffix('.d')
        command+=['-c','-emit-llvm','-o',str(ir),'-MD','-MF',str(depfile)]
        result=subprocess.run(command,cwd=row['directory'],capture_output=True,text=True)
        (ir.with_suffix('.log')).write_text(result.stdout+result.stderr)
        if result.returncode:raise ValueError('Actual SDK storage frontend failed: '+str(source)+'\n'+result.stderr)
        for dependency in [command[0], *dependency_paths(depfile.read_text())]:
            epoch.fingerprint(epoch.resolve(Path(row['directory'])/dependency))
        rows.append(dict(ir=str(ir),source=str(source),artifact=str(archive),member=member,identities=identities,command=command))
    inputs = {path: sha for path, (_, sha) in epoch.items()}
    parent.update(epoch)
    parent.paths.update(epoch.paths)
    (out/'providers.json').write_text(json.dumps(dict(providers=rows, inputs=inputs), indent=2))
    return rows


def emit_typed(selected, placements):
    c='#include "guest32/guest32.h"\n'
    for i,r in enumerate(selected):
        c+=f'extern unsigned char object_{i}[] __asm__("_{r["name"]}");\nstatic const G32_Field fields_{i}[]={{\n'
        for f in r['fields']:c+='{%d,%d,%d,%d,%d},\n'%(f['guest_offset'],f['native_offset'],f['width'],f['kind'],f['pointee_bytes'])
        c+='};\n'
    c+='int HG_Guest32BindTypedMainState(void *ram){const G32_TypedRange records[]={\n'
    for i,r in enumerate(selected):
        c+='{%du,%du,%du,object_%d,fields_%d,sizeof(fields_%d)/sizeof(*fields_%d)},\n'%(placements[r['name']]['offset'],r['guest_size'],r['native_size'],i,i,i,i)
    c+='};return g32_bind_typed_ranges(ram,records,sizeof(records)/sizeof(*records));}\n'
    return c


def resident_definitions(registry):
    return [d for d in registry['definitions']
            if d['image_owner'] == 'main' and d['abi_representation'] == 'native-arm64']


def conflicts(resident, members):
    names = {d['original_identity'] for d in resident}
    return [dict(name=g['name'], original_member=m['object'], guest_extent=g['size'])
            for m in members for g in m.get('description', {}).get('globals', [])
            if g['definition'] and not g.get('local') and g['name'] in names]


def emit_bindings(proven):
    text='#include "guest32/guest32.h"\n'
    for i,r in enumerate(proven):
        if not r['name'].replace('_','a').isalnum():raise ValueError('Unsupported original symbol identity')
        text+=f'extern unsigned char state_{i}[] __asm__("_{r["name"]}");\n'
    text+='int HG_Guest32BindProvenMainState(void *ram){\nconst G32_SharedRange ranges[]={\n'
    for i,r in enumerate(proven):text+=f'{{{r["guest_address"]}u,{r["size"]}u,state_{i}}},\n'
    text+='};return g32_bind_shared_ranges(ram,ranges,sizeof(ranges)/sizeof(*ranges));}\n'
    return text


def prove_resident_state(build, closure, game, lowerer, out, plan, *, role_inputs, typed_plans, typed_names):
    """Compare original and native storage before binding any resident ranges."""
    out.mkdir(parents=True, exist_ok=True)
    epoch = InputEpoch()
    resolve = epoch.resolve

    def load(path):
        epoch.fingerprint(resolve(path))
        return json.loads(path.read_text())

    epoch.fingerprint(resolve(lowerer))
    epoch.fingerprint(resolve(game/'main.lsf'))
    registry = load(build/'semantic-slots/registry.json')
    resident = resident_definitions(load(build/'native-overlays/provider-registry.json'))
    catalog = load(closure/'catalog.json')
    discovery = load(closure/'discovery.json')['members']
    members = {m['object']: m for m in discovery}
    owners = image_owners(image_manifest(game/'main.lsf'))
    state_conflicts = conflicts(resident, discovery)
    declared_proof = set(load(plan)['main_provider_plan']['proof_ir_members'])
    required_proof={row['original_member'] for row in state_conflicts}
    if required_proof-declared_proof:
        raise ValueError('Storage proof source is not declared: '+str(sorted(required_proof-declared_proof)))
    for member in sorted(required_proof):
        if not (closure/member/'guest.ll').is_file():
            raise ValueError('Declared storage proof IR was not produced: '+member)
    sdk_rows = recover_sdk(build, resident, {r['name'] for r in state_conflicts}, out/'sdk', epoch)
    # Index by complete source suffix because the build can use generated sources.
    native_by_source, sdk_by_name = defaultdict(set), defaultdict(set)
    native_hashes = {}
    sources = {members[r['original_member']]['source'] for r in state_conflicts}
    for record in registry.values():
        parts = Path(record['source']).parts
        for start in range(1, len(parts)):
            relative = '/'.join(parts[start:])
            if relative in sources:
                key = 'native_ir' if record['transformed'] else 'ir'
                path = Path(record[key]).resolve()
                native_by_source[relative].add(path)
                native_hashes[path] = record['native_sha256' if record['transformed'] else 'ir_sha256']
    for record in sdk_rows:
        for name in record['identities']:
            sdk_by_name[name].add(Path(record['ir']))

    candidates_by_row, paths = [], set()
    for row in state_conflicts:
        member = members[row['original_member']]
        candidates = native_by_source[member['source']] | sdk_by_name[row['name']]
        candidates = sorted({resolve(p) for p in candidates if p.exists()})
        guest = resolve(closure/row['original_member']/'guest.ll')
        candidates_by_row.append((row, guest, candidates))
        paths.update((guest, *candidates))
    for path in sorted(paths):
        actual = epoch.fingerprint(path)
        if actual != native_hashes.get(path, actual):
            raise ValueError('Approved native IR changed: '+str(path))
    request=out/'storage-inputs.json';output=out/'storage-contracts.json'
    request.write_text(json.dumps(list(map(str,sorted(paths))))+'\n')
    subprocess.run([str(lowerer),'--storage-contracts',str(request),str(output)],check=True)
    descriptions=json.loads(output.read_text())
    if set(descriptions)!=set(map(str,paths)):raise ValueError('Incomplete storage contract batch')
    rows = []
    for conflict, guest_path, candidates in candidates_by_row:
        row = dict(conflict, status='blocked')
        rows.append(row)
        member = members[row['original_member']]
        source = resolve(game/member['source'])
        if epoch.fingerprint(source) != member['sha256']:
            raise ValueError('Original resident source drift: '+str(source))
        guest = descriptions[str(guest_path)]
        native = []
        for path in candidates:
            candidate = descriptions[str(path)]
            if candidate['pointer_bits'] != 64:
                raise ValueError('Native storage is not ARM64')
            native.extend((path, g) for g in candidate['globals'] if g['name'] == row['name'] and not g['local'])
        gs = [g for g in guest['globals'] if g['name'] == row['name'] and not g['local']]
        if len(gs) != 1 or not native:
            row['reason'] = 'Actual defining native/guest LLVM storage is unavailable'
            continue
        g = gs[0]
        row['native_ir'] = str(native[0][0])
        native = [n for path, n in native]
        row['guest_shape'] = g['shape']
        row['native_shapes'] = [n['shape'] for n in native]
        owner_ok = owners.get(row['original_member']) == ['main']
        if not owner_ok:
            row['reason']='Original storage has section-split or nonresident ownership requiring proof'
            continue
        if guest['pointer_bits']!=32:raise ValueError('Original storage must be ARM32')
        if not pointer_free(g['shape']) or any(not pointer_free(n['shape']) for n in native):
            row['reason']='Pointer/callback fields require a typed entry and shared-state ABI';continue
        if any(n['shape']!=g['shape'] or n['constant']!=g['constant'] for n in native):
            row['reason']='Native scalar field offsets, widths, padding or qualifiers differ';continue
        if not g.get('initial_bytes') or any(n.get('initial_bytes')!=g['initial_bytes'] for n in native):
            row['reason']='Original and native initial scalar bytes differ or are unproven';continue
        view=catalog['c_globals'].get(row['name'],catalog['globals'].get(row['name']))
        if not view or view['size']!=g['shape']['size']:
            row['reason']='Complete backing extent or guest placement is not proven';continue
        row.update(status='byte-compatible',guest_address=view['offset'],size=view['size'])
    proven=[r for r in rows if r['status']=='byte-compatible']
    end = 0
    for row in sorted(proven, key=lambda r: r['guest_address']):
        start = row['guest_address']
        if row['size'] and start < end:
            raise ValueError('Overlapping backing objects require an explicit common native owner')
        end = max(end, start + row['size'])
    for source in role_inputs:
        epoch.fingerprint(resolve(game/source))
    typed = typed_plans(rows, game)
    selected = [r for r in typed if r['name'] in typed_names and 'fields' in r]
    engine = Path(__file__).resolve().parents[2]
    for module in tuple(sys.modules.values()):
        filename = getattr(module, '__file__', None)
        if filename and filename.endswith('.py') and Path(filename).resolve().is_relative_to(engine):
            epoch.fingerprint(resolve(filename))
    verify_tools(epoch, 'storage proof input')
    inputs = {path: sha for path, (_, sha) in epoch.items()}
    write_if_changed(out/'bindings.c',emit_bindings(proven))
    write_if_changed(out/'typed-plans.json',json.dumps(typed,indent=2)+'\n')
    write_if_changed(out/'typed-bindings.c',emit_typed(selected,catalog['c_globals']))
    report=dict(admitted=False,conflicts=len(rows),byte_compatible=len(proven),blocked=len(rows)-len(proven),rows=rows,inputs=inputs,
                invariant='Only existing resident storage is mapped; no initializer copy, duplicate storage or LP64 pointer bytes in guest words',
                execution_admission='Still requires all state, entry, threading and lifecycle contracts')
    write_if_changed(out/'state.json',json.dumps(report,indent=2)+'\n')
    # Generated SDK probes are private to this command, never external prerequisites.
    publish_dependencies(out/'state.d', out/'state.json', (p for p in inputs if not Path(p).is_relative_to(out)))
    return report


def compile_shared(command, output, build, *, inputs, depfile, virtual_files, **validation):
    """Emit identical guest frontends once, retaining each image's own receipt.

    Only output locations and equivalent private VFS locations are normalized.
    Target/language flags, working directory, environment, tools and transitive
    dependency contents still participate in the ordinary receipt validation.
    """
    started = time.perf_counter()
    operation = prepare(command, [output], inputs=[*inputs,*virtual_files.values()], depfile=depfile,
                        virtual_files=virtual_files, **validation)
    if not isinstance(operation, Pending):
        operation.shared_frontend_hit = False
        return operation
    normalized = list(command)
    for flag in ('-o', '-MF'):
        normalized[normalized.index(flag)+1] = flag + ':output'
    overlay = None
    if '-ivfsoverlay' in normalized:
        index = normalized.index('-ivfsoverlay')+1
        overlay = json.loads(Path(command[index]).read_text())
        if overlay != clang_overlay(virtual_files):
            # Unknown VFS semantics keep the original compile path.
            return operation.execute()
        normalized[index] = '-ivfsoverlay:private'
    virtual = [(name, Path(path).read_bytes()) for name,path in virtual_files.items()]
    key = hashlib.sha256(json.dumps([normalized, str(Path.cwd()),
        [(name, hashlib.sha256(data).hexdigest()) for name,data in virtual]],
        sort_keys=True).encode()).hexdigest()
    directory = Path(build)/'guest32-frontend'/key
    with backend_workspace(directory, 'compile.lock'):
        shared_command = list(command)
        shared_ir, shared_dep = directory/'guest.bc', directory/'guest.d'
        shared_command[shared_command.index('-o')+1] = str(shared_ir)
        shared_command[shared_command.index('-MF')+1] = str(shared_dep)
        shared_virtual = {}
        shared_inputs = list(inputs)
        if overlay is not None:
            for i, (name, data) in enumerate(virtual):
                path = directory/f'virtual-{i}'
                write_if_changed(path, data)
                shared_virtual[name] = path
                overlay['roots'][i]['external-contents'] = str(path)
            overlay_path = directory/'frontend.json'
            write_if_changed(overlay_path, json.dumps(overlay))
            shared_command[shared_command.index('-ivfsoverlay')+1] = str(overlay_path)
            shared_inputs.append(overlay_path)
        result = run_incremental(shared_command, [shared_ir], inputs=shared_inputs,
                     depfile=shared_dep, virtual_files=shared_virtual, **validation)
        if result.returncode == 0:
            write_if_changed(output, shared_ir.read_bytes())
            # Compiler prerequisites retain original virtual names. Each image
            # owns its depfile target and its normal content-validated receipt.
            _, prerequisites = dependency_parts(shared_dep.read_text())
            write_if_changed(depfile, depfile_escape(output) + ':' + prerequisites)
        reused = result.cache_hit
        result = operation.finish(subprocess.CompletedProcess(command, result.returncode,
            result.stdout, result.stderr), result.execution_seconds)
        result.shared_frontend_hit = reused
        result.wall_seconds = time.perf_counter()-started
        return result


def provider_abi_sha(data):
    return hashlib.sha256(data).hexdigest()


def provider_abi_encoded(path):
    return json.dumps(str(path))[1:-1].encode()


def provider_abi_normalize_flags(flags, game, build):
    return [arg.replace(str(game), '$GAME').replace(str(build), '$BUILD') for arg in flags]


def provider_abi_generated_hash(path, build):
    # Nitroarc's guards/comments embed destination paths. Their member IDs and
    # names remain authoritative; normalize only the variable build prefix.
    data = path.read_bytes().replace(str(build).encode(), b'$BUILD')
    guard = re.sub(r'[^a-zA-Z0-9_]', '_', str(build)).encode()
    return provider_abi_sha(data.replace(guard, b'BUILD'))


def provider_abi_compiler_version(clang):
    return subprocess.check_output([str(clang), '--version'], text=True).splitlines()[0]


def provider_abi_predefines(clang, flags):
    result = subprocess.run([str(clang), *flags, '-dM', '-E', '-x', 'c', '-'],
                            input=b'', capture_output=True, check=True)
    return provider_abi_sha(result.stdout)


def provider_abi_include_environment():
    return {key: os.environ.get(key) for key in ('CPATH','C_INCLUDE_PATH','CPLUS_INCLUDE_PATH')}


def load_declared_abi(path, game, build, records, adapted, flags, clang, output, *, recipe_hashes, input_epoch=None):
    fingerprint=input_epoch.fingerprint if input_epoch is not None else file_sha256
    raw = gzip.decompress(Path(path).read_bytes())
    raw = raw.replace(b'$GAME', provider_abi_encoded(game)).replace(b'$BUILD', provider_abi_encoded(build))
    data = json.loads(raw)
    contract = data['contract']
    if data.get('version') != 1:
        raise ValueError('Unsupported declared provider ABI version')
    if contract['flags'] != list(flags):
        raise ValueError('Declared ABI frontend flags changed; regenerate ABI data explicitly')
    actual_recipes = recipe_hashes(fingerprint)
    if contract['compiler'] != provider_abi_compiler_version(clang) or contract['recipes'] != actual_recipes:
        raise ValueError('Declared ABI compiler contract changed; regenerate ABI data explicitly')
    if contract['include_environment'] != provider_abi_include_environment():
        raise ValueError('Declared ABI include environment changed')
    if contract['predefines'] != provider_abi_predefines(clang, flags):
        raise ValueError('Declared ABI target macros changed; regenerate ABI data explicitly')
    roots = {'game': game, 'build': build}
    for scope, files in contract['inputs'].items():
        for relative, expected in files.items():
            source = roots[scope]/relative
            actual = provider_abi_generated_hash(source, build) if scope == 'build' else fingerprint(source)
            if actual != expected:
                raise ValueError('Declared ABI input changed: '+scope+'/'+relative)
    virtual = {str(Path(entry['name']).relative_to(game)): fingerprint(Path(entry['external-contents']))
               for entry in adapted}
    if virtual != contract['virtual']:
        raise ValueError('Declared ABI adaptations changed; regenerate ABI data explicitly')
    expected = [(r['object'],r.get('source'),r['kind']) for r in records]
    actual = [(r['object'],r.get('source'),r['kind']) for r in data['members']]
    if actual != expected:
        raise ValueError('Declared ABI ownership differs from the original source manifest')
    # Preserve the existing diagnostic/state-proof interface without another
    # JSON serialization of the complete table.
    output.write_bytes(raw)
    return data['members']


def provider_abi_freeze(discovery, game, build, clang, output, *, flags, recipe_hashes):
    data = json.loads(Path(discovery).read_text())
    overlay = json.loads((build/'provider-discovery/frontend.json').read_text())['roots']
    virtual_by_path = {str(Path(e['external-contents'])): e for e in overlay}
    inputs = {'game': {}, 'build': {}}
    checked = {}
    clang_sha = file_sha256(clang)
    def verify(path, expected):
        path = Path(path)
        if str(path) not in checked:
            checked[str(path)] = file_sha256(path)
        actual = checked[str(path)]
        if actual != expected:
            raise ValueError('ABI generation evidence is stale: '+str(path))
    for member in data['members']:
        if member.get('source'):
            source = game/member['source']
            inputs['game'][member['source']] = file_sha256(source)
        if 'description' in member:
            work = build/'provider-discovery/members'/member['object']
            for receipt in ('guest.ll.receipt.json', 'description.json.receipt.json'):
                evidence = json.loads((work/receipt).read_text())
                if evidence['environment'] != {key:os.environ.get(key) for key in evidence['environment']}:
                    raise ValueError('ABI generation environment differs from verified compilation')
                if receipt.startswith('guest.ll') and evidence['inputs'][evidence['command'][0]] != clang_sha:
                    raise ValueError('ABI generation compiler differs from verified compilation')
                for source, digest in {**evidence['inputs'], **evidence['outputs']}.items():
                    verify(source, digest)
            receipt = json.loads((work/'guest.ll.receipt.json').read_text())
            if json.loads((work/'description.json').read_text()) != member['description']:
                raise ValueError('ABI description differs from verified output: '+member['object'])
            for source in receipt['inputs']:
                path = Path(source)
                if source in virtual_by_path:
                    continue
                if path.is_relative_to(game):
                    inputs['game'][path.relative_to(game).as_posix()] = file_sha256(path)
                elif path.is_relative_to(build):
                    inputs['build'][path.relative_to(build).as_posix()] = provider_abi_generated_hash(path, build)
                elif path.name not in ('clang', 'SDKSettings.json'):
                    raise ValueError('Undeclared external ABI header: '+source)
        if member.get('kind') == 'C':
            member['frontend_diagnostic'] = '' if member.get('frontend') else 'Not a declared executable frontend; normal builds do not probe this source.'
    contract = dict(flags=provider_abi_normalize_flags(flags, game, build), compiler=provider_abi_compiler_version(clang),
        predefines=provider_abi_predefines(clang, flags),
        include_environment=provider_abi_include_environment(),
        recipes=recipe_hashes(), inputs=inputs,
        virtual={str(Path(e['name']).relative_to(game)):file_sha256(e['external-contents']) for e in overlay})
    payload = dict(version=1, provenance='ARM32 ABI declarations derived from pinned original sources; contains no executable code or objects.',
                   contract=contract, members=data['members'])
    raw = json.dumps(payload, separators=(',', ':')).encode()
    raw = raw.replace(provider_abi_encoded(game), b'$GAME').replace(provider_abi_encoded(build), b'$BUILD')
    output.write_bytes(gzip.compress(raw, mtime=0))
    return sum('description' in m for m in data['members'])


def stable_overlay(root, entries):
    """Retain effective virtual bytes under paths unaffected by publication."""
    files = {}
    for index, entry in enumerate(entries):
        name = entry['name']
        target = root / 'virtual' / str(index) / Path(name).name
        write_if_changed(target, Path(entry['external-contents']).read_bytes())
        files[name] = str(target)
    overlay = root / 'frontend.json'
    write_if_changed(overlay, json.dumps(clang_overlay(files)))
    return overlay, files


def resident_frontend(a, workspace, records, adapted, flags, abi, recipe_hashes, discovery_inputs, profile):
    """Share Clang jobs, virtual files and verified inputs between discovery and lowering."""
    discovery_root = a.build / 'provider-discovery'
    overlay, virtual_files = stable_overlay(discovery_root, adapted)
    discovery_tools=snapshot_tools([a.llvm_bin/'clang',a.lowerer],epoch=discovery_inputs)
    command = [str(a.llvm_bin / 'clang'), *flags, '-ivfsoverlay', str(overlay)]
    profile.checkpoint("source_and_frontend_setup")

    def frontend(member, source):
        ir = discovery_root / 'members' / member / 'guest.ll'
        return Frontend(command.copy(), source, ir, ir.with_suffix('.ll.d'))

    def frontends_for(sources, *, prefixes=None, codegen=None, workers=1, stage='frontend'):
        started = time.perf_counter()
        jobs = [frontend(member, source) for member, source in sources.items()]
        for job in jobs:
            job.ir.parent.mkdir(parents=True, exist_ok=True)
        completed, batch = compile_frontends(jobs, workspace, inputs=discovery_inputs,
            virtual_files=virtual_files, prefixes=prefixes, codegen=codegen, workers=workers)
        results = {}
        for member, job, result in zip(sources, jobs, completed):
            destination = a.out / member
            destination.mkdir(parents=True, exist_ok=True)
            (destination / 'frontend.log').write_text(result.stdout + result.stderr)
            if not result.returncode:
                copy_artifact(job.ir, destination / 'guest.ll')
            profile.observe(member, stage, result)
            results[member] = result
        if codegen:
            compiled = batch['jobs'] if batch else 0
            report = dict(jobs=len(sources), compiled=compiled, reused=len(sources)-compiled,
                          compiler_batch_seconds=batch['compiler_batch_seconds'] if batch else 0.0,
                          compiler_batch=batch, total_seconds=time.perf_counter()-started)
            (workspace / 'frontend-profile.json').write_text(json.dumps(report, indent=2) + '\n')
        return results

    def discover(r):
        """Generate developer ABI metadata using the same inputs as production."""
        if r['kind'] != 'C':
            return r
        member = r['object']
        source = a.game / r['source']
        record = dict(r, sha256=file_sha256(source))
        result = frontends_for({member: source})[member]
        record.update(frontend=not result.returncode, frontend_diagnostic=result.stderr)
        if result.returncode:
            return record
        cache = discovery_root / 'members' / member
        ir, desc = cache / 'guest.ll', cache / 'description.json'
        result = run_incremental([a.lowerer, ir, cache / 'unused.ll', '--diagnose', desc],
            [desc], inputs=[ir], tool_snapshot=discovery_tools[str(a.lowerer)], input_snapshot=discovery_inputs)
        profile.observe(member, 'describe', result)
        if result.returncode:
            record['frontend_diagnostic'] += result.stderr
        else:
            record['description'] = json.loads(desc.read_text())
            copy_artifact(desc, a.out / member / 'description.json')
        return record

    if a.refresh_abi:
        with ThreadPoolExecutor(max_workers=4) as pool:
            pending={pool.submit(discover,r):r for r in records};members=[]
            for task in as_completed(pending):
                members.append(task.result())
                if len(members)%100==0:print('described',len(members),'/',len(records),flush=True)
        verify_tools(discovery_tools)
        verify_tools(discovery_inputs,kind='discovery input')
        original_order={member:index for index,member in enumerate(row['object'] for row in records)}
        members.sort(key=lambda r:original_order[r['object']])
        (a.out/'discovery.json').write_text(json.dumps(dict(members=members),indent=2)+'\n')
        print('frontend',sum(m.get('frontend',False) for m in members),'/',sum(m['kind']=='C' for m in members),flush=True)
        profile.checkpoint('developer_abi_generation')
    else:
        members = load_declared_abi(abi, a.game, a.build, records, adapted, flags,
            a.llvm_bin / 'clang', a.out / 'discovery.json',
            recipe_hashes=recipe_hashes, input_epoch=discovery_inputs)
        print('declared ABI descriptions:',sum('description' in m for m in members),flush=True)
        profile.checkpoint('declared_abi_load')

    def compile_members(catalog, absolute_symbols, selected, expected_compiled, proof_members,
                        hardware_members, admit_hardware):
        backend = BackendInputs(catalog, a.out, workspace, direct=True)
        discovered = {r['object']: r for r in members}
        descriptions = {m: r['description'] for m, r in discovered.items() if 'description' in r}
        workers = compiler_workers()
        prefixes = PrefixSession(a.build/'compiler-prefixes/guest',
            [frontend(member, a.game / discovered[member]['source'])
             for member in sorted(expected_compiled | set(proof_members))],
            virtual_files=virtual_files,input_epoch=discovery_inputs)
        profile.checkpoint("closure_and_catalog_planning")
        if getattr(a,'plan_only',False):
            profile.write(a.out / 'plan-profile.json', rank=False)
            return
        # Freeze effective compiler-owned VFS inputs before any persistent reader
        # can cache their metadata. Publication also checks the complete input tree.
        for path,snapshot in snapshot_tools(virtual_files.values(),epoch=discovery_inputs).items():
            if discovery_inputs.setdefault(path,snapshot)!=snapshot:
                raise ValueError('Effective frontend input changed: '+path)
        frontends = frontends_for({m: a.game / discovered[m]['source'] for m in sorted(expected_compiled)},
                                  prefixes=prefixes, codegen=a.codegen, workers=workers)
        shutil.copyfile(workspace/'frontend-profile.json',a.out/'frontend-profile.json')
        abi_pool = ABIBuffers(catalog['globals'], absolute_symbols, catalog['c_globals'])
        abi_texts={member:abi_pool.render(descriptions[member]['globals'])
                   for member in sorted(selected) if member in descriptions and member not in hardware_members}
        def compile_member(member):
            if member in hardware_members:
                return admit_hardware(member)
            desc=descriptions.get(member)
            if desc is None:return dict(member=member,compiled=False,
                reason='original frontend did not compile',
                frontend_diagnostic=discovered.get(member,{}).get('frontend_diagnostic',''))
            frontend = frontends[member]
            if frontend.returncode:
                return dict(member=member, compiled=False, reason=frontend.stderr)
            return backend.member(discovered[member], abi_texts[member],
                                  discovery_root / 'members' / member / 'guest.ll')
        prepared = map_jobs(compile_member, sorted(selected), workers)
        jobs=[r for r in prepared if 'source_ir' in r]
        emitted=compile_backends(jobs,workspace,a.lowerer,a.llvm_bin/'clang',
            discovery_tools,discovery_inputs,profile.observe,codegen=a.codegen,workers=workers)
        shutil.copyfile(workspace/'backend-profile.json',a.out/'backend-profile.json')
        by_member={r['member']:r for r in emitted}
        results=[by_member[r['member']] if 'source_ir' in r else r for r in prepared]
        compiled={r['member'] for r in results if r['compiled']}
        verify_tools(discovery_tools)
        verify_tools(discovery_inputs,kind='provider input')
        profile.checkpoint("main_provider_lowering_and_codegen")
        # Storage verification consumes real ARM32 IR even for non-provider TUs.
        # These are declared proof inputs, never additional executable providers.
        for member in sorted(set(proof_members)-expected_compiled):
            source=a.game/discovered[member]['source']
            result = frontends_for({member: source}, prefixes=prefixes, stage='proof_frontend')[member]
            if result.returncode:
                raise ValueError('Declared storage proof IR failed: '+member+'\n'+result.stderr)
        verify_tools(discovery_tools)
        verify_tools(discovery_inputs,kind='proof input')
        prefixes.verify()
        prefixes.report(a.out/'prefix-profile.json')
        profile.checkpoint('declared_storage_proof_ir')
        # Persist actual compilation results before the publication guard can reject the
        # transaction. A copied historical closure.json is not fresh evidence.
        (a.out/'compilation-attempt.json').write_text(json.dumps(dict(
            selected_members=sorted(selected), results=results),indent=2)+'\n')
        (a.out/'hardware-admission.json').write_text(json.dumps(
            dict(members=[r for r in results if r.get('hardware_adapted')]),
            indent=2)+'\n')
        if compiled!=expected_compiled:
            missing=sorted(expected_compiled-compiled)
            unexpected=sorted(compiled-expected_compiled)
            reasons={r['member']:r.get('reason','') for r in results if r['member'] in missing}
            raise ValueError('Declared provider compilation failed; no retry: '+str(dict(
                missing=missing,unexpected=unexpected,reasons=reasons)))
        require_successful_compilations(results)
        return results, workers

    return members, compile_members


class BackendInputs:
    """Match the published catalog to the cache and prepare each member's ABI."""
    def __init__(self, catalog, destination, cache, *, direct=False):
        self.cache = cache
        self.destination = destination

        def publish(name, data):
            write_if_changed(destination / name, data)
            if cache != destination:
                write_if_changed(cache / name, data)
            return cache / name

        self.image = publish('compiler-catalog.hgc', image_buffer(catalog))
        self.native = publish('native-abi.ll', 'target datalayout = "e-p:64:64"\n')
        self.direct = publish('direct-catalog.hgc', image_buffer(catalog, direct_calls_only=True)) if direct else None

    def member(self, row, abi_text, ir=None):
        name = row['object']
        cache = self.cache / name
        destination = self.destination / name
        cache.mkdir(parents=True, exist_ok=True)
        abi = cache / 'abi.json'
        write_if_changed(abi, abi_text)
        if ir is None:
            ir = cache / 'guest.bc'
            if cache != destination:
                write_if_changed(ir, (destination / ir.name).read_bytes())
        calls = row['description']['calls']
        image = self.direct if self.direct and all(call['target'] for call in calls) else self.image
        return dict(member=name, source_ir=ir, cache=cache, destination=destination,
                    abi=abi, abi_text=abi_text, image=image, native=self.native,
                    extra_args=row.get('identity_args', ()))


class ABIBuffers:
    def __init__(self, placements, absolute_symbols, c_globals):
        self.placements = placements
        self.absolute_symbols = absolute_symbols
        self.c_globals = c_globals
        self.buffers = {}

    def render(self, globals_):
        # Last declaration wins, exactly as in the previous per-member dict.
        overrides = {g['name']: self.c_globals[g['key']] for g in globals_
                     if g['key'] in self.c_globals}
        key = tuple(sorted((name, value['offset'], value['size'])
                           for name, value in overrides.items()))
        if key not in self.buffers:
            placements = dict(self.placements)
            placements.update(overrides)
            self.buffers[key] = json.dumps(dict(version=1, calls={}, exports={},
                globals=placements, absolute_symbols=self.absolute_symbols),
                separators=(',', ':'))
        return self.buffers[key]


def pack_request(header, buffers):
    """Length-delimited UTF-8 buffers; no escaping or outer payload parsing."""
    buffers = [text.encode('utf-8') for text in buffers]
    header = json.dumps(dict(header, abi_lengths=list(map(len, buffers))),
                        separators=(',', ':')).encode('utf-8')
    return b''.join([b'HGABI1\n', str(len(header)).encode('ascii'), b'\n', header, *buffers])


def lower_request(workers, pending):
    """Embed existing buffers once; jobs reference the table through ABI paths."""
    buffers = []
    indices = {}
    paths = {}
    for job, _ in pending:
        text = job.get('abi_text')
        if text is None:
            text = job['abi'].read_text()
        if text not in indices:
            indices[text] = len(buffers)
            buffers.append(text)
        path = str(job['abi'])
        index = indices[text]
        if path in paths and paths[path] != index:
            raise ValueError('Conflicting ABI buffers for '+path)
        paths[path] = index
    return pack_request(dict(workers=workers, jobs=[op.command for _, op in pending],
                             abi_paths=paths), buffers)


@contextmanager
def backend_workspace(root, lock_name='writer.lock'):
    """One build-owned writer; publication never rebases compiler receipts."""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    with (root/lock_name).open('a') as lock:
        import fcntl
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield root


def compile_backends(jobs, workspace, lowerer, clang, tools, inputs, observe, *, codegen, workers=4):
    """Run the two compiler stages in order. Each module retains its own receipt."""
    started = time.perf_counter()
    codegen = Path(codegen).resolve()
    _, producer = compiler_contract(codegen)

    def stage(name, driver, log, output, configure):
        pending, results = [], {}
        for job in jobs:
            target = job['cache'] / output
            command, sources = configure(job, target)
            op = prepare(list(map(str, command)), [target], inputs=sources,
                         tool_snapshot=tools[str(command[0])], input_snapshot=inputs)
            if isinstance(op, Pending):
                pending.append((job, op))
            else:
                results[job['member']] = op
        prepared = time.perf_counter()
        duration = 0.0
        if pending:
            request = (lower_request(workers, pending) if name == 'lower' else
                       dict(workers=workers, jobs=[op.command for _, op in pending]))
            reports, duration = run_batch(workspace, name, driver, request,
                                          [str(job['cache'] / output) for job, _ in pending])
            for row, (job, op) in zip(reports['jobs'], pending):
                stream = 'stdout' if name == 'lower' else 'stderr'
                results[job['member']] = finish_job(op, row, output=stream)
        for job in jobs:
            result = results[job['member']]
            observe(job['member'], name, result)
            (job['destination'] / log).write_text(result.stdout + result.stderr)
        return results, len(pending), prepared, duration

    def lower(job, target):
        source, abi, native, image = (job[k] for k in ('source_ir', 'abi', 'native', 'image'))
        command = [lowerer, source, target, '--abi', abi, '--native-ir', native, '--image', image,
                   '--guest-externals', '--prefix', 'guest32_', *job.get('extra_args', ())]
        return command, [source, abi, native, image]

    def compile_object(job, target):
        source = job['cache'] / 'native.ll'
        return [clang, '-O2', '-c', source, '-o', target], [source, *producer]

    _, count, prepared, duration = stage('lower', [lowerer, '--lower-batch'], 'lower.log', 'native.ll', lower)
    emission = time.perf_counter()
    objects, *_ = stage('codegen', [codegen], 'object.log', 'native.o', compile_object)
    results = []
    for job in jobs:
        member, cache = job['member'], job['cache']
        result = objects[member]
        if not result.returncode and cache != job['destination']:
            for file in ('abi.json', 'native.ll', 'native.o'):
                copy_artifact(cache/file, job['destination']/file)
        results.append(dict(member=member, compiled=not result.returncode, reason=result.stderr))
    end = time.perf_counter()
    profile = dict(jobs=len(jobs), lowered=count, reused=len(jobs)-count,
                   lower_validation_seconds=prepared-started, lower_batch_seconds=duration,
                   lower_receipt_seconds=emission-prepared-duration,
                   codegen_and_publication_seconds=end-emission, total_seconds=end-started,
                   artifact_publication=artifact_statistics())
    (workspace / 'backend-profile.json').write_text(json.dumps(profile, indent=2) + '\n')
    return results


def image_buffer(catalog, *, direct_calls_only=False):
    """Typed HGCAT1 tables: shared strings/types/signatures and fixed code rows."""
    strings=[];string_ids={};lists=[];list_ids={};types=[];type_ids={};signatures=[];signature_ids={}
    def string(value):
        if not isinstance(value,str):raise ValueError('Image string required')
        if value not in string_ids:string_ids[value]=len(strings);strings.append(value.encode('utf-8'))
        return string_ids[value]
    def sequence(values):
        values=tuple(values)
        if values not in list_ids:list_ids[values]=len(lists);lists.append(values)
        return list_ids[values]
    def type_id(value):
        if isinstance(value,str):
            if value in ('void','ptr','float','double'):row=(('void','ptr','float','double').index(value),0,sequence(()))
            elif value.startswith('i') and value[1:].isdigit() and 0<int(value[1:])<=8388608:row=(4,int(value[1:]),sequence(()))
            else:raise ValueError('Unsupported image type: '+value)
        elif 'array' in value:
            if value['array']<0:raise ValueError('Negative image array extent')
            row=(5,value['array'],sequence([type_id(value['element'])]))
        else:row=(6,0,sequence(type_id(t) for t in value['struct']))
        if row not in type_ids:type_ids[row]=len(types);types.append(row)
        return type_ids[row]
    def boolean(code,key,default=False):
        value=code.get(key)
        return value if isinstance(value,bool) else default
    rows=[]
    flag_names='local sign_return address_taken definition coalesce returns_twice noreturn executable'.split()
    for code in catalog['codes']:
        if type(code['address']) is not int or not 0<=code['address']<=0xffffffff:raise ValueError('Invalid guest code address')
        returns=code.get('return_arguments',[])
        returns=returns if isinstance(returns,list) else []
        if any(type(i) is not int or i<0 for i in returns):raise ValueError('Invalid return argument index')
        uses=code.get('used_flat',[])
        uses=uses if isinstance(uses,list) else []
        sig=(type_id(code['return']),sequence(type_id(t) for t in code['params']),int(boolean(code,'varargs')))
        if sig not in signature_ids:signature_ids[sig]=len(signatures);signatures.append(sig)
        flags=sum(int(boolean(code,k,k=='executable')) << i for i,k in enumerate(flag_names))
        if direct_calls_only:flags |= 1<<7
        owner=code.get('overlay_owner',-1)
        if 'overlay_owner' in code and (not isinstance(owner,int) or isinstance(owner,bool) or not 0<=owner<=0xffffffff):raise ValueError('Invalid overlay owner')
        rows.append((code['address'],*[string(code[k]) for k in ('key','name','source','native')],signature_ids[sig],flags,
                     string(code.get('return_hook') if isinstance(code.get('return_hook'),str) else ''),
                     sequence([1,*[int(v) if isinstance(v,bool) else 1 for v in uses]]),
                     sequence(returns),owner))
    edges=[]
    for e in catalog.get('register_edges',[]):
        edges.append(tuple(string(e.get(k,'') or '') for k in ('source','function','target','previous','mode','global'))+
                     tuple(e.get(k,0) for k in ('line','argument','offset','result_bytes')))
    dispatcher=string(catalog.get('dispatcher_image',''))
    owners=[(string(k),string(v)) for k,v in catalog.get('dispatch_owners',{}).items()]
    parts=[b'HGCAT1\n',struct.pack('<III',int(direct_calls_only),dispatcher,len(strings))]
    for s in strings:parts.extend((struct.pack('<I',len(s)),s))
    parts.append(struct.pack('<I',len(lists)))
    for seq in lists:parts.append(struct.pack('<I',len(seq)));parts.append(struct.pack('<'+'I'*len(seq),*seq))
    for table,fmt in ((types,'<IQI'),(signatures,'<III'),(rows,'<10Iq'),(edges,'<10I'),(owners,'<II')):
        parts.append(struct.pack('<I',len(table)))
        parts.extend(struct.pack(fmt,*row) for row in table)
    return b''.join(parts)


def require_successful_compilations(results):
    failed=[r['member'] for r in results
            if not (r['compiled'] or r.get('hardware_adapted')) and r.get('attempted',True)]
    if failed:
        raise ValueError('Failed compilations cannot be published: '+str(sorted(failed)))


def compile_member(a, source, flags, overlay_inputs, absolute_symbols):
    """Compile a standalone C member against the exact ABI of its source image."""
    ir, native, obj = a.out / 'guest.ll', a.out / 'native.ll', a.out / 'provider.o'
    input_snapshot={}
    def run(args,outputs,**kw):
        r = run_incremental(list(map(str, args)), outputs, input_snapshot=input_snapshot, **kw)
        if r.returncode:raise RuntimeError(r.stdout+r.stderr)
    run([a.llvm_bin/'clang',*flags,'-S','-emit-llvm',source,'-o',ir,'-MD','-MF',str(ir)+'.d'],[ir],inputs=[source,*map(Path,overlay_inputs.values())],depfile=str(ir)+'.d')
    shared=json.loads(a.catalog.read_text()) if a.catalog else None
    abi=a.out/'abi.json'
    interface=a.out/'native-abi.ll';interface.write_text('target datalayout = "e-p:64:64"\n')
    desc=a.out/'description.json';subprocess.run([str(a.lowerer),str(ir),str(a.out/'unused.ll'),'--diagnose',str(desc)],check=True,capture_output=True)
    description = json.loads(desc.read_text())
    functions = description['functions']
    placements={}
    if shared is not None:
        code={f['key']:f for f in shared['codes']}
        for f in functions:
            if not f['definition']:continue
            canonical=code.get(f['key'])
            if not canonical or not canonical['definition'] or not same_definition(canonical, f):
                raise ValueError('shared catalog lacks matching original definition: '+f['key'])
        image_plan = shared.get('images', {}).get(a.owner)
        if image_plan is None and a.owner != 'main':
            raise ValueError('shared catalog lacks image owner: ' + a.owner)
        known = dict(shared.get('globals', {}))
        for scope, plan in [('shared', shared), ('image', image_plan or {})]:
            for section in ('assembly_globals', 'c_globals'):
                for key, value in plan.get(section, {}).items():
                    if known.setdefault(key, value) != value:
                        raise ValueError(f'conflicting {scope} storage: {key}')
        for g in description['globals']:
            placement=known.get(g['key'],known.get(g['name']))
            if placement is not None:placements[g['name']]=placement
            elif g['definition']:
                raise ValueError('shared catalog lacks defined storage: '+g['key'])
    abi.write_text(json.dumps(dict(version=1,calls={},exports={},globals=placements,
        absolute_symbols=absolute_symbols)))
    # Inline calls may coalesce. Taking their address still requires a verified identity.
    headers=[]
    for f in functions:
        origin=Path(f['origin']) if f.get('origin') else None
        if not f['definition'] or f['local'] or not origin or origin.suffix!='.h':continue
        if not re.search(r'\binline\b',origin.read_text().splitlines()[f['origin_line']-1]):
            raise ValueError('unreviewed external header definition: '+f['name'])
        if f['address_taken'] and shared is None:raise ValueError('header callback needs a verified code identity: '+f['name'])
        # No address is materialized: these entries are direct-call-only.
        headers.append(dict(f,address=0,native='guest32_'+f['name'],coalesce=True,used_flat=[True]*len(f['params'])))
    catalog=a.catalog.resolve() if a.catalog else a.out/'headers.json'
    if not a.catalog:catalog.write_text(json.dumps(dict(codes=headers)))
    run([a.lowerer,ir,native,'--abi',abi,'--native-ir',interface,'--image',catalog,'--guest-externals','--prefix','guest32_'],[native],inputs=[ir,abi,interface,catalog])
    subprocess.run([str(a.llvm_bin/'opt'),'-passes=verify','-disable-output',str(native)],check=True)
    run([a.llvm_bin/'clang','-O2','-c',native,'-o',obj],[obj],inputs=[native])
    archive = write_archive(a.llvm_bin / 'llvm-ar', a.out / 'provider.a', [obj])
    return archive, obj, description, headers, placements, input_snapshot


def compile_data(game, out, llvm, members, sources, historical, cached):
    """Compile complete resident data members after resolving all of their labels."""
    records, known, hashes, spans = [], {}, {}, []
    for member in members:
        r = sources[member]
        if r['kind']!='assembly':raise ValueError('requires original assembly data member')
        source = game / r['source']
        if member in cached:
            layout, placement, hashes[member] = cached[member]
            if layout.source != source or file_sha256(source) != hashes[member]:
                raise ValueError('main data changed during compilation: ' + member)
        else:
            layout, placement, hashes[member] = resident_layout(source, proof=historical.get(r['source']))
        for section, data in layout.raw.items():
            if section not in placement:raise ValueError('section lacks original coordinate: '+member+section)
            base=placement[section]['address']
            for start,end in spans:
                if base<end and start<base+len(data):raise ValueError('overlapping data members')
            spans.append((base,base+len(data)))
        for n,(s,o) in layout.labels.items():
            if n in known:raise ValueError('duplicate data definition: '+n)
            known[n]=placement[s]['address']+o
        records.append((member, layout, placement))
    objects, loads, placements = {}, [], {}
    for index, (member, layout, placement) in enumerate(records):
        labels = [block.symbol for block in layout.blocks if block.public]
        lines = data_source(labels, known)
        for name in labels:
            section, offset = layout.labels[name]
            placements[name] = dict(offset=known[name], size=len(layout.raw[section]) - offset)
        for j, section in enumerate(layout.raw):
            data, _ = relocate_section(layout, section, known)
            name = f'guest32_data_member_{index}_{j}'
            loads.append(name + '_load')
            emit_data_block(lines, name, placement[section]['address'], data)
        work = out / member
        work.mkdir(parents=True, exist_ok=True)
        generated, obj = work / 'data.c', work / 'data.o'
        generated.write_text('\n'.join(lines) + '\n')
        subprocess.run([llvm / 'clang', '-O2', '-c', generated, '-o', obj], check=True)
        objects[member] = obj
    archive = write_archive(llvm / 'llvm-ar', out / 'provider.a', list(objects.values()), numbered=True)
    data = dict(globals=placements, loaders=loads, static_end=max(end for _, end in spans), sources=hashes)
    return archive, objects, data


def archive_members(directory, image, coverage, tool, archive):
    summary, members = coverage['summary'], coverage['members']
    if coverage['image']['name'] != image:
        raise SystemExit('Incorrect original image')
    if not summary.get('complete_compilation') or summary.get('issues'):
        raise SystemExit('Guest compilation is incomplete')
    names = [m['object'] for m in members]
    if (names != coverage['image']['objects'] or len(names) != len(set(names))
            or len(names) != summary['c_total'] + summary['data_total']):
        raise SystemExit('Original image membership mismatch')

    root = directory.resolve()
    objects = []
    for member in members:
        proof = 'compiled' if member['kind'] in ('C', 'C++') else 'represented'
        if not member.get(proof):
            raise SystemExit(f"Incomplete member: {member['object']}")
        obj = (root / member['object'] / 'native.o').resolve()
        if not obj.is_relative_to(root) or not obj.is_file() or not obj.stat().st_size:
            raise SystemExit(f"Invalid object: {member['object']}")
        objects.append(obj)

    write_archive(tool, archive, objects, numbered=True)
    print(f"PASS: {len(objects)} original members archived")
    print(f"Archive: {archive}")
    print("Guest ABI interface admission remains separate.")


def archive_command(command):
    return subprocess.check_output(command, text=True)


def write_archive(tool, archive, objects, *, numbered=False, run=archive_command):
    """Replace the archive only after verifying the new member list in order."""
    if not objects or len(set(objects)) != len(objects):
        raise ValueError(f'Empty or duplicate archive inputs: {archive}')
    archive.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=archive.parent, prefix='guest32-archive-') as temp:
        target = Path(temp) / 'image.a'
        if numbered:
            # Native objects often share a basename. Cloning avoids changing
            # the input inode's ctime while giving each member a stable name.
            staged = []
            for index, obj in enumerate(objects):
                path = Path(temp) / f'member_{index:03d}.o'
                copy_artifact(obj, path)
                staged.append(path)
            objects = staged
        expected = [p.name for p in objects]
        if len(set(expected)) != len(expected):
            raise ValueError(f'Ambiguous archive member names: {archive}')
        run([tool, 'rcsD', target, *objects])
        if run([tool, 't', target]).splitlines() != expected:
            raise ValueError(f'Archive member verification failed: {archive}')
        replace_if_changed(target, archive)
    return archive
