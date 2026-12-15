"""Compiler commands for guest providers, native proofs, archives and asset plans."""
import argparse
import fcntl
import functools
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'compiler'), str(ROOT.parent / 'common/compiler'),
                str(ROOT.parent / 'common/overlays')]
import image as guest
import guest_link
from compilation import (CompileProfile, GenerationReceipt, InputEpoch, compile_native_program,
                         dependency_rule, ensure_approval, launch_object, publish)
from source_rules import (image_manifest, image_owners, clang_overlay, file_sha256, load_catalogue, path_parser,
                          source_record, source_records, write_if_changed)
from native_overlay_link import (overlay_preflight_validate, package_providers, provider_family, provider_identities,
                                 symbol_owners, symbols as emitted_symbols)


def member_main():
    p = path_parser(__doc__, 'game', 'build', 'out', 'llvm-bin', 'lowerer')
    p.add_argument('--owner',required=True);p.add_argument('--member',required=True)
    p.add_argument('--catalog',type=Path,help='Shared code and guest storage plan; never creates a second allocation for a planned definition')
    a=p.parse_args();a.game=a.game.resolve();a.build=a.build.resolve();a.out=a.out.resolve();a.out.mkdir(parents=True,exist_ok=True)
    a.llvm_bin=a.llvm_bin.resolve();a.lowerer=a.lowerer.resolve()
    images=image_manifest(a.game/'main.lsf')
    image=images[a.owner]
    if a.member not in image['objects']:p.error('member is not owned by selected original image')
    record=source_record(a.game,a.member)
    if record['kind']!='C':p.error('requires complete original C member')
    source = a.game / record['source']
    flags=guest.incremental_frontend_flags(a.game,a.build)
    overlay_flags,overlay_inputs=guest.incremental_frontend_private_overlay(a.game,a.out,[record])
    flags.extend(overlay_flags)
    archive, obj, description, headers, placements, input_snapshot = guest_link.compile_member(
        a, source, flags, overlay_inputs, guest.overlay_id_symbols(a.game, images))
    symbols = emitted_symbols(obj, nm=str(a.llvm_bin / 'llvm-nm'))
    identities, imports = provider_identities(description, placements=placements)
    family = provider_family(a.game, archive, a.member, source, symbols, headers,
        original_identities=identities, import_identities=imports,
        scope='complete original C member; original data coordinates remain external metadata')
    manifest = dict(schema=1, families={Path(a.member).stem: family})
    (a.out/'providers.json').write_text(json.dumps(manifest,indent=2)+'\n')
    dependencies = {source, Path(__file__).resolve(), Path(guest.__file__).resolve(),
                    Path(guest_link.__file__).resolve(), a.game / 'main.lsf'}
    if a.catalog:dependencies.add(a.catalog.resolve())
    dependencies.update(Path(d) for d in input_snapshot if not Path(d).is_relative_to(a.out))

    (a.out/'provider.d').write_text(dependency_rule(archive, sorted(dependencies)))
    print('PASS complete original provider',a.member,len(identities),'functions')


def member_data_main(argv=None, *, snapshot=None):
    p = path_parser(__doc__, 'game', 'out', 'llvm-bin')
    p.add_argument('--owner',required=True);p.add_argument('--member',action='append',required=True)
    a = p.parse_args(argv)
    try:
        return build_data(a.game, a.out, a.llvm_bin, a.owner, a.member, snapshot)
    except ValueError as error:
        p.error(str(error))


MAIN_DATA = ('lib/MSL_C/asm/MSL_Common_ctype.o', 'lib/MSL_C/asm/MSL_Common_errno.o',
             'lib/asm/wifi_data.o', 'lib/asm/wifi_bss.o')


