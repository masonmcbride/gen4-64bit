"""Compile the Nitro wireless drivers and verify the ARM7/ARM9 transport ABI.

The archive SDK supplies per-member compiler commands. The split SDK supplies
WL and WMSP C sources with ARM veneers and separate assembly data. Both forms
use the same ARM7 frontend, layout checks and guest code generator.
"""
import hashlib
import json
from pathlib import Path
import re
import struct
import subprocess

from assembly import SourceLayout, compile_region, native_block, storage_blocks, storage_offsets
from compilation import compile_arm7, frontend_inputs, preprocessor_options, record_commands
from guest_link import (allocate_code_addresses, argument_liveness, dispatcher,
                        relocate_section, resident_layout, write_archive)
from source_rules import (SDK_RECIPES, apply_patch_record, clang_overlay, file_sha256, load_catalogue,
                          netcheck_members, write_if_changed)


def record_layouts(text, required=()):
    """WM wire headers require named fields. The ARM7 census records known offsets only."""
    result = {}
    for block in text.split('*** Dumping AST Record Layout'):
        name = re.search(r'^\s*0 \| struct (\w+)\s*$', block, re.M)
        size = re.search(r'\[sizeof=(\d+), align=(\d+)\]', block)
        if not name or not size or (required and name[1] not in required):
            continue
        fields = {}
        for offset, decl in re.findall(r'^\s*(\d+) \|   (\S[^\n]*)$', block, re.M):
            field = re.search(r'(\w+)$', decl)
            if field:
                fields[field[1]] = dict(offset=int(offset), declaration=decl) if required else int(offset)
            elif required:
                raise ValueError('Unreviewed WM field: '+decl)
        result[name[1]] = dict(size=int(size[1]), align=int(size[2]), fields=fields)
    missing = set(required) - result.keys()
    if missing:
        raise ValueError('Incomplete WM compiler layouts: '+str(missing))
    return result


def arm7_layouts(out, members, run, *, split_wl):
    """Check the two original SDK spellings against one ARM7 callback ABI."""
    if split_wl:
        work = 'WmspWork', 'mutex', 'arm9Buf'
        buffer = 'WmspArm9Buf', 'callbackBuf'
        extra_members = ('wl_task.c',)
        extra_sizes = (('WlWork', 1684), ('WlInitParam', 52), ('WlBssDesc', 64))
    else:
        work = 'WMSPWork', 'fifoExclusive', 'wm7buf'
        buffer = 'WMArm7Buf', 'fifo7to9'
        extra_members = extra_sizes = ()
    commands = {member['member']: member['command'] for member in members}
    layouts = {}
    for name in (*extra_members, 'wmsp_system.c'):
        # Replay each real translation unit so its original header set stays intact.
        inputs, _ = frontend_inputs(commands[name])
        command = [arg for arg in inputs if arg not in ('-S', '-emit-llvm')]
        dump = run([*command, '-Xclang', '-fdump-record-layouts-complete', '-fsyntax-only'])
        write_if_changed(out / (name + '.layouts.log'), dump)
        layouts.update(record_layouts(dump))

    work_type, mutex, mailbox = work
    buffer_type, callback = buffer
    expected = {
        'OSContext': (72, {}),
        '_OSThread': (164, {'stackTop': 116}),
        'OSMutex': (24, {}),
        work_type: (5520, {mutex: 5416, mailbox: 5452, 'status': 5456}),
        buffer_type: (720, {callback: 8}),
    }
    for name, size in extra_sizes:
        expected[name] = size, {}
    for name, (size, offsets) in expected.items():
        record = layouts.get(name)
        if not record or record['size'] != size or not offsets.items() <= record['fields'].items():
            raise ValueError('Changed original ARM7 layout: ' + name)
    write_if_changed(out / 'arm32-layouts.json', json.dumps(layouts, indent=2) + '\n')
    return layouts


def compile_archive(sdk, build, out, compiler, commands, codegen):
    # Only the freestanding compiler's C-library declarations are needed here.
    # Actual external runtime calls are resolved as separate guest32 providers.
    headers = out / 'headers'
    write_if_changed(headers / 'stdio.h', '#pragma once\n#include <stddef.h>\n#include <stdarg.h>\n'
                     'int printf(const char *, ...);\nint sprintf(char *, const char *, ...);\n'
                     'int snprintf(char *, size_t, const char *, ...);\n')
    write_if_changed(headers / 'string.h', '#pragma once\n#include <stddef.h>\n'
                     'void *memcpy(void *, const void *, size_t);\nvoid *memset(void *, int, size_t);\n'
                     'int memcmp(const void *, const void *, size_t);\nsize_t strlen(const char *);\n')
    write_if_changed(headers / 'stdlib.h', '#pragma once\n#include <stddef.h>\nvoid abort(void);\nint abs(int);\n')

    wl_command = sdk / 'include/nitro_wl/ARM7/WlCmd.h'
    source = wl_command.read_text()
    if source.count('union _element {') != 1:
        raise ValueError('Nitro WL anonymous union declaration changed')
    compatibility_header = headers / wl_command.name
    write_if_changed(compatibility_header, source.replace('union _element {', 'union {'))
    vfs = out / 'vfs.json'
    overlay = clang_overlay({wl_command: compatibility_header}, global_names=True)
    write_if_changed(vfs, json.dumps(overlay))


    def configure(source):
        row = commands[source]
        original_options = [word for word in preprocessor_options(row) if word not in {
                                '-DSDK_ARM9', '-DSDK_CW_FORCE_EXPORT_SUPPORT',
                                '-DSP1P3_BUG_FOR_CONDITIONAL_ASM_INSTRUCTIONS'}]
        flags = ['--target=armv5te-none-eabi', '-ffreestanding', '-fno-builtin', '-fsigned-char',
                 '-std=gnu89', '-Wno-incompatible-library-redeclaration', '-g', '-O0',
                 '-Xclang', '-disable-O0-optnone', '-Xclang', '-disable-llvm-passes',
                 *original_options, '-I' + str(headers), '-ivfsoverlay', vfs,
                 '-include', 'nitro.h']
        return source, flags, [vfs, wl_command, compatibility_header]

    results, dependencies = compile_arm7(compiler, list(commands), out, configure, directory=build, codegen=codegen)
    for result in results:
        if not result['success']:
            log = out / Path(result['member']).with_suffix('.log')
            raise RuntimeError(f'ARM7 front end failed for {result["member"]}. See {log}')
    run = record_commands(out / 'layout-commands.json', 'exit', directory=build)
    arm7_layouts(out, results, run, split_wl=False)
    return dependencies


