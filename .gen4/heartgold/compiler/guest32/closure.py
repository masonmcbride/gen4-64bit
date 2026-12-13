"""Compiler commands for guest providers, native proofs, archives and asset plans."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import re
from image import incremental_run as member_cached_run
member_ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(member_ROOT/'cmake'))
from native_image_graph import parse_manifest as member_parse_manifest, source_record as member_source_record
from native_overlay_link import symbols as member_emitted_symbols


def member_main():
    p=argparse.ArgumentParser(description=__doc__)
    for name in ['game','build','out','llvm-bin','lowerer']:p.add_argument('--'+name,type=Path,required=True)
    p.add_argument('--owner',required=True);p.add_argument('--member',required=True)
    p.add_argument('--catalog',type=Path,help='Shared code and guest storage plan; never creates a second allocation for a planned definition')
    a=p.parse_args();a.game=a.game.resolve();a.build=a.build.resolve();a.out=a.out.resolve();a.out.mkdir(parents=True,exist_ok=True)
    a.llvm_bin=a.llvm_bin.resolve();a.lowerer=a.lowerer.resolve()
    images=member_parse_manifest(a.game/'main.lsf')
    image=images[a.owner]
    if a.member not in image['objects']:p.error('member is not owned by selected original image')
    record=member_source_record(a.game,a.member)
    if record['kind']!='C':p.error('requires complete original C member')
    source=a.game/record['source'];ir=a.out/'guest.ll';native=a.out/'native.ll';obj=a.out/'provider.o'
    from image import incremental_frontend_flags as frontend_flags, incremental_frontend_private_overlay as private_overlay
    flags=frontend_flags(a.game,a.build)
    overlay_flags,overlay_inputs=private_overlay(a.game,a.out,[record])
    flags.extend(overlay_flags)
    input_snapshot={}
    def run(args,outputs,**kw):
        r=member_cached_run(list(map(str,args)),outputs,input_snapshot=input_snapshot,**kw)
        if r.returncode:raise RuntimeError(r.stdout+r.stderr)
    run([a.llvm_bin/'clang',*flags,'-S','-emit-llvm',source,'-o',ir,'-MD','-MF',str(ir)+'.d'],[ir],inputs=[source,*map(Path,overlay_inputs.values())],depfile=str(ir)+'.d')
    shared=json.loads(a.catalog.read_text()) if a.catalog else None
    abi=a.out/'abi.json'
    interface=a.out/'native-abi.ll';interface.write_text('target datalayout = "e-p:64:64"\n')
    desc=a.out/'description.json';subprocess.run([str(a.lowerer),str(ir),str(a.out/'unused.ll'),'--diagnose',str(desc)],check=True,capture_output=True)
    functions=json.loads(desc.read_text())['functions']
    placements={}
    if shared is not None:
        code={f['key']:f for f in shared['codes']}
        for f in functions:
            if not f['definition']:continue
            canonical=code.get(f['key'])
            if not canonical or not canonical['definition'] or any(canonical[k]!=f[k] for k in ('params','return','body_hash')):
                raise ValueError('shared catalog lacks matching original definition: '+f['key'])
        known=dict(shared.get('globals',{}))
        for section in ('assembly_globals','c_globals'):
            for key,value in shared.get(section,{}).items():
                if key in known and known[key]!=value:
                    raise ValueError('conflicting shared storage: '+key)
                known[key]=value
        image_plan=shared.get('images',{}).get(a.owner)
        if image_plan is None and a.owner!='main':
            raise ValueError('shared catalog lacks image owner: '+a.owner)
        for section in ('assembly_globals','c_globals'):
            for key,value in (image_plan or {}).get(section,{}).items():
                if key in known and known[key]!=value:
                    raise ValueError('conflicting image storage: '+key)
                known[key]=value
        for g in json.loads(desc.read_text())['globals']:
            placement=known.get(g['key'],known.get(g['name']))
            if placement is not None:placements[g['name']]=placement
            elif g['definition']:
                raise ValueError('shared catalog lacks defined storage: '+g['key'])
    from image import original_layout_overlay_id_symbols as overlay_id_symbols
    abi.write_text(json.dumps(dict(version=1,calls={},exports={},globals=placements,
        absolute_symbols=overlay_id_symbols(a.game,images))))
    # Use the existing compiler's ODR representation for identical original
    # header inlines, just as image.py does across original image members.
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
    archive=a.out/'provider.a';subprocess.run([str(a.llvm_bin/'llvm-ar'),'rcsD',str(archive),str(obj)],check=True)
    symbols={s:a.member for s in member_emitted_symbols(obj,nm=str(a.llvm_bin/'llvm-nm'))}
    identities={'_guest32_'+f['name']:f['name'] for f in functions if f['definition'] and not f['local']}
    identities.update({'_guest32_address_'+g['name']:g['name'] for g in json.loads(desc.read_text())['globals'] if g['definition'] and not g['local'] and g['name'] in placements})
    imports={'_guest32_'+f['name']:f['name'] for f in functions if not f['definition']}
    imports.update({'_guest32_address_'+g['name']:g['name'] for g in json.loads(desc.read_text())['globals'] if not g['definition']})
    manifest=dict(schema=1,families={Path(a.member).stem:dict(archive=str(archive),sha256=hashlib.sha256(archive.read_bytes()).hexdigest(),
        original_members={a.member:hashlib.sha256(source.read_bytes()).hexdigest()},symbols=symbols,original_identities=identities,import_identities=imports,
        inline_definitions={f['name']:dict(origin=str(Path(f['origin']).relative_to(a.game)),line=f['origin_line'],
            body_hash=f['body_hash'],params=f['params'],result=f['return'],
            header_sha256=hashlib.sha256(Path(f['origin']).read_bytes()).hexdigest()) for f in headers},
        abi_representation='guest32',scope='complete original C member; original data coordinates remain external metadata')})
    (a.out/'providers.json').write_text(json.dumps(manifest,indent=2)+'\n')
    dependencies={source,Path(__file__).resolve(),Path(__file__).with_name('image.py').resolve(),a.game/'main.lsf'}
    dependencies.add(Path(__file__).with_name('image.py').resolve())
    if a.catalog:dependencies.add(a.catalog.resolve())
    dependencies.update(Path(d) for d in input_snapshot if not Path(d).is_relative_to(a.out))
    def escape(path):return str(path).replace('\\','\\\\').replace(' ','\\ ').replace('#','\\#').replace('$','$$')
    (a.out/'provider.d').write_text(escape(archive)+': '+' '.join(map(escape,sorted(dependencies)))+'\n')
    print('PASS complete original provider',a.member,len(identities),'functions')

def member_cli_member():
    member_main()


from image import original_layout_annotated_sections as member_data_annotated_sections, original_layout_verified_sections as member_data_verified_sections
member_data_ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(member_data_ROOT/'cmake'))
from native_data_ir import parse as member_data_parse, raw_layout as member_data_raw_layout, integer as member_data_integer
from native_image_graph import parse_manifest as member_data_parse_manifest, source_record as member_data_source_record
from native_overlay_link import symbols as member_data_symbols


def member_data_main(argv=None, *, snapshot=None):
    p=argparse.ArgumentParser(description=__doc__)
    for name in ('game','out','llvm-bin'):p.add_argument('--'+name,type=Path,required=True)
    p.add_argument('--owner',required=True);p.add_argument('--member',action='append',required=True)
    a=p.parse_args(argv);game=a.game.resolve();out=a.out.resolve();out.mkdir(parents=True,exist_ok=True);llvm=a.llvm_bin.resolve()
    manifest=snapshot['manifest'] if snapshot is not None else member_data_parse_manifest(game/'main.lsf')
    original=manifest[a.owner]['objects'];records=[];known={};spans=[]
    historical=json.loads(Path(__file__).with_name('catalogue.json').read_text())['original_data_layouts']
    for member in a.member:
        if member not in original:p.error('member is not owned by selected original image: '+member)
        r=snapshot['source_records'][member] if snapshot is not None else member_data_source_record(game,member)
        if r['kind']!='assembly':p.error('requires original assembly data member')
        source=game/r['source'];blocks=member_data_parse(source);raw,labels,refs=member_data_raw_layout(blocks)
        placement=member_data_annotated_sections(source.read_text(),raw,labels)
        if r['source'] in historical:
            proof=historical[r['source']]
            if hashlib.sha256(source.read_bytes()).hexdigest()!=proof['source_sha256']:raise ValueError('historical source changed')
            placement.update(member_data_verified_sections(raw,labels,refs,proof))
        for section,data in raw.items():
            if section not in placement:raise ValueError('section lacks original coordinate: '+member+section)
            base=placement[section]['address']
            for start,end in spans:
                if base<end and start<base+len(data):raise ValueError('overlapping data members')
            spans.append((base,base+len(data)))
        for n,(s,o) in labels.items():
            if n in known:raise ValueError('duplicate data definition: '+n)
            known[n]=placement[s]['address']+o
        records.append((r,blocks,raw,labels,refs,placement))
    objects=[];owners={};hashes={};loads=[];placements={}
    for index,(r,blocks,raw,labels,refs,placement) in enumerate(records):
        member=r['object'];source=game/r['source'];hashes[member]=hashlib.sha256(source.read_bytes()).hexdigest()
        lines=['#include <stdint.h>','#include <string.h>','extern void *g32_resolve(void*,uint32_t,uint32_t,uint32_t);']
        for block in blocks:
            n=block.symbol
            if block.public:
                lines.append('const uint32_t guest32_address_'+n+'='+str(known[n])+';')
                s,o=labels[n];placements[n]=dict(offset=known[n],size=len(raw[s])-o)
        for j,(section,data) in enumerate(raw.items()):
            data=bytearray(data)
            for (s,o),(expr,width) in refs.items():
                if s==section:data[o:o+width]=member_data_integer(expr,known).to_bytes(width,'little')
            name='guest32_data_member_'+str(index)+'_'+str(j);loads.append(name+'_load')
            lines.append('static const unsigned char '+name+'[]={'+','.join(map(str,data))+'};')
            lines.append('void '+name+'_load(void *ram){memcpy(g32_resolve(ram,'+str(placement[section]['address'])+','+str(len(data))+',0),'+name+','+str(len(data))+');}')
        work=out/member;work.mkdir(parents=True,exist_ok=True);generated=work/'data.c';obj=work/'data.o';generated.write_text('\n'.join(lines)+'\n')
        subprocess.run([str(llvm/'clang'),'-O2','-c',str(generated),'-o',str(obj)],check=True)
        objects.append(obj)
        for symbol in member_data_symbols(obj,nm=str(llvm/'llvm-nm')):
            if symbol in owners:raise ValueError('duplicate emitted data identity')
            owners[symbol]=member
    archive=out/'provider.a';subprocess.run([str(llvm/'llvm-ar'),'rcsD',str(archive),*map(str,objects)],check=True)
    identities={'_guest32_address_'+n:n for n in placements}
    family=dict(archive=str(archive),sha256=hashlib.sha256(archive.read_bytes()).hexdigest(),original_members=hashes,symbols=owners,original_identities=identities,import_identities={},abi_representation='guest32',scope='complete original data members; explicit loaders require main-image startup integration')
    (out/'providers.json').write_text(json.dumps(dict(schema=1,families={'original-data':family}),indent=2)+'\n')
    (out/'data.json').write_text(json.dumps(dict(globals=placements,loaders=loads,static_end=max(e for s,e in spans),sources=hashes),indent=2)+'\n')
    print('PASS',len(records),'complete original data members;',len(placements),'public guest coordinates')

def member_cli_data():
    member_data_main()


import os
import shutil
import tempfile


def member_archive_main(argv=None, *, coverage=None):
    p = argparse.ArgumentParser()
    p.add_argument("--coverage", type=Path, required=True)
    p.add_argument("--image-dir", type=Path, required=True)
    p.add_argument("--archive", type=Path, required=True)
    p.add_argument("--ar", required=True)
    p.add_argument("--image-name", required=True)
    a = p.parse_args(argv)

    d = coverage if coverage is not None else json.loads(a.coverage.read_text())
    summary = d["summary"]

    if d["image"]["name"] != a.image_name:
        raise SystemExit("Incorrect original image")

    if not summary.get("complete_compilation") or summary.get("issues"):
        raise SystemExit("Guest compilation is incomplete")

    members = d["members"]
    names = [m["object"] for m in members]

    if (names != d["image"]["objects"]
            or len(names) != len(set(names))
            or len(names) != summary["c_total"] + summary["data_total"]):
        raise SystemExit("Original image membership mismatch")

    root = a.image_dir.resolve()
    objects = []

    for m in members:
        complete = (
            m.get("compiled", False)
            if m["kind"] in ("C", "C++")
            else m.get("represented", False)
        )
        if not complete:
            raise SystemExit(f"Incomplete member: {m['object']}")

        obj = (root / m["object"] / "native.o").resolve()
        if (not obj.is_relative_to(root)
                or not obj.is_file()
                or obj.stat().st_size == 0):
            raise SystemExit(f"Invalid object: {m['object']}")

        objects.append(obj)

    a.archive.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(
        prefix="guest32-archive-",
        dir=a.archive.parent,
    ) as temp:
        temp = Path(temp)
        staged = []

        for i, obj in enumerate(objects):
            target = temp / f"member_{i:03d}.o"
            # Archive reads immutable completed objects. Give ar unique member
            # names without publishing another copy of every object's bytes.
            try:
                os.link(obj, target)
            except OSError as error:
                import errno
                if error.errno != errno.EXDEV:
                    raise
                shutil.copyfile(obj, target)
            staged.append(target)

        archive = temp / "image.a"
        subprocess.run(
            [a.ar, "rcsD", str(archive), *map(str, staged)],
            check=True,
        )

        listing = subprocess.run(
            [a.ar, "t", str(archive)],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.splitlines()

        if listing != [obj.name for obj in staged]:
            raise SystemExit("Archive member verification failed")

        if not a.archive.exists() or a.archive.read_bytes() != archive.read_bytes():
            os.replace(archive, a.archive)

    print(f"PASS: {len(objects)} original members archived")
    print(f"Archive: {a.archive}")
    print("Guest ABI interface admission remains separate.")

def member_cli_archive():
    member_archive_main()

import fcntl
import functools
import shlex
import time
from image import incremental_dependency_paths as semantic_slots_dependency_paths

semantic_slots_PRODUCTION_TARGET = r'(?:heartgold_(?:main|overlay_\d+|intro_title)|hg_dwc_status(?:_code)?|hg_dwc_main|hg_ovy0_wifi_code)'


def semantic_slots_digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def semantic_slots_lifetime_provider_sources(source, build, game):
    """Admit the original provider or its exact source-owned native adaptation."""
    providers = {source.resolve()}
    generated = build / 'native' / source.relative_to(game)
    if generated.exists():
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'cmake'))
        from native_sources import adapt
        expected = ('#line 1 ' + json.dumps(str(source), ensure_ascii=False) + '\n'
                    + adapt(source.relative_to(game).as_posix(), source.read_text(), game))
        if generated.read_text() != expected:
            raise ValueError('lifetime provider adaptation differs from declared source: ' + str(generated))
        providers.add(generated.resolve())
    return providers


def semantic_slots_write(path, content):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists() or path.read_text() != content:
        temp = path.with_suffix(path.suffix + '.pending')
        temp.write_text(content)
        temp.replace(path)



def semantic_slots_approval_text(row):
    """The exact per-object input selected by the mandatory global analysis."""
    fields=('key','source','directory','ir','ir_sha256','transformed','native_ir','native_sha256','codegen_inputs')
    data={k:row[k] for k in fields if k in row}
    if 'command_flags' in row:
        flags,source=row['command_flags'],row['command_source']
    else:
        flags,source,_=semantic_slots_canonical(row['command'])
    data.update(native_approval_version=1,command_flags=flags,command_source=source)
    return json.dumps(data,sort_keys=True)+'\n'

def semantic_slots_approval_path(registry_path,command):
    _,source,output=semantic_slots_canonical(command)
    target=re.search(r'CMakeFiles/('+semantic_slots_PRODUCTION_TARGET+r')\.dir/',output or '')
    if not target:return None
    member=hashlib.sha256((target[1]+'|'+os.path.abspath(source)).encode()).hexdigest()
    return registry_path.parent/'members'/member/'codegen.json'

def semantic_slots_ensure_approval(registry_path,path=None):
    # Make's missing-output rule restores metadata from the current successful
    # census, never from an object or a historical compilation checkpoint.
    registry=json.loads(registry_path.read_text())
    if path is None:
        for row in registry.values():
            semantic_slots_write(Path(row['ir']).with_name('codegen.json'),semantic_slots_approval_text(row))
    else:
        matches=[r for r in registry.values() if Path(r['ir']).parent==path.parent]
        if len(matches)!=1:raise RuntimeError('no unique current IR approval: '+str(path))
        semantic_slots_write(path,semantic_slots_approval_text(matches[0]))

def semantic_slots_replace_if_changed(pending,path):
    if path.exists() and path.read_bytes()==pending.read_bytes():pending.unlink()
    else:pending.replace(path)


def semantic_slots_publish_approvals(out,rows):
    ownership=out/'approval-outputs.json'
    active_approvals={Path(row['ir']).with_name('codegen.json') for row in rows}
    previous=set(map(Path,json.loads(ownership.read_text()))) if ownership.exists() else set()
    registry=out/'registry.json'
    if registry.exists():
        previous.update(Path(row['ir']).with_name('codegen.json')
                        for row in json.loads(registry.read_text()).values())
    if any(path.parent.parent!=out/'members' or path.name!='codegen.json'
           for path in previous|active_approvals):
        raise ValueError('Approval output outside declared members directory')
    # Journal all possible writes before publishing any of them, so a failed
    # attempt can be cleaned on retry without searching the members directory.
    semantic_slots_write(ownership,json.dumps(sorted(map(str,previous|active_approvals)))+'\n')
    invalidated_objects = 0
    for row in rows:
        output=row['command_output'] if 'command_output' in row else semantic_slots_canonical(row['command'])[2]
        obj = Path(row['directory']) / output
        depfile = Path(str(obj) + '.d')
        approval=Path(row['ir']).with_name('codegen.json')
        text=semantic_slots_approval_text(row)
        row_changed=not approval.exists() or approval.read_text()!=text
        semantic_slots_write(approval,text)
        # Ninja imports GCC depfiles into .ninja_deps and may remove the
        # original .d file. Its absence does not invalidate a compiled object.
        # Invalidate only when the approved codegen identity actually changes.
        # The codegen launcher records approval and IR dependencies for Ninja.
        if row_changed:
            if obj.exists():
                invalidated_objects += 1
            obj.unlink(missing_ok=True)
    for stale in previous-active_approvals:
        stale.unlink(missing_ok=True)
    semantic_slots_write(ownership,json.dumps(sorted(map(str,active_approvals)))+'\n')
    return invalidated_objects


def semantic_slots_canonical(command):
    result = []
    source = None
    output = None
    i = 0
    while i < len(command):
        arg = command[i]
        if arg in ('-o', '-MF', '-MT', '-MQ'):
            if arg == '-o':
                output = command[i + 1]
            i += 2
        elif arg in ('-c', '-MD', '-MMD', '-MP'):
            i += 1
        elif arg.endswith(('.c', '.cpp', '.cc')) and not arg.startswith('-'):
            source = arg
            i += 1
        else:
            result.append(arg)
            i += 1
    if source is None:
        raise ValueError('production compiler command lacks a source input')
    return result, source, output


def semantic_slots_identity(command):
    flags, source, _ = semantic_slots_canonical(command)
    return hashlib.sha256(json.dumps([flags, source]).encode()).hexdigest()


def semantic_slots_codegen(command, ir):
    flags, _, output = semantic_slots_canonical(command)
    # Preprocessor and language flags have already been applied to the exact
    # original input. Keep target, optimization and instrumentation for codegen.
    args = [flags[0]]
    i = 1
    while i < len(flags):
        flag = flags[i]
        if flag in ('-arch', '-isysroot', '-target'):
            args += flags[i:i+2]
            i += 2
        elif flag in ('-fPIC', '-fpic', '-fPIE', '-fpie', '-fno-pic', '-fno-pie'):
            args.append(flag)
            i += 1
        elif flag.startswith(('-O', '-g', '-fsanitize=', '-fno-sanitize=',
                              '-mmacosx-version-min=', '-fstack-protector')):
            args.append(flag)
            i += 1
        else:
            i += 1
    return [*args, '-c', str(ir), '-o', output]


def semantic_slots_census(build, lowerer):
    # Object launchers also import this module, once per production TU. Load
    # the census scheduler only when running the whole-program pass.
    from concurrent.futures import ThreadPoolExecutor
    started = time.perf_counter()
    phases = {}
    member_profiles = {}
    build = build.resolve()
    out = build / 'semantic-slots'
    out.mkdir(parents=True, exist_ok=True)
    lowerer_hash = semantic_slots_digest(lowerer)
    db = json.loads((build / 'compile_commands.json').read_text())
    selected = []
    for entry in db:
        command = entry.get('arguments') or shlex.split(entry['command'])
        if not re.search(r'CMakeFiles/' + semantic_slots_PRODUCTION_TARGET + r'\.dir/', ' '.join(command)):
            continue
        if Path(entry['file']).suffix not in ('.c', '.cpp', '.cc'):
            continue
        selected.append((entry, command, semantic_slots_canonical(command)))
    if not selected:
        raise ValueError('no participating production translation units')
    from image import incremental_source_compiler_PrefixSession as PrefixSession, incremental_source_compiler_compiler_workers as compiler_workers
    from image import incremental_InputEpoch as InputEpoch
    input_epoch = InputEpoch()
    prefixes = PrefixSession(build/'compiler-prefixes/native',
        [(facts[0],facts[1],entry['directory']) for entry,command,facts in selected], input_epoch=input_epoch)
    dependency_hashes = {}
    # Header identity is shared across translation units. Resolve each spelling
    # once per census, while retaining the exact same symlink-aware operation.
    # The cache is process-local; no prior build's filesystem identity is trusted.
    @functools.lru_cache(maxsize=None)
    def resolve_dependency(directory, path):
        return str(input_epoch.resolve(Path(directory) / path))
    # Hashes are shared across TU receipts. Source content, not timestamps alone,
    # determines reuse. Each successful compiler depfile defines its input set.
    def fingerprint(paths):
        result = {}
        for path in paths:
            # Most dependencies are shared headers already fingerprinted by
            # another TU. Do not construct a Path for each cache hit.
            if path not in dependency_hashes:
                dependency_hashes[path] = input_epoch.fingerprint(path)
            result[path] = dependency_hashes[path]
        return result
    frontends = {}
    compiler_inputs = {}
    for _, command, facts in selected:
        compiler = facts[0][0]
        if compiler in frontends:
            continue
        version = subprocess.check_output([compiler, '--version'], text=True)
        installed = re.search(r'^InstalledDir:\s*(.+)$', version, re.M)
        if not installed:
            raise ValueError('configured compiler lacks an InstalledDir identity')
        binary = str((Path(installed[1]) / 'clang').resolve())
        fingerprint([binary])
        frontends[compiler] = dict(version=version, binary=binary,
                                   sha256=dependency_hashes[binary])
        compiler_inputs[compiler]={compiler:semantic_slots_digest(compiler),binary:dependency_hashes[binary]}
    launcher=build/'guest32-compiler/native-object-launcher'
    if launcher.is_file():
        launcher_inputs=fingerprint([str(launcher)])
        for inputs in compiler_inputs.values():inputs.update(launcher_inputs)
    from image import incremental_source_compiler_contract as source_contract, incremental_source_compiler_run as run_source_batch, incremental_source_compiler_split_trace as split_source_trace
    source_tool=build/'guest32-compiler/guest32-codegen'
    source_declaration,shared_inputs=source_contract(source_tool)
    linked_compiler=source_declaration.get('compiler')
    shared_compilers={compiler for compiler in frontends if linked_compiler
                      and Path(compiler).resolve()==Path(linked_compiler).resolve()}
    if shared_compilers:
        producer_inputs=fingerprint(list(map(str,shared_inputs)))
        for compiler in shared_compilers:frontends[compiler]['producer']=producer_inputs
    def prepare_native(row):
        member_started = time.perf_counter()
        entry, command, (original_flags,source,output) = row
        key=hashlib.sha256(json.dumps([original_flags,source]).encode()).hexdigest()
        target = re.search(r'CMakeFiles/(' + semantic_slots_PRODUCTION_TARGET + r')\.dir/', ' '.join(command))[1]
        member = hashlib.sha256((target + '|' + os.path.abspath(entry['file'])).encode()).hexdigest()
        directory = out / 'members' / member
        directory.mkdir(parents=True, exist_ok=True)
        ir = directory / 'original.bc'
        dep = directory / 'original.d'
        receipt = directory / 'receipt.json'
        flags=list(original_flags)
        prefix_started = time.perf_counter()
        flags, prefix_inputs = prefixes.apply(flags, source, entry['directory'])
        prefix_seconds = time.perf_counter()-prefix_started
        pending_ir = directory / 'original.pending.bc'
        # Preserve frontend optimization/debug settings (including predefined
        # macros). Disable LLVM passes, not source-language compilation modes.
        # This bitcode is also the input to ordinary production object codegen.
        cmd = [*flags, '-Xclang', '-disable-O0-optnone',
               '-Xclang', '-disable-llvm-passes', '-c', '-emit-llvm', source,
               '-ftime-trace=' + str(directory / 'frontend-time-trace.json'),
               '-ftime-trace-granularity=1000',
               '-MD', '-MF', str(dep), '-MT', str(ir), '-o', str(pending_ir)]
        env = {k: os.environ.get(k) for k in ('SDKROOT', 'CPATH', 'C_INCLUDE_PATH', 'CPLUS_INCLUDE_PATH', 'MACOSX_DEPLOYMENT_TARGET')}
        old = json.loads(receipt.read_text()) if receipt.exists() else None
        valid = False
        reason = 'missing_receipt_or_ir'
        if old and ir.exists():
            try:
                checks = (
                    ('command', lambda: old['command'] == cmd),
                    ('environment', lambda: old['environment'] == env),
                    ('frontend', lambda: old.get('frontend') == frontends[flags[0]]),
                    ('prefix_inputs', lambda: set(prefix_inputs) <= set(old['inputs'])),
                    ('inputs', lambda: old['inputs'] == fingerprint(old['inputs'])),
                    ('ir_content', lambda: old['ir_sha256'] == semantic_slots_digest(ir)),
                )
                valid = True
                for name, check in checks:
                    if not check():
                        valid = False
                        reason = name
                        break
            except FileNotFoundError:
                reason = 'missing_input'
                valid = False
        checked = time.perf_counter()
        def complete(result=None, action_seconds=0.0, pooled=False):
            finish_started=time.perf_counter()
            dependency_seconds=receipt_seconds=0.0
            dependency_count = 0
            if not valid:
                p = result
                if p is None:raise RuntimeError('missing source compilation result: '+source)
                (directory / 'frontend.log').write_text(p.stdout + p.stderr)
                if p.returncode:
                    raise RuntimeError('production IR census failed: ' + source + '\n' + p.stderr[-4000:])
                rewritten_paths=None
                if prefix_inputs:
                    rewritten_paths=prefixes.rewrite_dependencies(dep, prefix_inputs, entry['directory'])
                semantic_slots_replace_if_changed(pending_ir,ir)
                dependency_started = time.perf_counter()
                paths = rewritten_paths if rewritten_paths is not None else semantic_slots_dependency_paths(dep.read_text())
                paths = [resolve_dependency(entry['directory'], p) for p in paths]
                paths += [resolve_dependency(entry['directory'], flags[0])]
                paths += [frontends[flags[0]]['binary']]
                if pooled:paths += list(map(str,shared_inputs))
                dependency_count = len(paths)
                dependency_seconds = time.perf_counter()-dependency_started
                receipt_started = time.perf_counter()
                receipt_inputs=fingerprint(paths)
                semantic_slots_write(receipt, json.dumps(dict(command=cmd, environment=env,
                    frontend=frontends[flags[0]], inputs=receipt_inputs,
                    ir_sha256=semantic_slots_digest(ir)), sort_keys=True))
                receipt_seconds = time.perf_counter()-receipt_started
            member_profiles[key] = dict(source=source, reused=valid,
                prefix_preparation_seconds=prefix_seconds,
                miss_reason=None if valid else reason,
                environment_changes={name: dict(previous=old['environment'].get(name), current=value)
                    for name, value in env.items()
                    if old and old.get('environment', {}).get(name) != value},
                frontend_trace=str(directory / 'frontend-time-trace.json'),
                compiler_process_seconds=0.0 if pooled else action_seconds,
                compiler_action_seconds=action_seconds if pooled else 0.0,
                execution_kind="persistent_frontend" if pooled else "compiler_process",
                dependency_resolution_seconds=dependency_seconds,
                dependency_count=dependency_count,
                fingerprint_and_receipt_seconds=receipt_seconds,
                validation_seconds=max(0.0, checked-member_started-prefix_seconds),
                emission_seconds=action_seconds+time.perf_counter()-finish_started,
                wall_seconds=checked-member_started+action_seconds+time.perf_counter()-finish_started,
                timing_scope="Per-member active costs; inclusive cohort/driver time is in frontend-batch-profile.json")
            return dict(key=key, source=source, ir=str(ir), command=command,
                        command_flags=original_flags,command_source=source,command_output=output,
                        directory=entry['directory'], inputs=sorted(old['inputs'] if valid else receipt_inputs),
                        codegen_inputs=compiler_inputs[flags[0]])
        request=dict(flags=[*flags,'-Xclang','-disable-O0-optnone','-Xclang','-disable-llvm-passes'],
            source=source,output=str(pending_ir),depfile=str(dep),dep_target=str(ir),format='bc',
            trace=str(directory/'frontend-time-trace.json'))
        return dict(valid=valid,command=cmd,directory=entry['directory'],
            request=request,pooled=flags[0] in shared_compilers,complete=complete)
    phases['setup_seconds'] = time.perf_counter()-started
    phase_started = time.perf_counter()
    workers=compiler_workers()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        prepared=list(pool.map(prepare_native,selected))
    preparation_seconds=time.perf_counter()-phase_started
    pending=[job for job in prepared if not job['valid'] and job['pooled']]
    records={};batch_profile=dict(jobs=0,compiler_batch_seconds=0.0,driver_expansions=0)
    trace_publication_seconds=0.0
    if pending:
        directories={job['directory'] for job in pending}
        if len(directories)!=1:raise ValueError('source cohort requires one compilation directory')
        records_list,batch_profile=run_source_batch([j['request'] for j in pending],out/'frontend-batch',
            source_tool,workers=workers,directory=next(iter(directories)),trace=True)
        records={r['output']:r for r in records_list}
        trace_started=time.perf_counter()
        split_source_trace(batch_profile['trace'],[j['request'] for j in pending])
        trace_publication_seconds=time.perf_counter()-trace_started
    def finish_native(job):
        if job['valid']:
            trace=Path(job['request']['trace'])
            if not trace.exists():semantic_slots_write(trace,json.dumps(dict(traceEvents=[],reused=True,source=job['request']['source'])))
            return job['complete'](pooled=job['pooled'])
        if job['pooled']:
            record=records[job['request']['output']]
            result=subprocess.CompletedProcess(job['command'],0,'',record['stderr'])
            return job['complete'](result,record['seconds'],True)
        started_action=time.perf_counter()
        result=subprocess.run(job['command'],cwd=job['directory'],capture_output=True,text=True)
        return job['complete'](result,time.perf_counter()-started_action)
    publication_started=time.perf_counter()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        rows=list(pool.map(finish_native,prepared))
    publication_seconds=time.perf_counter()-publication_started
    batch_profile.update(compiled=len(pending),reused=sum(j['valid'] for j in prepared),
        external_compiler_actions=sum(not j['valid'] and not j['pooled'] for j in prepared))
    verification_started=time.perf_counter()
    prefixes.verify()
    prefixes.report(out/'prefix-profile.json')
    batch_profile.update(preparation_seconds=preparation_seconds,
        trace_publication_seconds=trace_publication_seconds,
        receipt_publication_seconds=publication_seconds,
        final_verification_seconds=time.perf_counter()-verification_started,
        timing_scope='Sequential components of the inclusive IR census; preparation includes fresh header prefixes.')
    semantic_slots_write(out/'frontend-batch-profile.json',json.dumps(batch_profile,indent=2)+'\n')
    phases['ir_census_seconds'] = time.perf_counter()-phase_started
    phase_started = time.perf_counter()
    manifest = out / 'inputs.json'
    contracts = Path(__file__).with_name('catalogue.json')
    boundaries = json.loads(contracts.read_text())['semantic_slot_lifetimes']['boundaries']
    game = Path(__file__).resolve().parents[2] / 'upstream/pokeheartgold'
    census_sources={input_epoch.resolve(row['source']) for row in rows}
    for boundary in boundaries:
        source = game / boundary['owner']
        if boundary['effect'] != 'release' or semantic_slots_digest(source) != boundary['source_sha256']:
            raise ValueError('original lifetime boundary requires renewed source proof: ' + str(source))
        if not semantic_slots_lifetime_provider_sources(source, build, game).intersection(census_sources):
            raise ValueError('lifetime provider is outside the original production census: ' + str(source))
    from image import original_layout_registered_tables as registered_tables
    native_tables, table_obligations = registered_tables(game, semantic_slots_digest)
    resource_contracts = Path(__file__).with_name('catalogue.json')
    resources = json.loads(resource_contracts.read_text())['native_resource_contracts']
    for relative, expected in resources.get('evidence_inputs',{}).items():
        if semantic_slots_digest(game/relative)!=expected:
            raise ValueError('resource service semantics require renewed original proof: '+relative)
    effects = list(resources['observations'])
    resource_owners = []
    for owner in resources['owners']+resources.get('fusion_owners',[]):
        source = game/owner['source']
        if semantic_slots_digest(source) != owner['source_sha256']:
            raise ValueError('resource event owner requires renewed source proof: '+str(source))
        providers = semantic_slots_lifetime_provider_sources(source, build, game)
        selected = [r for r in rows if input_epoch.resolve(r['source']) in providers]
        if not selected:
            raise ValueError('resource event provider is outside production census: '+str(source))
        resource_owners.append(dict(source=str(source), source_sha256=semantic_slots_digest(source),
                                    modules=[r['ir'] for r in selected]))
        effects.extend(owner.get('events',[]))
    semantic_slots_write(manifest, json.dumps(dict(modules=[row['ir'] for row in rows], lifetimes=boundaries,
                                   native_tables=native_tables, resource_effects=effects,
                                   resource_fusions=resources.get('fusions',[]),
                                   allocation_contracts=resources.get('allocations',[])), indent=2))
    pending = out / 'plan.pending.json'
    phases['lifetime_validation_seconds'] = time.perf_counter()-phase_started
    phase_started = time.perf_counter()
    ir_hashes = {row['ir']: semantic_slots_digest(row['ir']) for row in rows}
    analysis_inputs = dict(compiler_sha256=lowerer_hash,
        manifest_sha256=semantic_slots_digest(manifest), ir_sha256=ir_hashes)
    analysis_receipt = out / 'analysis-receipt.json'
    analysis_reused = False
    if analysis_receipt.exists() and pending.exists():
        previous = json.loads(analysis_receipt.read_text())
        analysis_reused = (previous.get('inputs') == analysis_inputs
                           and previous.get('output_sha256') == semantic_slots_digest(pending))
    if not analysis_reused:
        subprocess.run([str(lowerer), '--semantic-slots', 'analyze', str(manifest), str(pending)], check=True)
        semantic_slots_write(analysis_receipt, json.dumps(dict(inputs=analysis_inputs,
            output_sha256=semantic_slots_digest(pending)), sort_keys=True) + '\n')
    phases['whole_program_analysis_seconds'] = time.perf_counter()-phase_started
    phase_started = time.perf_counter()
    if semantic_slots_digest(lowerer) != lowerer_hash:
        raise RuntimeError('compiler changed during semantic-slot census; rebuild required')
    plan = json.loads(pending.read_text())
    plan['input_sha256'] = ir_hashes
    plan['compiler_sha256'] = lowerer_hash
    plan['frontends'] = frontends
    plan['translation_units'] = len(rows)
    plan['native_table_obligations'] = table_obligations
    plan['resource_owners'] = resource_owners
    # A source-owned lifecycle summary must be proved in the selected provider,
    # never by a same-named function in an unrelated image.
    for owner, evidence in zip(resources['owners'], resource_owners):
        for effect in owner['events']:
            if 'cancel_before_destroy' not in effect:
                continue
            proofs = [s for s in plan['resource_sites']
                      if s['function']==effect['function'] and s.get('effect')=='cancel-before-destroy'
                      and s['module'] in evidence['modules'] and s['status']=='validated']
            if len(proofs)!=1:
                raise ValueError('resource summary lacks unique selected provider proof: '+effect['function'])
    getter_modules = {m for o in resource_owners[len(resources['owners']):] for m in o['modules']}
    for fusion in resources.get('fusions',[]):
        providers = [r for r in plan['resource_providers'] if r['function']==fusion['get']
                     and r['module'] in getter_modules]
        loader = plan['signatures'].get(fusion['load'])
        expected = [True if i=='output' else loader['pointer_args'][i]
                    for i in fusion['arguments']] if loader else None
        if (len(providers)!=1 or not providers[0]['pointer_return']
                or providers[0]['pointer_args']!=expected):
            raise ValueError('retained getter lacks source-owned native ABI proof: '+fusion['get'])
    eliminated = {(s['module'],s['function'],s['instruction']) for s in plan['native_sites']
                  if s['rule']=='R6' and s['status']=='transformed'}
    for site in plan['resource_sites']:
        if (site['module'],site['function'],site['instruction']) in eliminated:
            site['status']='eliminated'
            site['reason']='raw unpack replaced by admitted retained-native getter; see native_sites proof'
    semantic_slots_write(out / 'plan.json', json.dumps(plan, indent=2, sort_keys=True) + '\n')
    affected = set(plan['affected_modules'])
    registry = {}
    for row in rows:
        row['ir_sha256'] = ir_hashes[row['ir']]
        row['transformed'] = row['ir'] in affected
        if row['transformed']:
            native = Path(row['ir']).with_name('promoted.ll')
            pending_native = native.with_name('promoted.pending.ll')
            subprocess.run([str(lowerer), '--semantic-slots', 'apply', str(out / 'plan.json'), row['ir'], str(pending_native)], check=True)
            semantic_slots_replace_if_changed(pending_native,native)
            row['native_ir'] = str(native)
            row['native_sha256'] = semantic_slots_digest(native)
        registry[row['key']] = row
    if semantic_slots_digest(lowerer) != lowerer_hash:
        raise RuntimeError('compiler changed during pointer-slot application; rebuild required')
    registry_text = json.dumps(registry, indent=2, sort_keys=True) + '\n'
    registry_path = out / 'registry.json'
    changed = not registry_path.exists() or registry_path.read_text() != registry_text
    invalidated_objects = semantic_slots_publish_approvals(out,rows)
    semantic_slots_write(registry_path, registry_text)
    table_dependencies = {str(game/p) for t in native_tables for p in t['inputs']}
    table_dependencies.update(str(game/o['source']) for o in resources['owners']+resources.get('fusion_owners',[]))
    table_dependencies.update(str(game/p) for p in resources.get('evidence_inputs',{}))
    dependencies = sorted({p for row in rows for p in row['inputs']} | {str(contracts)}
                          | table_dependencies
                          | {str(resource_contracts),str(Path(__file__).parents[2]/'cmake/data/catalogue.json.gz')})
    def escape(path):
        return str(path).replace('\\', '\\\\').replace(' ', '\\ ').replace('#', '\\#').replace('$', '$$')
    semantic_slots_write(out / 'census.d', escape(out / 'complete.stamp') + ': ' + ' '.join(map(escape, dependencies)) + '\n')
    semantic_slots_write(out / 'complete.stamp', semantic_slots_digest(out / 'plan.json') + '\n' + semantic_slots_digest(out / 'registry.json') + '\n')
    (out / 'complete.stamp').touch()
    phases['application_and_outputs_seconds'] = time.perf_counter()-phase_started
    misses = {}
    for profile in member_profiles.values():
        if not profile['reused']:
            reason = profile['miss_reason']
            misses[reason] = misses.get(reason, 0) + 1
    reused = sum(profile['reused'] for profile in member_profiles.values())
    # Timing data must stay outside registry/receipts: changing measurements
    # must never invalidate otherwise identical production objects.
    semantic_slots_write(out / 'profile.json', json.dumps(dict(phases=phases,
        total_seconds=time.perf_counter()-started,
        translation_units=len(rows), reused=reused, compiled=len(rows)-reused,
        miss_reasons=misses, analysis_reused=analysis_reused,
        dependency_path_cache=dict(resolve_dependency.cache_info()._asdict()),
        analyzer_profile=str(pending) + '.profile.json', registry_changed=changed,
        invalidated_objects=invalidated_objects,
        members=sorted(member_profiles.values(), key=lambda p: p['wall_seconds'], reverse=True)),
        indent=2) + '\n')
    print('ABI profile: IR %.1fs (%d reused / %d compiled); analysis %.1fs (%s); outputs %.1fs; %d objects invalidated' %
          (phases['ir_census_seconds'], reused, len(rows)-reused,
           phases['whole_program_analysis_seconds'], 'reused' if analysis_reused else 'computed',
           phases['application_and_outputs_seconds'], invalidated_objects))
    print('semantic pointer slots: %d production TUs, %d transformed, %d admitted fields' %
          (len(rows), sum(r['transformed'] for r in rows), len(plan['slots'])))


def semantic_slots_launch(registry_path, command):
    approval=semantic_slots_approval_path(registry_path,command)
    if approval is not None:
        if not approval.exists():raise RuntimeError('production IR approval missing; run build.sh: '+str(approval))
        row=json.loads(approval.read_text())
        if row.get('key')!=semantic_slots_identity(command):
            raise RuntimeError('changed production command requires a fresh semantic-slot census: '+row['source'])
    else:
        # Non-production compiler fixtures keep the existing registry interface.
        registry = json.loads(registry_path.read_text())
        row = registry.get(semantic_slots_identity(command))
    if row is None:
        _, source, _ = semantic_slots_canonical(command)
        if any(r['source'] == source for r in registry.values()):
            raise RuntimeError('changed production command requires a fresh semantic-slot census: ' + source)
        return subprocess.call(command)
    ir = row['native_ir'] if row['transformed'] else row['ir']
    expected_hash = row['native_sha256'] if row['transformed'] else row['ir_sha256']
    if semantic_slots_digest(ir) != expected_hash:
        raise RuntimeError('production IR receipt changed: ' + ir)
    result = subprocess.call(semantic_slots_codegen(command, ir))
    if result == 0 and '-MF' in command:
        # This dependency belongs to this object, not to its shared source.
        # Transformed IR codegen does not emit the original header depfile.
        depfile = Path(command[command.index('-MF') + 1])
        _, _, output = semantic_slots_canonical(command)
        def escape(path):
            return str(path).replace('\\', '\\\\').replace(' ', '\\ ').replace('#', '\\#').replace('$', '$$')
        # Header/source changes first refresh the mandatory census. An object
        # consumes only its approved IR; unrelated global facts cannot stale it.
        dependencies = ([approval,Path(ir),*map(Path,row.get('codegen_inputs',{}))] if approval is not None else
                        [registry_path,registry_path.with_name('plan.json'),*row.get('inputs',[])])
        depfile.write_text(escape(output) + ': ' + ' '.join(map(escape, dependencies)) + '\n')
    if result == 0 and row['transformed']:
        _, _, output = semantic_slots_canonical(command)
        semantic_slots_write(str(output) + '.semantic-slot.json', json.dumps(dict(
            source=row['source'], native_ir=row['native_ir'],
            native_sha256=row['native_sha256'], object_sha256=semantic_slots_digest(output),
            **({'approval_sha256':semantic_slots_digest(approval)} if approval is not None else
               {'registry_sha256':semantic_slots_digest(registry_path)})), sort_keys=True) + '\n')
    return result

def semantic_slots_cli_semantic_slots():
    if len(sys.argv) in (3,4) and sys.argv[1]=='ensure':
        semantic_slots_ensure_approval(Path(sys.argv[2]),Path(sys.argv[3]) if len(sys.argv)==4 else None);sys.exit(0)
    if len(sys.argv) > 1 and sys.argv[1] == 'launch':
        sys.exit(semantic_slots_launch(Path(sys.argv[2]), sys.argv[3:]))
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--build', type=Path, required=True)
    parser.add_argument('--lowerer', type=Path, required=True)
    args = parser.parse_args()
    lock = args.build.resolve() / 'semantic-slots/census.lock'
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open('a') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        semantic_slots_census(args.build, args.lowerer)


from collections import Counter


@functools.lru_cache(None)
def semantic_slots_semantic_report_digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


@functools.lru_cache(None)
def semantic_slots_semantic_report_symbols(path):
    rows=[line.split() for line in subprocess.check_output(['nm',str(path)],text=True).splitlines()]
    return ({p[-1] for p in rows if len(p)>=2},
            {p[-1] for p in rows if len(p)>=2 and p[-2]!='U'})


@functools.lru_cache(None)
def semantic_slots_semantic_report_direct_outputs(build, node):
    query=subprocess.check_output(['ninja','-C',str(build),'-t','query',node],text=True)
    after=False;outputs=[]
    for line in query.splitlines():
        if line.strip()=='outputs:':
            after=True
            continue
        if after:
            path=Path(line.strip())
            path=path if path.is_absolute() else build/path
            if path.exists() and path.is_relative_to(build):
                outputs.append(path)
    return outputs


@functools.lru_cache(None)
def semantic_slots_semantic_report_linked_outputs(build, obj):
    """Follow object membership and direct links; archive ordering isn't membership."""
    candidates=[]
    for path in semantic_slots_semantic_report_direct_outputs(build,str(obj.relative_to(build))):
        if path.suffix=='.a':
            candidates.extend(semantic_slots_semantic_report_direct_outputs(build,str(path.relative_to(build))))
        else:
            candidates.append(path)
    outputs=set()
    for path in candidates:
        relative=path.relative_to(build)
        if path.name=='heartgold' or (path.suffix=='.dylib' and
                (len(relative.parts)==1 or relative.parts[0]=='native-overlays')):
            outputs.add(path)
    return sorted(outputs)