def build_data(game, out, llvm, owner, members, snapshot):
    game, out, llvm = game.resolve(), out.resolve(), llvm.resolve()
    out.mkdir(parents=True, exist_ok=True)
    manifest=snapshot['manifest'] if snapshot is not None else image_manifest(game/'main.lsf')
    original = manifest[owner]['objects']
    cached = snapshot.get('main_data', {}) if snapshot else {}
    for member in members:
        if member not in original:
            raise ValueError('member is not owned by selected original image: ' + member)
    sources = snapshot['source_records'] if snapshot else {m: source_record(game, m) for m in members}
    historical = load_catalogue(guest.DEFAULT_PLAN)['original_data_layouts']
    archive, objects, data = guest_link.compile_data(game, out, llvm, members, sources, historical, cached)
    owners = symbol_owners({m: sorted(emitted_symbols(obj, nm=str(llvm / 'llvm-nm')))
                            for m, obj in objects.items()})
    placements, hashes = data['globals'], data['sources']
    identities={'_guest32_address_'+n:n for n in placements}
    family=dict(archive=str(archive),sha256=file_sha256(archive),original_members=hashes,symbols=owners,original_identities=identities,import_identities={},abi_representation='guest32',scope='complete original data members; explicit loaders require main-image startup integration')
    (out/'providers.json').write_text(json.dumps(dict(schema=1,families={'original-data':family}),indent=2)+'\n')
    (out/'data.json').write_text(json.dumps(data, indent=2)+'\n')
    print('PASS',len(members),'complete original data members;',len(placements),'public guest coordinates')


slots_PRODUCTION_TARGET = r'(?:heartgold_(?:main|overlay_\d+|intro_title)|hg_dwc_services|hg_dwc_main)'


def slots_lifetime_provider_sources(source, build, game):
    """Admit the original provider or its exact source-owned native adaptation."""
    providers = {source.resolve()}
    generated = build / 'native' / source.relative_to(game)
    if generated.exists():
        from native_sources import render
        expected = render(game, source, 'native')
        if generated.read_text() != expected:
            raise ValueError('lifetime provider adaptation differs from declared source: ' + str(generated))
        providers.add(generated.resolve())
    return providers


def slots_main():
    if len(sys.argv) in (3,4) and sys.argv[1]=='ensure':
        ensure_approval(Path(sys.argv[2]),Path(sys.argv[3]) if len(sys.argv)==4 else None);sys.exit(0)
    if len(sys.argv) > 1 and sys.argv[1] == 'launch':
        sys.exit(launch_object(Path(sys.argv[2]), sys.argv[3:], fixture_targets=slots_PRODUCTION_TARGET))
    args = path_parser(__doc__, 'build', 'lowerer').parse_args()
    lock = args.build.resolve() / 'semantic-slots/census.lock'
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open('a') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        game = ROOT.parents[1] / 'upstream/pokeheartgold'
        tables, obligations = guest.registered_tables(game, file_sha256)
        compile_native_program(args.build, args.lowerer, slots_PRODUCTION_TARGET, game=game,
            contracts=load_catalogue(guest.DEFAULT_PLAN), native_tables=tables, table_obligations=obligations,
            providers=slots_lifetime_provider_sources,
            contract_paths=[guest.DEFAULT_PLAN, ROOT / 'compiler/data/catalogue.json'])


report_digest = functools.lru_cache(None)(file_sha256)


@functools.lru_cache(None)
def report_symbols(path):
    rows=[line.split() for line in subprocess.check_output(['nm',str(path)],text=True).splitlines()]
    return ({p[-1] for p in rows if len(p)>=2},
            {p[-1] for p in rows if len(p)>=2 and p[-2]!='U'})


@functools.lru_cache(None)
def report_direct_outputs(build, node):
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
def report_linked_outputs(build, obj):
    """Follow object membership and direct links; archive ordering isn't membership."""
    candidates=[]
    for path in report_direct_outputs(build,str(obj.relative_to(build))):
        if path.suffix=='.a':
            candidates.extend(report_direct_outputs(build,str(path.relative_to(build))))
        else:
            candidates.append(path)
    outputs=set()
    for path in candidates:
        relative=path.relative_to(build)
        if path.name=='heartgold' or (path.suffix=='.dylib' and
                (len(relative.parts)==1 or relative.parts[0]=='native-overlays')):
            outputs.add(path)
    return sorted(outputs)