def ack(args):
    symbols = subprocess.check_output([args.readelf, '--wide', '--symbols', args.nef], text=True)
    global_record, = re.findall(r'^\s*\d+:\s+(\w+)\s+(\d+)\s+OBJECT\s+GLOBAL\s+DEFAULT\s+\d+\s+wmspW$', symbols, re.M)
    function_record, = re.findall(r'^\s*\d+:\s+(\w+)\s+(\d+)\s+FUNC\s+GLOBAL\s+DEFAULT\s+\d+\s+WMSP_GetBuffer4Callback2Wm9$', symbols, re.M)
    address, size = int(global_record[0], 16), int(global_record[1])
    entry, function_size = int(function_record[0], 16), int(function_record[1])
    if args.layouts and size != json.loads(args.layouts.read_text())['WMSPWork']['size']:
        raise ValueError('Linked ARM7 wmspW differs from the compiled SDK layout')
    image = args.image.read_bytes()
    sections = struct.unpack('<9I', image[-36:])
    main, main_size, _, wram, wram_size, _, ext, ext_size, ext_bss = sections
    if (main, wram, ext) != (0x027e0000, 0x037f8000, 0x06000000) or not (
            wram <= entry < entry + function_size <= wram + wram_size and
            ext + ext_size <= address < address + size <= ext + ext_size + ext_bss):
        raise ValueError('original ARM7 wireless coordinates changed')
    wram_start = 0x1e8 + main_size
    start = wram_start + (entry - wram)
    # The matched code loads this address to read and set the callback flag.
    routine = image[start:start + function_size + 8]
    if struct.pack('<I', 0x027fff96) not in routine:
        raise ValueError('ARM7 WM acknowledgement word changed')
    abi = {'version': 1, 'calls': {}, 'exports': {}, 'globals': {'wmspW': {'offset': address, 'size': size}}}
    write_if_changed(args.abi, json.dumps(abi, indent=2) + '\n')
    write_if_changed(args.native, 'target datalayout = "e-p:64:64"\n')


# Only an original ARM tail jump can become a declaration. The destination ABI
# is verified separately when the complete image is linked.
VENEER = re.compile(r'(?m)^[ \t]*asm[ \t]+(?P<signature>[^{};]+?)\s*\{\s*'
                    r'ldr\s+pc\s*,\s*=(?P<target>[A-Za-z_]\w*)\s*;?\s*\}')


def translate_veneers(text, body=None):
    veneers = {}

    def translate(match):
        signature, target = match['signature'].strip(), match['target']
        name = re.search(r'\b([A-Za-z_]\w*)\s*\(', signature)
        if not name or not name[1].startswith('__VENEER_') or name[1] == target or name[1] in veneers:
            raise ValueError('Invalid ARM tail-jump veneer: '+signature)
        veneers[name[1]] = dict(veneer=name[1], target=target, signature=signature)
        return body(signature, name[1], target) if body else signature + ';'

    return VENEER.sub(translate, text), list(veneers.values())


def adapt_member(source, generated_dir):
    adapted, veneers = translate_veneers(source.read_text())
    if not veneers:
        return source, []
    generated = generated_dir/source.name
    generated.write_text(f'#line 1 "{source}"\n'+adapted)
    return generated, veneers


def compile_split(compiler, sources, includes, out, codegen):
    generated = out / 'generated'
    generated.mkdir(parents=True, exist_ok=True)
    flags = ['-target', 'armv5-apple-darwin', '-ffreestanding', '-fno-builtin', '-fsigned-char',
             '-fno-short-enums', '-std=gnu89', '-DSDK_ARM7', '-DSDK_CODE_ARM', '-DSDK_FINALROM',
             '-O0', '-g', '-Xclang', '-disable-O0-optnone', '-Xclang', '-disable-llvm-passes']
    flags += ['-I'+str(path) for path in includes if path.is_dir()]
    aliases = {}

    def configure(source):
        adapted, aliases[source.name] = adapt_member(source, generated)
        return adapted, [*flags, '-iquote', source.parent], []

    results, dependencies = compile_arm7(compiler, sources, out, configure,
                                         workers=4, codegen=codegen)
    for result in results:
        result['veneers'] = aliases[result['member']]
        status = 'PASS' if result['success'] else 'BLOCKED'
        print(f'{status}: {result["member"]}')
        for veneer in result['veneers']:
            print(f'    VENEER: {veneer["veneer"]} -> {veneer["target"]}')
        for diagnostic in result['diagnostics']:
            print(f'    {diagnostic}')

    # Keep per-member signatures: the same destination can have distinct original
    # declarations. This is a closure input, never an assertion of ABI admission.
    (out / "veneer-aliases.json").write_text(json.dumps({
        "version": 1,
        "provider_admitted": False,
        "members": {r["member"]: r["veneers"] for r in results if r["veneers"]},
    }, indent=2) + "\n")

    passed = sum(r["success"] for r in results)

    evidence = dict(stage="ARM32 LLVM IR frontend", members=len(results), passed=passed,
                    blocked=len(results) - passed, provider_admitted=False, results=results)
    (out / "evidence.json").write_text(json.dumps(evidence, indent=2) + "\n")
    print()
    print(f"ARM7 wireless members: {len(results)}")
    print(f"Frontend passed: {passed}")
    print("Translated veneers:", sum(len(r["veneers"]) for r in results))
    print(f"Frontend blocked: {len(results) - passed}")
    print(f"Evidence: {out / 'evidence.json'}")

    if passed != len(results):
        raise SystemExit(1)
    return results, dependencies


PREFIX = 'HG_Wl32_'


