"""Prove storage compatibility and check the links before admitting Guest32 providers."""
import argparse
import json
import re
import subprocess
import sys
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from image import DEFAULT_PLAN, ROOT, original_script_names
from assembly import storage_fields
from compilation import digest as sha256
from guest_link import conflicts, hardware_identities, prove_resident_state, resident_definitions
from native_overlay_link import (generate_contracts, interface, object_symbol_reader,
                                 overlay_bindings_bindings, recorded_link_tokens, symbols)
from source_rules import image_manifest, path_parser, dispatch, source_records, write_if_changed


def prove_state(build, closure, game, lowerer, out):
    # Only these two source-owned structures have reviewed field roles.
    return prove_resident_state(build, closure, game, lowerer, out, DEFAULT_PLAN,
        role_inputs=(*ROLE_INPUTS, 'include/script.h', 'src/data/fieldmap/script_cmd_table.h'),
        typed_plans=typed_plans, typed_names={'gSystem', 'gMainOverlayState'})


def proof_arguments(*extra):
    return path_parser(__doc__, 'build', 'closure', 'lowerer', 'out', *extra).parse_args()


def state_main():
    args = proof_arguments('game')
    r = prove_state(**{name: path.resolve() for name, path in vars(args).items()})
    print(f"{r['byte_compatible']}/{r['conflicts']} resident layouts byte-compatible; {r['blocked']} blocked; execution not admitted")


ROLE_INPUTS={'include/system.h': '5934b8f85966bb3a86b159d53008a6fbe2287d7482275e36f21b2292df1f8d76', 'include/main.h': '243e6fa876ab5d29475416b2b06decf2aae519db3f7e1d028e5ccf4914d92468', 'src/main.c': '863e25fcc674429f89637f4773e08301ad3755ff79a43572c7facdbc2ca6254b'}


def prove_script_command_roles(game, guest, native, fields):
    """Classify original script-table entries; do not authorize execution."""
    count = len(original_script_names(game))
    if (len(fields) != count or guest['size'] != 4 * count
            or native['size'] != 8 * count):
        raise ValueError('Script callback table layout/count mismatch')

    for i, field in enumerate(fields):
        if (field['kind'] != 3 or field['width'] != 4
                or field['guest_offset'] != 4 * i
                or field['native_offset'] != 8 * i):
            raise ValueError('Script callback field projection mismatch')
        field['kind'] = 2

    return count


def typed_plans(rows, game):
    for source,digest in ROLE_INPUTS.items():
        if sha256(game/source)!=digest:raise ValueError('Typed field role source drift: '+source)
    result=[]
    for row in rows:
        if row['status']=='byte-compatible' or not row.get('native_shapes'):continue
        entry=dict(name=row['name'],original_member=row['original_member'],admitted=False)
        result.append(entry)
        try:
            native=row['native_shapes'][0];guest=row['guest_shape']
            fields = storage_fields(guest, native)
            # These roles come from the original System and MainOverlayState
            # declarations. Their callbacks still need actual callable adapters.
            if row['name']=='gScriptCmdTable':
                entry['script_callback_count'] = prove_script_command_roles(
                    game, guest, native, fields)
            if row['name']=='gSystem':
                for f in fields:
                    if f['kind']:f['kind']=2 if f['path'][0] in (0,2,4,5) else 1
            elif row['name']=='gMainOverlayState':
                for f in fields:
                    if f['kind']:f['kind']=1
            for f in fields:
                f['pointee_bytes']=4 if row['name']=='gSystem' and f['kind']==1 and f['path'][0] in (10,len(guest['fields'])-1) else 0
            entry.update(guest_size=guest['size'],native_size=native['size'],fields=fields,
                         reason='Pointee/callable ownership and lifetime remain execution gates')
        except ValueError as error:entry['reason']=str(error)
    return result


def main(argv=None, *, snapshot=None, overlays=None):
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--build',type=Path,required=True);p.add_argument('--compiler',required=True)
    p.add_argument('--image-root',type=Path,help='Jointly planned image directories named OVY_<id>')
    p.add_argument('--out',type=Path);p.add_argument('--lowerer',type=Path,required=True)
    p.add_argument('--diagnostic-stages',action='store_true',help='Reproduce the historical incomplete-provider link experiments')
    p.add_argument('--provider-manifest',type=Path,action='append',default=[],help='Additional source-owned guest providers for measured link experiments')
    return link_images(**vars(p.parse_args(argv)), snapshot=snapshot, overlays=overlays)