def semantic_report(build, worklist):
    root=Path(__file__).resolve().parents[2]
    game=root.parents[1]/'upstream/pokeheartgold'
    images=image_manifest(game/'main.lsf')
    owners=image_owners(images)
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
        locator=dict(source=relative,source_sha256=report_digest(original),
                     function=site['function'],instruction=site['instruction'],
                     ir=site['ir'],rule=site['rule'],version=site['version'])
        receipt=dict(site,site_id=hashlib.sha256(json.dumps(locator,sort_keys=True).encode()).hexdigest(),
                     analysis_family=family,
                     original_source=str(original),original_source_sha256=report_digest(original),
                     production_source=row['source'],production_source_sha256=report_digest(row['source']),
                     original_ir_sha256=row['ir_sha256'],
                     selected_ir=row.get('native_ir') if row['transformed'] else row['ir'],
                     selected_ir_sha256=row.get('native_sha256') if row['transformed'] else row['ir_sha256'],
                     compile_command_sha256=hashlib.sha256(json.dumps(row['command']).encode()).hexdigest(),
                     object=str(obj),object_sha256=report_digest(obj),target=target,original_images=providers)
        receipt['receipt_id']=hashlib.sha256((receipt['site_id']+'|'+family).encode()).hexdigest()
        assert report_digest(receipt['selected_ir'])==receipt['selected_ir_sha256']
        assert report_digest(site['module'])==row['ir_sha256']
        if row['transformed']:
            proof_path=Path(str(obj)+'.semantic-slot.json')
            proof=json.loads(proof_path.read_text())
            assert proof['object_sha256']==report_digest(obj),obj
            assert proof['native_sha256']==row['native_sha256'],obj
            approval=Path(row['ir']).with_name('codegen.json')
            assert proof['approval_sha256']==report_digest(approval),obj
            receipt['object_approval']=str(proof_path)
        imported_symbol=site.get('getter') or (site.get('callee') if site['rule']=='R4' and site['status']=='transformed' else None)
        if imported_symbol:
            imported=subprocess.check_output(['nm','-u',str(obj)],text=True)
            assert '_'+imported_symbol in imported,(obj,imported_symbol)
            linked=[]
            for artifact in report_linked_outputs(build,obj):
                all_symbols,defined=report_symbols(artifact)
                if '_'+site['function'] in defined and '_'+imported_symbol in all_symbols:
                    linked.append(dict(path=str(artifact),sha256=report_digest(artifact)))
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
            sources.append(dict(source=relative,source_sha256=report_digest(source),
                images=owners.get(str(Path(relative).with_suffix('.o')),[]),
                resource_anchors=resource_anchors,
                native_site_counts=dict(Counter(s['status'] for s in matched))))
        scenarios.append(dict(scenario,observed_roots=sources,
            current_gameplay_verification='not exercised; checkbox evidence not imported',
            unresolved='transitive call/callback, resource-selection and runtime scenario evidence still required'))
    return dict(schema=1,worklist=str(worklist),worklist_sha256=report_digest(worklist),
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

def report_main():
    a = path_parser(__doc__, 'build', 'worklist', 'output').parse_args()
    evidence=semantic_report(a.build.resolve(),a.worklist.resolve())
    a.output.parent.mkdir(parents=True,exist_ok=True)
    a.output.write_text(json.dumps(evidence,indent=2,sort_keys=True)+'\n')
    print(json.dumps({k:evidence[k] for k in ['production_translation_units','validated_table_contracts','native_site_counts','resource_site_counts']}))


"""Describe original sources and compile a declared main-provider dependency closure.

Definitions come from verified frontend IR and manifest ownership, not lexical
name hits. Compilation uses one declared code catalog and guest storage plan.
Failed original members are retained in the inventory with their diagnostics.
"""


def declared_execution_members(selected, descriptions, hardware, blocked):
    """Compilation validates this plan; its results never choose the plan."""
    required=set(selected)-set(hardware)-set(blocked)
    missing=required-descriptions.keys()
    if missing:
        raise ValueError('Declared providers lack frontend descriptions: '+str(sorted(missing)))
    return required


def provider_arguments(*, finish=False):
    parser = path_parser(__doc__, 'game', 'build', 'out', 'llvm-bin', 'lowerer', 'codegen', 'image-root')
    parser.add_argument('--provider-plan', type=Path, default=guest.DEFAULT_PLAN)
    parser.add_argument('--root-symbol', action='append', default=[], help='Additional production caller demands')
    if finish:
        parser.add_argument('--compiler', required=True)
        parser.set_defaults(reuse_discovery=True, discover_only=False, refresh_abi=False, plan_only=False)
    else:
        parser.add_argument('--discover-only', action='store_true')
        parser.add_argument('--refresh-abi', action='store_true', help='Regenerate the declared ABI during discovery')
        parser.add_argument('--plan-only', action='store_true', help='Plan execution and storage without compiling')
        parser.add_argument('--reuse-discovery', action='store_true', help='Refresh changed inputs in the existing census')
    args = parser.parse_args()
    if args.refresh_abi and not args.discover_only:
        parser.error('--refresh-abi requires --discover-only')
    for name, value in vars(args).items():
        if isinstance(value, Path):
            setattr(args, name, value.resolve())
    return args


def main():
    args = provider_arguments()
    publish(args.out, lambda out: build(args, out))


def build(args, out):
    a = argparse.Namespace(**vars(args))
    a.out = out
    with guest_link.backend_workspace(a.build/'provider-compilation') as workspace:
        return build_in_workspace(a,workspace)


def build_in_workspace(a,workspace):
    profile = CompileProfile()
    a.out.mkdir(parents=True,exist_ok=True)
    discovery_inputs=InputEpoch()
    manifest=image_manifest(a.game/'main.lsf');original=manifest['main']['objects']
    source_model_path=a.build/'native-graph/source-records.json'
    source_model=json.loads(source_model_path.read_text()) if source_model_path.is_file() else None
    records=source_records(a.game,original,model=source_model)
    records_by_member={row['object']:row for row in records}
    declared_plan,selected=guest.load_provider_plan(getattr(a,'provider_plan',guest.DEFAULT_PLAN),
        a.game,records,a.root_symbol,input_epoch=discovery_inputs)
    adapted = provider_sources(a.game, a.out)
    members, compile_members = guest_link.resident_frontend(
        a, workspace, records, adapted, guest.incremental_frontend_flags(a.game, a.build),
        guest.DEFAULT_ABI, guest.provider_abi_recipe_hashes, discovery_inputs, profile)
    if a.discover_only:
        profile.write(a.out / 'discovery-profile.json', rank=False)
        return
    shared=json.loads((a.image_root/'shared.json').read_text())
    descriptions = {m['object']: m['description'] for m in members if 'description' in m}
    catalog = a.out / 'catalog.json'
    earlier = json.loads(catalog.read_text()).get('codes', []) if catalog.is_file() else []
    functions = guest_link.resident_functions(descriptions, shared['codes'], selected, earlier)
    # Selection is source-owned input, never a compilation/search result.
    for name,owner in declared_plan['entrypoints'].items():
        if not any(f['name']==name and f['definition'] and not f['local']
                   for f in descriptions.get(owner,{}).get('functions',[])):
            raise ValueError('Declared entrypoint definition is absent: '+name+' in '+owner)
    print('declared original main providers:',len(selected),flush=True)
    historical = load_catalogue(guest.DEFAULT_PLAN)['original_data_layouts']
    placements, c_globals, cursor, unplaced, main_data = guest_link.resident_storage(
        a.game, shared, members, selected, descriptions, historical, MAIN_DATA)
    guest.apply_layout(functions.values(),a.game)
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
    admitted = {f['key'] for member in expected_compiled
                for f in descriptions[member]['functions'] if f['definition']}
    available = admitted | {f['key'] for f in shared['codes'] if f['definition']}
    for key, f in functions.items():
        f['executable'] = not f['definition'] or key in available
    catalog_data=dict(codes=list(functions.values()),globals=placements,c_globals=c_globals,
        images=shared['images'],static_end=cursor,register_edges=shared.get('register_edges',[]))
    catalog.write_text(json.dumps(catalog_data,indent=2)+'\n')
    # Every declared provider must compile or satisfy its hardware contract.
    absolute_symbols=guest.overlay_id_symbols(a.game,manifest)
    discovered={r['object']:r for r in members}
    # Explicit hardware providers; never counted as original C compilation.

    def admit_hardware(member):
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
                    source_sha256=file_sha256(source),
                    archive_sha256=file_sha256(archive),
                    verified_exports=['_guest32_'+n for n in names])
    compiled = compile_members(catalog_data, absolute_symbols, selected, expected_compiled,
                               declared_plan['proof_ir_members'], hardware_members, admit_hardware)
    if a.plan_only:
        return
    results, workers = compiled
    families = package_providers(a.game, a.out, a.lowerer, results, discovered, functions, discovery_inputs)
    # Production bootstrap dispatch is derived from emitted, admitted main code,
    # never declaration-only or nonresident overlay coordinates.
    dispatch,entries=guest_link.dispatcher(list(functions.values()),admitted)
    dispatch_source=a.out/'thread-entry.c';dispatch_source.write_text(dispatch)
    dispatch_object=a.out/'thread-entry.o';dispatch_archive=a.out/'thread-entry.a'
    subprocess.run(list(map(str,[a.llvm_bin/'clang','-O2','-I'+str(ROOT.parent/'common'),'-c',dispatch_source,'-o',dispatch_object])),check=True)
    guest_link.write_archive(a.llvm_bin / 'llvm-ar', dispatch_archive, [dispatch_object])
    (a.out/'thread-entry.json').write_text(json.dumps(dict(entries=entries,overlay_policy='reject until original residency loader exists'),indent=2)+'\n')
    runtime_families={}
    for name,archive,owner in [('thread-entry',dispatch_archive,'generated main code catalog'),('context',a.build/'libheartgold_guest32_context.a','lib/NitroSDK/src/os/os_context.c'),('cache',a.build/'libheartgold_guest32_cache.a','lib/NitroSDK/src/os/os_cache.c')]:
        exports = sorted(emitted_symbols(archive, nm=str(a.llvm_bin / 'llvm-nm')))
        runtime_families[name]=dict(link_into_image=True,archive=str(archive),sha256=file_sha256(archive),symbols={n:owner for n in exports},original_identities={n:n.removeprefix('_guest32_') for n in exports},abi_representation='guest32')
    (a.out/'runtime-providers.json').write_text(json.dumps(dict(families=runtime_families),indent=2)+'\n')
    (a.out/'providers.json').write_text(json.dumps(dict(schema=1,families=families),indent=2)+'\n')
    report=dict(roots=sorted(declared_plan['root_demands']),selected_members=sorted(selected),results=results,conflicts=[],unplaced_data=unplaced,static_end=cursor,counts=dict(discovered=len(members),frontend=sum(m.get('frontend',False) for m in members),selected=len(selected),compiled=sum(r['compiled'] for r in results)))
    (a.out/'closure.json').write_text(json.dumps(report,indent=2)+'\n');print(json.dumps(report['counts']),flush=True)
    profile.checkpoint('archives_dispatch_and_provider_manifests')
    profile.write(a.out / 'provider-profile.json', counts=report['counts'], workers=workers)
    print('Provider profile: ' + json.dumps(profile.phases), flush=True)
    return dict(catalog=catalog_data, manifest=manifest, source_records=records_by_member,
                source_model=source_model, input_epoch=discovery_inputs, main_data=main_data)