def lower_image(game, out, llvm, lowerer, members, data_members, *, private_storage=False):
    run = record_commands(out/'image-commands.json', 'exit')
    arm7_layouts(out, members, run, split_wl=True)

    run([llvm / 'llvm-link', *[out / (Path(r['member']).stem + '.ll') for r in members],
         '-S', '-o', out / 'linked.ll'])
    run([lowerer, out / 'linked.ll', out / 'unused.ll',
         '--diagnose', out / 'description.json'])
    description = json.loads((out / 'description.json').read_text())
    functions = {f['key']: f for f in description['functions']}

    # Preserve veneer identities. Only destinations defined by this original
    # guest image can be resolved here. SDK services keep their original types
    # and remain obligations of the ARM7 execution environment.
    aliases = {}
    for member in members:
        for veneer in member['veneers']:
            previous = aliases.setdefault(veneer['veneer'], veneer['target'])
            if previous != veneer['target']:
                raise ValueError('conflicting veneer destinations')
    wrappers = ['target triple = "armv5-apple-darwin"',
                'target datalayout = "e-m:o-p:32:32-i64:64-n32-S64"']
    resolved = []
    for name, target in sorted(aliases.items()):
        source, dest = functions.get(name), functions.get(target)
        if not source or not dest or not dest['definition']:
            continue
        if source['definition'] or source['varargs'] or dest['varargs']:
            raise ValueError('unreviewed veneer definition: ' + name)
        if source['params'] != dest['params']:
            raise ValueError('internal veneer ABI mismatch: ' + name)
        # Original ARM veneers preserve machine lanes, not C return spellings.
        # A void veneer discards r0; a narrow scalar veneer observes its low bits.
        narrow = (source['return'].startswith('i') and dest['return'].startswith('i')
                  and int(source['return'][1:]) < int(dest['return'][1:]) <= 32)
        if source['return'] != dest['return'] and source['return'] != 'void' and not narrow:
            raise ValueError('unproved internal veneer result ABI: ' + name)
        types = source['params']
        if any(not isinstance(t, str) for t in types):
            raise ValueError('aggregate veneer ABI: ' + name)
        args = ', '.join(t + ' %a' + str(i) for i, t in enumerate(types))
        result = source['return']
        wrappers += [f'declare {dest["return"]} @{target}({", ".join(types)})',
                     f'define {result} @{name}({args}) {{',
                     ('  ' if dest['return'] == 'void' else '  %value = ') +
                     f'call {dest["return"]} @{target}({args})']
        if narrow:wrappers.append(f'  %result = trunc {dest["return"]} %value to {result}')
        wrappers += ['  ret void' if result == 'void' else f'  ret {result} '+('%result' if narrow else '%value'), '}']
        resolved.append(dict(veneer=name, target=target, params=types, result=result))
    (out / 'internal-veneers.ll').write_text('\n'.join(wrappers) + '\n')
    run([llvm / 'llvm-link', out / 'linked.ll', out / 'internal-veneers.ll',
         '-S', '-o', out / 'image.ll'])
    run([lowerer, out / 'image.ll', out / 'unused.ll',
         '--diagnose', out / 'description.json'])
    description = json.loads((out / 'description.json').read_text())
    functions = {f['key']: f for f in description['functions']}

    # Anchored data must agree with *every* original address comment, including
    # the gap/alignment before a later label. No sequential packing fallback.
    sections, placements, known, hashes = [], {}, {}, {}
    for relative in data_members:
        layout, placements_by_section, hashes[relative] = resident_layout(game / relative, arm7=True)
        for section, data in layout.raw.items():
            if section not in placements_by_section:
                raise ValueError('unproved ARM7 section placement: ' + relative + section)
            base = placements_by_section[section]['address']
            if any(base < old['base'] + old['size'] and old['base'] < base + len(data)
                   for old in sections):
                raise ValueError('overlapping ARM7 sections')
            sections.append(dict(source=relative, section=section, base=base,
                                 size=len(data), layout=layout))
            for name, (owner, offset) in layout.labels.items():
                if owner != section:
                    continue
                if name in known:
                    raise ValueError('duplicate ARM7 data identity: ' + name)
                known[name] = base + offset
                placements[name] = dict(offset=base + offset, size=len(data) - offset)

    # Address-taken entries in original task/command tables must participate in
    # the same guest dispatcher as pointers materialized by the original C.
    for section in sections:
        for (owner, _), (expression, _) in section['layout'].references.items():
            if owner != section['section']:
                continue
            if expression in functions:
                if not functions[expression]['definition']:
                    raise ValueError('table references an undefined original function: ' + expression)
                functions[expression]['address_taken'] = True
    identities = allocate_code_addresses(functions)
    liveness = argument_liveness(functions)
    codes = [dict(f, address=identities[key], native=PREFIX + f['name'],
                  used_flat=liveness[key]) for key, f in sorted(functions.items())]
    (out / 'catalog.json').write_text(json.dumps(dict(codes=codes), indent=2) + '\n')

    # Do not silently reinterpret a C declaration whose original assembly label
    # has a different spelling. Such source reconstruction discrepancies are
    # explicit blockers, never guessed aliases.
    globals_ = {}
    private_cursor = 0x037f8000
    private_records = []
    missing_data = []
    for global_ in description['globals']:
        name = global_['name']
        if private_storage and name not in placements and global_['definition']:
            alignment=global_['alignment']
            private_cursor=(private_cursor+alignment-1)&~(alignment-1)
            placements[name]=dict(offset=private_cursor,size=global_['size'])
            private_records.append(dict(name=name,**placements[name]))
            private_cursor+=global_['size']
            if private_cursor>0x037fc000:raise ValueError('ARM7 private globals exceed reserved shared WRAM')
        if name not in placements:
            missing_data.append(name)
            continue
        place = placements[name]
        if global_['size'] > place['size']:
            raise ValueError('ARM7 original data extent mismatch: ' + name)
        globals_[name] = place
    (out / 'abi.json').write_text(json.dumps(dict(version=1, calls={}, exports={},
                                                globals=globals_)) + '\n')
    if private_storage:
        for f in codes:
            if f['name']=='OS_CreateThread' and f['definition']:
                f.update(return_hook='g32_bind_thread_context',return_arguments=[0,3,4])
        (out / 'catalog.json').write_text(json.dumps(dict(codes=codes),indent=2)+'\n')
        (out / 'private-storage.json').write_text(json.dumps(private_records,indent=2)+'\n')
    (out / 'native-abi.ll').write_text('target datalayout = "e-p:64:64"\n')
    run([lowerer, out / 'image.ll', out / 'lowered.ll', '--guest-externals',
         '--prefix', PREFIX, '--abi', out / 'abi.json', '--native-ir', out / 'native-abi.ll',
         '--image', out / 'catalog.json', *(['--typed-state'] if private_storage else [])])
    run([llvm / 'opt', '-passes=verify', '-disable-output', out / 'lowered.ll'])
    run([llvm / 'clang', '-O2', '-c', out / 'lowered.ll', '-o', out / 'wireless.o'])

    names = dict(known, **{key: identities[key] for key in functions})
    lines = ['#include <stdint.h>', '#include <string.h>',
             'extern void *g32_resolve(void *,uint32_t,uint32_t,uint32_t);']
    defined_globals={g['name'] for g in description['globals'] if g['definition']}
    for name, place in sorted(globals_.items()):
        if name in defined_globals:continue # The lowerer emits these identities.
        # LLVM/Mach-O retain the original $ characters in original identifiers.
        lines.append(f'const uint32_t {PREFIX}address_{name} = {place["offset"]}u;')
    loaders, data_evidence = [], []
    for i, section in enumerate(sections):
        data, relocations = relocate_section(section['layout'], section['section'], names)
        name = PREFIX + 'data_' + str(i)
        lines.append(f'static const unsigned char {name}[] = {{' + ','.join(map(str, data)) + '};')
        loaders.append(f'memcpy(g32_resolve(ram,{section["base"]}u,{len(data)}u,0),{name},{len(data)}u);')
        data_evidence.append(dict(source=section['source'], section=section['section'],
                                  address=section['base'], size=len(data),
                                  sha256=hashlib.sha256(data).hexdigest(), relocations=relocations))
    lines.append('void HG_Wl32_LoadOriginalData(void *ram) {\n' + '\n'.join(loaders) + '\n}')
    (out / 'data.c').write_text('\n'.join(lines) + '\n')
    run([llvm / 'clang', '-O2', '-c', out / 'data.c', '-o', out / 'data.o'])
    write_archive(llvm / 'llvm-ar', out / 'wireless-audit.a', [out / 'wireless.o', out / 'data.o'], run=run)
    definitions = set()
    imports = set()
    for object_ in ('wireless.o', 'data.o'):
        definitions.update(run([llvm / 'llvm-nm', '--defined-only', '--extern-only',
                                '--just-symbol-name', out / object_]).splitlines())
        imports.update(run([llvm / 'llvm-nm', '--undefined-only', '--just-symbol-name',
                            out / object_]).splitlines())
    unresolved = sorted(imports - definitions)
    evidence = dict(stage='complete ARM7 image lowering and original-data relocation',
                    provider_admitted=False, frontend_members=len(members),
                    original_definitions=sum(f['definition'] for f in functions.values()) - len(resolved),
                    internal_veneers=resolved, assembly_sources=hashes,
                    sections=data_evidence, missing_data=missing_data,
                    unresolved_imports=unresolved,
                    runtime_verified=False)
    evidence['unresolved_provider_contracts'] = [
        dict(name=f['name'], target=aliases.get(f['name'], f['name']),
             params=f['params'], result=f['return'], sign_return=f['sign_return'])
        for f in functions.values()
        if '_' + PREFIX + f['name'] in unresolved
    ]
    (out / 'image-evidence.json').write_text(json.dumps(evidence, indent=2) + '\n')
    print(f'ARM7 image: {evidence["original_definitions"]} original functions lowered; '
          f'{len(resolved)} internal veneers; {len(unresolved)} unresolved imports; NOT ADMITTED')
    return evidence


