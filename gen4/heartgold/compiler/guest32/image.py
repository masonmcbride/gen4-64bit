"""HeartGold image planning, original register contracts and provider admission."""
import argparse
import fnmatch
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from collections import Counter, defaultdict
from contextlib import nullcontext
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'compiler'), str(ROOT.parent / 'common/compiler'),
                str(ROOT.parent / 'common/overlays')]
from assembly import SourceLayout, header_constants, parse, raw_layout
from compilation import (CompileProfile, InputEpoch, dependency_paths, dependency_rule, map_jobs,
                         run_incremental, snapshot_tools, verify_tools)
from guest_link import (ABIBuffers, BackendInputs, MAIN_BASE, MAIN_SIZE, allocate_code_addresses,
                        anchored_sections, backend_workspace, compile_backends,
                        compile_shared, overlay_data_sources, plan_overlay, private_inline_plan,
                        recover_sections, shared_extend, shared_plan, verified_sections,
                        whole_program_project, archive_members, provider_abi_freeze, provider_abi_sha)
from native_image_graph import read_catalogue
from native_data_ir import (data_layouts_METADATA, data_layouts_contracts, data_layouts_validate_inputs,
                            geometry)
from native_overlay_link import provider_registry_import_records as whole_program_import_records
from source_rules import (file_sha256, image_manifest, image_owners, path_parser, source_record, source_records, write_if_changed)

def provider_inputs(a):
    paths = [ROOT/'CMakeLists.txt', provider_plan_LOCK, a.provider_plan, a.lowerer,
             a.codegen, Path(a.compiler), Path(sys.executable),
             Path('/usr/bin/otool'), Path('/usr/bin/xcrun')]
    paths += [a.llvm_bin/name for name in ('clang', 'llvm-ar', 'llvm-nm')]
    contract = a.build/'guest32-compiler/codegen-inputs.json'
    paths.append(contract)
    if contract.exists():
        paths.extend(map(Path, json.loads(contract.read_text())['libraries']))
    runtime_inputs=a.build/'guest32-runtime-inputs.txt'
    paths.append(runtime_inputs)
    paths.append(a.build/'guest32-publication-outputs.txt')
    paths.append(a.build/'native-graph/source-records.json')
    if runtime_inputs.exists():
        paths.extend(map(Path,runtime_inputs.read_text().splitlines()))
    registry = a.build/'native-overlays/provider-registry.json'
    paths.append(registry)
    if registry.exists():
        paths.extend(Path(d['artifact']) for d in json.loads(registry.read_text())['definitions']
                     if d['image_owner'] == 'main' and d['abi_representation'] == 'native-arm64')
    # Full source/recipe trees are conservative, including new headers and
    # source-selection contracts; stable backend caches are not inputs.
    directories = (a.game, ROOT, ROOT.parent/'common', a.build/'include',
                      a.build/'generated/files', a.image_root,
                      *(a.build/('guest32-'+n) for n in ('account', 'crc', 'std', 'mi')))
    return paths, directories


def incremental_frontend_cxx_flags(game, member):
    """Honor the original build's exception policy, including per-member rules."""
    common=(game/'common.mk').read_text()
    if not re.search(r'(?m)^EXCCFLAGS\s*:=\s*-Cpp_exceptions off\s*$',common):
        raise ValueError('unproved original default C++ exception policy')
    enabled=False;matches=[]
    for line in (game/'Makefile').read_text().splitlines():
        line=line.split('#',1)[0].strip()
        if not re.search(r'EXCCFLAGS\s*[:+?]?=',line):continue
        rule=re.fullmatch(r'(.+?):\s*(?:private\s+)?EXCCFLAGS\s*:?=\s*-Cpp_exceptions\s+(on|off)',line)
        if not rule:raise ValueError('unsupported original per-member exception rule: '+line)
        for pattern in rule[1].split():
            if not pattern.startswith('$(BUILD_DIR)/'):raise ValueError('unknown original target pattern')
            if fnmatch.fnmatchcase(member,pattern.removeprefix('$(BUILD_DIR)/')):matches.append(rule[2])
    if len(set(matches))>1:raise ValueError('conflicting original C++ exception policies')
    if matches:enabled=matches[-1]=='on'
    return ['-std=gnu++98','-fexceptions' if enabled else '-fno-exceptions']


def incremental_frontend_private_overlay(game, out, records):
    """Reuse approved declaration-only adaptations without native layouts."""
    from native_sources import PRIVATE_FUNCTIONS,guest32_frontend,write_if_changed,GUEST32_PRISTINE_COMPAT
    paths=set()
    for record in records:
        if record['source'] in PRIVATE_FUNCTIONS:
            paths.update((record['source'],PRIVATE_FUNCTIONS[record['source']][0]))
    approved={
        'lib/NitroSDK/src/mic.c',
        'lib/NitroSDK/src/rtc/rtc_api.c',
        'lib/src/nitrocrypto_rc4_fast.c',
        'src/comm_state.c',
        'lib/include/nitro/os/thread.h',
        *GUEST32_PRISTINE_COMPAT,
    }
    selected={r['source'] for r in records}
    paths.update(selected & approved)
    if 'lib/NitroSDK/src/os/os_thread.c' in selected:
        paths.add('lib/include/nitro/os/thread.h')
    roots=[]
    for relative in sorted(paths):
        source=game/relative;target=out/'frontend'/relative
        write_if_changed(target,guest32_frontend(relative,source.read_text(),game))
        roots.append({'type':'file','name':str(source),'external-contents':str(target),'use-external-name':False})
    if not roots:return [],{}
    overlay=out/'frontend.json';write_if_changed(overlay,json.dumps(dict(version=0,roots=roots)))
    return ['-ivfsoverlay',str(overlay)],{r['name']:r['external-contents'] for r in roots}


def incremental_frontend_flags(game, build):
    # The original sources use block-scoped for declarations. GNU89 accepts the
    # syntax but puts repeated loop variables in one scope. Preserve the existing
    # header inline definition convention independently of C99 loop scoping.
    return ['-target','armv5-apple-darwin','-ffreestanding','-fno-builtin',
            '-fsigned-char','-fno-short-enums','-std=gnu99','-fgnu89-inline',
            '-Wno-error=implicit-function-declaration','-Wno-error=implicit-int',
            '-Wno-error=incompatible-pointer-types','-DSDK_ARM9','-DSDK_CODE_ARM',
            '-DSDK_FINALROM','-DHEARTGOLD','-DENGLISH',
            *['-I'+str(d) for d in (build/'include',game/'include',game/'include/library',
                                  game/'lib/include',game/'lib/NitroSDK/include',game/'files',build/'generated/files')],
            '-fmacro-prefix-map='+str(game)+'=.',
            '-O0','-g','-Xclang','-disable-O0-optnone','-Xclang','-disable-llvm-passes']