def provider_sources(game, out):
    """Keep the provider ABI checks on the sources Clang sees in each build."""
    from native_sources import guest32_frontend, GUEST32_PRISTINE_COMPAT

    files = {}
    for relative in ('lib/include/nitro/os/thread.h','lib/include/nitro/os/context.h','src/comm_state.c',
                     'lib/NitroSDK/src/os/os_alarm_before_handler.c','lib/NitroSDK/src/os/os_alarm_after_handler.c',
                     'lib/libCPS/src/cps_bignum.c','lib/libVCT/src/vct_audio_send.c',
                     'lib/NitroSDK/src/mic.c','lib/NitroSDK/src/rtc/rtc_api.c','lib/src/nitrocrypto_rc4_fast.c',
                     *GUEST32_PRISTINE_COMPAT):
        source = game / relative
        files[source] = out / 'frontend' / relative
        write_if_changed(files[source], guest32_frontend(relative, source.read_text(), game))

    header = 'include/map_object_behavior.h'
    files[game / header] = out / 'adapted' / header
    write_if_changed(files[game / header], guest.validate_trainer_header((game / header).read_text()))

    # A general adaptation, if present, must precede the task lifecycle check.
    battle = 'src/scrcmd_battle.c'
    source = game / battle
    text = guest.validate_trainer_calls(battle, files.get(source, source).read_text())
    files[source] = out / 'adapted' / battle
    write_if_changed(files[source], text)

    overlay = clang_overlay(files)
    write_if_changed(out / 'frontend.json', json.dumps(overlay))
    return overlay['roots']