def semantic_slots_semantic_report_report(build, worklist):
    root=Path(__file__).resolve().parents[2]
    game=root/'upstream/pokeheartgold'
    sys.path.insert(0,str(root/'cmake'))
    from native_image_graph import ownership, parse_manifest
    images=parse_manifest(game/'main.lsf')
    owners=ownership(images)
    registry=json.loads((build/'semantic-slots/registry.json').read_text())
    by_ir={r['ir']:r for r in registry.values()}
    plan=json.loads((build/'semantic-slots/plan.json').read_text())
    supplied=json.loads(worklist.read_text())
    def provenance(row):
        source=Path(row['source'])
        original=source
        if source.is_relative_to(build/'native'):
            original=game/source.relative_to(build/'native')
        relative=original.relative_to(game).as_posix() if original.is_relative_to(game) else str(original)
        return original,relative
    receipts=[]
    families=[('native-transformation',s) for s in plan['native_sites']]+[
              ('resource-event',s) for s in plan['resource_sites']]
    for family,site in families:
        row=by_ir[site['module']]
        original,relative=provenance(row)
        obj=Path(row['directory'])/row['command_output']
        target=re.search(r'CMakeFiles/([^/]+)\.dir/',row['command_output'])[1]
        providers=[dict(image=name,id=images[name]['id'])
                   for name in owners.get(str(Path(relative).with_suffix('.o')),[])]
        locator=dict(source=relative,source_sha256=semantic_slots_semantic_report_digest(original),
                     function=site['function'],instruction=site['instruction'],
                     ir=site['ir'],rule=site['rule'],version=site['version'])
        receipt=dict(site,site_id=hashlib.sha256(json.dumps(locator,sort_keys=True).encode()).hexdigest(),
                     analysis_family=family,
                     original_source=str(original),original_source_sha256=semantic_slots_semantic_report_digest(original),
                     production_source=row['source'],production_source_sha256=semantic_slots_semantic_report_digest(row['source']),
                     original_ir_sha256=row['ir_sha256'],
                     selected_ir=row.get('native_ir') if row['transformed'] else row['ir'],
                     selected_ir_sha256=row.get('native_sha256') if row['transformed'] else row['ir_sha256'],
                     compile_command_sha256=hashlib.sha256(json.dumps(row['command']).encode()).hexdigest(),
                     object=str(obj),object_sha256=semantic_slots_semantic_report_digest(obj),target=target,original_images=providers)
        receipt['receipt_id']=hashlib.sha256((receipt['site_id']+'|'+family).encode()).hexdigest()
        assert semantic_slots_semantic_report_digest(receipt['selected_ir'])==receipt['selected_ir_sha256']
        assert semantic_slots_semantic_report_digest(site['module'])==row['ir_sha256']
        if row['transformed']:
            proof_path=Path(str(obj)+'.semantic-slot.json')
            proof=json.loads(proof_path.read_text())
            assert proof['object_sha256']==semantic_slots_semantic_report_digest(obj),obj
            assert proof['native_sha256']==row['native_sha256'],obj
            approval=Path(row['ir']).with_name('codegen.json')
            assert proof['approval_sha256']==semantic_slots_semantic_report_digest(approval),obj
            receipt['object_approval']=str(proof_path)
        imported_symbol=site.get('getter') or (site.get('callee') if site['rule']=='R4' and site['status']=='transformed' else None)
        if imported_symbol:
            imported=subprocess.check_output(['nm','-u',str(obj)],text=True)
            assert '_'+imported_symbol in imported,(obj,imported_symbol)
            linked=[]
            for artifact in semantic_slots_semantic_report_linked_outputs(build,obj):
                all_symbols,defined=semantic_slots_semantic_report_symbols(artifact)
                if '_'+site['function'] in defined and '_'+imported_symbol in all_symbols:
                    linked.append(dict(path=str(artifact),sha256=semantic_slots_semantic_report_digest(artifact)))
            if site.get('getter'):
                assert linked,(obj,site['function'],imported_symbol)
            receipt['linked_images']=linked
            if not linked:
                receipt['link_obligation']='compiled call proved; consumer body was not found in current linked image symbol tables'
            receipt['tests']=['native_semantic_rules','native_source_pipeline']
        receipts.append(receipt)
    # This is a join to supplied rows, not a second historical classification.
    # Exact source roots for the first five scenarios are source observations;
    # remaining scenarios keep their supplied anchors and unresolved root proof.
    roots={
      'G01':['src/scrcmd_c.c','src/hatch_egg_task.c','src/application/hatch_egg_app.c','src/application/hatch_egg_gfx.c'],
      'G02':['src/evolution_scene.c'],
      'G03':['src/field/encounter_effect.c','src/field/encounter_effect_wild.c','src/battle/battle_command.c'],
      'G04':['src/battle/battle_command.c','src/catching_show.c'],
      'G05':[p for image in images.values() for o in image['objects']
             if o.startswith('src/field/encounter_effect') for p in [o[:-2]+'.c'] if (game/p).exists()]}
    scenarios=[]
    for scenario in supplied['gameplay_queue']:
        sources=[]
        for relative in dict.fromkeys(roots.get(scenario['id'],[])):
            source=game/relative
            assert source.exists(),source
            matched=[r for r in receipts if r['original_source']==str(source)]
            resource_anchors=[dict(line=n,text=line.strip()) for n,line in enumerate(source.read_text().splitlines(),1)
                              if re.search(r'\bNARC_[A-Za-z0-9_]+',line)]
            sources.append(dict(source=relative,source_sha256=semantic_slots_semantic_report_digest(source),
                images=owners.get(str(Path(relative).with_suffix('.o')),[]),
                resource_anchors=resource_anchors,
                native_site_counts=dict(Counter(s['status'] for s in matched))))
        scenarios.append(dict(scenario,observed_roots=sources,
            current_gameplay_verification='not exercised; checkbox evidence not imported',
            unresolved='transitive call/callback, resource-selection and runtime scenario evidence still required'))
    return dict(schema=1,worklist=str(worklist),worklist_sha256=semantic_slots_semantic_report_digest(worklist),
        production_translation_units=plan['translation_units'],
        validated_table_contracts=len(plan['native_tables']),
        native_site_counts=dict(Counter(s['rule']+':'+s['status'] for s in plan['native_sites'])),
        resource_site_counts=dict(Counter(s['rule']+':'+s['status'] for s in plan['resource_sites'])),
        recovered_production_address_narrowings=sum(bool(s.get('recovers_narrowed_address')) for s in plan['native_sites']),
        manually_reviewed_physical_sites=len({s['site_id'] for s in receipts
            if s['function'] in ['DressUpMon_CreateEx','FreeBgTilemapBuffer','WildEffect_LoadCharData']}),
        reviewed_scope='executable rules evaluated every census module; blocked sites are obligations, not confirmed defects or manual review claims',
        slot_obligations=plan['blocked'],table_obligations=plan['native_table_obligations'],
        receipts=receipts,scenario_queue=scenarios,
        supplied_history=supplied['historical_runtime_records'],
        supplied_law_routing=supplied['laws'],
        linked_closure=json.loads((build/'native-overlays/dynamic-closure.json').read_text()),
        remaining_rule_obligations={
            'R1':'arithmetic domains, cross-call narrowing, serialized/MMIO distinctions and escaping aliases require stronger original frontend facts',
            'R2':'production ARM32 declaration identity/layout extraction, connected allocation/copy/clear resizing, allocator alignment and peak-live bytes remain unproved',
            'R3':'native table consumer checks cover registered geometry; raw enclosing aliases and returned callback owners are blocked',
            'R4':'direct pointer-call arguments require complete agreeing provider types and closed native transports; getter admission and existing bridges retained; aggregate returns, indirect ABI and H17/H18 still need evidence',
            'R5':'cancel-before-destroy and local dominating-destroy schedules checked; cross-function, callback and transition lifetime invariants remain obligations',
            'R6':'closed local loader/unpack pairs fused; other raw unpackers, transitive resource consumers and concrete invalid-asset selections remain obligations',
            'R7':'existing SDK/source corrections retained and tested; no blanket proof of original effects or gameplay algorithms',
            'V':'object approval and linked getter imports verified here; scenario coverage and normal save/reload need isolated gameplay evidence'})

