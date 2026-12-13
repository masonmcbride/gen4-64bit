import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
def cli_wl_arm7_guest32():
    from pathlib import Path
    from concurrent.futures import ThreadPoolExecutor
    import argparse
    import hashlib
    import json
    import re
    import subprocess

    lower_image = wl_arm7_image_lower_image

    parser = argparse.ArgumentParser()
    parser.add_argument("--game", type=Path, required=True)
    parser.add_argument("--build", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--llvm-bin", type=Path, required=True)
    parser.add_argument("--lowerer", type=Path)
    parser.add_argument("--depfile", type=Path)
    args = parser.parse_args()

    game = args.game.resolve()
    out = args.out.resolve()

    out.mkdir(parents=True, exist_ok=True)
    if args.depfile:
        (out / "complete.stamp").unlink(missing_ok=True)

    sources = sorted(
        list((game / "sub/lib/src").glob("wl_*.c"))
        + list((game / "sub/lib/src").glob("wmsp_*.c"))
    )

    assert sources, "Original ARM7 wireless sources missing"

    includes = [
        args.build / "include",
        game / "sub/include",
        game / "sub/lib/include",
        game / "sub/lib/NitroSDK/include",
        game / "lib/include",
        game / "lib/NitroSDK/include",
        game / "include",
        game / "include/library",
    ]

    flags = [
        "-target", "armv5-apple-darwin",
        "-ffreestanding",
        "-fno-builtin",
        "-fsigned-char",
        "-fno-short-enums",
        "-std=gnu89",
        "-DSDK_ARM7",
        "-DSDK_CODE_ARM",
        "-DSDK_FINALROM",
        "-O0", "-g",
        "-Xclang", "-disable-O0-optnone",
        "-Xclang", "-disable-llvm-passes",
    ]

    flags += [
        "-I" + str(path)
        for path in includes
        if path.is_dir()
    ]



    # Translate only source-proven ARM tail-jump veneers.
    # No arbitrary assembly bodies are removed.
    VENEER = re.compile(
        r"(?m)^[ \t]*asm[ \t]+"
        r"(?P<signature>[^{};]+?)"
        r"\s*\{\s*"
        r"ldr\s+pc\s*,\s*="
        r"(?P<target>[A-Za-z_]\w*)"
        r"\s*;?\s*\}",
    )

    generated_dir = out / "generated"
    generated_dir.mkdir(exist_ok=True)


    def adapt_member(source):
        original = source.read_text()
        aliases = {}
        evidence = []

        def translate(match):
            signature = match["signature"].strip()
            target = match["target"]

            name = re.search(
                r"\b([A-Za-z_]\w*)\s*\(",
                signature
            )

            assert name, signature
            veneer = name[1]

            assert veneer.startswith("__VENEER_"), veneer
            assert veneer != target
            assert veneer not in aliases

            aliases[veneer] = target

            evidence.append({
                "veneer": veneer,
                "target": target,
                "signature": signature,
            })

            # Preserve the ARM32 declaration and identity. Destination types may
            # differ at the C level; a provider must resolve the machine ABI.
            return signature + ";"

        adapted = VENEER.sub(translate, original)

        if not evidence:
            return source, evidence

        generated = generated_dir / source.name

        generated.write_text(
            f'#line 1 "{source}"\n'
            + adapted
        )

        return generated, evidence


    def compile_member(source):
        ir = out / (source.stem + ".ll")
        log = out / (source.stem + ".log")

        ir.unlink(missing_ok=True)

        adapted_source, veneers = adapt_member(source)

        command = [
            str(args.llvm_bin / "clang"),
            *flags,
            "-S",
            "-emit-llvm",
            "-iquote", str(source.parent),
            str(adapted_source),
            *(["-MD", "-MF", str(out / (source.stem + ".d"))] if args.depfile else []),
            "-o", str(ir),
        ]

        process = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )

        log.write_text(process.stdout)

        success = process.returncode == 0 and ir.exists()

        if success:
            content = ir.read_text()
            success = (
                'target datalayout' in content
                and 'target triple' in content
            )

        return {
            "member": source.name,
            "veneers": veneers,
            "sha256": hashlib.sha256(
                source.read_bytes()
            ).hexdigest(),
            "success": success,
            "exit": process.returncode,
            "command": command,
            "generated_sha256": hashlib.sha256(adapted_source.read_bytes()).hexdigest(),
            "diagnostics": [
                line for line in process.stdout.splitlines()
                if "error:" in line
            ][:4],
        }


    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(compile_member, sources))

    for result in results:
        status = "PASS" if result["success"] else "BLOCKED"

        print(f'{status}: {result["member"]}')

        for veneer in result["veneers"]:
            print(f'    VENEER: {veneer["veneer"]} -> {veneer["target"]}')

        for diagnostic in result["diagnostics"]:
            print(f"    {diagnostic}")

    # Keep per-member signatures: the same destination can have distinct original
    # declarations. This is a closure input, never an assertion of ABI admission.
    (out / "veneer-aliases.json").write_text(json.dumps({
        "version": 1,
        "provider_admitted": False,
        "members": {r["member"]: r["veneers"] for r in results if r["veneers"]},
    }, indent=2) + "\n")

    passed = sum(r["success"] for r in results)

    evidence = {
        "stage": "ARM32 LLVM IR frontend",
        "members": len(results),
        "passed": passed,
        "blocked": len(results) - passed,
        "provider_admitted": False,
        "results": results,
    }

    (out / "evidence.json").write_text(
        json.dumps(evidence, indent=2) + "\n"
    )

    print()
    print(f"ARM7 wireless members: {len(results)}")
    print(f"Frontend passed: {passed}")
    print("Translated veneers:", sum(len(r["veneers"]) for r in results))
    print(f"Frontend blocked: {len(results) - passed}")
    print(f"Evidence: {out / 'evidence.json'}")

    if passed == len(results) and args.lowerer:
        for artifact in ("image-evidence.json", "wireless-audit.a"):
            (out / artifact).unlink(missing_ok=True)
        lower_image(game, out, args.llvm_bin.resolve(), args.lowerer.resolve(), results)

    if passed == len(results) and args.depfile:
        from image import incremental_dependency_paths as dependency_paths
        from native_sources import source_batch_publish_dependencies as publish_dependencies
        dependencies = set(sources)
        depfiles = []
        for source in sources:
            depfile = out / (source.stem + ".d")
            depfiles.append(depfile)
            dependencies.update(Path(p).resolve() for p in
                                dependency_paths(depfile.read_text()))
        # Adapted files belong to this producer; only external reads are inputs.
        dependencies = {p for p in dependencies if not p.is_relative_to(out)}
        publish_dependencies(args.depfile, out / "complete.stamp", dependencies)
        for depfile in depfiles:
            depfile.unlink()

    raise SystemExit(0 if passed == len(results) else 1)