def check_closure(path):
    """An audit artifact cannot authorize linking an incomplete live backend."""
    evidence = json.loads(Path(path).read_text())
    missing = evidence['unresolved_provider_contracts']
    if missing or evidence['missing_data']:
        print('ARM7 provider closure BLOCKED:', len(missing), 'SDK/provider imports;',
              len(evidence['missing_data']), 'data identities')
        for requirement in missing:
            print('  ' + requirement['name'] + ' -> ' + requirement['target'])
        return 1
    print('ARM7 symbol closure passed; execution/memory/IRQ/lifecycle admission still required')
    return 0


def register_masks(table):
    layout = SourceLayout.read(table)

    def table(name, fmt, count):
        section, offset = layout.labels[name]
        end = offset + struct.calcsize(fmt)*count
        if end > len(layout.raw[section]):
            raise ValueError('Truncated original ARM7 table: '+name)
        return struct.iter_unpack(fmt, layout.raw[section][offset:end])

    masks = {offset: 0xffff for offset, _ in table('macInitRegs', '<HH', 25)}
    masks.update((offset, 0xffff) for offset, in table('macTxRxRegAdrs', '<H', 16))
    masks.update(table('test_reg', '<HH', 27))
    values = ''.join(f'[{offset//2}]=0x{mask:04x},\n' for offset, mask in sorted(masks.items()))
    return '/* Original MAC init/test writable masks. */\nstatic const uint16_t hg_arm7_reg_mask[0x800]={\n'+values+'};\n'


def compile_runtime(game, parent, llvm, lowerer, *, link_script, boot, services,
                    data_members, expected_members):
    """Compile the original OS services and bind the port's boot and service providers."""
    out = parent/'runtime'
    out.mkdir(exist_ok=True)
    (out/'hw_masks.h').write_text(register_masks(game / data_members[0]))
    evidence = json.loads((parent/'evidence.json').read_text())
    if evidence['passed'] != expected_members or evidence['members'] != expected_members:
        raise ValueError('Incomplete ARM7 wireless frontend')
    members = evidence['results'][:]
    command = members[0]['command']
    # The service units share the target and include options, but emit their own IR.
    flags = ['-S', '-emit-llvm', *command[1:command.index('-iquote')], '-fdeclspec']
    run = record_commands(out/'build-commands.json', 'status')
    # These are declaration corrections only. Guest structure definitions stay
    # byte-for-byte original, including the ARM7 context without ARM9 CP state.
    thread=(game/'sub/lib/src/OS_thread.c').read_text()
    private=set(re.findall(r'\bstatic\s+(?:inline\s+)?[\w *]+?\b(\w+)\s*\(',thread))
    vfs={}
    for rel in ('lib/include/nitro/os/thread.h','lib/include/nitro/os/context.h'):
        source=game/rel;text=source.read_text()
        if rel.endswith('/thread.h'):
            text='\n'.join(line for line in text.splitlines() if not any(re.search(r'\b'+n+r'\(',line) and line.endswith(';') for n in private))+'\n'
        else:
            text=text.replace('BOOL OS_SaveContext(register OSContext *context);','__attribute__((returns_twice)) BOOL OS_SaveContext(register OSContext *context);')
            text=text.replace('void OS_LoadContext(register OSContext *context);','__attribute__((noreturn)) void OS_LoadContext(register OSContext *context);')
        vfs[source]=out/source.name
        write_if_changed(vfs[source],text)
    overlay=out/'headers.json'
    write_if_changed(overlay,json.dumps(clang_overlay(vfs)))
    stack=re.search(r'\bStackSize\s+(\d+)\s+(\d+)',link_script.read_text())
    if not stack:
        raise ValueError('Missing ARM7 stack sizes in original link specification')
    sys_stack,irq_stack=map(int,stack.groups())
    for name in services:
        source=game/'sub/lib/src'/name;text=source.read_text()
        text=text.replace('(s32)SDK_SYS_STACKSIZE',f'(s32){sys_stack}').replace('(s32)SDK_IRQ_STACKSIZE',f'(s32){irq_stack}')
        if name=='OS_irqHandler.c':
            # CPU exception entry/switching belongs to the existing continuation engine.
            # Retain the original C wait protocol and queue allocation, not a new queue.
            for symbol in ('OS_IrqHandler','OS_IrqHandler_ThreadSwitch'):
                match=re.search(r'asm void '+symbol+r'\([^;{]*\)\s*\{',text)
                if match:
                    end, depth = match.end(), 1
                    while depth and end < len(text):
                        depth += (text[end]=='{') - (text[end]=='}')
                        end += 1
                    if depth:
                        raise ValueError('Unterminated ARM7 IRQ handler: '+symbol)
                    text=text[:match.start()]+text[match.start():match.end()-1].replace('asm ','')+';'+text[end:]
            text=text.replace('asm void OS_IrqHandler_ThreadSwitch(void);','void OS_IrqHandler_ThreadSwitch(void);')
        if name=='os_alarm_handler.c':
            pattern=r'asm void OSi_AlarmHandler\(void \*arg\)\s*\{\s*stmfd sp!, \{r0, lr\}\s*bl OSi_ArrangeTimer\s*ldmfd sp!, \{r0, lr\}\s*bx lr\s*\}'
            text,count=re.subn(pattern,'void OSi_AlarmHandler(void *arg) { OSi_ArrangeTimer(); }',text)
            if count!=1:raise ValueError('original alarm exception veneer changed')
        generated=out/('source-'+name);generated.write_text('#line 1 '+json.dumps(str(source))+'\n'+text)
        ir=out/(source.stem+'.ll')
        command=[llvm/'clang',*flags,'-ivfsoverlay',overlay,'-iquote',source.parent,generated,'-o',ir]
        run(command)
        description=out/(source.stem+'.frontend.json')
        run([lowerer,ir,out/'unused.ll','--diagnose',description])
        module=ir.read_text()
        # The existing lowerer coalesces external header inline definitions by
        # source ownership. Preserve that same ownership when linking ARM7 IR first.
        for f in json.loads(description.read_text())['functions']:
            if f['definition'] and not f['local'] and Path(f.get('origin','')).suffix=='.h':
                pattern=r'(?m)^define (?!linkonce_odr)([^\n]*@'+re.escape(f['name'])+r'\()'
                module=re.sub(pattern,r'define linkonce_odr \1',module)
        ir.write_text(module)
        members.append(dict(member=name,command=list(map(str,command)),veneers=[],sha256=file_sha256(source)))
    for r in evidence['results']:
        target=out/(Path(r['member']).stem+'.ll')
        if not target.exists():target.symlink_to(parent/target.name)
    ir = out/'boot.ll'
    cmd=[llvm/'clang',*flags,'-ivfsoverlay',overlay,'-iquote',game/'sub/lib/src',boot,'-o',ir]
    run(cmd)
    members.append(dict(member='boot.c',command=list(map(str,cmd)),veneers=[],sha256=file_sha256(boot)))
    report = lower_image(game, out, llvm, lowerer, members, data_members, private_storage=True)
    codes=json.loads((out/'catalog.json').read_text())['codes']
    text,_=dispatcher(codes,{f['key'] for f in codes if f['definition']})
    initializers=re.findall(r'^define void @('+PREFIX+r'initialize_\d+)\(', (out/'lowered.ll').read_text(),re.M)
    text+='\n'+''.join('extern void '+n+'(void*);\n' for n in initializers)
    text+='void HG_Arm7InitializeGlobals(void *ram){'+''.join(n+'(ram);' for n in initializers)+'}\n'
    (out/'dispatch.c').write_text(text)
    # Use the unresolved imports of the linked image. SDK veneers with original
    # implementations were resolved and checked during lowering.
    direct = {'OS_InitContext', 'OS_SaveContext', 'OS_LoadContext', 'OS_DisableInterrupts',
              'OS_RestoreInterrupts', 'OS_GetProcMode', 'MIi_CpuCopy32', 'MIi_CpuClearFast',
              'MI_CpuCopy8', 'MI_CpuFill8'}
    halfword = {'MIi_CpuClear16', 'MIi_CpuCopy16'}
    bridges = direct | halfword | {'MIi_CpuClear32'}
    imports = {r['name']: r['target'] for r in report['unresolved_provider_contracts']}
    aliases = {name: target for name, target in sorted(imports.items())
               if name != target or name in halfword}
    aliases.update((name, name) for name in sorted(direct & imports.keys()))
    assembly = ['.text', '.p2align 2']
    for name, target in aliases.items():
        native = ('guest32_' if target in bridges else PREFIX) + target
        if PREFIX+name==native:continue
        assembly+=['.globl _'+PREFIX+name,'_'+PREFIX+name+':','    b _'+native]
    (out/'aliases.S').write_text('\n'.join(assembly)+'\n')
    print('Original ARM7 OS services compiled and linked; runtime artifacts:',out,flush=True)