"""Manifest-complete original guest compilation; never drops failed members."""


def package_image(directory, image, coverage, tool, archive=None):
    if archive is None:
        archive = directory.resolve() / f"libheartgold_overlay_{coverage['image']['id']}.a"
    archive_members(directory, image, coverage, tool, archive)


def archive_image(argv=None, *, coverage=None):
    parser = path_parser(None, 'coverage', 'image-dir', 'archive')
    parser.add_argument('--ar', required=True)
    parser.add_argument('--image-name', required=True)
    args = parser.parse_args(argv)
    if coverage is None:
        coverage = json.loads(args.coverage.read_text())
    package_image(args.image_dir, args.image_name, coverage, args.ar, args.archive)


def build_overlays(game, build, out, llvm_bin, lowerer, catalog, snapshot=None):
    """Compile the two independently owned images within one CPU budget."""
    jobs=min(12,os.cpu_count() or 1)
    large=max(1,min(8,jobs-1))
    small=max(1,jobs-large)
    # One immutable semantic snapshot for both original image consumers.
    manifest=snapshot['manifest'] if snapshot is not None else image_manifest(Path(game)/'main.lsf')
    shared=snapshot['catalog'] if snapshot is not None else json.loads(Path(catalog).read_text())
    source_model=snapshot.get('source_model') if snapshot is not None else None
    if source_model is None:
        source_model_path=Path(build)/'native-graph/source-records.json'
        if source_model_path.is_file():source_model=json.loads(source_model_path.read_text())
    input_epoch=snapshot['input_epoch'] if snapshot is not None and 'input_epoch' in snapshot else InputEpoch()
    prepared=dict(images=manifest,shared=shared,source_model=source_model,input_epoch=input_epoch,
        backend_root=Path(build)/'provider-compilation/overlay-backends',
        tools=snapshot_tools([Path(lowerer).resolve(),Path(llvm_bin).resolve()/'clang',Path(llvm_bin).resolve()/'clang++'],epoch=input_epoch))
    def compile_image(ident):
        directory=Path(out)/f'OVY_{ident}'
        result=main(list(map(str,[
            '--game',game,'--build',build,'--out',directory,'--llvm-bin',llvm_bin,
            '--lowerer',lowerer,'--shared-catalog',catalog,'--image',f'OVY_{ident}',
            '--jobs',large if ident==0 else small])),prepared=prepared)
        package_image(directory, f'OVY_{ident}', result['coverage'], Path(llvm_bin) / 'llvm-ar')
        return ident,result
    return dict(map_jobs(compile_image, (0, 38), min(2, jobs)))