def semantic_slots_cli_semantic_report():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--build',type=Path,required=True)
    p.add_argument('--worklist',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True)
    a=p.parse_args()
    evidence=semantic_slots_semantic_report_report(a.build.resolve(),a.worklist.resolve())
    a.output.parent.mkdir(parents=True,exist_ok=True)
    a.output.write_text(json.dumps(evidence,indent=2,sort_keys=True)+'\n')
    print(json.dumps({k:evidence[k] for k in ['production_translation_units','validated_table_contracts','native_site_counts','resource_site_counts']}))



def plan_order(jobs):
    owners={}
    for index,job in enumerate(jobs):
        for output in job['outputs']:
            if output in owners:raise ValueError('Duplicate asset owner: '+output)
            owners[output]=index
    result=[];states={}
    def visit(index):
        state=states.get(index,0)
        if state==1:raise ValueError('Cyclic declared asset plan')
        if state==2:return
        states[index]=1
        for source in jobs[index]['inputs']:
            if source in owners:visit(owners[source])
        states[index]=2;result.append(jobs[index])
    for index in range(len(jobs)):visit(index)
    return result


def plan_main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plan',required=True,type=Path);parser.add_argument('--tool',type=Path)
    parser.add_argument('--report',type=Path);parser.add_argument('--prepare',action='store_true')
    a=parser.parse_args();spec=json.loads(a.plan.read_text())
    if spec['mode']!='data':spec['jobs']=plan_order(spec['jobs'])
    prepared=a.plan.with_suffix('.ordered.json')
    text=json.dumps(spec,separators=(',',':'))+'\n'
    if not prepared.exists() or prepared.read_text()!=text:prepared.write_text(text)
    if not a.prepare:
        subprocess.run([str(a.tool),str(prepared),str(a.report)],check=True)
        result=json.loads(a.report.read_text())
        print(f"Native assets: {result['jobs']} declared outputs, {result['seconds']:.3f}s")