WM_SOURCE = 'lib/NitroSDK/src/wm_requests.c'
WM_HEADER = 'lib/include/nitro/wm/wm_internal.h'
REQUEST_HASHES = {WM_SOURCE: '224be3a3adef3221a15676f8f54325fbc3b5c0b737155f7221b7b97ef3495c94',
          WM_HEADER: 'd9385da7eac7429a1de49eb0de810d90e7a8a6d0c0a483a3e9a15df9b38b79b1'}
WM_TYPES = ('WmMPParam', 'WmStatus', 'WmSystemWork', 'WmParentParam',
         'WmScanParam', 'WmScanExParam', 'WmCommandBuffer',
         'WmConnectRequest', 'WmScanRequest', 'WmScanExRequest', 'WmStartMPRequest')


def wm_inputs(args, hashes, log):
    game, out = args.game.resolve(), args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    inputs = {}
    for source, expected in hashes.items():
        data = (game/source).read_bytes()
        if hashlib.sha256(data).hexdigest() != expected:
            raise ValueError('Pinned WM input changed: '+source)
        inputs[source] = data
    return game, out, inputs, record_commands(out/log, 'returncode', diagnostics=True)


def compile_requests(a, flags):
    game, out, inputs, run = wm_inputs(a, REQUEST_HASHES, 'commands.json')
    original, header = inputs[WM_SOURCE].decode(), inputs[WM_HEADER].decode()
    # Verbatim original declarations in standalone compiler layout probes.
    preamble = ('typedef unsigned char u8; typedef unsigned short u16; '
                'typedef unsigned int u32; typedef void (*WmCallback)(void *);\n')
    for macro in ('WM_API_REQUEST_COUNT', 'WM_PORT_COUNT'):
        match = re.search(r'^#define '+macro+r'\s+(\d+)', header, re.M)
        if not match:
            raise ValueError('WM declaration constant drift: '+macro)
        preamble += '#define '+macro+' '+match[1]+'\n'
    records = {}
    for name in WM_TYPES:
        match = re.search(r'typedef struct '+name+r' \{.*?\} '+name+r';',
                          original if name.endswith('Request') else header, re.S)
        if not match:
            raise ValueError('Original WM record missing: '+name)
        records[name] = match[0]
    probe = out/'layout-probe.c'
    probe.write_text(preamble+'\n'.join(records.values())+'\n')
    measured = {}
    for bits, target in ((32, 'armv5-apple-darwin'), (64, 'arm64-apple-macosx14.0.0')):
        log = run([a.llvm_bin/'clang', '-target', target, '-ffreestanding',
                   '-Xclang', '-fdump-record-layouts-complete', '-fsyntax-only', probe])
        (out/('layout'+str(bits)+'.log')).write_text(log)
        measured[bits] = record_layouts(log, WM_TYPES)
    arm = measured[32]
    for name, size in zip(WM_TYPES[-4:], (40, 16, 60, 64)):
        assert arm[name]['size'] == size
    assert arm['WmSystemWork']['size'] == 340
    for field, offset in [('mpSendData', 0x7c), ('childBitmap', 0x182), ('isChild', 0x188)]:
        assert arm['WmStatus']['fields'][field]['offset'] == offset
    # A separate native wire view, never a packed host-pointer object.
    wire = '#ifndef HG_WM_GUEST32_LAYOUT_H\n#define HG_WM_GUEST32_LAYOUT_H\n#include <stdint.h>\n#include <stddef.h>\n'
    wire += '#if __BYTE_ORDER__ != __ORDER_LITTLE_ENDIAN__\n#error WM requires little endian\n#endif\n'
    for name, record in records.items():
        record = re.sub(r'\b(?:const\s+)?(?:void|u16|WmStatus)\s*\*', 'uint32_t ', record)
        record = re.sub(r'\bWmCallback\b', 'uint32_t', record)
        for old, new in [('u8', 'uint8_t'), ('u16', 'uint16_t'), ('u32', 'uint32_t')]:
            record = re.sub(r'\b'+old+r'\b', new, record)
        for macro in ('WM_API_REQUEST_COUNT', 'WM_PORT_COUNT'):
            record = re.sub(r'\b'+macro+r'\b', re.search(r'^#define '+macro+r'\s+(\d+)', header, re.M)[1], record)
        for typename in WM_TYPES:
            record = re.sub(r'\b'+typename+r'\b', 'HG_Wm32_'+typename, record)
        if '*' in re.sub(r'//[^\n]*', '', record):
            raise ValueError('Unconverted wire pointer: '+name)
        wire += record+'\n'
        wire += '_Static_assert(sizeof(HG_Wm32_'+name+') == '+str(arm[name]['size'])+', "WM size");\n'
        wire += '_Static_assert(_Alignof(HG_Wm32_'+name+') == '+str(arm[name]['align'])+', "WM alignment");\n'
        for field, info in arm[name]['fields'].items():
            wire += '_Static_assert(offsetof(HG_Wm32_'+name+', '+field+') == '+str(info['offset'])+', "WM field");\n'
    wire += '#endif\n'
    (out/'wm_guest32_layout.h').write_text(wire)
    # Assert original types in the complete TU too. No source body is copied or
    # changed: Clang force-includes the untouched original before these checks.
    assertions = ''
    for name, info in arm.items():
        assertions += '_Static_assert(sizeof('+name+') == '+str(info['size'])+', "original WM size");\n'
        for field, desc in info['fields'].items():
            assertions += '_Static_assert(__builtin_offsetof('+name+', '+field+') == '+str(desc['offset'])+', "original WM offset");\n'
    (out/'assertions.c').write_text(assertions)
    run([a.llvm_bin/'clang', *flags, '-include', game/WM_SOURCE,
         '-MD', '-MF', out/'wm.d', '-MT', out/'complete.stamp',
         '-S', '-emit-llvm', out/'assertions.c', '-o', out/'original.ll'])
    # Clang records the generated assertions.c as an input.
    # Remove only that internal edge, preserving the original headers.
    depfile = out/'wm.d'
    generated = str((out/'assertions.c').resolve())
    deps = depfile.read_text()
    if generated not in deps:
        raise ValueError('Expected generated assertions source in WM depfile')
    depfile.write_text(deps.replace(generated, '', 1))
    (out/'abi.json').write_text(json.dumps(dict(version=1, calls={}, exports={}, globals={})))
    (out/'native.ll').write_text('target datalayout = "e-p:64:64"\n')
    run([a.lowerer, out/'original.ll', out/'lowered.ll', '--guest-externals',
         '--prefix', 'HG_Wm32_', '--abi', out/'abi.json', '--native-ir', out/'native.ll'])
    run([a.llvm_bin/'clang', '-c', '-O2', out/'lowered.ll', '-o', out/'wm_requests.o'])
    definitions = set(re.findall(r'^(?:u16|WMErrCode|BOOL)\s+(\w+)\(', original, re.M))
    prototypes = '#ifndef HG_WM_GUEST32_API_H\n#define HG_WM_GUEST32_API_H\n#include <stdint.h>\n'
    scalar = {'ptr': 'void *', 'i8': 'uint8_t', 'i16': 'uint16_t', 'i32': 'uint32_t', 'void': 'void'}
    found = set()
    for ret, name, arguments in re.findall(r'^define (?:hidden )?(\w+) @HG_Wm32_(\w+)\(([^)]*)\)', (out/'lowered.ll').read_text(), re.M):
        if name not in definitions:
            continue
        found.add(name)
        args = [scalar[arg.strip().split()[0]] for arg in arguments.split(',')]
        prototypes += scalar[ret]+' HG_Wm32_'+name+'('+', '.join(args)+');\n'
    assert found == definitions and len(found) == 29
    (out/'wm_guest32_api.h').write_text(prototypes+'#endif\n')
    evidence = dict(source_hashes=REQUEST_HASHES, owner='resident',
                    definitions={name: 'HG_Wm32_'+name for name in sorted(found)},
                    arm32=arm, arm64=measured[64], admitted=False,
                    provider_abi='guest32 context + ARM32 values; not native Nintendo ABI')
    (out/'evidence.json').write_text(json.dumps(evidence, indent=2)+'\n')
    def width(declaration, bits):
        count = re.search(r'\[(\d+)\]', declaration)
        count = int(count[1]) if count else 1
        if '*' in declaration or 'WmCallback' in declaration:
            element = bits // 8
        elif declaration.startswith('struct '):
            element = measured[bits][declaration.split()[1]]['size']
        else:
            element = {'u8': 1, 'u16': 2, 'u32': 4}[declaration.split('[')[0].split()[0]]
        return count * element
    table = '| Record.field | ARM32 offset | ARM64 offset | ARM32/64 width | Wire representation |\n|---|---:|---:|---:|---|\n'
    for name in WM_TYPES:
        for field, info in arm[name]['fields'].items():
            host = measured[64][name]['fields'][field]
            widths = [width(info['declaration'], 32), width(host['declaration'], 64)]
            if info['offset'] == host['offset'] and widths[0] == widths[1]:
                continue
            decl = info['declaration']
            representation = ('guest code identity (uint32_t)' if 'WmCallback' in decl else
                              'guest data address (uint32_t)' if '*' in decl else
                              'original fixed-width data')
            table += '| '+name+'.'+field+' | '+hex(info['offset'])+' | '+hex(host['offset'])+' | '+str(widths[0])+'/'+str(widths[1])+' | '+representation+' |\n'
    (out/'field-table.md').write_text(table)
    nm = run(['nm', '-gU', out/'wm_requests.o'])
    assert all('_HG_Wm32_'+name in {line.split()[-1] for line in nm.splitlines() if line.split()} for name in found)
    (out/'definitions.txt').write_text(nm)
    (out/'imports.txt').write_text(run(['nm', '-u', out/'wm_requests.o']))
    (out/'complete.stamp').write_text(REQUEST_HASHES[WM_SOURCE]+'\n')
    print('WM guest32: complete original unit, 29 original definitions; audit only')