def verify_bindings(out):
    """Check the actual Mach-O imports against emitted provider evidence."""
    for ident in (0, 38):
        image = out / f'links/OVY_{ident}-global.dylib'
        result = json.loads(image.with_suffix('.json').read_text())
        if result['returncode'] or result['unresolved']:
            raise ValueError(f'Original image link incomplete: OVY_{ident}')
        overlay_preflight_validate(image)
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
    write_if_changed(out / 'bindings.json', json.dumps(bindings, indent=2) + '\n')


def cli_finish():
    """Publish a complete provider generation only after both global links pass."""
    from admission import link_images

    args = provider_arguments(finish=True)
    cache = GenerationReceipt(args, guest.provider_inputs)

    def finish(out):
        timing = CompileProfile()
        out.mkdir(parents=True, exist_ok=True)
        stamp = out / 'complete.stamp'
        stamp.unlink(missing_ok=True)
        snapshot = build(args, out)
        timing.checkpoint('main_provider_closure')
        build_data(args.game, out / 'data', args.llvm_bin, 'main', MAIN_DATA, snapshot)
        catalog = out / 'catalog.json'
        (out / 'shared.json').write_bytes(catalog.read_bytes())
        timing.checkpoint('main_data')
        overlays = guest.build_overlays(args.game, args.build, out, args.llvm_bin, args.lowerer,
                                        catalog, snapshot=snapshot)
        timing.checkpoint('overlay_frontend_lowering_codegen_archives')
        manifests = [out / name for name in ('providers.json', 'data/providers.json', 'runtime-providers.json')]
        link_images(build=args.build, compiler=args.compiler, lowerer=args.lowerer, image_root=out,
                    out=out / 'links', provider_manifest=manifests, snapshot=snapshot, overlays=overlays)
        timing.checkpoint('global_links')
        verify_bindings(out)
        timing.checkpoint('preflight_and_binding_validation')
        profile = dict(total_seconds=time.perf_counter() - timing.start, phases=timing.phases)
        (out / 'finish-profile.json').write_text(json.dumps(profile, indent=2) + '\n')
        print('Provider finish profile: ' + json.dumps(timing.phases), flush=True)
        cache.validate()
        stamp.write_text('Both original overlay image links and preflight passed.\n')

    output_index=args.build/'guest32-publication-outputs.txt'
    outputs=[str(Path(path).relative_to(args.out)) for path in output_index.read_text().splitlines()]
    # Main member IR/ABI is produced in stable compiler workspaces and copied here;
    # it contains original source identities, never transaction-directory names.
    # Data member C contains only emitted original bytes. Root reports, overlays,
    # adapted frontend sources and linker evidence can contain generation paths.
    relocations=[name for name in outputs if name.split('/',1)[0] not in ('src','lib','data')
                 or name in ('data/data.json','data/providers.json')]
    receipts=[name+'.receipt.json' for name in outputs
              if (name.startswith('OVY_') and Path(name).name in
                  ('guest.bc','operations.json','native.ll','native.o'))
              or (name.startswith('data/') and Path(name).name=='data.o')]
    publish(args.out,finish,reuse=cache.reuse,committed=cache.record,outputs=outputs,
            relocations=relocations,receipts=receipts)


if __name__ == "__main__":
    from source_rules import dispatch
    if sys.argv[1:3] in (['--task', 'plan'], ['--task', 'catalogue']):
        sys.path.insert(0, str(ROOT / 'assets'))
        from asset_manifest import plan_main, plan_cli_catalogue
        dispatch(plan=plan_main, catalogue=plan_cli_catalogue)
        raise SystemExit(0)
    dispatch('closure',
             member=member_main,
             data=member_data_main,
             archive=guest.archive_image,
             semantic_slots=slots_main,
             semantic_report=report_main,
             closure=main,
             finish=cli_finish)