def plan_cli_plan():
    plan_main()


import gzip
plan_catalogue_ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(plan_catalogue_ROOT/'compiler/guest32'))
from image import incremental_dependency_paths as plan_catalogue_dependency_paths


def plan_catalogue_generate(game,ntr,build,clang,out):
    includes=[game,game/'include',game/'files',game/'asm',game/'asm/include',game/'lib/include',
              game/'lib/NitroSDK/include',ntr/'include',build/'generated/files',build/'generated/files/msgdata']
    profiles={};routes={};fingerprints={};header_scopes={}
    def identity(p):
        p=p.resolve()
        for tag,base in [('game',game),('ntr',ntr),('generated',build/'generated/files')]:
            if p.is_relative_to(base):return tag+':'+p.relative_to(base).as_posix()
        raise ValueError('Undeclared constant input: '+str(p))
    def resolve(name,parent):
        hits=[p for directory in [parent,*includes] if (p:=directory/name).is_file()]
        if not hits:raise ValueError('Missing original include: '+name)
        return hits[0].resolve()
    def track(p):
        key=identity(p)
        if key.startswith('generated:'):raise ValueError('Generated contents cannot enter source constant catalogue')
        fingerprints[key]=hashlib.sha256(p.read_bytes()).hexdigest()
        return key
    def local_header(p):
        key=track(p)
        definitions={}
        for line in p.read_text().splitlines():
            m=re.fullmatch(r'\s*#define\s+(\w+)\s+(.+?)\s*',line)
            if m:
                definitions[m[1]]=m[2].split('//',1)[0].strip()
        header_scopes[key]=definitions
    def asm_headers(relative,seen=None):
        seen=seen or set();p=game/relative
        if p in seen:return []
        seen.add(p);track(p);result=[]
        for name in re.findall(r'^\s*(?:#include|\.include)\s+"([^"]+)"',p.read_text(),re.M):
            target=resolve(name,p.parent)
            if target.suffix=='.inc':result+=asm_headers(target.relative_to(game).as_posix(),seen)
            else:result.append(target)
        return result
    selections={'field':['fielddata/script/scr_seq'], 'battle':['battledata/script/move_script','battledata/script/subscript']}
    for profile,archives in selections.items():
        headers=asm_headers('asm/macros/script.inc' if profile=='field' else 'asm/macros/btlcmd.inc')
        if profile=='field':
            for event in sorted((game/'files/fielddata/eventdata/zone_event').glob('*.json')):
                data=json.loads(event.read_text())
                if 'header' in data:
                    local_header(resolve(data['header'],event.parent))
        for archive in archives:
            for source in sorted((game/'files'/archive).glob('*.s')):
                bindings=[]
                for name in re.findall(r'^\s*#include\s+"([^"]+)"',source.read_text(),re.M):
                    target=resolve(name,source.parent);bindings.append(dict(name=name,path=identity(target)))
                    if target.is_relative_to(game/'files'):
                        local_header(target)
                    elif not target.is_relative_to(build):headers.append(target)
                if profile=='battle':bindings.append(dict(name='msg/msg_0197.h',path='generated:msgdata/msg/msg_0197.h'))
                routes[source.relative_to(game).as_posix()]=dict(profile=profile,headers=bindings)
        headers=list(dict.fromkeys(p for p in headers if not p.is_relative_to(build)))
        with tempfile.TemporaryDirectory(dir=build,prefix='asset constants ') as tmp:
            dep=Path(tmp)/'headers.d'
            cmd=[str(clang),'-E','-dM','-x','assembler-with-cpp','-DPM_ASM','-DSDK_ASM',
                 '-Werror=macro-redefined','-MD','-MF',str(dep),'-MT','constants']
            if profile=='battle':cmd+=['-D__ASM_PM_']
            for directory in includes:cmd+=['-I',str(directory)]
            text=''.join('#include '+json.dumps(str(p))+'\n' for p in headers)
            r=subprocess.run([*cmd,'-'],input=text,capture_output=True,text=True,check=True)
            for name in plan_catalogue_dependency_paths(dep.read_text()):
                if name!='-':track(Path(name))
            constants={}
            for line in r.stdout.splitlines():
                match=re.fullmatch(r'#define (\w+)(\([^)]*\))?\s*(.*)',line)
                if not match:raise ValueError('Unknown constant definition: '+line)
                name,params,body=match.groups()
                if name.startswith('__'):continue
                constants[name]=dict(params=None if params is None else [p.strip() for p in params[1:-1].split(',') if p.strip()],body=body)
            profiles[profile]=constants
    # Event headers introduce only original map/script definitions, already
    # represented by the field constant scope. Record their literal include routes.
    for source in sorted((game/'files/fielddata/eventdata/zone_event').glob('*.json')):
        data=json.loads(source.read_text());headers=[]
        if 'header' in data:
            target=resolve(data['header'],source.parent);headers.append(dict(name=data['header'],path=identity(target)))
            track(target)
        routes[source.relative_to(game).as_posix()]=dict(profile='field',headers=headers)
    track(game/'files/fielddata/eventdata/zone_event.json.txt')
    def enum_header(relative,enum):
        path=game/relative;track(path)
        text=re.sub(r'/\*.*?\*/|//[^\n]*','',path.read_text(),flags=re.S)
        body=re.search(r'\benum\s+'+enum+r'\s*\{([^}]+)\}',text).group(1)
        previous=None
        for entry in body.split(','):
            entry=entry.strip()
            if not entry:continue
            name,separator,value=entry.partition('=');name=name.strip()
            if not re.fullmatch(r'\w+',name):raise ValueError('Unsupported source enum member: '+entry)
            value=value.strip() if separator else '0' if previous is None else previous+' + 1'
            profiles['field'][name]=dict(params=None,body=value);previous=name
    enum_header('include/filesystem_files_def.h','NarcId')
    enum_header('include/catching_show.h','PalParkEncounterType')
    for relative,pattern,kind,template in [
        ('files/data/resdat','*.json','resdat','files/data/resdat.json.txt'),
        ('files/data/mmodel/mmodel','*.json','mmodel','files/data/mmodel/mmodel.json.txt'),
        ('files/arc','ppark.json','ppark','files/arc/ppark.json.txt')]:
        track(game/template)
        for source in sorted((game/relative).glob(pattern)):
            routes[source.relative_to(game).as_posix()]=dict(profile='field',headers=[],format=kind)
    track(game/'include/sprite_resource.h');track(game/'include/sprite_resource_header.h')
    value=dict(version=1,provenance='Pinned source constants and include routes only; no compiled asset payloads.',
               inputs=fingerprints,profiles=profiles,routes=routes,header_scopes=header_scopes)
    payload=(json.dumps(value,separators=(',',':'))+'\n').encode()
    out.write_bytes(gzip.compress(payload,mtime=0) if out.suffix=='.gz' else payload)
    print('Constant profiles:',{k:len(v) for k,v in profiles.items()},'routes:',len(routes),'source contracts:',len(fingerprints))