def unresolved(stderr):
    return sorted(set(re.findall(r'^\s+"([^"]+)", referenced from:', stderr, re.M)))


def link_images(*, build, compiler, lowerer, image_root, out, provider_manifest,
                diagnostic_stages=False, snapshot=None, overlays=None):
    b = build.resolve()
    out = (out or b / 'guest32-closure').resolve()
    out.mkdir(parents=True, exist_ok=True)
    native_registry=json.loads((b/'native-overlays/provider-registry.json').read_text())
    native_paths = sorted({Path(d['artifact']) for d in resident_definitions(native_registry)})
    account=b/'guest32-account/provider.a';crc=b/'guest32-crc/provider.a'
    mi=b/'libheartgold_guest32_mi.a'
    std=b/'guest32-std/provider.a'
    archives=[(image_root/f'OVY_{i}' if image_root else b/f'guest32-ovy{i}-image')/f'libheartgold_overlay_{i}.a' for i in (0,38)]
    archives=[path.resolve() for path in archives]
    image_catalogs={archive:overlays[ident]['catalog'] if overlays is not None else json.loads((archive.parent/'image.json').read_text()) for ident,archive in zip((0,38),archives)}
    if image_root:
        shared=snapshot['catalog'] if snapshot is not None else json.loads((image_root/'shared.json').read_text())
        for ident,archive in zip((0,38),archives):
            c=image_catalogs[archive]
            assert c['codes']==shared['codes'] and c['static_end']==shared['static_end']
            assert all(c[k]==shared['images'][f'OVY_{ident}'][k] for k in ('assembly_globals','c_globals'))
    runtime=[]
    hardware=[
        b/'libheartgold_guest32_context.a',
        b/'libheartgold_guest32_cache.a',
    ]
    for archive in hardware:
        if not archive.is_file():
            raise ValueError('required Guest32 hardware archive missing: '+str(archive))
    # Current source and consumer catalogs own admission. A historical greedy
    # frontier is neither a declared build input nor evidence for this build.
    game = ROOT.parents[1] / 'upstream/pokeheartgold'
    codes = [f for archive in archives
             for f in image_catalogs[archive]['codes']]
    required = hardware_identities(game, codes,snapshot['manifest'] if snapshot is not None else None)
    common=[str(b/'libheartgold_guest32_runtime.a'),str(b/'libheartgold_guest32_scalar_bridges.a'),str(b/'libheartgold_guest32_libc_memory.a')]
    native_interface=out/'native-main.tbd'
    manifests=[b/'guest32-account/providers.json',b/'guest32-crc/providers.json',b/'guest32-std/providers.json',b/'guest32-mi/providers.json'];catalogs=[]
    additional=[]
    for path in provider_manifest:
        manifests.append(path.resolve())
        for family in json.loads(path.read_text())['families'].values():
            if family.get('link_into_image',False):runtime.append(str(Path(family['archive']).resolve()))
            if family['abi_representation']!='guest32':raise ValueError('experimental manifest requires guest32 representation')
            additional.append(Path(family['archive']).resolve())
    runtime.sort(key=lambda path: 'thread-entry' in path)
    runtime.extend(str(archive.resolve()) for archive in hardware)
    coverages={archive:overlays[ident]['coverage'] if overlays is not None else json.loads((archive.parent/'coverage.json').read_text()) for ident,archive in zip((0,38),archives)}
    candidate_archives = {*native_paths, account, crc, mi, std, *hardware, *archives, *additional,
                          *map(Path, common), *map(Path, runtime)}
    scan_paths = sorted(candidate_archives)
    scan_paths.extend(archive.parent/m['object']/'native.o'
                      for archive in archives for m in coverages[archive]['members'])
    read_symbols,hardware_rows=object_symbol_reader(scan_paths,lowerer,out,required)
    demanded=set().union(*(read_symbols(archive,True) for archive in archives))
    if not required<=demanded:raise ValueError('hardware identities absent from current image imports')
    def hardware_definitions(paths, *, external=False):
        found = defaultdict(list)
        for archive in sorted({Path(path).resolve() for path in paths if Path(path).is_file()}):
            for row in hardware_rows[archive]:
                kind = row['kind']
                eligible = kind in ('T','D','S') if external else kind.upper() in ('T','D','S','B')
                if eligible and row['name'] in required:
                    found[row['name']].append(str(archive))
        return found

    exported = hardware_definitions(hardware, external=True)
    for symbol in sorted(required):
        if len(exported[symbol]) != 1:
            raise ValueError(f'hardware export ownership violation: {symbol} {exported[symbol]}')
    print('PASS source-verified hardware provider contract:',len(required),'unique identities')
    interface(native_interface,'@executable_path/heartgold',set().union(*(read_symbols(path) for path in native_paths)))
    for ident,archive in zip((0,38),archives):
        directory=archive.parent;coverage=coverages[archive];catalog=image_catalogs[archive];catalogs.append(catalog)
        assert coverage['summary']['complete_compilation'] and [m['object'] for m in coverage['members']]==coverage['image']['objects']
        owners={}
        for m in coverage['members']:
            for symbol in sorted(read_symbols(directory/m['object']/'native.o')):
                owners[symbol] = m['object']
        if read_symbols(archive) != owners.keys():
            raise ValueError(f'Guest archive has different exports from its members: {archive}')
        names={'_'+f['native']:f['name'] for f in catalog['codes']}
        names.update({'_guest32_address_'+n:n for n in catalog['assembly_globals']})
        names.update({'_guest32_address_'+n:n for n in catalog['c_globals'] if '|' not in n})
        family=dict(archive=str(archive),sha256=sha256(archive),symbols=owners,
                    original_members={m['object']:m['sha256'] for m in coverage['members']},original_identities=names,import_identities=names,abi_representation='guest32')
        path=out/f'OVY_{ident}-providers.json';path.write_text(json.dumps(dict(families={str(ident):family}),indent=2)+'\n');manifests.append(path)
    # Cross-image references must retain compatible emitted register classes.
    def abi(t):
        if t=='ptr':return 'i32'
        if isinstance(t,str) and t.startswith('i') and t[1:].isdigit() and int(t[1:])<32:return 'i32'
        return t
    for caller,provider in [(catalogs[0],catalogs[1]),(catalogs[1],catalogs[0])]:
        definitions={f['name']:f for f in provider['codes'] if f['definition'] and not f['local']}
        for f in caller['codes']:
            if f['definition'] or f['name'] not in definitions:continue
            d=definitions[f['name']]
            assert all(abi(x)==abi(y) for x,y in zip(f['params'],d['params'])),('incompatible cross-image register classes',f['name'])
            assert len(f['params'])>=len(d['params']),('missing cross-image argument',f['name'])
            assert f['return']=='void' or abi(f['return'])==abi(d['return']),('incompatible cross-image result',f['name'])
    # Reject competing definitions across every admitted provider archive.
    # A hardware-owned identity must have exactly one authoritative definition.
    def validate_hardware_ownership(definitions):
        for symbol in sorted(required):
            providers=definitions.get(symbol,[])
            if len(providers)!=1 or providers!=exported[symbol]:
                raise ValueError(
                    'duplicate or missing hardware provider: '
                    +symbol+' '+str(providers)
                )

    all_definitions=hardware_definitions(candidate_archives)
    validate_hardware_ownership(all_definitions)

    # Negative regression: the actual validator must reject an extra owner.
    for symbol in sorted(required):
        duplicate={k:list(v) for k,v in all_definitions.items()}
        duplicate[symbol].append('synthetic-duplicate.a')
        try:
            validate_hardware_ownership(duplicate)
        except ValueError:
            pass
        else:
            raise AssertionError(
                'duplicate-provider rejection failed: '+symbol
            )

    print('PASS global hardware provider uniqueness:',len(candidate_archives),'candidate artifacts')
    print('PASS duplicate-provider rejection:',len(required),'cases')
    # Resolve the native Apple SDK explicitly. Guest32's generated Mach-O
    # images must use the same system-library search root as the host build.
    sdk = subprocess.run(
        ['xcrun', '--sdk', 'macosx', '--show-sdk-path'],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    if not sdk or not (Path(sdk) / 'usr/lib/libSystem.tbd').is_file():
        raise RuntimeError('macOS SDK libSystem.tbd unavailable: ' + sdk)

    contracts = out/'contracts'
    results = {}

    def link(job):
        phase, ident, archive = job
        destination = out/f'OVY_{ident}-{phase}.dylib'
        # The staging directory changes on every publication. Never embed it in LC_ID_DYLIB.
        args = [compiler, '-isysroot', sdk, '-dynamiclib', '-Wl,-force_load,'+str(archive),
                '-Wl,-install_name,@rpath/'+destination.name]
        # Resolve guest providers before adapters that pull in native copies of guest state.
        if phase == 'global':
            args.extend(runtime)
            args.append('@'+str(contracts/f'image_{ident}.rsp'))
        args.extend(common)
        if phase != 'global':
            args.append(str(native_interface))
        if phase in ('providers', 'admitted', 'source'):
            args.extend([str(account), str(crc)])
        if phase in ('admitted', 'source'):
            args.append(str(mi))
        if phase == 'source':
            args.append(str(std))
        args.extend(['-o', str(destination)])
        cwd = contracts if phase == 'global' else None
        result = subprocess.run(args, cwd=cwd, capture_output=True, text=True)
        log = destination.with_suffix('.log')
        log.write_text(result.stdout+result.stderr)
        missing = unresolved(result.stderr)
        if result.returncode and not missing:
            raise RuntimeError('link failed without symbol diagnostic: '+str(log))
        status = 'not run: image link failed' if result.returncode else 'not run by diagnostic driver'
        record = dict(command=args, returncode=result.returncode, unresolved=missing,
                      log=str(log), preflight=status)
        if cwd:
            record['cwd'] = str(cwd)
        destination.with_suffix('.json').write_text(json.dumps(record, indent=2)+'\n')
        results[phase, ident] = record

    phases=('before','providers','admitted','source','global') if diagnostic_stages else ('global',)
    jobs=[(phase,ident,archive) for phase in phases
          for ident,archive in zip((0,38),archives)]
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures=[]
        def ready():
            read_symbols.validate()
            futures.extend(pool.submit(link,job) for job in jobs)
        generate_contracts([*native_paths,account,crc,mi,std,*additional,*hardware],archives,contracts,
            provider_manifests=manifests,image_names={0:'OVY_0',38:'OVY_38'},
            read_symbols=read_symbols, on_interfaces_ready=ready, relative_responses=True)
        for future in futures:future.result()
    read_symbols.validate()
    if not diagnostic_stages:
        summary={f'OVY_{ident}':dict(returncode=results['global',ident]['returncode'],
                     unresolved=results['global',ident]['unresolved']) for ident in (0,38)}
        (out/'summary.json').write_text(json.dumps(summary,sort_keys=True)+'\n')
        if any(row['returncode'] or row['unresolved'] for row in summary.values()):
            raise ValueError('complete original image link failed: '+str(out/'summary.json'))
        print(json.dumps(summary,sort_keys=True));return
    # Group the measured baseline by actual original definitions, retaining
    # ambiguous alternatives rather than selecting a provider by prefix alone.
    model=json.loads((b/'shared-ds-links/global-report/provider-registry.json').read_text()) if (b/'shared-ds-links/global-report/provider-registry.json').exists() else native_registry
    definitions=defaultdict(list)
    for row in model['definitions']:definitions[row['original_identity']].append(row)
    groups=defaultdict(list)
    declarations={}
    for f in catalogs[0]['codes']:
        if not f['local']:declarations.setdefault(f['name'],f)
    for exported in results[('before',0)]['unresolved']:
        identity=exported[len('_guest32_address_'):] if exported.startswith('_guest32_address_') else exported[len('_guest32_'):] if exported.startswith('_guest32_') else exported[1:]
        candidates=definitions[identity]
        original_members=sorted({row['original_member'] for row in candidates if row.get('original_member')})
        artifacts=sorted({Path(row['artifact']).name for row in candidates})
        key=' | '.join(original_members) or ('native provider archive: '+' | '.join(artifacts) if artifacts else 'provider ownership not yet established')
        declaration=declarations.get(identity)
        if exported.startswith('_guest32_address_'):kind='guest data coordinates; native data address cannot substitute'
        elif not exported.startswith('_guest32_'):kind='native implementation required by existing scalar adapter'
        elif declaration and declaration.get('varargs'):kind='original guest variadic register/stack contract; typed formatting/scanning adapter required'
        elif declaration and ('ptr' in declaration['params'] or declaration['return']=='ptr'):kind='guest-compile original member, or validate checked spans, layouts and callback ownership at native boundary'
        else:kind='exact scalar widths and signedness adapter, or guest-compile original member'
        groups[key].append(dict(exported_identity=exported,original_identity=identity,abi_requirement=kind,
            original_signature={k:declaration[k] for k in ('params','return','varargs')} if declaration else None,
            candidate_owners=sorted({r['image_owner'] for r in candidates})))
    (out/'OVY_0-provider-groups.json').write_text(json.dumps([dict(original_members=k,requirements=v) for k,v in sorted(groups.items(),key=lambda x:-len(x[1]))],indent=2)+'\n')
    summary={}
    for ident in (0,38):
        before=set(results['before',ident]['unresolved']);after=set(results['global',ident]['unresolved']);standalone=set(results['source',ident]['unresolved'])
        previous=set(results['providers',ident]['unresolved'])
        mi_only=set(results['admitted',ident]['unresolved'])
        summary['OVY_'+str(ident)]=dict(before=len(before),after_provider_dependencies=len(standalone),after_global_interfaces=len(after),
            removed_by_provider_batch=sorted(before-standalone),added_provider_dependencies=sorted(standalone-before),
            removed_with_global_interfaces=sorted(before-after),added_with_global_interfaces=sorted(after-before))
        summary['OVY_'+str(ident)].update(before_MI_admission=len(previous),
            removed_by_MI=sorted(previous-mi_only),added_by_MI=sorted(mi_only-previous),
            removed_by_STD=sorted(mi_only-standalone),added_by_STD=sorted(standalone-mi_only))
    summary['actual_failed_guest_image_links_before']=sum(results['before',i]['returncode']!=0 for i in (0,38))
    summary['actual_failed_guest_image_links_after']=sum(results['global',i]['returncode']!=0 for i in (0,38))
    summary['distinct_guest_undefined_before']=len(set().union(*(set(results['before',i]['unresolved']) for i in (0,38))))
    summary['distinct_guest_undefined_after']=len(set().union(*(set(results['global',i]['unresolved']) for i in (0,38))))
    summary['scope']='Complete guest archives; source phase includes account/CRC/MI/STD dependency demands. Providers phase retains the measured 189/76 baseline. Global phase uses global interfaces; executable closure and shared image placement remain unproven. No diagnostic artifact is automatically admitted to game image selection.'
    if image_root:
        summary['scope']='Jointly planned original guest data and code identities; complete separate archives. Actual linker failures remain authoritative. Runtime residency, native call boundaries and executable closure are unproven; no game image admission.'
    (out/'summary.json').write_text(json.dumps(summary,indent=2)+'\n')
    print(json.dumps(summary,indent=2))


def admit(a, report):
    b, closure, out = a.build.resolve(), a.closure.resolve(), a.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    game = ROOT.parents[1]/'upstream/pokeheartgold'

    def run(args, log, *, cwd=None):
        r = subprocess.run(list(map(str, args)), cwd=cwd, capture_output=True, text=True)
        (out/log).write_text(r.stdout+r.stderr)
        return r

    def link(owner, ident, *, archive=None):
        # Only the original consumer and its interface change in an extended link.
        source = 'OVY_0' if archive else owner
        previous = json.loads((closure/f'links/{source}-global.json').read_text())
        if previous['returncode'] or previous['unresolved']:
            raise ValueError('Original image link incomplete: '+source)
        image = out/f'libheartgold_image_{ident}.dylib'
        args = [arg for arg in previous['command'] if not arg.startswith('-Wl,-install_name,')]
        if archive:
            args = ['-Wl,-force_load,'+str(archive) if arg.startswith('-Wl,-force_load,') else arg
                    for arg in args]
            args.append(str(closure/'links/contracts/interfaces/image_0.tbd'))
        args[args.index('-o')+1] = str(image)
        args.append('-Wl,-install_name,@rpath/'+image.name)
        result = run(args, f'{owner}-link.log')
        if result.returncode:
            return result, image, None
        run([sys.executable, '-B', ROOT.parent/'common/overlays/native_overlay_link.py',
             '--task', 'native_overlay_preflight', '--otool', '/usr/bin/otool', image],
            f'{owner}-preflight.log').check_returncode()
        providers = owners if not archive else owners | {symbol: ident for symbol in symbols(archive)}
        return result, image, overlay_bindings_bindings(image, providers)

    # Reuse actual compiled provider contracts, not a handwritten export list.
    registry = json.loads((closure/'links/contracts/provider-registry.json').read_text())
    owners = {}
    for row in registry['definitions']:
        owner = -1 if row['image_owner'] == 'main' else int(row['image_owner'].removeprefix('OVY_'))
        symbol = row['native_exported_identity']
        if symbol in owners and owners[symbol] != owner:
            raise ValueError('nonunique emitted provider: '+symbol)
        owners[symbol] = owner
    manifest = image_manifest(game/'main.lsf')
    sources={row['object']:row for row in source_records(game,
             [member for ident in (0,38) for member in manifest['OVY_'+str(ident)]['objects']],
             b/'native-graph/source-records.json')}
    for ident in (0,38):
        owner = 'OVY_'+str(ident)
        coverage = json.loads((closure/owner/'coverage.json').read_text())
        assert coverage['summary']['complete_compilation']
        assert [m['object'] for m in coverage['members']] == manifest[owner]['objects']
        for member in coverage['members']:
            source = game/sources[member['object']]['source']
            assert sha256(source) == member['sha256']
        r, image, actual = link(owner, ident)
        if r.returncode:
            report['barriers'].append(dict(image=owner, cause='strict-link', diagnostic=r.stderr))
        else:
            report['images'][owner] = dict(path=str(image), sha256=sha256(image),summary=coverage['summary'],bindings=actual,exact_members=True)

    # Whole original consumer images, including C++, go through the same compiler.
    # A standalone synthetic storage plan is never accepted for production.
    base = json.loads((closure/'catalog.json').read_text())
    report['native_partial_links'] = {}
    definitions = {f['name']:f for f in base['codes'] if f['definition'] and not f['local']}
    storage = dict(base['globals'])
    storage.update({k:v for image in base['images'].values() for k,v in image['assembly_globals'].items()})
    # The native Wi-Fi and DWC providers now live in the executable. Replay
    # its exact link in isolation when comparing rejected guest providers.
    target = 'heartgold'
    args = recorded_link_tokens(b, target)
    args[args.index('-o')+1] = str(out/target)
    r = run(args, target+'-link.log', cwd=b)
    missing = unresolved(r.stderr)
    functions, data = {}, {}
    for symbol in missing:
        name = symbol.removeprefix('_')
        if name in definitions:
            f = definitions[name]
            functions[symbol] = dict(source=f['source'],params=f['params'],result=f['return'],
                emitted_guest_provider=owners.get('_'+f['native']),
                admission='not admitted: native arena/callback/pointee ABI requires proof')
        elif name in storage:
            data[symbol] = dict(guest_view=storage[name],admission='not admitted: DS view does not establish native layout or ownership')
    report['native_partial_links'][target] = dict(returncode=r.returncode,unresolved=missing,functions=functions,data=data)
    common = ['--game',game,'--build',b,'--llvm-bin',a.llvm_bin,'--lowerer',a.lowerer]
    # OVY_75's actual link exposes GtsServer_* and title-screen data providers.
    # Compile their complete original owners too, rather than importing a
    # fabricated subset under those names.
    candidates = ['OVY_'+str(i) for i in (39,44,45,73,75,90,91,92,93)]
    candidates += ['OVY_70','intro_title']
    # Compile independent original owners under one bounded worker budget.
    # Publish diagnostics and admission results in original manifest order.
    def compile_candidate(owner):
        directory = out/owner
        command = [sys.executable, '-B', ROOT/'compiler/guest32/image.py',
                   *common, '--out', directory, '--image', owner,
                   '--base-catalog', closure/'catalog.json', '--jobs', '2']
        return subprocess.run(list(map(str, command)), capture_output=True, text=True)

    schedule = sorted(candidates, key=lambda owner: (owner != 'OVY_45', candidates.index(owner)))

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {owner: pool.submit(compile_candidate, owner) for owner in schedule}
        compiled = {owner: futures[owner].result() for owner in candidates}

    for owner in candidates:
        ident = manifest[owner]['id']
        directory = out/owner
        row = report['consumers'][owner] = dict(admitted=False)
        # Census, extend and codegen share the same checked original records.
        # Do not launch a second frontend/planning pass over identical members.
        r = compiled[owner]
        (out/f'{owner}-compile.log').write_text(r.stdout+r.stderr)
        if r.returncode and not (directory/'shared.json').exists():
            row.update(cause='storage-or-ABI-proof' if (directory/'plan.json').exists()
                       else 'original-member-or-code-ownership',diagnostic=r.stderr)
            continue
        if r.returncode:
            row.update(cause='original-caller-compilation',diagnostic=r.stderr)
        else:
            archive = directory/f'libheartgold_overlay_{ident}.a'
            run([sys.executable,ROOT/'compiler/guest32/closure.py', "--task", 'archive','--coverage',directory/'coverage.json','--image-dir',directory,'--archive',archive,'--ar',a.llvm_bin/'llvm-ar','--image-name',owner],f'{owner}-archive.log').check_returncode()
            row.update(archive=str(archive),cause='native-entry-and-state-ownership-not-admitted')
            # Strictly link the complete original caller image with the same
            # main/peer contracts. This does not authorize native callers to
            # call the resulting guest entries or instantiate their state.
            linked, image, actual = link(owner, ident, archive=archive)
            row['link_returncode'] = linked.returncode
            row['unresolved'] = unresolved(linked.stderr)
            if not linked.returncode:
                row.update(image=str(image),bindings=actual)
        coverage = directory/'coverage.json'
        if coverage.is_file():
            row['coverage'] = str(coverage)
            row['summary'] = json.loads(coverage.read_text())['summary']

    # The completed overlay links cannot authorize copies of native main state.
    resident = resident_definitions(json.loads((b/'native-overlays/provider-registry.json').read_text()))
    state = conflicts(resident, json.loads((closure/'discovery.json').read_text())['members'])
    proof_path=b/'execution-boundary/state/state.json'
    if proof_path.exists():
        proof=json.loads(proof_path.read_text())
        fresh=all(Path(path).is_file() and sha256(Path(path))==digest
                  for path,digest in proof['inputs'].items())
        report['shared_state_proof']=dict(fresh=fresh,path=str(proof_path),
            byte_compatible=proof['byte_compatible'] if fresh else 0,
            blocked=proof['blocked'] if fresh else len(state),
            execution_admitted=False,
            requirement='Byte layout alone does not admit native callers, threads or image callbacks')
    report['barriers'].append(dict(cause='shared-main-state-ownership',potential_conflicts=state,requirement='lower participating native caller/state closure or prove typed boundaries; never instantiate a second main state'))
    report['barriers'].append(dict(cause='production-entry-and-lifecycle',requirement='native callers do not supply a guest arena; original guest initializers, per-image reset, callback and thread-entry admission remain required'))


def admission_main():
    a = proof_arguments('llvm-bin')
    out=a.out.resolve();out.mkdir(parents=True,exist_ok=True)
    report=dict(admitted=False, images={}, consumers={}, barriers=[],
                scope='production admission, not name-based ABI substitution')
    try:
        admit(a,report)
    finally:
        # Publish once, preserving partial diagnostics on failure. A write
        # failure must propagate before emitting the expected rejection.
        (out/'admission.json').write_text(json.dumps(report,indent=2)+'\n')
    raise SystemExit('Production guest32 admission rejected; see '+str(out/'admission.json'))


if __name__ == "__main__":
    dispatch('guest32_closure',
             guest32_closure=main,
             guest32_admission=admission_main,
             guest32_state=state_main)