def main(argv=None, *, prepared=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--game',type=Path,default=ROOT.parents[1]/'upstream/pokeheartgold')
    p.add_argument('--build',type=Path,required=True)
    p.add_argument('--out',type=Path,required=True)
    p.add_argument('--llvm-bin',type=Path,required=True)
    p.add_argument('--lowerer',type=Path,required=True)
    p.add_argument('--report-only',action='store_true')
    p.add_argument('--plan-only',action='store_true',help='Describe original members and placements without emitting objects')
    catalog_options=p.add_mutually_exclusive_group()
    catalog_options.add_argument('--shared-catalog',type=Path,help='Use a jointly planned storage and code identity catalog')
    catalog_options.add_argument('--base-catalog',type=Path,help='Extend a base catalog from this image census, then compile it once')
    p.add_argument('--image',default='OVY_0',help='Original overlay name from main.lsf')
    p.add_argument('--jobs',type=int,default=min(8,os.cpu_count() or 1))
    a=p.parse_args(argv);a.game=a.game.resolve();a.build=a.build.resolve();a.out=a.out.resolve();a.out.mkdir(parents=True,exist_ok=True)
    if a.base_catalog:
        if a.plan_only:p.error('--base-catalog already includes planning')
        for name in ('plan.json','shared.json'):(a.out/name).unlink(missing_ok=True)
    if a.jobs<1:p.error('--jobs must be positive')
    profile = CompileProfile(overlay=True)
    a.lowerer=a.lowerer.resolve();a.llvm_bin=a.llvm_bin.resolve()
    tools=prepared['tools'] if prepared is not None else snapshot_tools([a.lowerer,a.llvm_bin/'clang',a.llvm_bin/'clang++'])
    input_snapshot=prepared['input_epoch'].fork() if prepared is not None else InputEpoch()
    def cached_run(command,*args,**kwargs):
        return run_incremental(command,*args,tool_snapshot=tools[str(command[0])],
            input_snapshot=input_snapshot,**kwargs)
    images=prepared['images'] if prepared is not None else image_manifest(a.game/'main.lsf')
    image=images[a.image]
    constants=overlay_id_constants(a.game,images)
    if image['kind']!='Overlay':p.error('--image must name an original overlay')
    source_model=a.build/'native-graph/source-records.json'
    records=source_records(a.game,image['objects'],source_model,model=prepared['source_model'] if prepared is not None else None)
    virtual_flags, virtual_files = incremental_frontend_private_overlay(a.game, a.out, records)
    base_flags = incremental_frontend_flags(a.game, a.build) + virtual_flags

    def member(record):
        r = dict(record)
        source = a.game / r['source']
        r['sha256'] = input_snapshot.fingerprint(source)
        work=a.out/r['object'];work.mkdir(parents=True,exist_ok=True)
        if r['kind'] not in ('C','C++'):
            try:
                layout = SourceLayout.read(source, constants=constants)
                sections, labels, refs = layout.raw, layout.labels, layout.references
                r['layout'] = layout
                r.update(parsed=True,labels={k:list(v) for k,v in labels.items()},bytes={k:len(v) for k,v in sections.items()},
                         relocations=[dict(section=k[0],offset=k[1],expression=v[0],width=v[1]) for k,v in refs.items()],
                         represented=False,issues=[dict(kind='guest-data',source=str(source),line=0,llvm='',reason='shared guest image bytes, labels and relocation lowering required')])
            except ValueError as e:r.update(parsed=False,represented=False,issues=[dict(kind='guest-data',reason=str(e),source=str(source),line=0,llvm='')])
            return r
        ir=work/'guest.bc'
        flags = base_flags
        if r['kind']=='C++':
            # Compile the original C++ ABI, including its real mangled names,
            # vtables and exception operations. Unsupported IR remains fatal.
            flags=[f for f in flags if f not in ('-std=gnu99','-fgnu89-inline')]
            flags += incremental_frontend_cxx_flags(a.game, r['object'])
        args=[str(a.llvm_bin/('clang++' if r['kind']=='C++' else 'clang')),*flags,'-c','-emit-llvm','-fno-discard-value-names',str(source),'-o',str(ir),'-MD','-MF',str(work/'guest.ll.d')]
        run=compile_shared(args,ir,a.build,inputs=[source,a.game/'Makefile',a.game/'common.mk'],
            depfile=str(work/'guest.ll.d'),virtual_files=virtual_files,
            tool_snapshot=tools[args[0]],input_snapshot=input_snapshot)
        profile.observe(r['object'],'frontend',run)
        (work/'frontend.log').write_text(run.stdout+run.stderr);r.update(frontend=run.returncode==0,command=args)
        if run.returncode:
            r.update(compiled=False,issues=[dict(kind='frontend',source=str(source),line=0,llvm='',reason=run.stderr)]);return r
        diag=work/'operations.json'
        run=cached_run([str(a.lowerer),str(ir),str(work/'native.ll'),'--diagnose',str(diag),'--source-ir',str(work/'guest.ll')], [diag,work/'guest.ll'], inputs=[ir])
        profile.observe(r['object'],'describe',run)
        if run.returncode:raise RuntimeError(run.stderr)
        r['description']=json.loads(diag.read_text())
        r['issues']=r['description']['issues'];r['compiled']=False
        return r
    members = map_jobs(member, records, a.jobs)
    layouts = {r['source']: r.pop('layout') for r in members if 'layout' in r}
    # Closed-image identity proof: source-file inlines with only local direct
    # uses may keep their own bodies. Any outside declaration use or nonprivate
    # definition preserves the ownership rejection instead of guessing an ODR.
    identity_args,unsafe=private_inline_plan(members)
    for r in members:
        r['identity_args']=identity_args[r['object']]
        if not r['identity_args']:continue
        work=a.out/r['object'];diag=work/'operations.json'
        run=cached_run([str(a.lowerer),str(work/'guest.bc'),str(work/'native.ll'),'--diagnose',str(diag),*r['identity_args']],
                       [diag],inputs=[work/'guest.bc',a.game/r['source']])
        profile.observe(r['object'],'inline_identity',run)
        if run.returncode:raise RuntimeError(run.stderr)
        r['description']=json.loads(diag.read_text());r['issues']=r['description']['issues']
    (a.out/'inline-identities.json').write_text(json.dumps(dict(unsafe_external_uses=sorted(unsafe),
        members={r['object']:r['identity_args'] for r in members if r['identity_args']}),indent=2)+'\n')
    verify_tools(input_snapshot,kind='input')
    profile.checkpoint('frontend_and_descriptions')
    # Retain a complete original-member census even if code ownership or data
    # placement prevents creating a shared catalog later in this batch.
    (a.out/'frontend-coverage.json').write_text(json.dumps(dict(image=image,
        members=[{k:v for k,v in r.items() if k not in ('description','relocations','labels')} for r in members],
        cpp_total=sum(r['kind']=='C++' for r in members)),indent=2)+'\n')
    historical_layouts=read_catalogue(DEFAULT_PLAN)['original_data_layouts']
    verified = {}
    for r in members:
        if r['kind']!='assembly' or not r.get('parsed'):continue
        layout = layouts[r['source']]
        raw, labels, refs = layout.raw, layout.labels, layout.references
        original_sections=anchored_sections(raw,labels,image['id'])
        if r['source'] in historical_layouts:
            proof=historical_layouts[r['source']]
            assert r['sha256']==proof['source_sha256'],('original data source changed',r['source'])
            if 'image_id' in proof and proof['image_id']!=image['id']:raise ValueError('historical data image owner mismatch')
            verify_recovery(a.game,a.game/r['source'],(raw,labels,refs),proof,constants)
            original_sections.update(verified_sections(raw,labels,refs,proof))
        verified[r['source']] = original_sections
    # Original ARM register contracts are data, not function-name rules in the compiler.
    register_spec=read_catalogue(DEFAULT_PLAN).get('ovy'+str(image['id'])+'_registers',
                   dict(source_hashes={},original_functions={},implicit_r0=[],edges=[]))
    if 'owner' in register_spec and register_spec['owner']!=image['name']:
        raise ValueError('original register contract owner mismatch')
    for relative,digest in register_spec['source_hashes'].items():
        assert file_sha256(a.game / relative)==digest,('register contract source changed',relative)
    register_spec=scoped_spec(image['name'], register_spec)
    validate_machine_edges(a.game,register_spec)
    register_edges=[]
    for edge in register_spec['edges']:
        edge=dict(edge)
        proof=register_spec['original_functions'][edge['function']]
        if edge['mode']=='preserved-argument':
            proof=register_spec['original_functions']['gti2Listen']
            instructions=[x.strip() for x in proof.splitlines() if x.startswith('\t') and not x.startswith('\tarm_func_')]
            assert instructions==['str r1, [r0, #0x20]','bx lr'],instructions
        if edge['mode']=='branch-value':
            assert '\tldr r1, [sb, #0xc]\n\tldr r5, [sb, #4]\n\tstr r1, [sp, #4]' in proof
            wrapper=register_spec['original_functions'][edge['target']]
            assert '\tmov r1, #0\n\tmov r2, r1\n\tbx ip' in wrapper
            assert 'ldr r0,' not in wrapper
        assert edge['evidence'] in proof,('register evidence mismatch',edge)
        edge['source']=str(a.game/edge['source']);register_edges.append(edge)
    contract=read_catalogue(DEFAULT_PLAN)['ovy0_layout']
    for relative,expected in contract['inputs'].items():
        assert file_sha256(a.game / relative)==expected,relative
    groups = contract['groups'] if image['name'] == 'OVY_0' else ()
    record, sections, constraints = plan_overlay(
        a.game, a.out, image['name'], members, layouts, verified,
        register_spec['implicit_r0'], register_edges, groups)
    paused_at = time.perf_counter()
    def compile_prepared(shared_override=None,shared_path=None):
        nonlocal paused_at
        placements = record['assembly_globals']
        if paused_at is None:
            raise ValueError('Prepared image plan already compiled')
        # Time spent waiting for the joint image layout belongs to the caller.
        waited = time.perf_counter() - paused_at
        profile.start += waited
        profile.last += waited
        paused_at = None
        shared=shared_override
        if shared is not None:
            if shared_path is not None:a.shared_catalog=Path(shared_path)
        elif a.base_catalog:
            if image['name']=='OVY_0':
                record['ac_socket_config'] = access_point_contract(a.game, placements, layouts)
            (a.out/'plan.json').write_text(json.dumps(record,separators=(',',':'))+'\n')
            shared = shared_extend(json.loads(a.base_catalog.read_text()),image['name'],record,borrow_base=True)
            a.shared_catalog=a.out/'shared.json'
            a.shared_catalog.write_text(json.dumps(shared,separators=(',',':'))+'\n')
        elif a.shared_catalog:
            shared=prepared['shared'] if prepared is not None else json.loads(a.shared_catalog.read_text())
        plan = None
        if shared is not None:
            plan = shared['images'][image['name']]
            placements = plan['assembly_globals']
            record.update(codes=shared['codes'], register_edges=shared['register_edges'],
                          static_end=shared['static_end'], assembly_globals=placements, c_globals=plan['c_globals'])
        own_globals = record['c_globals']
        code_values = {f['name']: f['address'] for f in record['codes'] if not f['local']}
        if image['name']=='OVY_0':
            record['ac_socket_config'] = access_point_contract(a.game, placements, layouts)
        catalog=a.out/'image.json';catalog.write_text(json.dumps(record,separators=(',',':'))+'\n')
        profile.checkpoint('identity_and_storage_planning')
        absolute_symbols=overlay_id_symbols(a.game,images)
        shared_placements=dict(placements)
        if a.shared_catalog:shared_placements.update(shared['globals'])
        # Preserve the original key-then-public-name fallback for each TU's globals.
        global_views={}
        for r in members:
            for g in r.get('description',{}).get('globals',[]):
                placement=own_globals.get(g['key'],own_globals.get(g['name']))
                if placement is not None:global_views[g['key']]=placement
        abi_buffers=ABIBuffers(shared_placements,absolute_symbols,global_views)
        backend_root=prepared.get('backend_root') if prepared is not None else None
        with (backend_workspace(backend_root/a.image) if backend_root is not None else nullcontext(a.out)) as cache_root:
            backend = BackendInputs(record, a.out, cache_root)
            jobs = [backend.member(r, abi_buffers.render(r['description']['globals']))
                    for r in members if r.get('frontend')]
            if jobs:
                results=compile_backends(jobs,a.out,a.lowerer,a.llvm_bin/'clang',tools,input_snapshot,profile.observe,
                                         codegen=a.build/'guest32-compiler/guest32-codegen',workers=a.jobs)
                members_by_name={r['object']:r for r in members}
                for result in results:
                    r=members_by_name[result['member']];r['compiled']=result['compiled'];r['blocking_diagnostic']=result['reason'] if not result['compiled'] else ''
            else:
                subprocess.run([str(a.lowerer),'--check-image',str(backend.image)],check=True)
        profile.checkpoint('lowering_verification_and_codegen')
        known={n:v['offset'] for n,v in placements.items()};known.update(code_values);known.update({n:v['offset'] for n,v in own_globals.items() if '|' not in n})
        if a.shared_catalog:known.update({n:v['offset'] for n,v in shared['globals'].items()})

        # Resolve original numeric macros separately from guest address identities.
        # Only constants required by parsed original assembly are admitted.
        required = {name for section in sections for ref in section['references'] if ref['width'] < 4
                    for name in re.findall(r'\b[A-Za-z_]\w*\b', ref['expression']) if name not in known}
        header_inventory = a.build / 'guest32-header-inputs.txt'
        if required:
            inventory = header_inventory.read_text().splitlines()
            headers = (Path(path) for path in inventory if Path(path).is_relative_to(a.game / 'include'))
            known.update(header_constants(required, headers, constants))

        data_sources, unresolved = overlay_data_sources(
            a.out, image['id'], members, sections, placements, plan, known)

        def emit_data(r):
            if r['kind']!='assembly' or not r.get('parsed'):return
            work=a.out/r['object'];source=work/'data.c'
            source.write_text('\n'.join(data_sources[r['object']]) + '\n')
            run=cached_run([str(a.llvm_bin/'clang'),'-arch','arm64','-O2','-c',str(source),'-o',str(work/'native.o'),'-MD','-MF',str(work/'data.d')],[work/'native.o'],inputs=[source],depfile=work/'data.d')
            profile.observe(r['object'],'data_codegen',run)
            (work/'object.log').write_text(run.stdout+run.stderr);r['represented']=run.returncode==0
            r['issues']=[] if r['represented'] else r['issues']
        map_jobs(emit_data, members, min(a.jobs, 4))
        (a.out/'data-relocations.json').write_text(json.dumps(dict(external_guest_coordinates=sorted(unresolved),sections=[{k:v for k,v in s.items() if k!='data'} for s in sections]),indent=2)+'\n')
        summary=dict(c_total=sum(r['kind'] in ('C','C++') for r in members),cpp_total=sum(r['kind']=='C++' for r in members),frontend=sum(r.get('frontend',False) for r in members),
                     compiled=sum(r.get('compiled',False) for r in members),data_total=sum(r['kind']=='assembly' for r in members),
                     data_represented=sum(r.get('represented',False) for r in members),
                     issues=dict(Counter(i['kind'] for r in members for i in r['issues'])))
        summary['complete_compilation']=summary['compiled']==summary['c_total'] and summary['data_represented']==summary['data_total'] and not constraints
        verify_tools(input_snapshot,kind='input')
        coverage=dict(image=image,summary=summary,members=members)
        (a.out/'coverage.json').write_text(json.dumps(coverage,separators=(',',':'))+'\n')
        # Root CMake must observe transitive frontend headers too; receipts only
        # help once this driver has actually been scheduled.
        dependencies = {Path(__file__).resolve(), DEFAULT_PLAN.resolve(), header_inventory,
                        a.game/'lib/include/nitro/fs/overlay.h', a.game/'Makefile',
                        a.game/'common.mk', ROOT/'compiler/native_sources.py'}
        if image['name'] == 'OVY_0':
            dependencies.update(a.game/source for source in ACCESS_POINT_INPUTS)
        if source_model.is_file():
            dependencies.add(source_model)
        dependencies.update(map(Path, virtual_files))
        if a.shared_catalog:dependencies.add(a.shared_catalog.resolve())
        if a.base_catalog:dependencies.add(a.base_catalog.resolve())
        # The compiler already recorded its complete observed input set. Do not
        # rediscover receipt files and deserialize that same information again.
        dependencies.update(Path(p) for p in input_snapshot if not Path(p).is_relative_to(a.out))
        dependencies.update(Path(p) for p in tools if not Path(p).is_relative_to(a.out))
        (a.out/'image.d').write_text(dependency_rule(a.out/'complete.stamp', sorted(dependencies)))
        print(json.dumps(summary))
        profile.checkpoint('data_relocations_and_coverage')
        profile.write(a.out / 'compile-profile.json')
        if summary['complete_compilation']:
            verify_tools(tools)
            (a.out/'complete.stamp').write_text('manifest-complete guest compilation\n')
        if not summary['complete_compilation'] and not a.report_only:raise SystemExit(1)
        return dict(coverage=coverage,catalog=record)

    if a.plan_only:
        if image['name']=='OVY_0':
            record['ac_socket_config'] = access_point_contract(a.game, record['assembly_globals'], layouts)
        (a.out/'plan.json').write_text(json.dumps(record,separators=(',',':'))+'\n')
        verify_tools(tools);verify_tools(input_snapshot,kind='input')
        paused_at=time.perf_counter()
        return dict(catalog=record,compile=compile_prepared)
    return compile_prepared()


def overlay_id_constants(game, images):
    """Resolve the authoritative assembly SDK macro using original image IDs."""
    header = (game/'lib/include/nitro/fs/overlay.h').read_text()
    if not re.search(r'(?m)^#define\s+FS_OVERLAY_ID\(name\)\s+SDK_OVERLAY_##name##_ID\s*$', header):
        raise ValueError('original assembly overlay-ID macro changed')
    return {'FS_OVERLAY_ID('+name+')':image['id'] for name,image in images.items()
            if image['kind']=='Overlay'}


def overlay_id_symbols(game, images):
    """C's address expression denotes the original linker's absolute ID value."""
    header = (game/'lib/include/nitro/fs/overlay.h').read_text()
    if not re.search(r'#define\s+FS_OVERLAY_ID\(name\)\s+\(\(u32\)&\(SDK_OVERLAY_\s*##\s*name\s*##\s*_ID\)\)', header):
        raise ValueError('original C overlay-ID macro changed')
    constants = overlay_id_constants(game, images)
    return {'SDK_OVERLAY_'+name+'_ID': constants['FS_OVERLAY_ID('+name+')']
            for name,image in images.items() if image['kind']=='Overlay'}


def verify_recovery(game, source, current, proof, constants):
    """Reproduce new historical proofs; a catalog number is not evidence."""
    provenance=proof['provenance']
    if provenance.get('rule')!='anchored-retained-range-v1':return
    images=image_manifest(game/'main.lsf')
    image=next((v for v in images.values() if v['kind']=='Overlay' and v['id']==proof['image_id']),None)
    relative=str(source.resolve().relative_to(game.resolve()))
    original=str(Path(relative).with_suffix('.o'))
    members=[] if image is None else [m for m in image['objects'] if m==original]
    if (len(members)!=1 or source_record(game,members[0]).get('source')!=relative
            or image_owners(images)[members[0]]!=[image['name']]):
        raise ValueError('historical placement has no unique original image owner: '+relative)
    result=subprocess.run(['git','-C',str(game),'show',provenance['commit']+':'+provenance['path']],
                          capture_output=True)
    if result.returncode or hashlib.sha256(result.stdout).hexdigest()!=provenance['sha256']:
        raise ValueError('missing or changed historical placement evidence: '+str(source))
    text=result.stdout.decode()
    recovered=recover_sections(current,raw_layout(parse(source,text=text,constants=constants)),text,proof['image_id'])
    if recovered!=proof['sections']:
        raise ValueError('historical placement proof does not reproduce: '+str(source))


def registered_tables(game, digest):
    tables, obligations = [], []
    for owner, contract in sorted(data_layouts_contracts().items()):
        policies = contract.get('layouts', {})
        if not policies:
            continue
        try:
            data_layouts_validate_inputs(game, contract, digest)
            if contract.get('blocker'):
                raise ValueError(contract['blocker'])
        except ValueError as error:
            obligations.append(dict(owner=owner, reason=str(error)))
            continue
        for symbol, policy in sorted(policies.items()):
            if not (policy.get('pointers') or policy.get('member_pointers') or policy.get('kind')):
                continue
            try:
                row = geometry(symbol, policy)
                row.update(owner=owner, inputs=contract['inputs'],
                           registry_sha256=digest(data_layouts_METADATA))
                tables.append(row)
            except ValueError as error:
                obligations.append(dict(owner=owner, symbol=symbol, reason=str(error)))
    return tables, obligations


def apply_layout(codes, game):
    source=Path(game)/'lib/NitroSDK/src/os/os_thread.c'
    expected='eb91f80067f2aa05ef0e17d31c3c5c77aec256e7ce1e4e3e2211da1572723ed5'
    for f in codes:
        if f['name']!='OS_CreateThread' or not f['definition']:continue
        if file_sha256(source)!=expected:raise ValueError('OS_CreateThread original source changed')
        if Path(f['origin']).resolve()!=source.resolve() or f['return']!='void' or f['params']!=['ptr','ptr','ptr','ptr','i32','i32']:raise ValueError('OS_CreateThread lifecycle ABI changed')
        for relative,digest in {'lib/include/nitro/os/common/thread_shared.h':'c5912e365f7a55ab466f1c4db082a5fa9ca1222d69b1709b16bac256369123e2','lib/include/nitro/os/context.h':'15cb1600a66fecc17c1a0501539e778eb4a58a5fa5e224dd28c072367904a337'}.items():
            if file_sha256(Path(game) / relative)!=digest:raise ValueError('original context/thread layout changed: '+relative)
        f.update(return_hook='g32_bind_thread_context',return_arguments=[0,3,4])


REVIEWED_OVERLAYS = frozenset(("OVY_0", "OVY_38"))


def validate_machine_edges(game, spec):
    """Validate adjacent ARM call evidence before LLVM register recovery."""
    p=spec.get('provenance',{})
    rule=spec.get('machine_rule')
    if rule not in ('adjacent-call-result-v1','arm-call-contracts-v1'):return
    blob=subprocess.check_output(['git','-C',str(game),'show',p['commit']+':'+p['path']])
    if hashlib.sha256(blob).hexdigest()!=p['sha256']:raise ValueError('changed ARM register evidence')
    text=blob.decode()
    for rename in spec.get('renames',[]):
        diff=subprocess.check_output(['git','-C',str(game),'show',rename['commit'],'--',rename['path'],*([rename['previous_path']] if rename.get('previous_path') else [])],text=True)
        if not all(s in diff for s in rename['evidence']):raise ValueError('unproved historical callee rename')
    for e in spec['edges']:
        proof=spec['original_functions'][e['function']]
        if proof not in text or e['evidence'] not in proof:raise ValueError('unproved ARM function or call edge')
        target=e.get('arm_target',e['target'])
        if rule=='arm-call-contracts-v1':
            if e['mode']=='indirect-result':
                offset=e['arm_result_offset']
                pattern=(r"\tadd r0, sp, #"+re.escape(offset)+r"\n"
                    r"(?:\tstr r[0-9]+, \[sp(?:, #[^\]]+)?\]\n)*"
                    r"\tbl "+re.escape(target)+r"\n\tldr r[0-9]+, \[sp, #"+re.escape(offset)+r"\]")
                if e.get('result_bytes')!=4 or not re.fullmatch(pattern,e['evidence']):
                    raise ValueError('unproved ARM indirect result home')
                provider=spec['original_functions'][e['target']]
                if provider not in text or not re.search(r'\tstr r[0-9]+, \[r0\]',provider):
                    raise ValueError('unproved ARM indirect result store')
            elif e['mode']=='dominating-global':
                label=e['arm_continuation'];literal=e['arm_literal']
                required='\tldr r0, '+literal+' @ ='+e['arm_global_address']+'\n\tldr r0, [r0]\n\tcmp r0, #0\n\tbne '+label
                if e['evidence']!=required or label+':\n\tbl '+target not in proof:
                    raise ValueError('unproved ARM tested global continuation')
            else:raise ValueError('unsupported ARM call contract mode')
            if target!=e['target'] and not any(r['old']==target and r['new']==e['target'] for r in spec.get('renames',[])):
                raise ValueError('unknown ARM call identity')
            continue
        previous=e.get('arm_previous',e['previous'])
        if e['mode']!='previous-result' or e.get('argument',0)!=0:
            raise ValueError('unsupported ARM register evidence shape')
        if e['evidence']!='\tbl '+previous+'\n\tbl '+target:
            raise ValueError('ARM result is not preserved by adjacent direct calls')
        for old,new in ((target,e['target']),(previous,e['previous'])):
            if old!=new and not any(r['old']==old and r['new']==new for r in spec.get('renames',[])):
                raise ValueError('unknown ARM call identity')


def scoped_spec(owner, spec):
    if (spec.get('owner')==owner or (owner in REVIEWED_OVERLAYS and 'owner' not in spec)):
        return spec

    def empty(value):
        if isinstance(value, dict):
            return {key: empty(item) for key, item in value.items()}
        if isinstance(value, list):
            return []
        return value

    return empty(spec)


def validate_trainer_calls(relative, text):
    if str(relative) != "src/scrcmd_battle.c":
        return text
    for fragment in (
        "SysTask **approachTask;",
        "if (TrainerApproach_IsDone(*approachTask) == TRUE) {",
        "if (*approachTask == NULL) {",
        "TrainerApproach_Delete(*approachTask);",
    ):
        expected = 2 if fragment == "SysTask **approachTask;" else 1
        if text.count(fragment) != expected:
            raise ValueError("Original task lifecycle drift: " + fragment)
    return text


def validate_trainer_header(text):
    before = "BOOL TrainerApproach_IsDone(SysTask *task);"
    if text.count(before) != 1:
        raise ValueError("Original trainer public prototype drift")
    return text


def original_script_names(game):
    game = Path(game)
    decl = (game / "include/script.h").read_text()
    if not re.search(
        r"typedef\s+BOOL\s*\(\s*\*\s*ScrCmdFunc\s*\)"
        r"\s*\(\s*ScriptContext\s*\*\s*ctx\s*\)\s*;",
        decl,
    ):
        raise ValueError("Original script callback signature drift")

    source = (game / "src/data/fieldmap/script_cmd_table.h").read_text()
    match = re.search(
        r"const\s+ScrCmdFunc\s+gScriptCmdTable\s*\[\s*\]"
        r"\s*=\s*\{(.*?)\};", source, re.S,
    )
    if not match:
        raise ValueError("Original callback initializer unavailable")
    clean = re.sub(r"/\*.*?\*/|//[^\n]*", "", match.group(1), flags=re.S)
    names = [v.strip() for v in clean.split(",") if v.strip()]
    if not names or any(
        not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", n) for n in names
    ):
        raise ValueError("Original callback initializer requires review")
    return names


ACCESS_POINT_INPUTS = {'lib/NitroDWC/src/ap_connect.c': 'c18173889587609b14cc993dc51c4982b4abf0a8a4693b0b068f29112e9d4601', 'lib/NitroDWC/src/ap_connect_control.c': '232d1850ab8e956a77926dd4ebe4214ad1e236766156ba8712431b8c2d096ff5', 'lib/NitroDWC/asm/dwc_lib_rodata.s': '005b06c27607825c74e17a436136ed908881b3de9f96142503f92ed2662fd75c'}


def access_point_contract(game, placements, layouts):
    for source,digest in ACCESS_POINT_INPUTS.items():
        if file_sha256(game / source)!=digest:
            raise ValueError('AC socket configuration source drift: '+source)
    source=(game/'lib/NitroDWC/src/ap_connect.c').read_text()
    control=(game/'lib/NitroDWC/src/ap_connect_control.c').read_text()
    copy=re.search(r'MI_CpuCopy8\(DWCi_AC_SocketConfigTemplate, cfg, (0x[0-9a-f]+)\)',source)
    size=int(copy[1],16)
    allocation=re.search(r'DWCi_AC_Globals\.p4 = DWCi_AC_Alloc\(4, (0x[0-9a-f]+)\)',control)
    if not allocation or int(allocation[1],16)!=size:
        raise ValueError('AC command allocation/copy extent mismatch')
    if 'return DWCi_AC_Globals.p4;' not in control:
        raise ValueError('AC destination ownership changed')
    layout = layouts['lib/NitroDWC/asm/dwc_lib_rodata.s']
    raw, labels, refs = layout.raw, layout.labels, layout.references
    section,start=labels['DWCi_AC_SocketConfigTemplate']
    next_label=min(p for s,p in labels.values() if s==section and p>start)
    adjacent=labels['ov00_022160F0']
    if next_label-start!=72 or adjacent!=(section,next_label) or size!=88:
        raise ValueError('AC original template/adjacent record extent changed')
    if refs.get((section,next_label))!=('sStr_NINTENDO_DS',4):
        raise ValueError('AC adjacent original guest pointer target changed')
    if placements['ov00_022160F0']['offset']-placements['DWCi_AC_SocketConfigTemplate']['offset']!=72:
        raise ValueError('AC guest source records are no longer contiguous')
    if start+size>len(raw[section]):raise ValueError('AC copy source is incomplete')
    prefix=re.search(r'typedef struct SocCfg \{(.*?)\} SocCfg;',source,re.S)[1]
    fields=re.findall(r'u32\s+(\w+)\s*;',prefix)
    if len(fields)!=9:raise ValueError('AC scalar prefix requires a new layout proof')
    return dict(representation='original guest32; no native pointer widening',
                template_size=72,allocation_size=size,copy_size=size,
                declared_scalar_prefix_size=4*len(fields),
                adjacent_record='ov00_022160F0',adjacent_bytes_copied=16,
                adjacent_pointer='sStr_NINTENDO_DS',pointer_width=4,
                unrelocated_span_sha256=hashlib.sha256(raw[section][start:start+size]).hexdigest(),
                native_SOC_Startup_admitted=False,source_hashes=ACCESS_POINT_INPUTS)


def shared_main():
    p = path_parser(__doc__, 'game', 'build', 'out', 'llvm-bin', 'lowerer')
    p.add_argument('--images',nargs='+',default=['OVY_0','OVY_38'])
    p.add_argument('--prior-catalog',type=Path)
    a=p.parse_args()
    for name in ('game','build','out','llvm_bin','lowerer'):
        setattr(a,name,getattr(a,name).resolve())
    a.out.mkdir(parents=True,exist_ok=True)
    (a.out/'complete.stamp').unlink(missing_ok=True)
    driver = Path(__file__).resolve()
    archive = driver.with_name('closure.py')
    common=['--game',str(a.game),'--build',str(a.build),'--llvm-bin',str(a.llvm_bin),'--lowerer',str(a.lowerer)]
    catalogs={};prepared_images={};manifest=image_manifest(a.game/'main.lsf')
    epoch=InputEpoch()
    model_path=a.build/'native-graph/source-records.json'
    source_model=json.loads(model_path.read_text()) if model_path.is_file() else None
    initial=dict(images=manifest,source_model=source_model,input_epoch=epoch,
                 tools=snapshot_tools([a.lowerer,a.llvm_bin/'clang',a.llvm_bin/'clang++'],epoch=epoch))
    for owner in a.images:
        directory=a.out/owner
        prepared_images[owner] = main([*common,'--image',owner,'--out',str(directory),'--plan-only'],prepared=initial)
        catalogs[owner]=prepared_images[owner]['catalog']
    catalog=a.out/'shared.json'
    prior_path=a.prior_catalog or catalog
    if a.prior_catalog and not prior_path.is_file():
        raise ValueError('prior shared catalog missing: '+str(prior_path))
    previous=json.loads(prior_path.read_text()) if prior_path.is_file() else None
    merged=shared_plan(catalogs, previous)
    # These are native-layout blockers, not permission to widen guest memory.
    # Reuse their source guards while leaving native recipe admission blocked.
    guarded={};storage_contracts=data_layouts_contracts()
    for owner in a.images:
        for member in manifest[owner]['objects']:
            if member not in storage_contracts:continue
            contract=storage_contracts[member];data_layouts_validate_inputs(a.game,contract)
            guarded.update(contract['inputs'])
    merged['source_guards']=guarded
    catalog.write_text(json.dumps(merged,indent=2)+'\n')
    for owner in a.images:
        directory=a.out/owner
        result=prepared_images[owner]['compile'](merged,catalog)
        package_image(directory, owner, result['coverage'], a.llvm_bin / 'llvm-ar')
    dependencies = {driver, archive, ROOT.parent/'common/compiler/guest_link.py', a.game/'main.lsf'}
    if a.prior_catalog and prior_path.resolve()!=catalog.resolve():
        dependencies.add(prior_path.resolve())
    dependencies.update(a.game/path for path in guarded)
    for owner in a.images:
        dependencies.update(Path(path) for path in dependency_paths((a.out/owner/'image.d').read_text())
                            if not Path(path).is_relative_to(a.out))

    (a.out/'shared.d').write_text(dependency_rule(a.out/'complete.stamp', sorted(dependencies)))
    (a.out/'complete.stamp').write_text(file_sha256(catalog)+'\n')


def whole_program_main():
    a = path_parser(__doc__, 'game', 'build', 'out').parse_args()
    closure = a.build / 'provider-closure170'
    inputs = {}

    def read(path):
        raw = path.read_bytes()
        inputs[str(path.resolve())] = hashlib.sha256(raw).hexdigest()
        return json.loads(raw)

    units = []
    discovery_path = closure / 'discovery.json'
    discovery = read(discovery_path)
    discovery_reference=str(discovery_path.resolve())
    for i, record in enumerate(discovery['members']):
        if 'description' in record:
            units.append((f'{discovery_reference}#/members/{i}/description',
                          record['object'], record['description']))
    # Reuse each actual per-TU LLVM diagnosis from the existing image compiler.
    candidates = a.build / 'native-overlays/guest32-admission'
    original_images=image_manifest(a.game/'main.lsf')
    for directory in sorted(candidates/name for name in original_images) if candidates.is_dir() else []:
        coverage_path = directory / 'coverage.json'
        if not directory.is_dir() or not coverage_path.is_file():
            continue
        coverage = read(coverage_path)
        for member in coverage['members']:
            desc_path = directory / member['object'] / 'operations.json'
            if desc_path.is_file():
                units.append((str(desc_path.resolve()) + '#', member['object'], read(desc_path)))
    catalog_path = closure / 'catalog.json'
    catalog = read(catalog_path)
    manifest_path = a.game / 'main.lsf'
    inputs[str(manifest_path.resolve())] = file_sha256(manifest_path)
    result = whole_program_project(image_manifest(manifest_path), units, catalog)
    result['catalog'] = str(catalog_path.resolve())
    catalog_reference=result['catalog']
    result['memory_plan'] = dict(reference=catalog_reference + '#/images',
                                 c_globals=catalog_reference + '#/c_globals',
                                 known_globals=catalog_reference + '#/globals',
                                 production_complete=False)
    result['provider_registry'] = str(closure.resolve() / 'links/contracts/provider-registry.json')
    registry = read(Path(result['provider_registry']))
    result['provider_records'] = len(registry['definitions'])
    result['provider_abi_obligations'] = dict(
        reference=result['provider_registry'] + '#/imports',
        statuses=dict(sorted(Counter(
            r['status'] for r in whole_program_import_records(registry)).items())))
    result['compiler_coverage'] = read(closure / 'closure.json')['counts']
    # A current source mismatch invalidates discovery evidence, not merely its
    # cache. Preserve the exact member as an open obligation.
    for record in discovery['members']:
        if 'source' in record and 'sha256' in record:
            source = a.game / record['source']
            if file_sha256(source) != record['sha256']:
                result['obligations'].append(dict(kind='stale-original-description', member=record['object']))
    result['inputs'] = dict(sorted(inputs.items()))
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(result, indent=2, sort_keys=True) + '\n')
    print(f"{len(result['function_definitions'])} defined identities; "
          f"{len(result['strongly_connected_regions'])} observed dependency regions; "
          f"{len(result['obligations'])} open obligations; production NOT admitted")