def plan_cli_catalogue():
    p=argparse.ArgumentParser(description=__doc__)
    for name in ['game','ntr','build','clang','output']:p.add_argument('--'+name,type=Path,required=True)
    a=p.parse_args();plan_catalogue_generate(a.game.resolve(),a.ntr.resolve(),a.build.resolve(),a.clang.resolve(),a.output.resolve())

"""Describe original sources and compile a declared main-provider dependency closure.

Definitions come from verified frontend IR and manifest ownership, not lexical
name hits. Compilation uses one declared code catalog and guest storage plan.
Failed original members are retained in the inventory with their diagnostics.
"""
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from image import original_layout_annotated_sections as annotated_sections, original_layout_verified_sections as verified_sections, original_layout_MAIN_BASE as MAIN_BASE, original_layout_MAIN_SIZE as MAIN_SIZE
from image import argument_liveness
from image import original_layout_image_buffer as image_buffer
ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'cmake'))
from native_image_graph import parse_manifest, source_record, source_records
from native_data_ir import parse, raw_layout, integer
from native_overlay_link import symbols as emitted_symbols


def declared_execution_members(selected, descriptions, hardware, blocked):
    """Compilation validates this plan; its results never choose the plan."""
    required=set(selected)-set(hardware)-set(blocked)
    missing=required-descriptions.keys()
    if missing:
        raise ValueError('Declared providers lack frontend descriptions: '+str(sorted(missing)))
    return required


def original_root_owners(descriptions, names):
    """Resolve new demands to unique original main-image C definitions."""
    owners = {}
    for name in names:
        matches = sorted(
            member for member, desc in descriptions.items()
            if any(
                f['name'] == name
                and f['definition']
                and not f['local']
                for f in desc['functions']
            )
        )
        if len(matches) != 1:
            raise ValueError(
                'expected exactly one original main provider for '
                + name + ': ' + repr(matches)
            )
        owners[name] = matches[0]
    return owners



def merge_main_overlay_pins(main_codes, overlay_codes):
    """Merge identical identities while retaining definition ABI metadata."""
    pinned = {f['key']: dict(f) for f in main_codes}
    fields = ('params', 'return', 'local', 'varargs')

    for incoming in overlay_codes:
        key = incoming['key']
        previous = pinned.get(key)

        if previous is None:
            pinned[key] = dict(incoming)
            continue

        if previous['address'] != incoming['address']:
            raise ValueError('shared code address changed: ' + key)

        previous_definition = bool(previous.get('definition'))
        incoming_definition = bool(incoming.get('definition'))

        if previous_definition == incoming_definition:
            if any(
                previous.get(field) != incoming.get(field)
                for field in fields
            ):
                raise ValueError(
                    'conflicting same-kind guest ABI: ' + key
                )
        elif previous_definition and not incoming_definition:
            continue

        pinned[key] = dict(incoming)

    return pinned


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for n in ('game','build','out','llvm-bin','lowerer','codegen','image-root'):p.add_argument('--'+n,type=Path,required=True)
    p.add_argument('--discover-only',action='store_true')
    p.add_argument('--refresh-abi',action='store_true',help='Developer-only generation; requires --discover-only')
    p.add_argument('--plan-only',action='store_true',help='Write the declared execution/catalog plan without compiling')
    p.add_argument('--provider-plan',type=Path,default=ROOT/'compiler/guest32/catalogue.json')
    p.add_argument('--root-symbol',action='append',default=[])
    p.add_argument('--reuse-discovery',action='store_true',help='Refresh effective changed inputs in the existing census, retaining unaffected original discovery')
    a=p.parse_args()
    if a.refresh_abi and not a.discover_only:p.error('--refresh-abi requires --discover-only')
    for n in ('game','build','out','llvm_bin','lowerer','codegen','image_root'):setattr(a,n,getattr(a,n).resolve())
    from image import incremental_publish as publish
    def worker(stage):
        staged=argparse.Namespace(**vars(a));staged.out=stage
        build(staged)
    publish(a.out,worker)


def build(a):
    backend_workspace = globals()['discovery_backend_workspace']
    with backend_workspace(a.build/'provider-compilation') as workspace:
        return build_in_workspace(a,workspace)