import hashlib
import json
import re
import subprocess
import sys as wl_arm7_image_sys

wl_arm7_image_ROOT = Path(__file__).resolve().parents[1]
wl_arm7_image_sys.path[:0] = [str(wl_arm7_image_ROOT / 'compiler/guest32'), str(wl_arm7_image_ROOT / 'cmake')]
from image import original_layout_allocate as wl_arm7_image_allocate
from image import argument_liveness as wl_arm7_image_argument_liveness
from native_data_ir import parse as wl_arm7_image_parse, raw_layout as wl_arm7_image_raw_layout, integer as wl_arm7_image_integer

wl_arm7_image_PREFIX = 'HG_Wl32_'
wl_arm7_runtime_PREFIX = wl_arm7_image_PREFIX
wl_arm7_image_DATA_MEMBERS = ('sub/asm/wireless_rodata.s', 'sub/lib/asm/wmsp_bss.s',
                'sub/asm/rtc_wvr_bss.s')


def wl_arm7_image_lower_image(game, out, llvm, lowerer, members, *, private_storage=False):
    commands = []

    def run(command):
        command = list(map(str, command))
        result = subprocess.run(command, capture_output=True, text=True)
        commands.append(dict(command=command, exit=result.returncode,
                             stdout=result.stdout, stderr=result.stderr))
        (out / 'image-commands.json').write_text(json.dumps(commands, indent=2) + '\n')
        if result.returncode:
            raise RuntimeError(result.stdout + result.stderr)
        return result.stdout

    # Compiler measurements use the actual original translation units. The WL
    # and WMSP reconstructed headers are intentionally not merged into one TU.
    layouts = {}
    for member_name in ('wl_task.c', 'wmsp_system.c'):
        member = next(r for r in members if r['member'] == member_name)
        command = member['command']
        command = command[:-2]  # omit -o and its path
        command = [arg for arg in command if arg not in ('-S', '-emit-llvm')]
        # Layout inspection must not recreate the frontend's temporary depfile.
        if '-MF' in command:
            index = command.index('-MF')
            del command[index:index + 2]
        command = [arg for arg in command if arg != '-MD']
        dump = run([*command, '-Xclang', '-fdump-record-layouts-complete', '-fsyntax-only'])
        (out / (member_name + '.layouts.log')).write_text(dump)
        for block in dump.split('*** Dumping AST Record Layout'):
            name = re.search(r'^\s*0 \| struct (\w+)\s*$', block, re.M)
            size = re.search(r'\[sizeof=(\d+), align=(\d+)\]', block)
            if not name or not size:
                continue
            fields = {}
            for offset, declaration in re.findall(r'^\s*(\d+) \|   (\S[^\n]*)$', block, re.M):
                field = re.search(r'(\w+)$', declaration)
                if field:
                    fields[field[1]] = int(offset)
            layouts[name[1]] = dict(size=int(size[1]), align=int(size[2]), fields=fields)
    for name, size in (('OSContext', 72), ('_OSThread', 164), ('WlWork', 1684),
                       ('WlInitParam', 52), ('WmspWork', 5520), ('WlBssDesc', 64)):
        if layouts[name]['size'] != size:
            raise ValueError('changed original ARM7 layout: ' + name)
    if layouts['_OSThread']['fields']['stackTop'] != 116:
        raise ValueError('changed original ARM7 thread stack offset')
    (out / 'arm32-layouts.json').write_text(json.dumps(layouts, indent=2) + '\n')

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
    for relative in wl_arm7_image_DATA_MEMBERS:
        source = game / relative
        blocks = wl_arm7_image_parse(source)
        raw, labels, refs = wl_arm7_image_raw_layout(blocks)
        anchors = {}
        for name, address in re.findall(
                r'^([A-Za-z_.$][\w.$]*):\s*;\s*0x([0-9A-Fa-f]{8})',
                source.read_text(), re.M):
            if name in labels:
                section, offset = labels[name]
                anchors.setdefault(section, set()).add(int(address, 16) - offset)
        for section, data in raw.items():
            bases = anchors.get(section, set())
            if len(bases) != 1:
                raise ValueError('unproved ARM7 section placement: ' + relative + section)
            base = next(iter(bases))
            if not any(begin <= base and base + len(data) <= end for begin, end in
                       ((0x03800000, 0x03810000), (0x06000000, 0x06020000))):
                raise ValueError('ARM7 data outside original WRAM/loaded wireless image')
            if any(base < old['base'] + len(old['data']) and old['base'] < base + len(data)
                   for old in sections):
                raise ValueError('overlapping ARM7 sections')
            sections.append(dict(source=relative, section=section, base=base,
                                 data=bytearray(data), refs=refs))
            for name, (owner, offset) in labels.items():
                if owner != section:
                    continue
                if name in known:
                    raise ValueError('duplicate ARM7 data identity: ' + name)
                known[name] = base + offset
                placements[name] = dict(offset=base + offset, size=len(data) - offset)
        hashes[relative] = hashlib.sha256(source.read_bytes()).hexdigest()

    # Address-taken entries in original task/command tables must participate in
    # the same guest dispatcher as pointers materialized by the original C.
    for section in sections:
        for (owner, _), (expression, _) in section['refs'].items():
            if owner != section['section']:
                continue
            if expression in functions:
                if not functions[expression]['definition']:
                    raise ValueError('table references an undefined original function: ' + expression)
                functions[expression]['address_taken'] = True
    identities = wl_arm7_image_allocate(functions)
    liveness = wl_arm7_image_argument_liveness(functions)
    codes = [dict(f, address=identities[key], native=wl_arm7_image_PREFIX + f['name'],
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
         '--prefix', wl_arm7_image_PREFIX, '--abi', out / 'abi.json', '--native-ir', out / 'native-abi.ll',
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
        lines.append(f'const uint32_t {wl_arm7_image_PREFIX}address_{name} = {place["offset"]}u;')
    loaders, data_evidence = [], []
    for i, section in enumerate(sections):
        data = section['data']
        relocations = []
        for (owner, offset), (expression, width) in section['refs'].items():
            if owner != section['section']:
                continue
            value = names.get(expression)
            if value is None:
                value = wl_arm7_image_integer(expression, names)
            data[offset:offset + width] = value.to_bytes(width, 'little')
            relocations.append(dict(offset=offset, expression=expression, width=width, value=value))
        name = wl_arm7_image_PREFIX + 'data_' + str(i)
        lines.append(f'static const unsigned char {name}[] = {{' + ','.join(map(str, data)) + '};')
        loaders.append(f'memcpy(g32_resolve(ram,{section["base"]}u,{len(data)}u,0),{name},{len(data)}u);')
        data_evidence.append(dict(source=section['source'], section=section['section'],
                                  address=section['base'], size=len(data),
                                  sha256=hashlib.sha256(data).hexdigest(), relocations=relocations))
    lines.append('void HG_Wl32_LoadOriginalData(void *ram) {\n' + '\n'.join(loaders) + '\n}')
    (out / 'data.c').write_text('\n'.join(lines) + '\n')
    run([llvm / 'clang', '-O2', '-c', out / 'data.c', '-o', out / 'data.o'])
    run([llvm / 'llvm-ar', 'rcsD', out / 'wireless-audit.a', out / 'wireless.o', out / 'data.o'])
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
        if '_' + wl_arm7_image_PREFIX + f['name'] in unresolved
    ]
    (out / 'image-evidence.json').write_text(json.dumps(evidence, indent=2) + '\n')
    print(f'ARM7 image: {evidence["original_definitions"]} original functions lowered; '
          f'{len(resolved)} internal veneers; {len(unresolved)} unresolved imports; NOT ADMITTED')
    return evidence
wl_arm7_runtime_lower_image = wl_arm7_image_lower_image


def wl_arm7_image_check_closure(path):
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

def cli_wl_arm7_image():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check-closure', type=Path, required=True)
    raise SystemExit(wl_arm7_image_check_closure(parser.parse_args().check_closure))


import argparse
import sys as wl_arm7_runtime_sys

wl_arm7_runtime_ROOT=Path(__file__).resolve().parents[1]
wl_arm7_runtime_sys.path[:0]=[str(wl_arm7_runtime_ROOT/'compiler/guest32'),str(wl_arm7_runtime_ROOT/'cmake')]
from image import original_layout_dispatcher as wl_arm7_runtime_dispatcher
from native_data_ir import parse as wl_arm7_runtime_parse, raw_layout as wl_arm7_runtime_raw_layout

wl_arm7_runtime_SERVICES=('OS_thread.c','OS_message.c','OS_mutex.c','OS_alloc.c',
          'to90_arm7_alarm_prefix.c','OS_valarm.c','OS_tick.c','OS_timer.c',
          'OS_interrupt.c','OS_irqTable.c','OS_irqHandler.c','os_alarm_handler.c',
          'os_terminate.c','math_count_population.c')

def wl_arm7_runtime_main():
 p=argparse.ArgumentParser(description=__doc__)
 for name in ('build','llvm-bin','lowerer'):p.add_argument('--'+name,type=Path,required=True)
 a=p.parse_args();build=a.build.resolve();llvm=a.llvm_bin.resolve();game=wl_arm7_runtime_ROOT/'upstream/pokeheartgold'
 parent=build/'wl-arm7-guest32';out=parent/'runtime';out.mkdir(exist_ok=True)
 raw,labels,_=wl_arm7_runtime_raw_layout(wl_arm7_runtime_parse(game/'sub/asm/wireless_rodata.s'))
 masks={}
 def table(name,count):
  section,offset=labels[name];data=raw[section][offset:offset+4*count]
  return [(int.from_bytes(data[i:i+2],'little'),int.from_bytes(data[i+2:i+4],'little')) for i in range(0,len(data),4)]
 for offset,_ in table('macInitRegs',25):masks[offset]=0xffff
 section,offset=labels['macTxRxRegAdrs']
 for i in range(16):masks[int.from_bytes(raw[section][offset+2*i:offset+2*i+2],'little')]=0xffff
 for offset,mask in table('test_reg',27):masks[offset]=mask
 (out/'hw_masks.h').write_text('/* Original MAC init/test writable masks. */\nstatic const uint16_t hg_arm7_reg_mask[0x800]={\n'+''.join(f'[{o//2}]=0x{m:04x},\n' for o,m in sorted(masks.items()))+'};\n')
 evidence=json.loads((parent/'evidence.json').read_text())
 assert evidence['passed']==evidence['members']==85
 members=evidence['results'][:]
 flags=members[0]['command'][1:];flags=flags[:flags.index('-iquote')]
 flags+=['-fdeclspec']
 commands=[]
 def run(cmd):
  r=subprocess.run(list(map(str,cmd)),capture_output=True,text=True)
  commands.append(dict(command=list(map(str,cmd)),status=r.returncode,stdout=r.stdout,stderr=r.stderr))
  (out/'build-commands.json').write_text(json.dumps(commands,indent=2)+'\n')
  if r.returncode:raise RuntimeError(r.stdout+r.stderr)
  return r.stdout
 # These are declaration corrections only. Guest structure definitions stay
 # byte-for-byte original, including the ARM7 context without ARM9 CP state.
 thread=(game/'sub/lib/src/OS_thread.c').read_text()
 private=set(re.findall(r'\bstatic\s+(?:inline\s+)?[\w *]+?\b(\w+)\s*\(',thread))
 vfs=[]
 for rel in ('lib/include/nitro/os/thread.h','lib/include/nitro/os/context.h'):
  source=game/rel;text=source.read_text()
  if rel.endswith('/thread.h'):
   text='\n'.join(line for line in text.splitlines() if not any(re.search(r'\b'+n+r'\(',line) and line.endswith(';') for n in private))+'\n'
  else:
   text=text.replace('BOOL OS_SaveContext(register OSContext *context);','__attribute__((returns_twice)) BOOL OS_SaveContext(register OSContext *context);')
   text=text.replace('void OS_LoadContext(register OSContext *context);','__attribute__((noreturn)) void OS_LoadContext(register OSContext *context);')
  target=out/Path(rel).name;target.write_text(text)
  vfs.append(dict(type='file',name=str(source),**{'external-contents':str(target),'use-external-name':False}))
 overlay=out/'headers.json';overlay.write_text(json.dumps(dict(version=0,roots=vfs)))
 stack=re.search(r'\bStackSize\s+(\d+)\s+(\d+)',(game/'sub/ichneumon_sub.lsf').read_text())
 assert stack
 sys_stack,irq_stack=map(int,stack.groups())
 for name in wl_arm7_runtime_SERVICES:
  source=game/'sub/lib/src'/name;text=source.read_text()
  text=text.replace('(s32)SDK_SYS_STACKSIZE',f'(s32){sys_stack}').replace('(s32)SDK_IRQ_STACKSIZE',f'(s32){irq_stack}')
  if name=='OS_irqHandler.c':
   # CPU exception entry/switching belongs to the existing continuation engine.
   # Retain the original C wait protocol and queue allocation, not a new queue.
   for symbol in ('OS_IrqHandler','OS_IrqHandler_ThreadSwitch'):
    match=re.search(r'asm void '+symbol+r'\([^;{]*\)\s*\{',text)
    if match:
     end=match.end();depth=1
     while depth:depth+=(text[end]=='{')-(text[end]=='}');end+=1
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
  run([a.lowerer,ir,out/'unused.ll','--diagnose',description])
  module=ir.read_text()
  # The existing lowerer coalesces external header inline definitions by
  # source ownership. Preserve that same ownership when linking ARM7 IR first.
  for f in json.loads(description.read_text())['functions']:
   if f['definition'] and not f['local'] and Path(f.get('origin','')).suffix=='.h':
    pattern=r'(?m)^define (?!linkonce_odr)([^\n]*@'+re.escape(f['name'])+r'\()'
    module=re.sub(pattern,r'define linkonce_odr \1',module)
  ir.write_text(module)
  members.append(dict(member=name,command=list(map(str,command)),veneers=[],sha256=hashlib.sha256(source.read_bytes()).hexdigest()))
 for r in evidence['results']:
  target=out/(Path(r['member']).stem+'.ll')
  if not target.exists():target.symlink_to(parent/target.name)
 boot=wl_arm7_runtime_ROOT/'hardware_drivers/wireless/arm7/boot.c';ir=out/'boot.ll'
 cmd=[llvm/'clang',*flags,'-ivfsoverlay',overlay,'-iquote',game/'sub/lib/src',boot,'-o',ir]
 run(cmd);members.append(dict(member='boot.c',command=list(map(str,cmd)),veneers=[],sha256=hashlib.sha256(boot.read_bytes()).hexdigest()))
 wl_arm7_runtime_lower_image(game,out,llvm,a.lowerer.resolve(),members,private_storage=True)
 codes=json.loads((out/'catalog.json').read_text())['codes']
 text,_=wl_arm7_runtime_dispatcher(codes,{f['key'] for f in codes if f['definition']})
 initializers=re.findall(r'^define void @('+wl_arm7_runtime_PREFIX+r'initialize_\d+)\(', (out/'lowered.ll').read_text(),re.M)
 text+='\n'+''.join('extern void '+n+'(void*);\n' for n in initializers)
 text+='void HG_Arm7InitializeGlobals(void *ram){'+''.join(n+'(ram);' for n in initializers)+'}\n'
 (out/'dispatch.c').write_text(text)
 # Aliases are executable branches to existing guest ABI implementations, not
 # declaration-only providers. Original veneers with available C bodies were
 # already emitted by lower_image with checked ARM32 signatures.
 defs={f['name'] for f in codes if f['definition']}
 mapping=json.loads((wl_arm7_runtime_ROOT/'hardware_drivers/wireless/arm7/providers.json').read_text())
 assembly=['.text','.p2align 2']
 aliases={name:target for name,target in mapping.items() if name not in defs}
 for f in codes:
  if not f['definition'] and f['name'] in ('OS_InitContext','OS_SaveContext','OS_LoadContext','OS_DisableInterrupts','OS_RestoreInterrupts','OS_GetProcMode','MIi_CpuCopy32','MIi_CpuClearFast','MI_CpuCopy8','MI_CpuFill8'):
   aliases[f['name']]=f['name']
 for name,target in aliases.items():
  native=('guest32_'+target if target.startswith(('MIi_','MI_Cpu','OS_')) and target in (
    'MIi_CpuClear16','MIi_CpuClear32','MIi_CpuClearFast','MIi_CpuCopy16','MIi_CpuCopy32','MI_CpuCopy8','MI_CpuFill8',
    'OS_InitContext','OS_SaveContext','OS_LoadContext','OS_DisableInterrupts','OS_RestoreInterrupts','OS_GetProcMode')
    else wl_arm7_runtime_PREFIX+target)
  if wl_arm7_runtime_PREFIX+name==native:continue
  assembly+=['.globl _'+wl_arm7_runtime_PREFIX+name,'_'+wl_arm7_runtime_PREFIX+name+':','    b _'+native]
 (out/'aliases.S').write_text('\n'.join(assembly)+'\n')
 print('Original ARM7 OS services compiled and linked; runtime artifacts:',out,flush=True)

def cli_wl_arm7_runtime():
    wl_arm7_runtime_main()



wm_guest32_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(wm_guest32_ROOT / 'compiler/guest32'))
from image import incremental_frontend_flags as wm_guest32_flags