WM_CORE = 'lib/NitroSDK/src/wm_core.c'
WM_DATA = 'lib/asm/nitro_sdk_data.s'
PROVIDER_HASHES = {WM_CORE: '2eda06dc03fecfe37b07c2ac89d2b8b11a63973c3a50f32dfbfabcd40a384bed',
          WM_DATA: '5677a289072e2d843d96b1707a892efb0b78c0ea079585db9a996fd2193df9c7'}


def compile_providers(a, flags):
    game, out, _, run = wm_inputs(a, PROVIDER_HASHES, 'provider-commands.json')
    run([a.llvm_bin/'clang', *flags, '-MD', '-MF', out/'core.d',
         '-MT', out/'providers.stamp', '-S', '-emit-llvm', game/WM_CORE, '-o', out/'core.ll'])
    run([a.lowerer, out/'core.ll', out/'unused.ll', '--diagnose', out/'core.json'])
    desc = json.loads((out/'core.json').read_text())
    definitions = {f['key']: f for f in desc['functions'] if f['definition']}
    owned = {key: f for key, f in definitions.items() if f['origin'] == str(game/WM_CORE)}
    if not owned:
        raise ValueError('Missing original WM core source ownership')
    ids = allocate_code_addresses(definitions)
    catalog = [dict(f, address=ids[key],
                    native=('HG_Wm32_core_local_' if f['local'] else 'HG_Wm32_')+f['name'])
               for key, f in definitions.items()]
    (out/'core-catalog.json').write_text(json.dumps(dict(codes=catalog), indent=2)+'\n')
    # Select every source-owned definition, not a function subset. Referenced
    # header helpers are retained by the existing lowerer's dependency closure.
    # Unreferenced public header definitions are not WM source-owned providers.
    run([a.lowerer, out/'core.ll', out/'core.native.ll', '--guest-externals',
         '--prefix', 'HG_Wm32_', '--image', out/'core-catalog.json',
         '--abi', out/'abi.json', '--native-ir', out/'native.ll',
         *[arg for f in owned.values() for arg in ('--entry', f['name'])]])
    run([a.llvm_bin/'clang', '-O2', '-c', out/'core.native.ll', '-o', out/'wm_core.o'])
    # Original storage labels are aliases into ONE contiguous work allocation.
    # Record their original extents, never invent a DS placement for that span.
    assembly = (game/WM_DATA).read_text()
    block = assembly.split('gWmWork:\n', 1)[1].split('\n\n\t.section', 1)[0]
    rows = [('gWmWork', 8)] + [(name, int(size, 0)) for name, size in
                              re.findall(r'^(gWm\w+):\n\s*\.space (0x[0-9A-Fa-f]+|\d+)', block, re.M)]
    offset = 0
    storage = {}
    for name, size in rows:
        storage[name] = dict(offset=offset, size=size)
        offset += size
    initial = re.search(r'^gWmNextTgid:\n\s*\.byte ([^\n]+)', assembly, re.M)
    initial = bytes(int(value.strip(), 0) for value in initial[1].split(','))
    assert initial == bytes((0, 0, 1, 0))
    assert storage['gWmCommandQueue']['offset'] == 8
    assert storage['gWmPortEvent']['offset'] == 0x50
    assert storage['gWmCommandBuffers']['offset'] == 0xa0
    (out/'state-template.h').write_text(
        '/* Original WM data; templates are not live counter instances. */\n'
        'static const unsigned char HG_WmNextTgidInitial[4] = {'+
        ','.join(map(str, initial))+'};\n')
    evidence = dict(source_hashes=PROVIDER_HASHES, owner='resident', admitted=False,
                    definitions={f['name']: dict(native='HG_Wm32_'+f['name'],
                                                 line=f['origin_line'], body_hash=f['body_hash'])
                                 for f in owned.values()},
                    storage=dict(source=WM_DATA, aliases=storage, total_size=offset,
                                 next_tgid_initial=list(initial), guest_placement=None),
                    callback_catalog='core-catalog.json',
                    unmapped_accesses={'WmClearFifoRecvFlag': 0x027fff96,
                                       'WM_GetAllowedChannel': 0x027ffcfa})
    (out/'providers.json').write_text(json.dumps(evidence, indent=2)+'\n')
    (out/'core-definitions.txt').write_text(run(['nm', '-gU', out/'wm_core.o']))
    (out/'core-imports.txt').write_text(run(['nm', '-u', out/'wm_core.o']))
    (out/'providers.stamp').write_text(PROVIDER_HASHES[WM_CORE]+'\n')
    print('Compiled all', len(owned), 'original WM-core definitions; platform/storage gate retained')