DEFAULT_PLAN = Path(__file__).with_name('catalogue.json')
provider_plan_LOCK = Path(__file__).resolve().parents[3] / 'build/sources.lock.json'


def load_provider_plan(path, game, records, requested_roots, *, input_epoch=None):
    fingerprint=input_epoch.fingerprint if input_epoch is not None else file_sha256
    plan = json.loads(Path(path).read_text())
    if "main_provider_plan" in plan:plan = plan["main_provider_plan"]
    if plan.get('version') != 2:
        raise ValueError('Unsupported provider plan version')
    pins = json.loads(provider_plan_LOCK.read_text())['repositories']
    if plan['source_commit'] != pins['upstream/pokeheartgold']['revision']:
        raise ValueError('Provider plan does not match the declared game pin')
    if fingerprint(game/'main.lsf') != plan['source_manifest_sha256']:
        raise ValueError('Original source manifest changed; update the provider plan explicitly')
    members = plan['members']
    names = [m['object'] for m in members]
    if not names or names != sorted(set(names)):
        raise ValueError('Provider plan must contain sorted, unique members')
    original = {r['object']: r for r in records}
    for member in members:
        name = member['object']
        record = original.get(name)
        if record is None or record['kind'] != 'C' or record['source'] != member['source']:
            raise ValueError('Provider plan ownership mismatch: '+name)
        if fingerprint(game/record['source']) != member['source_sha256']:
            raise ValueError('Provider source changed; update its declaration explicitly: '+name)
    selected = set(names)
    compiled = plan['compiled_members']
    hardware = plan['hardware_members']
    if compiled != sorted(set(compiled)) or set(compiled) & hardware.keys() or set(compiled) | hardware.keys() != selected:
        raise ValueError('Provider plan must explicitly partition compiled and hardware members')
    proof = plan['proof_ir_members']
    if proof != sorted(set(proof)) or any(m not in original or original[m]['kind']!='C' for m in proof):
        raise ValueError('Storage proof IR must name unique original C members')
    for root in requested_roots:
        if root not in plan['entrypoints']:
            raise ValueError('Entrypoint is not declared in provider plan: '+root)
        if plan['entrypoints'][root] not in selected:
            raise ValueError('Entrypoint owner is not selected: '+root)
    return plan, selected