wm_guest32_SOURCE = 'lib/NitroSDK/src/wm_requests.c'
wm_guest32_HEADER = 'lib/include/nitro/wm/wm_internal.h'
wm_guest32_HASHES = {wm_guest32_SOURCE: '224be3a3adef3221a15676f8f54325fbc3b5c0b737155f7221b7b97ef3495c94',
          wm_guest32_HEADER: 'd9385da7eac7429a1de49eb0de810d90e7a8a6d0c0a483a3e9a15df9b38b79b1'}
wm_guest32_TYPES = ('WmMPParam', 'WmStatus', 'WmSystemWork', 'WmParentParam',
         'WmScanParam', 'WmScanExParam', 'WmCommandBuffer',
         'WmConnectRequest', 'WmScanRequest', 'WmScanExRequest', 'WmStartMPRequest')


def wm_guest32_layouts(text):
    result = {}
    for block in text.split('*** Dumping AST Record Layout'):
        name = re.search(r'^\s*0 \| struct (\w+)\s*$', block, re.M)
        size = re.search(r'\[sizeof=(\d+), align=(\d+)\]', block)
        if not name or not size or name[1] not in wm_guest32_TYPES:
            continue
        fields = {}
        for offset, decl in re.findall(r'^\s*(\d+) \|   (\S[^\n]*)$', block, re.M):
            field = re.search(r'(\w+)$', decl)
            if not field:
                raise ValueError('Unreviewed WM field: ' + decl)
            fields[field[1]] = dict(offset=int(offset), declaration=decl)
        result[name[1]] = dict(size=int(size[1]), align=int(size[2]), fields=fields)
    if set(result) != set(wm_guest32_TYPES):
        raise ValueError('Incomplete WM compiler layouts: ' + str(set(wm_guest32_TYPES)-set(result)))
    return result