# Native NitroWiFi and NitroDWC data layouts and work areas.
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
def wifi_constants_selected(layout, source, public_aliases):
    lines = {b.symbol: b.line for b in layout.blocks}
    chosen, evidence = [], []
    literals = {
        'sFmt_IntDotIntDotIntDotInt': ('.data', 80, b'%d.%d.%d.%d\0'),
        'gCpsSslNoCertificateAlert': ('.rodata', 0, bytes.fromhex('1503000002012900')),
    }
    records = {name: ('.data', start, size) for name, (start, size) in wifi_constants_RECORDS.items()}
    records.update((name, (section, start, len(data))) for name, (section, start, data) in literals.items())
    for name, (section, start, size) in records.items():
        aliases = {alias: pos for alias, (owner, pos) in public_aliases.items() if owner == name}
        data = layout.constant(name, section, start, size, aliases)
        if name in literals and data != literals[name][2]:
            raise ValueError('Wi-Fi literal changed: ' + name)
        blocks, _ = compile_region(layout, section, start, start + size, owner='resident', requested_owner='resident')
        if section == '.rodata':
            for block in blocks:
                block['segment'] = '__TEXT'
        chosen.extend(blocks)
        evidence.append(dict(symbol=name, source=source, line=lines[name],
                             original_owner='resident', original_offset=start, size=size, alignment=4,
                             bytes_hex=data.hex(), sha256=hashlib.sha256(data).hexdigest(),
                             pointer_count=0, aliases=aliases))
    return chosen, dict(owner='resident', partial_member=True, records=evidence,
                        public_aliases=public_aliases)


WIFI_BSS = 'lib/asm/wifi_bss.s'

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

# The two layouts differ where native pointers replace serialized 32-bit words.
CPS_GUEST = {
    'gCpsState': 0, 'gCpsAlloc': 20, 'gCpsFree': 64, 'gSoclNetmask': 28,
    'gSoclGateway': 44, 'gSoclHostAddress': 80, 'gCpsDnsServers': 96, 'gCpsRandom': 104,
}
CPS_NATIVE = {
    'gCpsState': 0, 'gCpsAlloc': 24, 'gCpsFree': 80, 'gSoclNetmask': 40,
    'gSoclGateway': 56, 'gSoclHostAddress': 108, 'gCpsDnsServers': 132, 'gCpsRandom': 144,
}
# SoclConfig gains three widened pointers and final alignment padding.
WCM_NATIVE = {
    'gSocSoclConfig': (72, {}),
    'gCpsTcpipThread': (424, {}),
    'gWcmWork': (8, {}),
    'gWcmCpsif': (96, {'gWcmCpsifSendQueue': 8, 'gWcmCpsifMutex': 24}),
}


def wifi_bss_selected(layout):
    raw, labels = layout.raw, layout.labels
    public = {b.symbol for b in layout.blocks if b.public}
    groups, records = [], []
    for name, (size, aliases) in wifi_bss_safe_GROUPS.items():
        offsets = storage_offsets(raw, labels, name, size)
        if name not in public or offsets != {name: 0, **aliases}:
            raise ValueError('Wi-Fi exports or aliases changed: ' + name)
        groups.extend(storage_blocks(offsets, size, alignment=4))
        records.append(dict(symbol=name, original_offset=labels[name][1], size=size,
                            aliases=aliases, original_owner='resident'))

    start = labels['gCpsState'][1]
    guest = storage_offsets(raw, labels, 'gCpsState', 128)
    if any(guest.get(name) != offset for name, offset in CPS_GUEST.items()):
        raise ValueError('Original CPS alias drift')
    if any(offset > CPS_GUEST['gCpsRandom'] for offset in guest.values()):
        raise ValueError('Original CPS extent drift')
    groups.extend(storage_blocks(CPS_NATIVE, 168))
    records.append(dict(symbol='gCpsState', original_offset=start, original_size=128, native_size=168,
                        original_aliases=CPS_GUEST, native_aliases=CPS_NATIVE, original_owner='resident'))

    if labels['gSocInetNtoABuffer'] != ('.bss', 0x38) or 'gSocSoclConfig' not in public:
        raise ValueError('Original SoclConfig size or linkage changed')
    original = {'gSocSoclConfig': 0, 'gCpsTcpipThread': 948, 'gWcmWork': 6936, 'gWcmCpsif': 6940,
                'gWcmCpsifSendQueue': 6944, 'gWcmCpsifMutex': 6952}
    for name, absolute in original.items():
        if labels[name] != ('.bss', start + absolute - 0x014c):
            raise ValueError('Original Wi-Fi BSS drift: ' + name)
    for name, (size, aliases) in WCM_NATIVE.items():
        groups.extend(storage_blocks({name: 0, **aliases}, size))
        records.append(dict(symbol=name, native_size=size))
        if aliases:
            records[-1]['native_aliases'] = aliases

    return groups, dict(records=records)


dwc_native_data_RODATA = 'lib/NitroDWC/asm/dwc_lib_rodata.s'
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


# Check private layouts against the same native ABI used by their consumers.
# Empty field maps need a size measurement only.
DWC_LAYOUTS = {
    'NetErrorState': (8, dict(type=0, code=4)),
    'NetAllocHeader': (32, dict(size=4, unk_08=8)),
    'NetAllocator': (16, dict(free=0, alloc=8)),
    'NetConnectionState': (16, dict(error=0, connection=8)),
    'NetConnection': (100, dict(phase=16, apSpotInfo=88)),
    'NetStartParams': (24, dict(priority=16, one=17)),
    'MatchKeyEntry': (24, dict(id=0, isString=1, buffer=8, value=16)),
    'NatGlobals': (32, dict(negotiators=24)),
    'HState': (24, dict(a=0, b=8, state=16)),
    'Globals': (40, dict(p0=0, p4=8, p8=16, ctx=24, work=32)),
    'HttpList': (16, dict(head=0, count=8)),
}
DWC_LIB_BSS = 'lib/NitroDWC/asm/dwc_lib_bss.s'
DWC_GAMESPY_BSS = 'lib/NitroDWC/asm/dwc_gamespy_bss.s'
# DS extent and the C type that supplies the native allocation.
DWC_STATE = {
    dwc_native_data_RODATA: {
        'gDwcNetError': (8, 'NetErrorState'), 'gDwcNetAllocator': (8, 'NetAllocator'),
        'gDwcNetConnection': (8, 'NetConnectionState'),
    },
    DWC_LIB_BSS: {
        'gDwcMatchKeys': (154 * 12, 'MatchKeyEntry[154]'),
        'gDwcGt2Connections': (128, '__typeof__(gDwcGt2Connections)'),
        'gDwcValidAidList': (32, 'u8[32]'), 'gDwcMatch': (32, 'MatchGlobal'),
        'gDwcGt2ConnectionInfo': (256, '__typeof__(gDwcGt2ConnectionInfo)'),
        'gDwcTransport': (4, 'Transport *'), 'gDwcFriends': (16, 'FriendGlobal'),
        'DWCi_Beacon_Work': (4, 'void *'), 'DWCi_Beacon_ApSearch': (12, 'HState'),
        'DWCi_AC_Globals': (20, 'Globals'), 'DWCi_GHTTPRequestList': (8, 'HttpList'),
    },
    DWC_GAMESPY_BSS: {
        'nnNegotiatorList': (20, 'NatGlobals'), 'sbServerGlobals': (4, '__typeof__(sbServerGlobals)'),
        'sbNoServer': (8, 'SBServer *'), 'sbListGlobals': (8, 'SBListGlobals'),
    },
}