DEFAULT_ABI = Path(__file__).with_name('main_provider_abi.json.gz')


def provider_abi_recipe_hashes(fingerprint=None):
    # Only the ARM32 frontend contract belongs in the ABI receipt. Other cache
    # and publication helpers share its module but cannot alter declarations.
    import ast
    import inspect
    def tree(value):
        if isinstance(value,ast.AST):
            return [type(value).__name__,[(key,tree(item)) for key,item in ast.iter_fields(value)]]
        if isinstance(value,list):return [tree(item) for item in value]
        return value
    definitions=[ast.parse(inspect.getsource(function)) for function in
                 (incremental_frontend_flags,incremental_frontend_cxx_flags,incremental_frontend_private_overlay)]
    module=ROOT/'compiler/guest32/image.py'
    if fingerprint is not None:
        fingerprint(module)
    else:
        fingerprint = file_sha256
    result={module.relative_to(ROOT).as_posix():provider_abi_sha(json.dumps([tree(t) for t in definitions],separators=(',',':')).encode())}
    lower = ROOT.parent / 'common/guest32/lower.cpp'
    result['compiler/guest32/lower.cpp'] = fingerprint(lower)
    paths = sorted((ROOT / 'compiler/guest32').glob('*.h'))
    for path in paths:
        result[path.relative_to(ROOT).as_posix()] = fingerprint(path)
    return result


def cli_provider_abi():
    parser = path_parser('Explicit developer-only ABI declaration generation',
                         'discovery', 'game', 'build', 'clang', 'output')
    args = parser.parse_args()
    game, build = args.game.resolve(), args.build.resolve()
    count = provider_abi_freeze(args.discovery.resolve(), game, build, args.clang.resolve(),
                                args.output.resolve(), flags=incremental_frontend_flags(game, build),
                                recipe_hashes=provider_abi_recipe_hashes)
    print('Declared ABI descriptions:', count)


if __name__ == "__main__":
    from source_rules import dispatch
    dispatch('image',
             image=main,
             shared=shared_main,
             whole_program=whole_program_main,
             provider_abi=cli_provider_abi)