def wm_guest32_main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('game', 'build', 'out', 'llvm-bin', 'lowerer'):
        parser.add_argument('--'+name, type=Path, required=True)
    a = parser.parse_args()
    game, build, out = a.game.resolve(), a.build.resolve(), a.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    commands = []

    def run(args):
        args = list(map(str, args))
        r = subprocess.run(args, capture_output=True, text=True)
        commands.append(dict(command=args, returncode=r.returncode,
                             stdout=r.stdout, stderr=r.stderr))
        (out/'commands.json').write_text(json.dumps(commands, indent=2)+'\n')
        if r.returncode:
            raise RuntimeError(r.stdout+r.stderr)
        return r.stdout+r.stderr

    texts = {}
    for relative, digest in wm_guest32_HASHES.items():
        data = (game/relative).read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError('Pinned WM source drift: '+relative)
        texts[relative] = data.decode()
    original, header = texts[wm_guest32_SOURCE], texts[wm_guest32_HEADER]
    # Verbatim original declarations in standalone compiler layout probes.
    preamble = ('typedef unsigned char u8; typedef unsigned short u16; '
                'typedef unsigned int u32; typedef void (*WmCallback)(void *);\n')
    for macro in ('WM_API_REQUEST_COUNT', 'WM_PORT_COUNT'):
        match = re.search(r'^#define '+macro+r'\s+(\d+)', header, re.M)
        if not match:
            raise ValueError('WM declaration constant drift: '+macro)
        preamble += '#define '+macro+' '+match[1]+'\n'
    records = {}
    for name in wm_guest32_TYPES:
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
        measured[bits] = wm_guest32_layouts(log)
    arm = measured[32]
    for name, size in zip(wm_guest32_TYPES[-4:], (40, 16, 60, 64)):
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
        for typename in wm_guest32_TYPES:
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
    run([a.llvm_bin/'clang', *wm_guest32_flags(game, build), '-include', game/wm_guest32_SOURCE,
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
    evidence = dict(source_hashes=wm_guest32_HASHES, owner='resident',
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
    for name in wm_guest32_TYPES:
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
    (out/'complete.stamp').write_text(wm_guest32_HASHES[wm_guest32_SOURCE]+'\n')
    print('WM guest32: complete original unit, 29 original definitions; audit only')

def cli_wm_guest32():
    wm_guest32_main()



wm_guest32_providers_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(wm_guest32_providers_ROOT/'compiler/guest32'))
from image import incremental_frontend_flags as wm_guest32_providers_flags
from image import original_layout_allocate as wm_guest32_providers_allocate

wm_guest32_providers_CORE = 'lib/NitroSDK/src/wm_core.c'
wm_guest32_providers_DATA = 'lib/asm/nitro_sdk_data.s'
wm_guest32_providers_HASHES = {wm_guest32_providers_CORE: '2eda06dc03fecfe37b07c2ac89d2b8b11a63973c3a50f32dfbfabcd40a384bed',
          wm_guest32_providers_DATA: '5677a289072e2d843d96b1707a892efb0b78c0ea079585db9a996fd2193df9c7'}


def wm_guest32_providers_main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ('game', 'build', 'out', 'llvm-bin', 'lowerer'):
        p.add_argument('--'+name, type=Path, required=True)
    a = p.parse_args()
    game, build, out = a.game.resolve(), a.build.resolve(), a.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    commands = []

    def run(args):
        r = subprocess.run(list(map(str, args)), capture_output=True, text=True)
        commands.append(dict(command=list(map(str, args)), returncode=r.returncode,
                             stdout=r.stdout, stderr=r.stderr))
        (out/'provider-commands.json').write_text(json.dumps(commands, indent=2)+'\n')
        if r.returncode:
            raise RuntimeError(r.stdout+r.stderr)
        return r.stdout+r.stderr

    for source, digest in wm_guest32_providers_HASHES.items():
        if hashlib.sha256((game/source).read_bytes()).hexdigest() != digest:
            raise ValueError('Pinned WM provider drift: '+source)
    run([a.llvm_bin/'clang', *wm_guest32_providers_flags(game, build), '-MD', '-MF', out/'core.d',
         '-MT', out/'providers.stamp', '-S', '-emit-llvm', game/wm_guest32_providers_CORE, '-o', out/'core.ll'])
    run([a.lowerer, out/'core.ll', out/'unused.ll', '--diagnose', out/'core.json'])
    desc = json.loads((out/'core.json').read_text())
    definitions = {f['key']: f for f in desc['functions'] if f['definition']}
    owned = {key: f for key, f in definitions.items() if f['origin'] == str(game/wm_guest32_providers_CORE)}
    if not owned:
        raise ValueError('Missing original WM core source ownership')
    ids = wm_guest32_providers_allocate(definitions)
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
    assembly = (game/wm_guest32_providers_DATA).read_text()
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
    evidence = dict(source_hashes=wm_guest32_providers_HASHES, owner='resident', admitted=False,
                    definitions={f['name']: dict(native='HG_Wm32_'+f['name'],
                                                 line=f['origin_line'], body_hash=f['body_hash'])
                                 for f in owned.values()},
                    storage=dict(source=wm_guest32_providers_DATA, aliases=storage, total_size=offset,
                                 next_tgid_initial=list(initial), guest_placement=None),
                    callback_catalog='core-catalog.json',
                    unmapped_accesses={'WmClearFifoRecvFlag': 0x027fff96,
                                       'WM_GetAllowedChannel': 0x027ffcfa})
    (out/'providers.json').write_text(json.dumps(evidence, indent=2)+'\n')
    (out/'core-definitions.txt').write_text(run(['nm', '-gU', out/'wm_core.o']))
    (out/'core-imports.txt').write_text(run(['nm', '-u', out/'wm_core.o']))
    (out/'providers.stamp').write_text(wm_guest32_providers_HASHES[wm_guest32_providers_CORE]+'\n')
    print('Compiled all', len(owned), 'original WM-core definitions; platform/storage gate retained')

def cli_wm_guest32_providers():
    wm_guest32_providers_main()



if __name__ == "__main__":
    import sys
    tasks = {'wl_arm7_guest32': 'cli_wl_arm7_guest32', 'wl_arm7_image': 'cli_wl_arm7_image', 'wl_arm7_runtime': 'cli_wl_arm7_runtime', 'wm_guest32': 'cli_wm_guest32', 'wm_guest32_providers': 'cli_wm_guest32_providers'}
    if len(sys.argv)>2 and sys.argv[1]=="--task":
        task=sys.argv[2]
        del sys.argv[1:3]
    else:
        task='wl_arm7_guest32'
    globals()[tasks[task]]()