for name, (_, fields) in DWC_LAYOUTS.items():
    dwc_native_data_MEASURE[name] = (name, tuple(fields))
for members in DWC_STATE.values():
    for _, ty in members.values():
        dwc_native_data_MEASURE.setdefault(ty, (ty, ()))


def dwc_abi_source(game, socket):
    s = """#include <stddef.h>
#include <stdint.h>
#include <cps/cps_ssl_internal.h>
#include <dwc/persist_internal.h>
#include <dwc/dwc_main_internal.h>
#include <dwc/auth_internal.h>
#include <dwc/net_common_internal.h>
#include <dwc/match_internal.h>
#include <dwc/sb_internal.h>
#include <nitrowifi/socl_internal.h>
typedef struct HA HA;
typedef struct Ctx Ctx;
typedef struct ApConnectWork ApConnectWork;
typedef struct HttpReq HttpReq;
"""
    for file, types in [('ap_connect', ('KeyTable', 'HState')), ('ap_connect_control', ('Globals', 'HttpList')),
                        ('nat_negotiate', ('NatGlobals',))]:
        original = (game / f'lib/NitroDWC/src/{file}.c').read_text()
        for name in types:
            definition, = re.findall(rf'typedef struct {name} \{{.*?\}} {name};', original, re.S)
            s += definition + '\n'
    s += socket+'\n'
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
        from native_overlay_link import MachO
        obj = MachO.storage(path)
        data = obj.data
        symbol = next(s for s in obj.symbols() if s['name'] == '_HG_DwcNativeLayout')
        section = obj.sections[symbol['section'] - 1]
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
    for ty, (size, offsets) in DWC_LAYOUTS.items():
        if result[ty]['size'] != size or result[ty]['fields'] != offsets:
            raise ValueError('Unexpected native wireless layout: ' + ty)
    for ty, alignment in [('NetErrorState', 4), ('NetAllocator', 8), ('MatchKeyEntry', 8)]:
        if result[ty]['alignment'] != alignment:
            raise ValueError('Unexpected native alignment: ' + ty)
    for ty, size in [('void *', 8), ('MatchKeyEntry[154]', 3696), ('__typeof__(gDwcGt2Connections)', 256), ('u8[32]', 32)]:
        if result[ty]['size'] != size:
            raise ValueError('Unexpected native size: ' + ty)
    if result['MatchGlobal']['size'] < 32:
        raise ValueError('Incomplete native MatchGlobal')
    return result


DOWNLOAD_ARRAYS = {
    'gNdBase64Alphabet': ('char', 65, 1),
    'gNdApInfoTemplate': ('char', 13, 1),
    'gNdActionList': ('char', 9, 1),
    'gNdActionCount': ('char', 9, 1),
    'gNdActionContents': ('char', 13, 1),
    'gNdPowersOfTen': ('u64', 16, 8),
    'gNhttpDefaultBoundary': ('char', 20, 1),
    'gNhttpFormDataHeader': ('char', 38, 1),
    'gNhttpOctetStreamHeader': ('char', 75, 1),
    'gNhttpDecimalDivisors': ('u32', 9, 4),
}


def http_fields(download, data, state):
    if not download:
        return {label: 'gDwcNetCheckState.' + field for label, field in netcheck_members(state).items()}
    engine = data.storage_members('gNdWork', 52, {
        4: 'hasApInfo', 8: 'token', 12: 'allocFunc', 16: 'url', 24: 'callback',
        28: 'error', 32: 'freeFunc', 36: 'requestId', 40: 'strings',
    })
    socket = state.storage_members('gNhttpWork', 36, {
        4: 'error', 8: 'allocFunc', 12: 'freeFunc', 16: 'currentJob',
        20: 'quit', 28: 'nextJobId', 32: 'jobs',
    })
    return {**{label: 'gNdWork.' + field for label, field in engine.items()},
            **{label: 'gNhttpWork.' + field for label, field in socket.items()}}


def http_source(name, text, fields):
    # The SDK declares interior labels as externs. Only redirect their uses.
    text = re.sub(r'^extern .*$|\bov\d\d_[0-9A-F]{8}\b',
                  lambda match: fields.get(match[0], match[0]), text, flags=re.M)
    if name.startswith('nd-'):
        text = text.replace('"dwc/http_socket_internal.h"', '"nd_internal.h"')
        return text.replace('HttpEngineFileInfo', 'DWCNdFileInfo')
    text = text.replace('errno == 34', 'errno == ERANGE')
    text = text.replace('response.error', 'response.returncode')
    if name == 'wfc-auth-client':
        return text.replace('out->error', 'out->returncode')
    return text.replace('result.error', 'result.returncode')


def generate_dwc_http(sources, destination, assembly, state, binary, *, download, recipes, description):
    """Resolve SDK network work areas and verify constants against the linked overlay."""
    data = SourceLayout.read(assembly)
    raw, labels = data.raw, data.labels
    fields = http_fields(download, data, SourceLayout.read(state))
    catalogue = load_catalogue(SDK_RECIPES)['dwc'] | recipes
    group = 'nd' if download else 'wfc'
    outputs, symbols = {}, set()
    for path in sources:
        output = destination.with_name(path.name)
        if output.resolve() == path.resolve():
            raise ValueError('Generated output must not overwrite source')
        name = group + '-' + path.stem.replace('_', '-')
        outputs[output] = apply_patch_record(name, path.read_text(), catalogue[name],
                                            lambda key, text: http_source(key, text, fields))
        source = re.sub(r'^extern char [^\n]+\n', '', outputs[output], flags=re.M)
        symbols.update(re.findall(r'\b(?:sStr|sFmt)_\w+\b', source))
    const_arrays = DOWNLOAD_ARRAYS if download else {}
    symbols.update(const_arrays)
    lines = [f'/* HTTP constants checked against the {description}. */', '#include <nitro/types.h>']
    for name in sorted(symbols):
        section, start = labels[name]
        if name in const_arrays:
            item_type, count, width = const_arrays[name]
            end = start + count * width
        else:
            item_type, width = 'char', 1
            end = raw[section].index(b'\x00', start) + 1
        values = raw[section][start:end]
        if not values or values not in binary:
            raise ValueError(f'SDK HTTP data absent from {description}: {name}')
        initializer = ', '.join(hex(int.from_bytes(values[i:i + width], 'little'))
                                for i in range(0, len(values), width))
        qualifier = 'const ' if download else ''
        lines.append(f'{qualifier}{item_type} {name}[] = {{{initializer}}};')
    for path, source in outputs.items():
        write_if_changed(path, source)
    write_if_changed(destination, '\n'.join(lines) + '\n')