def build_in_workspace(a,workspace):
    started=time.perf_counter();phase_started=started
    phases={};operations=[]
    def checkpoint(name):
        nonlocal phase_started
        phases[name]=time.perf_counter()-phase_started
        phase_started=time.perf_counter()
    def observe(member,stage,result):
        operations.append(dict(member=member,stage=stage,returncode=result.returncode,
            cache_hit=result.cache_hit,wall_seconds=result.wall_seconds,
            execution_seconds=result.execution_seconds,
            validation_seconds=result.validation_seconds,
            prefix_preparation_seconds=getattr(result,'prefix_preparation_seconds',0.0),
            receipt_seconds=max(0,result.wall_seconds-result.execution_seconds-result.validation_seconds-
                                getattr(result,'prefix_preparation_seconds',0.0))))
    a.out.mkdir(parents=True,exist_ok=True)
    from image import incremental_InputEpoch as InputEpoch
    discovery_inputs=InputEpoch()
    manifest=parse_manifest(a.game/'main.lsf');original=manifest['main']['objects']
    source_model_path=a.build/'native-graph/source-records.json'
    source_model=json.loads(source_model_path.read_text()) if source_model_path.is_file() else None
    records=source_records(a.game,original,model=source_model)
    records_by_member={row['object']:row for row in records}
    from image import provider_plan_load as load_provider_plan, provider_plan_DEFAULT_PLAN as DEFAULT_PLAN
    declared_plan,selected=load_provider_plan(getattr(a,'provider_plan',DEFAULT_PLAN),
        a.game,records,a.root_symbol,ROOT/'CMakeLists.txt',input_epoch=discovery_inputs)
    # Keep approved frontend-only corrections in their existing owning layer.
    # VFS preserves canonical original source/debug identities and quoted includes.
    sys.path.insert(0,str(ROOT/'cmake'))
    from native_sources import guest32_frontend, write_if_changed, GUEST32_PRISTINE_COMPAT
    adapted=[]
    for relative in ('lib/include/nitro/os/thread.h','lib/include/nitro/os/context.h','src/comm_state.c',
                     'lib/NitroSDK/src/os/os_alarm_before_handler.c','lib/NitroSDK/src/os/os_alarm_after_handler.c',
                     'lib/libCPS/src/cps_bignum.c','lib/libVCT/src/vct_audio_send.c',
                     'lib/NitroSDK/src/mic.c','lib/NitroSDK/src/rtc/rtc_api.c','lib/src/nitrocrypto_rc4_fast.c',
                     *GUEST32_PRISTINE_COMPAT):
        source=a.game/relative;output=a.out/'frontend'/relative
        from image import original_layout_adapt as adapt_trainer_approach_abi
        adapted_source=guest32_frontend(relative,source.read_text(),a.game)
        adapted_source=adapt_trainer_approach_abi(relative,adapted_source)
        write_if_changed(output,adapted_source)
        adapted.append({'type':'file','name':str(source),'external-contents':str(output),'use-external-name':False})
    # Correct the reconstructed public prototype in virtual source only.
    from image import original_layout_adapt_public_header as adapt_public_header
    header_source=a.game/'include/map_object_behavior.h'
    header_output=a.out/'adapted/include/map_object_behavior.h'
    write_if_changed(
        header_output,adapt_public_header(header_source.read_text()))
    adapted.append({
        'type':'file',
        'name':str(header_source),
        'external-contents':str(header_output),
        'use-external-name':False,
    })
    # Ensure the resident script callback TU is always virtualized.
    # It may not appear in the general frontend-adaptation selection.
    from image import original_layout_adapt as adapt_battle_call
    battle_source=a.game/'src/scrcmd_battle.c'
    battle_entry=next(
        (r for r in adapted if r['name']==str(battle_source)),None)
    if battle_entry:
        battle_text=Path(battle_entry['external-contents']).read_text()
    else:
        battle_text=battle_source.read_text()
    battle_text=adapt_battle_call('src/scrcmd_battle.c',battle_text)
    battle_output=a.out/'adapted/src/scrcmd_battle.c'
    write_if_changed(battle_output,battle_text)
    if battle_entry:
        battle_entry['external-contents']=str(battle_output)
    else:
        adapted.append({
            'type':'file',
            'name':str(battle_source),
            'external-contents':str(battle_output),
            'use-external-name':False,
        })
    overlay=a.out/'frontend.json';write_if_changed(overlay,json.dumps(dict(version=0,roots=adapted)))
    stable_overlay = globals()['discovery_stable_overlay']
    discover_cached = globals()['discovery_discover']
    compile_frontend = globals()['discovery_compile_frontend']
    compile_frontends = globals()['discovery_compile_frontends']
    compile_backends = globals()['discovery_compile_backends']
    from image import incremental_InputEpoch as InputEpoch, incremental_snapshot_tools as snapshot_tools, incremental_verify_tools as verify_tools
    discovery_root=a.build/'provider-discovery'
    overlay,virtual_files=stable_overlay(discovery_root,adapted)
    discovery_tools=snapshot_tools([a.llvm_bin/'clang',a.lowerer],epoch=discovery_inputs)
    discovery_paths={}
    from image import incremental_frontend_flags as frontend_flags
    flags=frontend_flags(a.game,a.build)+['-ivfsoverlay',str(overlay)]
    checkpoint("source_and_frontend_setup")
    def discover(r):
        r=dict(r)
        if r['kind']!='C':return r
        source=a.game/r['source']
        r['sha256']=hashlib.sha256(source.read_bytes()).hexdigest()
        return discover_cached(r,source,discovery_root/'members'/r['object'],a.out/r['object'],
            a.llvm_bin/'clang',a.lowerer,flags,virtual_files,discovery_tools,discovery_inputs,observe,discovery_paths)
    if getattr(a,'refresh_abi',False):
        with ThreadPoolExecutor(max_workers=4) as pool:
            pending={pool.submit(discover,r):r for r in records};members=[]
            for task in as_completed(pending):
                members.append(task.result())
                if len(members)%100==0:print('described',len(members),'/',len(records),flush=True)
        verify_tools(discovery_tools)
        verify_tools(discovery_inputs,kind='discovery input')
        original_order={member:index for index,member in enumerate(original)}
        members.sort(key=lambda r:original_order[r['object']])
        (a.out/'discovery.json').write_text(json.dumps(dict(members=members),indent=2)+'\n')
        print('frontend',sum(m.get('frontend',False) for m in members),'/',sum(m['kind']=='C' for m in members),flush=True)
        checkpoint('developer_abi_generation')
    else:
        from image import provider_abi_load as load_declared_abi, provider_abi_DEFAULT_ABI as DEFAULT_ABI
        members=load_declared_abi(DEFAULT_ABI,a.game,a.build,records,adapted,
            frontend_flags(a.game,a.build),a.llvm_bin/'clang',a.out/'discovery.json',input_epoch=discovery_inputs)
        print('declared ABI descriptions:',sum('description' in m for m in members),flush=True)
        checkpoint('declared_abi_load')
    if a.discover_only:
        (a.out/'discovery-profile.json').write_text(json.dumps(dict(
            total_seconds=time.perf_counter()-started,phases=phases,operations=operations),indent=2)+'\n')
        return
    shared=json.loads((a.image_root/'shared.json').read_text())
    functions={};definitions=defaultdict(list);data_definitions=defaultdict(list)
    descriptions={m['object']:m['description'] for m in members if 'description' in m}
    for member,desc in descriptions.items():
        for f in desc['functions']:
            if f['definition']:definitions[f['key']].append((member,f))
        for g in desc['globals']:
            if g['definition']:data_definitions[g['key']].append((member,g))
    # Overlay definitions belong to their genuine original images, never main.
    # A merged main catalog must never be consumed as overlay input.
    overlay_definitions={f['key']:f for f in shared['codes'] if f['definition']}
    for f in shared['codes']:functions[f['key']]=dict(f)
    conflicts=[]
    for member,desc in descriptions.items():
        for f in desc['functions']:
            old=functions.get(f['key'])
            if f['definition']:
                if f['key'] in overlay_definitions:
                    peer=overlay_definitions[f['key']]
                    if not (peer.get('coalesce') and Path(f.get('origin','')).suffix=='.h' and all(peer[k]==f[k] for k in ('params','return','body_hash'))):
                        conflicts.append(dict(key=f['key'],reason='definition owned by original overlay as well as main',member=member));continue
                candidates=definitions[f['key']]
                same=all(all(g[k]==f[k] for k in ('params','return','body_hash','origin','origin_line')) for _,g in candidates)
                if len(candidates)>1 and not (same and Path(f.get('origin','')).suffix=='.h'):
                    conflicts.append(dict(key=f['key'],reason='multiple original definitions require ownership resolution',members=[m for m,g in candidates]));continue
            if not old or f['definition']:
                updated=dict(f)
                updated['address']=old['address'] if old else 0
                functions[f['key']]=updated
            functions[f['key']]['address_taken']|=bool(old and old['address_taken'])
    if conflicts:
        raise ValueError('original provider ownership conflicts: '+str(conflicts[:8]))
    from image import original_layout_allocate as allocate_code_addresses
    old_catalog=a.out/'catalog.json'
    earlier=json.loads(old_catalog.read_text()).get('codes', []) if old_catalog.is_file() else []
    pinned=merge_main_overlay_pins(earlier,shared['codes'])
    addresses=allocate_code_addresses(functions, pinned.values())
    for key,f in sorted(functions.items()):
        f['address']=addresses[key]
        if 'native' not in f:f['native']='guest32_'+(hashlib.sha256(key.encode()).hexdigest()[:16]+'_' if f['local'] else '')+f['name']
        f['coalesce']=f['definition'] and not f['local'] and Path(f.get('origin','')).suffix=='.h'
    # Selection is source-owned input, never a compilation/search result.
    for name,owner in declared_plan['entrypoints'].items():
        if not any(f['name']==name and f['definition'] and not f['local']
                   for f in descriptions.get(owner,{}).get('functions',[])):
            raise ValueError('Declared entrypoint definition is absent: '+name+' in '+owner)
    print('declared original main providers:',len(selected),flush=True)
    # Discovery is global; reachability is not. Only code values materialized
    # by these original members or the two complete consumer images belong to
    # this link's callback domain. Unrelated main-image callbacks must not turn
    # every indirect call into a dependency on the whole game.
    taken={f['key'] for f in shared['codes'] if f['address_taken']}
    for member in selected:
        taken.update(f['key'] for f in descriptions.get(member,{}).get('functions',[]) if f['address_taken'])
    for key,f in functions.items():f['address_taken']=key in taken
    for key,live in argument_liveness(functions).items():functions[key]['used_flat']=live
    placements=dict(shared['globals']);occupied=[(v['offset'],v['offset']+v['size']) for v in placements.values()]
    cursor=shared['static_end'];unplaced=[];assembly=[]
    historical=json.loads(Path(__file__).with_name('catalogue.json').read_text())['original_data_layouts']
    for r in members:
        if r['kind']!='assembly':continue
        source=a.game/r['source']
        try:
            blocks=parse(source);raw,labels,refs=raw_layout(blocks)
            sections=annotated_sections(source.read_text(),raw,labels)
            if r['source'] in historical:
                proof=historical[r['source']]
                if hashlib.sha256(source.read_bytes()).hexdigest()!=proof['source_sha256']:raise ValueError('historical source changed')
                sections.update(verified_sections(raw,labels,refs,proof))
            missing=[s for s in raw if s not in sections]
            for s in missing:unplaced.append(dict(member=r['object'],section=s,reason='no verified original numeric coordinate'))
            # Every section is required for whole-member admission.
            if missing:continue
            for n,(s,off) in labels.items():
                view=dict(offset=sections[s]['address']+off,size=len(raw[s])-off)
                if n in placements and placements[n]!=view:raise ValueError('conflicting original storage coordinate: '+n)
                placements[n]=view
            assembly.append((r,blocks,raw,labels,refs,sections))
        except ValueError as e:unplaced.append(dict(member=r['object'],reason=str(e)))
    # Relocatable C data uses a joint coordinate after all known original bytes.
    # Any known assembly definition wins, including interior aliases.
    cursor=max([cursor,*[v['offset']+v['size'] for v in placements.values()]])
    c_globals={}
    for member in sorted(selected):
        for g in descriptions.get(member,{}).get('globals',[]):
            if not g['definition'] or g['key'] in c_globals:continue
            if g['key'] in placements:
                if g['size']>placements[g['key']]['size']:unplaced.append(dict(member=member,symbol=g['key'],reason='C object exceeds original section extent'));continue
                c_globals[g['key']]=placements[g['key']];continue
            cursor=(cursor+g['alignment']-1)&~(g['alignment']-1)
            c_globals[g['key']]=dict(offset=cursor,size=g['size']);cursor+=g['size']
    if cursor>=MAIN_BASE+MAIN_SIZE:raise ValueError('whole-provider static guest storage exceeds DS RAM')
    from image import original_layout_apply as apply
    apply(functions.values(),a.game)
    # Source discovery is not executable admission. An unrelated unavailable
    # main callback must not synthesize imports into every overlay dispatch.
    # Keep its original identity and dependency evidence; calls fail closed.
    hardware_members={'lib/NitroSDK/src/os/os_system.o': ('context', ('OS_EnableInterrupts', 'OS_DisableInterrupts', 'OS_RestoreInterrupts', 'OS_DisableInterrupts_IrqAndFiq', 'OS_RestoreInterrupts_IrqAndFiq', 'OS_GetCpsrIrq', 'OS_GetProcMode', 'OS_SpinWait')), 'lib/NitroSDK/src/os/os_cache.o': ('cache', ('DC_InvalidateAll', 'DC_StoreAll', 'DC_FlushAll', 'DC_InvalidateRange', 'DC_StoreRange', 'DC_FlushRange', 'DC_WaitWriteBufferEmpty', 'IC_InvalidateAll', 'IC_InvalidateRange'))}
    expected_compiled=declared_execution_members(selected,descriptions,hardware_members,{})
    if expected_compiled!=set(declared_plan['compiled_members']):
        raise ValueError('Executable domain differs from the declared provider plan')
    if declared_plan['hardware_members']!={m:hardware_members[m][0] for m in selected & hardware_members.keys()}:
        raise ValueError('Hardware ownership differs from the declared provider plan')
    (a.out/'execution-plan.json').write_text(json.dumps(dict(
        selected_members=sorted(selected),compiled_members=sorted(expected_compiled),
        hardware_members=sorted(selected & hardware_members.keys()),
        blocked_members=[]),indent=2)+'\n')
    def execution_domain(declared_members):
        available={key for key,defs in definitions.items() if any(member in declared_members for member,f in defs)}
        available.update(overlay_definitions)
        for key,f in functions.items():f['executable']=not f['definition'] or key in available
    execution_domain(expected_compiled)
    catalog_data=dict(codes=list(functions.values()),globals=placements,c_globals=c_globals,
        images=shared['images'],static_end=cursor,register_edges=shared.get('register_edges',[]))
    catalog=a.out/'catalog.json';catalog.write_text(json.dumps(catalog_data,indent=2)+'\n')
    compiler_image=a.out/'compiler-catalog.hgc';compiler_text=image_buffer(catalog_data)
    direct_image=a.out/'direct-catalog.hgc';direct_text=image_buffer(catalog_data,direct_calls_only=True)
    native=a.out/'native-abi.ll';native_text='target datalayout = "e-p:64:64"\n'
    for path,text in ((compiler_image,compiler_text),(direct_image,direct_text),(native,native_text)):
        path.write_bytes(text) if isinstance(text,bytes) else path.write_text(text)
    # Stable command/input paths retain content-validated compilation receipts.
    # Published artifacts remain independent files in the transaction directory.
    backend_files=[]
    for source,text in ((compiler_image,compiler_text),(direct_image,direct_text),(native,native_text)):
        target=workspace/source.name
        if isinstance(text,bytes):
            if not target.is_file() or target.read_bytes()!=text:target.write_bytes(text)
        else:write_if_changed(target,text)
        backend_files.append(target)
    backend_image,backend_direct,backend_native=backend_files
    conflict_keys={r['key'] for r in conflicts}
    # Every declared provider must compile or satisfy its hardware contract.
    from image import original_layout_overlay_id_symbols as overlay_id_symbols
    absolute_symbols=overlay_id_symbols(a.game,manifest)
    discovered={r['object']:r for r in members}
    # Explicit hardware providers; never counted as original C compilation.

    def admit_hardware(member):
        import re
        family,names=hardware_members[member]
        source=a.game/records_by_member[member]['source']
        original=set(re.findall(r'(?m)^asm\s+\w+\s+(\w+)\s*\(',source.read_text()))
        if original!=set(names):
            raise ValueError('hardware source contract changed: '+member)
        archive=a.build/('libheartgold_guest32_'+family+'.a')
        if not archive.is_file():
            raise ValueError('missing hardware archive: '+str(archive))
        exports=emitted_symbols(archive,nm=str(a.llvm_bin/'llvm-nm'))
        for name in names:
            hits=[f for f in functions.values() if f['name']==name]
            if len(hits)!=1 or hits[0]['definition']:
                raise ValueError('hardware identity conflict: '+name)
            if '_guest32_'+name not in exports:
                raise ValueError('missing hardware export: '+name)
        return dict(member=member,compiled=False,attempted=True,
                    hardware_adapted=True,hardware_family=family,
                    source_sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
                    archive_sha256=hashlib.sha256(archive.read_bytes()).hexdigest(),
                    verified_exports=['_guest32_'+n for n in names])
    from image import incremental_source_compiler_PrefixSession as PrefixSession, incremental_source_compiler_compiler_workers as compiler_workers
    workers = compiler_workers()
    prefixes = PrefixSession(a.build/'compiler-prefixes/guest',
        [([str(a.llvm_bin/'clang'), *flags], str(a.game/discovered[member]['source']), str(Path.cwd()))
         for member in sorted(expected_compiled | set(declared_plan['proof_ir_members']))],
        virtual_files=virtual_files,input_epoch=discovery_inputs)
    checkpoint("closure_and_catalog_planning")
    if getattr(a,'plan_only',False):
        (a.out/'plan-profile.json').write_text(json.dumps(dict(
            total_seconds=time.perf_counter()-started,phases=phases,operations=operations),indent=2)+'\n')
        return
    # Freeze effective compiler-owned VFS inputs before any persistent reader
    # can cache their metadata. Publication also checks the complete input tree.
    for path,snapshot in snapshot_tools(virtual_files.values(),epoch=discovery_inputs).items():
        if discovery_inputs.setdefault(path,snapshot)!=snapshot:
            raise ValueError('Effective frontend input changed: '+path)
    frontends=compile_frontends([
        dict(member=member,source=a.game/discovered[member]['source'],
             cache=discovery_root/'members'/member,destination=a.out/member)
        for member in sorted(expected_compiled)],workspace,a.llvm_bin/'clang',flags,
        virtual_files,discovery_tools,discovery_inputs,observe,prefixes,
        codegen=a.codegen,workers=workers,resolved_paths=discovery_paths)
    shutil.copyfile(workspace/'frontend-profile.json',a.out/'frontend-profile.json')
    from image import original_layout_ABIBuffers as ABIBuffers
    abi_pool=ABIBuffers(placements,absolute_symbols,c_globals)
    abi_texts={member:abi_pool.render(descriptions[member]['globals'])
               for member in sorted(selected) if member in descriptions and member not in hardware_members}
    def compile_member(member):
        if member in hardware_members:
            return admit_hardware(member)
        desc=descriptions.get(member)
        if desc is None:return dict(member=member,compiled=False,
            reason='original frontend did not compile',
            frontend_diagnostic=discovered.get(member,{}).get('frontend_diagnostic',''))
        if any(f['definition'] and f['key'] in conflict_keys for f in desc['functions']):return dict(member=member,compiled=False,reason='unresolved canonical original code ownership')
        work=a.out/member;work.mkdir(parents=True,exist_ok=True)
        source=a.game/discovered[member]['source']
        frontend=frontends[member]
        if frontend.returncode:
            return dict(member=member,compiled=False,reason=frontend.stderr)
        backend=workspace/member;backend.mkdir(parents=True,exist_ok=True)
        abi=backend/'abi.json';abi_text=abi_texts[member]
        write_if_changed(abi,abi_text)
        image=backend_image if any(not call['target'] for call in desc['calls']) else backend_direct
        source_ir=discovery_root/'members'/member/'guest.ll'
        return dict(member=member,source_ir=source_ir,cache=backend,destination=work,
            abi=abi,abi_text=abi_text,image=image,native=backend_native)
    with ThreadPoolExecutor(max_workers=workers) as pool:prepared=list(pool.map(compile_member,sorted(selected)))
    jobs=[r for r in prepared if 'source_ir' in r]
    emitted=compile_backends(jobs,workspace,a.lowerer,a.llvm_bin/'clang',
        discovery_tools,discovery_inputs,observe,codegen=a.codegen,workers=workers)
    shutil.copyfile(workspace/'backend-profile.json',a.out/'backend-profile.json')
    by_member={r['member']:r for r in emitted}
    results=[by_member[r['member']] if 'source_ir' in r else r for r in prepared]
    compiled={r['member'] for r in results if r['compiled']}
    verify_tools(discovery_tools)
    verify_tools(discovery_inputs,kind='provider input')
    checkpoint("main_provider_lowering_and_codegen")
    # Storage verification consumes real ARM32 IR even for non-provider TUs.
    # These are declared proof inputs, never additional executable providers.
    for member in sorted(set(declared_plan['proof_ir_members'])-expected_compiled):
        source=a.game/discovered[member]['source']
        result=compile_frontend(source,discovery_root/'members'/member,a.out/member,
            a.llvm_bin/'clang',flags,virtual_files,discovery_tools,discovery_inputs,discovery_paths,prefixes)
        observe(member,'proof_frontend',result)
        if result.returncode:
            raise ValueError('Declared storage proof IR failed: '+member+'\n'+result.stderr)
    verify_tools(discovery_tools)
    verify_tools(discovery_inputs,kind='proof input')
    prefixes.verify()
    prefixes.report(a.out/'prefix-profile.json')
    checkpoint('declared_storage_proof_ir')
    from image import incremental_require_successful_compilations as require_successful_compilations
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
    # Package each declared member with its actual emitted-symbol evidence.
    from native_overlay_link import object_symbol_reader
    compiled_results=[r for r in results if r['compiled']]
    objects=[a.out/r['member']/'native.o' for r in compiled_results]
    archive_outputs={obj:obj.with_name('provider.a') for obj in objects}
    artifacts=a.out/'provider-artifacts';artifacts.mkdir(exist_ok=True)
    # One LLVM invocation reads each object and writes its deterministic archive.
    # This preserves per-member ownership without 595 nm/ar subprocess pairs.
    read_symbols,_=object_symbol_reader(objects,a.lowerer,artifacts,set(),archive_outputs)
    source_paths={a.game/discovered[r['member']]['source'] for r in compiled_results}
    source_paths.update(Path(f['origin']) for r in compiled_results
        for f in descriptions[r['member']]['functions']
        if f['definition'] and not f['local'] and Path(f.get('origin','')).suffix=='.h')
    for path in sorted(source_paths):discovery_inputs.fingerprint(path)
    source_evidence={str(path):discovery_inputs[str(path)] for path in source_paths}
    families={}
    for r in compiled_results:
        member=r['member'];work=a.out/member;desc=descriptions[member];source=a.game/discovered[member]['source']
        archive=work/'provider.a'
        owners={s:member for s in read_symbols(work/'native.o')}
        identities={'_'+functions[f['key']]['native']:f['name'] for f in desc['functions'] if f['definition']}
        identities.update({'_guest32_code_address_'+f['name']:f['name'] for f in desc['functions'] if f['definition'] and not f['local']})
        identities.update({'_guest32_address_'+g['name']:g['name'] for g in desc['globals'] if g['definition'] and not g['local']})
        imports={'_'+functions[f['key']]['native']:f['name'] for f in desc['functions'] if not f['definition']}
        imports.update({'_guest32_code_address_'+f['name']:f['name'] for f in desc['functions'] if not f['definition'] and f['address_taken']})
        imports.update({'_guest32_address_'+g['name']:g['name'] for g in desc['globals'] if not g['definition']})
        headers=[f for f in desc['functions'] if f['definition'] and not f['local'] and Path(f.get('origin','')).suffix=='.h']
        families[member]=dict(archive=str(archive),sha256=hashlib.sha256(archive.read_bytes()).hexdigest(),original_members={member:source_evidence[str(source)][1]},symbols=owners,original_identities=identities,import_identities=imports,abi_representation='guest32',
                             inline_definitions={f['name']:dict(origin=str(Path(f['origin']).relative_to(a.game)),line=f['origin_line'],body_hash=f['body_hash'],params=f['params'],result=f['return'],header_sha256=source_evidence[str(Path(f['origin']))][1]) for f in headers})
    # Production bootstrap dispatch is derived from emitted, admitted main code,
    # never declaration-only or nonresident overlay coordinates.
    from image import original_layout_dispatcher as dispatcher
    admitted={f['key'] for r in results if r['compiled'] for f in descriptions[r['member']]['functions'] if f['definition']}
    dispatch,entries=dispatcher(list(functions.values()),admitted)
    dispatch_source=a.out/'thread-entry.c';dispatch_source.write_text(dispatch)
    dispatch_object=a.out/'thread-entry.o';dispatch_archive=a.out/'thread-entry.a'
    subprocess.run(list(map(str,[a.llvm_bin/'clang','-O2','-I'+str(ROOT/'hardware_drivers'),'-c',dispatch_source,'-o',dispatch_object])),check=True)
    subprocess.run(list(map(str,[a.llvm_bin/'llvm-ar','rcsD',dispatch_archive,dispatch_object])),check=True)
    (a.out/'thread-entry.json').write_text(json.dumps(dict(entries=entries,overlay_policy='reject until original residency loader exists'),indent=2)+'\n')
    runtime_families={}
    for name,archive,owner in [('thread-entry',dispatch_archive,'generated main code catalog'),('context',a.build/'libheartgold_guest32_context.a','lib/NitroSDK/src/os/os_context.c'),('cache',a.build/'libheartgold_guest32_cache.a','lib/NitroSDK/src/os/os_cache.c')]:
        exports=emitted_symbols(archive,nm=str(a.llvm_bin/'llvm-nm'))
        runtime_families[name]=dict(link_into_image=True,archive=str(archive),sha256=hashlib.sha256(archive.read_bytes()).hexdigest(),symbols={n:owner for n in exports},original_identities={n:n.removeprefix('_guest32_') for n in exports},abi_representation='guest32')
    (a.out/'runtime-providers.json').write_text(json.dumps(dict(families=runtime_families),indent=2)+'\n')
    (a.out/'providers.json').write_text(json.dumps(dict(schema=1,families=families),indent=2)+'\n')
    report=dict(roots=sorted(declared_plan['root_demands']),selected_members=sorted(selected),results=results,conflicts=conflicts,unplaced_data=unplaced,static_end=cursor,counts=dict(discovered=len(members),frontend=sum(m.get('frontend',False) for m in members),selected=len(selected),compiled=sum(r['compiled'] for r in results)))
    (a.out/'closure.json').write_text(json.dumps(report,indent=2)+'\n');print(json.dumps(report['counts']),flush=True)
    read_symbols.validate()
    verify_tools(source_evidence,kind='provider source')
    checkpoint('archives_dispatch_and_provider_manifests')
    profile=dict(total_seconds=time.perf_counter()-started,phases=phases,
        operations=sorted(operations,key=lambda r:r['wall_seconds'],reverse=True),
        counts=report['counts'],workers=workers)
    (a.out/'provider-profile.json').write_text(json.dumps(profile,indent=2)+'\n')
    print('Provider profile: '+json.dumps(phases),flush=True)
    return dict(catalog=catalog_data,manifest=manifest,source_records=records_by_member,source_model=source_model,input_epoch=discovery_inputs)

def cli_closure():
    main()


from contextlib import contextmanager
from image import incremental_run as discovery_run
from image import incremental_copy_artifact as discovery_copy_artifact, incremental_statistics as discovery_artifact_statistics


@contextmanager
def discovery_backend_workspace(root):
    """One build-owned writer; publication never rebases compiler receipts."""
    root=Path(root)
    root.mkdir(parents=True,exist_ok=True)
    with (root/'writer.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        yield root


def discovery_stable_overlay(root, entries):
    """Retain effective virtual bytes under paths unaffected by publication."""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    roots = []
    for index, entry in enumerate(entries):
        target = root / 'virtual' / str(index) / Path(entry['name']).name
        target.parent.mkdir(parents=True, exist_ok=True)
        data = Path(entry['external-contents']).read_bytes()
        if not target.exists() or target.read_bytes() != data:
            target.write_bytes(data)
        roots.append(dict(entry, **{'external-contents': str(target)}))
    overlay = root / 'frontend.json'
    text = json.dumps(dict(version=0, roots=roots))
    if not overlay.exists() or overlay.read_text() != text:
        overlay.write_text(text)
    return overlay, {entry['name']: entry['external-contents'] for entry in roots}


def discovery_compile_frontend(source, cache, destination, clang, flags,
                     virtual_files, tools, inputs, resolved_paths=None, prefixes=None):
    import time
    cache, destination = Path(cache), Path(destination)
    cache.mkdir(parents=True, exist_ok=True)
    destination.mkdir(parents=True, exist_ok=True)
    ir = cache/'guest.ll'
    started = time.perf_counter()
    compiler_flags, prefix_inputs = ([str(clang), *flags], ())
    if prefixes is not None:
        compiler_flags, prefix_inputs = prefixes.apply(compiler_flags, source, Path.cwd())
    prefix_seconds = time.perf_counter()-started
    command = [*compiler_flags, '-S', '-emit-llvm', str(source), '-o', str(ir),
               '-MD', '-MF', str(ir)+'.d']
    arguments = dict(inputs=[source], depfile=str(ir)+'.d', virtual_files=virtual_files,
                     tool_snapshot=tools[str(clang)], input_snapshot=inputs, resolved_paths=resolved_paths)
    result = (prefixes.run(command, [ir], prefix_inputs=prefix_inputs, **arguments)
              if prefixes is not None else discovery_run(command, [ir], **arguments))
    result.prefix_preparation_seconds = prefix_seconds
    result.wall_seconds += prefix_seconds
    (destination/'frontend.log').write_text(result.stdout+result.stderr)
    if not result.returncode:
        discovery_copy_artifact(ir, destination/'guest.ll')
    return result


def discovery_compile_frontends(jobs, workspace, clang, flags, virtual_files, tools, inputs,
                      observe, prefixes, *, codegen, workers, resolved_paths=None):
    """Fresh source actions in a persistent Clang, with per-TU receipts."""
    from concurrent.futures import ThreadPoolExecutor
    from image import incremental_Pending as Pending
    import subprocess
    import time
    if not jobs:
        return {}
    started=time.perf_counter();workspace=Path(workspace);workspace.mkdir(parents=True,exist_ok=True)
    from image import incremental_source_compiler_contract as contract, incremental_source_compiler_run as run_batch
    codegen=Path(codegen).resolve();_,extra=contract(codegen)
    def prepare_job(job):
        cache,destination=Path(job['cache']),Path(job['destination'])
        cache.mkdir(parents=True,exist_ok=True);destination.mkdir(parents=True,exist_ok=True)
        ir=cache/'guest.ll';dep=str(ir)+'.d'
        prefix_started=time.perf_counter()
        actual,prefix_inputs=prefixes.apply([str(clang),*flags],job['source'],Path.cwd())
        prefix_seconds=time.perf_counter()-prefix_started
        command=[*actual,'-S','-emit-llvm',str(job['source']),'-o',str(ir),'-MD','-MF',dep]
        operation=prefixes.prepare(command,[ir],inputs=[job['source'],*extra],depfile=dep,
            prefix_inputs=prefix_inputs,virtual_files=virtual_files,tool_snapshot=tools[str(clang)],
            input_snapshot=inputs,resolved_paths=resolved_paths)
        request=dict(flags=actual,source=str(job['source']),output=str(ir),depfile=dep)
        return job,operation,request,prefix_seconds
    with ThreadPoolExecutor(max_workers=workers) as pool:prepared=list(pool.map(prepare_job,jobs))
    pending=[entry for entry in prepared if isinstance(entry[1],Pending)]
    batch_seconds=0.0;records={};batch_profile=None
    if pending:
        rows,batch_profile=run_batch([r for _,_,r,_ in pending],workspace,codegen,workers=workers)
        batch_seconds=batch_profile['compiler_batch_seconds']
        records={r['output']:r for r in rows}
    completed={}
    for job,operation,request,prefix_seconds in prepared:
        if isinstance(operation,Pending):
            record=records[request['output']]
            result=operation.finish(subprocess.CompletedProcess(operation.command,0,'',record['stderr']),record['seconds'])
        else:result=operation
        result.prefix_preparation_seconds=prefix_seconds;result.wall_seconds+=prefix_seconds
        destination=Path(job['destination']);(destination/'frontend.log').write_text(result.stdout+result.stderr)
        if not result.returncode:discovery_copy_artifact(Path(job['cache'])/'guest.ll',destination/'guest.ll')
        observe(job['member'],'frontend',result);completed[job['member']]=result
    (workspace/'frontend-profile.json').write_text(json.dumps(dict(jobs=len(jobs),compiled=len(pending),
        reused=len(jobs)-len(pending),compiler_batch_seconds=batch_seconds,
        compiler_batch=batch_profile,
        total_seconds=time.perf_counter()-started),indent=2)+'\n')
    return completed


def discovery_discover(record, source, cache, destination, clang, lowerer, flags,
             virtual_files, tools, inputs, observe, resolved_paths=None):
    """Developer-only metadata generation; production uses declared ABI data."""
    record = dict(record)
    cache, destination = Path(cache), Path(destination)
    ir, desc = cache/'guest.ll', cache/'description.json'
    result = discovery_compile_frontend(source,cache,destination,clang,flags,virtual_files,tools,inputs,resolved_paths)
    observe(record['object'], 'frontend', result)
    record.update(frontend=not result.returncode, frontend_diagnostic=result.stderr)
    if result.returncode:
        return record
    result = discovery_run([str(lowerer), str(ir), str(cache/'unused.ll'), '--diagnose', str(desc)],
                 [desc], inputs=[ir], tool_snapshot=tools[str(lowerer)], input_snapshot=inputs)
    observe(record['object'], 'describe', result)
    if result.returncode:
        record['frontend_diagnostic'] += result.stderr
    else:
        record['description'] = json.loads(desc.read_text())
        discovery_copy_artifact(desc, destination/'description.json')
    return record


def discovery_prepare_lower(source_ir, cache, lowerer, abi, image, native, tools, inputs, extra_args=()):
    from image import incremental_prepare as prepare
    return prepare(list(map(str,[lowerer,source_ir,cache/'native.ll','--abi',abi,
        '--native-ir',native,'--image',image,'--guest-externals','--prefix','guest32_',*extra_args])),
        [cache/'native.ll'],inputs=[source_ir,abi,native,image],
        tool_snapshot=tools[str(lowerer)],input_snapshot=inputs)


def discovery_prepare_object(cache, clang, tools, inputs, extra_inputs=()):
    from image import incremental_prepare as prepare
    return prepare(list(map(str,[clang,'-O2','-c',cache/'native.ll','-o',cache/'native.o'])),
        [cache/'native.o'],inputs=[cache/'native.ll',*extra_inputs],
        tool_snapshot=tools[str(clang)],input_snapshot=inputs)


def discovery_publish_object(member, cache, destination, result, observe):
    observe(member,'codegen',result)
    (destination/'object.log').write_text(result.stdout+result.stderr)
    if not result.returncode and Path(cache)!=Path(destination):
        for file in ('abi.json','native.ll','native.o'):
            discovery_copy_artifact(cache/file,destination/file)
    return dict(member=member,compiled=not result.returncode,reason=result.stderr)


def discovery_compile_object(member, cache, destination, clang, tools, inputs, observe):
    from image import incremental_Pending as Pending
    result=discovery_prepare_object(cache,clang,tools,inputs)
    if isinstance(result,Pending):result=result.execute()
    return discovery_publish_object(member,cache,destination,result,observe)


def discovery_compile_objects(jobs, workspace, codegen, clang, tools, inputs, observe, workers):
    """One native Clang batch with independent per-module invalidation."""
    import subprocess
    from image import incremental_Pending as Pending
    codegen=Path(codegen).resolve()
    contract=codegen.with_name('codegen-inputs.json')
    declaration=json.loads(contract.read_text())
    if declaration.get('version')!=1 or len(declaration.get('libraries',[]))!=2:
        raise ValueError('Invalid declared native compiler library inputs')
    extra_inputs=[codegen,contract,*map(Path,declaration['libraries'])]
    pending=[];completed={}
    for job in jobs:
        result=discovery_prepare_object(job['cache'],clang,tools,inputs,extra_inputs)
        if isinstance(result,Pending):pending.append((job,result))
        else:completed[job['member']]=result
    if pending:
        request=workspace/'codegen-jobs.json';report=workspace/'codegen-report.json'
        request.write_text(json.dumps(dict(workers=workers,
            jobs=[operation.command for _,operation in pending]))+'\n')
        report.unlink(missing_ok=True)
        result=subprocess.run([str(codegen),str(request),str(report)],capture_output=True,text=True)
        (workspace/'codegen-batch.log').write_text(result.stdout+result.stderr)
        if result.returncode:
            raise ValueError('Declared native codegen batch failed:\n'+result.stdout+result.stderr)
        records=json.loads(report.read_text())['jobs']
        if (len(records)!=len(pending) or any(record['output']!=operation.command[5]
                for record,(_,operation) in zip(records,pending))):
            raise ValueError('Incomplete native codegen batch report')
        for record,(job,operation) in zip(records,pending):
            completed[job['member']]=operation.finish(
                subprocess.CompletedProcess(operation.command,0,'',record['stderr']),record['seconds'])
    return [discovery_publish_object(job['member'],job['cache'],job['destination'],
            completed[job['member']],observe) for job in jobs]


def discovery_compile_backend(member, source_ir, cache, destination, lowerer, clang,
                    abi, image, native, tools, inputs, observe):
    """Single-module entry retained for isolated fixtures and regressions."""
    from image import incremental_Pending as Pending
    cache,destination=Path(cache),Path(destination)
    cache.mkdir(parents=True,exist_ok=True)
    destination.mkdir(parents=True,exist_ok=True)
    result=discovery_prepare_lower(source_ir,cache,lowerer,abi,image,native,tools,inputs)
    if isinstance(result,Pending):result=result.execute()
    observe(member,'lower',result)
    (destination/'lower.log').write_text(result.stdout+result.stderr)
    if result.returncode:return dict(member=member,compiled=False,reason=result.stderr)
    return discovery_compile_object(member,cache,destination,clang,tools,inputs,observe)


def discovery_compile_backends(jobs, workspace, lowerer, clang, tools, inputs, observe, *, codegen, workers=4):
    """Finite lowering and native Clang batches with per-module receipts."""
    import subprocess
    import time
    from image import incremental_Pending as Pending
    started=time.perf_counter()
    pending=[]
    for job in jobs:
        result=discovery_prepare_lower(job['source_ir'],job['cache'],lowerer,job['abi'],
            job['image'],job['native'],tools,inputs,job.get('extra_args',()))
        if isinstance(result,Pending):pending.append((job,result))
        else:
            observe(job['member'],'lower',result)
            (job['destination']/'lower.log').write_text(result.stdout+result.stderr)
    validation_seconds=time.perf_counter()-started
    batch_seconds=receipt_seconds=0.0
    if pending:
        request=workspace/'lower-jobs.buffer';report=workspace/'lower-report.json'
        from image import original_layout_lower_request as lower_request
        request.write_bytes(lower_request(workers,pending))
        report.unlink(missing_ok=True)
        batch_started=time.perf_counter()
        result=subprocess.run([str(lowerer),'--lower-batch',str(request),str(report)],
            capture_output=True,text=True)
        batch_seconds=time.perf_counter()-batch_started
        (workspace/'lower-batch.log').write_text(result.stdout+result.stderr)
        if result.returncode:
            raise ValueError('Declared provider lowering batch failed:\n'+result.stdout+result.stderr)
        records=json.loads(report.read_text())['jobs']
        if (len(records)!=len(pending) or any(record['output']!=operation.command[2]
                for record,(_,operation) in zip(records,pending))):
            raise ValueError('Incomplete provider lowering batch report')
        receipt_started=time.perf_counter()
        for record,(job,operation) in zip(records,pending):
            result=operation.finish(subprocess.CompletedProcess(operation.command,0,record['stdout'],''),record['seconds'])
            observe(job['member'],'lower',result)
            (job['destination']/'lower.log').write_text(result.stdout)
        receipt_seconds=time.perf_counter()-receipt_started
    codegen_started=time.perf_counter()
    results=discovery_compile_objects(jobs,workspace,codegen,clang,tools,inputs,observe,workers)
    profile=dict(jobs=len(jobs),lowered=len(pending),reused=len(jobs)-len(pending),
        lower_validation_seconds=validation_seconds,lower_batch_seconds=batch_seconds,
        lower_receipt_seconds=receipt_seconds,codegen_and_publication_seconds=time.perf_counter()-codegen_started,
        total_seconds=time.perf_counter()-started,artifact_publication=discovery_artifact_statistics())
    (workspace/'backend-profile.json').write_text(json.dumps(profile,indent=2)+'\n')
    return results

def cli_finish():
    """Finish the existing provider closure, real overlay links and preflight."""
    import argparse,json,subprocess,sys,re,time
    from pathlib import Path
    finish_ROOT=Path(__file__).resolve().parents[2]
    finish_p=argparse.ArgumentParser(description=__doc__)
    for n in ('game','build','out','llvm-bin','lowerer','codegen','image-root'):finish_p.add_argument('--'+n,type=Path,required=True)
    finish_p.add_argument('--compiler',required=True)
    finish_p.add_argument('--provider-plan',type=Path,default=finish_ROOT/'compiler/guest32/catalogue.json')
    finish_p.add_argument('--root-symbol',action='append',default=[],help='Additional source-owned production caller demands')
    finish_a=finish_p.parse_args()
    def finish_run(args):subprocess.run(list(map(str,args)),check=True)
    def finish_finish(stage):
     started=time.perf_counter();phase_started=started;phases={}
     def checkpoint(name):
      nonlocal phase_started
      phases[name]=time.perf_counter()-phase_started;phase_started=time.perf_counter()
     py=[sys.executable,'-B'];driver=finish_ROOT/'compiler/guest32';out=stage;out.mkdir(parents=True,exist_ok=True)
     (out/'complete.stamp').unlink(missing_ok=True)
     build_closure = globals()['build']
     closure_args=argparse.Namespace(**vars(finish_a))
     closure_args.out=out;closure_args.reuse_discovery=True;closure_args.discover_only=False
     for name in ('game','build','llvm_bin','lowerer','codegen','image_root'):
      setattr(closure_args,name,getattr(closure_args,name).resolve())
     snapshot=build_closure(closure_args)
     checkpoint("main_provider_closure")
     build_data = globals()['member_data_main']
     build_data(list(map(str,['--game',finish_a.game,'--out',out/'data','--llvm-bin',finish_a.llvm_bin,'--owner','main',*[x for m in ('lib/MSL_C/asm/MSL_Common_ctype.o','lib/MSL_C/asm/MSL_Common_errno.o','lib/asm/wifi_data.o','lib/asm/wifi_bss.o') for x in ('--member',m)]])),snapshot=snapshot)
     (out/'shared.json').write_bytes((out/'catalog.json').read_bytes())
     checkpoint("main_data")
     from image import build_overlays
     overlays=build_overlays(finish_a.game,finish_a.build,out,finish_a.llvm_bin,finish_a.lowerer,out/'catalog.json',snapshot=snapshot)
     checkpoint("overlay_frontend_lowering_codegen_archives")
     from guest32_closure import main as link_images
     link_images(list(map(str,['--build',finish_a.build,'--compiler',finish_a.compiler,'--lowerer',finish_a.lowerer,'--image-root',out,'--out',out/'links',*[x for m in ('providers.json','data/providers.json','runtime-providers.json') for x in ('--provider-manifest',out/m)]])),snapshot=snapshot,overlays=overlays)
     checkpoint("global_links")
     for ident in (0,38):
      result=json.loads((out/f'links/OVY_{ident}-global.json').read_text())
      if result['returncode'] or result['unresolved']:raise SystemExit('Original image link incomplete: OVY_'+str(ident))
      from native_overlay_link import overlay_preflight_validate as validate_overlay
      validate_overlay(out/f'links/OVY_{ident}-global.dylib')
     # Verify actual Mach-O imports against emitted original-provider evidence.
     registry=json.loads((out/'links/contracts/provider-registry.json').read_text())
     exports={row['native_exported_identity']:row for row in registry['definitions']}
     bindings={}
     for ident in (0,38):
      image=out/f'links/OVY_{ident}-global.dylib'
      report=subprocess.run(['xcrun','dyld_info','-imports',str(image)],capture_output=True,text=True,check=True).stdout
      (out/f'links/OVY_{ident}-imports.txt').write_text(report)
      assert not re.search(r'\s_VCT_(AddConferenceClient|EnableEchoCancel|EnableVAD|SetCodec)\s',report),'native VCT state bridge was pulled'
      bound=[]
      for symbol,owner in re.findall(r'\s(_guest32_\w+)\s+\(from ([^)]+)\)',report):
       assert symbol in exports,('no emitted provider for actual binding',symbol,owner)
       row=exports[symbol]
       expected='heartgold' if row['image_owner']=='main' else 'libheartgold_image_'+row['image_owner'].removeprefix('OVY_')
       assert owner==expected,('wrong Mach-O provider binding',symbol,owner,expected)
       assert row['abi_representation']=='guest32',('guest/native representation mismatch',symbol)
       bound.append(dict(symbol=symbol,binding=owner,provider=row))
      bindings[str(ident)]=bound
     (out/'bindings.json').write_text(json.dumps(bindings,indent=2)+'\n')
     checkpoint('preflight_and_binding_validation')
     (out/'finish-profile.json').write_text(json.dumps(dict(total_seconds=time.perf_counter()-started,phases=phases),indent=2)+'\n')
     print('Provider finish profile: '+json.dumps(phases),flush=True)

     finish_cache.validate()
     (out/'complete.stamp').write_text('Both original overlay image links and preflight passed.\n')

    from image import incremental_publish as finish_publish
    from image import incremental_FinishCache as finish_FinishCache
    for name in ('game','build','out','llvm_bin','lowerer','codegen','image_root','provider_plan'):
     setattr(finish_a,name,getattr(finish_a,name).resolve())
    finish_cache=finish_FinishCache(finish_a,finish_ROOT)
    finish_output_index=finish_a.build/'guest32-publication-outputs.txt'
    finish_outputs=[str(Path(path).relative_to(finish_a.out)) for path in finish_output_index.read_text().splitlines()]
    # Main member IR/ABI is produced in stable compiler workspaces and copied here;
    # it contains original source identities, never transaction-directory names.
    # Data member C contains only emitted original bytes. Root reports, overlays,
    # adapted frontend sources and linker evidence can contain generation paths.
    finish_relocations=[name for name in finish_outputs if name.split('/',1)[0] not in ('src','lib','data')
                 or name in ('data/data.json','data/providers.json')]
    finish_receipts=[name+'.receipt.json' for name in finish_outputs
              if (name.startswith('OVY_') and Path(name).name in
                  ('guest.bc','operations.json','native.ll','native.o'))
              or (name.startswith('data/') and Path(name).name=='data.o')]
    finish_publish(finish_a.out,finish_finish,reuse=finish_cache.reuse,committed=finish_cache.record,outputs=finish_outputs,
            relocations=finish_relocations,receipts=finish_receipts)



if __name__ == "__main__":
    import sys
    tasks = {'member': 'member_cli_member', 'data': 'member_cli_data', 'archive': 'member_cli_archive', 'semantic_slots': 'semantic_slots_cli_semantic_slots', 'semantic_report': 'semantic_slots_cli_semantic_report', 'plan': 'plan_cli_plan', 'catalogue': 'plan_cli_catalogue', 'closure': 'cli_closure', 'finish': 'cli_finish'}
    if len(sys.argv)>2 and sys.argv[1]=="--task":
        task=sys.argv[2]
        del sys.argv[1:3]
    else:
        task='closure'
    globals()[tasks[task]]()
