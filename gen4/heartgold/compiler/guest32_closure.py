import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'common/overlays'))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'common/compiler'))
import argparse
import hashlib
import json
import subprocess


def guest32_state_write(path,text):
    if not path.exists() or path.read_text()!=text:path.write_text(text)


def guest32_state_conflicts(build, closure):
    native=json.loads((build/'native-overlays/provider-registry.json').read_text())
    names={d['original_identity'] for d in native['definitions']
           if d['image_owner']=='main' and d['abi_representation']=='native-arm64'}
    discovery=json.loads((closure/'discovery.json').read_text())
    return [dict(name=g['name'],original_member=m['object'],guest_extent=g['size'])
            for m in discovery['members'] for g in m.get('description',{}).get('globals',[])
            if g['definition'] and not g.get('local') and g['name'] in names]


def guest32_state_emit_bindings(proven):
    text='#include "guest32/guest32.h"\n'
    for i,r in enumerate(proven):
        if not r['name'].replace('_','a').isalnum():raise ValueError('Unsupported original symbol identity')
        text+=f'extern unsigned char state_{i}[] __asm__("_{r["name"]}");\n'
    text+='int HG_Guest32BindProvenMainState(void *ram){\nconst G32_SharedRange ranges[]={\n'
    for i,r in enumerate(proven):text+=f'{{{r["guest_address"]}u,{r["size"]}u,state_{i}}},\n'
    text+='};return g32_bind_shared_ranges(ram,ranges,sizeof(ranges)/sizeof(*ranges));}\n'
    return text


def guest32_state_prove(build,closure,game,lowerer,out):
    from functools import cache
    resolve_text=cache(lambda path: Path(path).resolve())
    resolve=lambda path: resolve_text(str(path))
    out.mkdir(parents=True,exist_ok=True)
    registry=json.loads((build/'semantic-slots/registry.json').read_text())
    catalog=json.loads((closure/'catalog.json').read_text())
    discovery=json.loads((closure/'discovery.json').read_text())
    members={m['object']:m for m in discovery['members']}
    inputs={str(resolve(lowerer)):hashlib.sha256(lowerer.read_bytes()).hexdigest()}
    from native_image_graph import parse_manifest, ownership
    owners=ownership(parse_manifest(game/'main.lsf'))
    for path in (game/'main.lsf',build/'semantic-slots/registry.json',build/'native-overlays/provider-registry.json',closure/'catalog.json',closure/'discovery.json'):
        inputs[str(resolve(path))]=hashlib.sha256(path.read_bytes()).hexdigest()
    state_conflicts=guest32_state_conflicts(build,closure)
    provider_plan=Path(__file__).resolve().parents[1]/'compiler/guest32/catalogue.json'
    declared_proof=set(json.loads(provider_plan.read_text())['main_provider_plan']['proof_ir_members'])
    required_proof={row['original_member'] for row in state_conflicts}
    if required_proof-declared_proof:
        raise ValueError('Storage proof source is not declared: '+str(sorted(required_proof-declared_proof)))
    for member in sorted(required_proof):
        if not (closure/member/'guest.ll').is_file():
            raise ValueError('Declared storage proof IR was not produced: '+member)
    inputs[str(provider_plan)]=hashlib.sha256(provider_plan.read_bytes()).hexdigest()
    recover = guest32_state_guest32_sdk_storage_recover
    sdk_rows,sdk_inputs=recover(build,{r['name'] for r in state_conflicts},out/'sdk')
    inputs.update(sdk_inputs)
    # Index the exact suffix relation once; each conflict formerly scanned all
    # 1,259 native members and repeatedly parsed the same paths.
    native_by_source={};native_hashes={}
    sources={members[row['original_member']]['source'] for row in state_conflicts}
    for record in registry.values():
        parts=Path(record['source']).as_posix().split('/')
        for start in range(1,len(parts)):
            relative='/'.join(parts[start:])
            if relative in sources:
                path=resolve(record['native_ir'] if record['transformed'] else record['ir'])
                native_by_source.setdefault(relative,[]).append(path)
                native_hashes[path]=record['native_sha256'] if record['transformed'] else record['ir_sha256']
    sdk_by_name={}
    for record in sdk_rows:
        for name in record['identities']:sdk_by_name.setdefault(name,[]).append(Path(record['ir']))
    candidates_by_row=[];paths=set()
    for row in state_conflicts:
        source=members[row['original_member']]['source']
        candidates=sorted({resolve(p) for p in native_by_source.get(source,[])+sdk_by_name.get(row['name'],[]) if p.exists()})
        candidates_by_row.append(candidates);paths.update(candidates)
        paths.add(resolve(closure/row['original_member']/'guest.ll'))
    for path in sorted(paths):
        digest=hashlib.sha256(path.read_bytes()).hexdigest()
        if path in native_hashes and digest!=native_hashes[path]:
            raise ValueError('Approved native IR changed: '+str(path))
        inputs[str(path)]=digest
    request=out/'storage-inputs.json';output=out/'storage-contracts.json'
    request.write_text(json.dumps(list(map(str,sorted(paths))))+'\n')
    subprocess.run([str(lowerer),'--storage-contracts',str(request),str(output)],check=True)
    descriptions=json.loads(output.read_text())
    if set(descriptions)!=set(map(str,paths)):raise ValueError('Incomplete storage contract batch')
    def describe(path):return descriptions[str(resolve(path))]
    rows=[]
    for conflict,candidates in zip(state_conflicts,candidates_by_row):
        row=dict(conflict,status='blocked');rows.append(row)
        owner_ok=owners.get(row['original_member'])==['main']
        member=members[row['original_member']];source=game/member['source']
        if hashlib.sha256(source.read_bytes()).hexdigest()!=member['sha256']:
            raise ValueError('Original resident source drift: '+str(source))
        inputs[str(resolve(source))]=member['sha256']
        guest=describe(closure/row['original_member']/'guest.ll')
        native=[]
        for path in candidates:
            if path.exists():
                candidate=describe(path)
                if candidate['pointer_bits']!=64:raise ValueError('Native storage is not ARM64')
                native.extend(g for g in candidate['globals'] if g['name']==row['name'] and not g['local'])
        gs=[g for g in guest['globals'] if g['name']==row['name'] and not g['local']]
        if len(gs)!=1 or not native:
            row['reason']='Actual defining native/guest LLVM storage is unavailable';continue
        g=gs[0];row['native_ir']=str(next(path for path in sorted(set(candidates)) if path.exists() and any(n['name']==row['name'] and not n['local'] for n in describe(path)['globals'])))
        row['guest_shape']=g['shape'];row['native_shapes']=[n['shape'] for n in native]
        if not owner_ok:
            row['reason']='Original storage has section-split or nonresident ownership requiring proof'
            continue
        if guest['pointer_bits']!=32:raise ValueError('Original storage must be ARM32')
        if not guest32_state_pointer_free(g['shape']) or any(not guest32_state_pointer_free(n['shape']) for n in native):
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
    for i,r in enumerate(proven):
        for other in proven[:i]:
            if max(r['guest_address'],other['guest_address'])<min(r['guest_address']+r['size'],other['guest_address']+other['size']):
                raise ValueError('Overlapping backing objects require an explicit common native owner')
    typed=guest32_state_plans(rows,game)
    selected=[r for r in typed if r['name'] in ('gSystem','gMainOverlayState') and 'fields' in r]
    for source in (game/'include/system.h',game/'include/main.h',game/'src/main.c',
                   game/'include/script.h',game/'src/data/fieldmap/script_cmd_table.h'):
        inputs[str(resolve(source))]=hashlib.sha256(source.read_bytes()).hexdigest()
    root=Path(__file__).resolve().parents[1]
    for module in tuple(sys.modules.values()):
        filename=getattr(module,'__file__',None)
        if filename:
            path=resolve(filename)
            if path.suffix=='.py' and path.is_relative_to(root):
                inputs[str(path)]=hashlib.sha256(path.read_bytes()).hexdigest()
    # The batch observes one immutable snapshot; reject changed inputs instead
    # of combining a cached description with a later digest of different bytes.
    for path,digest in inputs.items():
        if hashlib.sha256(Path(path).read_bytes()).hexdigest()!=digest:
            raise ValueError('Storage proof input changed during analysis: '+path)
    guest32_state_write(out/'bindings.c',guest32_state_emit_bindings(proven))
    guest32_state_write(out/'typed-plans.json',json.dumps(typed,indent=2)+'\n')
    guest32_state_write(out/'typed-bindings.c',guest32_state_emit(selected,catalog['c_globals']))
    report=dict(admitted=False,conflicts=len(rows),byte_compatible=len(proven),blocked=len(rows)-len(proven),rows=rows,inputs=inputs,
                invariant='Only existing resident storage is mapped; no initializer copy, duplicate storage or LP64 pointer bytes in guest words',
                execution_admission='Still requires all state, entry, threading and lifecycle contracts')
    guest32_state_write(out/'state.json',json.dumps(report,indent=2)+'\n')
    def escape(path):
        return str(path).replace('\\','\\\\').replace(' ','\\ ').replace('#','\\#').replace('$','$$')
    # SDK probes under out are this command's private intermediates, not inputs
    # that Make must independently produce before it can run this command.
    dependencies=[path for path in sorted(inputs) if not Path(path).is_relative_to(out)]
    guest32_state_write(out/'state.d',escape(out/'state.json')+': '+ ' '.join(map(escape,dependencies))+'\n')
    (out/'state.json').touch()
    return report

def guest32_state_cli_guest32_state():
    p=argparse.ArgumentParser(description=__doc__)
    for n in ('build','closure','game','lowerer','out'):p.add_argument('--'+n,type=Path,required=True)
    a=p.parse_args();r=guest32_state_prove(a.build.resolve(),a.closure.resolve(),a.game.resolve(),a.lowerer.resolve(),a.out.resolve())
    print(f"{r['byte_compatible']}/{r['conflicts']} resident layouts byte-compatible; {r['blocked']} blocked; execution not admitted")



sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'compiler/guest32'))
from image import original_layout_original_script_names as guest32_state_guest32_typed_state_original_script_names


def guest32_state_guest32_typed_state_flat(guest,native,go=0,no=0,path=()):
    if guest['kind']!=native['kind']:raise ValueError('Guest/native field kinds differ')
    kind=guest['kind']
    if kind=='pointer':return [dict(guest_offset=go,native_offset=no,width=4,kind=3,path=path)]
    if kind in ('integer','float'):
        if guest!=native:raise ValueError('Scalar width requires a separate semantic proof')
        return [dict(guest_offset=go,native_offset=no,width=guest['size'],kind=0,path=path)]
    if kind=='array':
        if guest['count']!=native['count']:raise ValueError('Array element counts differ')
        if guest['element']==native['element'] and guest32_state_guest32_typed_state_plain(guest):
            return [dict(guest_offset=go,native_offset=no,width=guest['size'],kind=0,path=path)]
        return [field for i in range(guest['count']) for field in guest32_state_guest32_typed_state_flat(guest['element'],native['element'],go+i*guest['element']['size'],no+i*native['element']['size'],path+(i,))]
    if kind=='struct':
        if len(guest['fields'])!=len(native['fields']):raise ValueError('Native record has different fields')
        return [field for i,(g,n) in enumerate(zip(guest['fields'],native['fields']))
                for field in guest32_state_guest32_typed_state_flat(g['type'],n['type'],go+g['offset'],no+n['offset'],path+(i,))]
    raise ValueError('Unverified aggregate representation')


def guest32_state_guest32_typed_state_plain(shape):
    if shape['kind'] in ('integer','float'):return True
    if shape['kind']=='array':return guest32_state_guest32_typed_state_plain(shape['element'])
    if shape['kind']=='struct':return all(guest32_state_guest32_typed_state_plain(f['type']) for f in shape['fields'])
    return False
guest32_state_pointer_free = guest32_state_guest32_typed_state_plain


guest32_state_guest32_typed_state_ROLE_INPUTS={'include/system.h': '5934b8f85966bb3a86b159d53008a6fbe2287d7482275e36f21b2292df1f8d76', 'include/main.h': '243e6fa876ab5d29475416b2b06decf2aae519db3f7e1d028e5ccf4914d92468', 'src/main.c': '863e25fcc674429f89637f4773e08301ad3755ff79a43572c7facdbc2ca6254b'}


def guest32_state_guest32_typed_state_prove_script_command_roles(game, guest, native, fields):
    """Classify original script-table entries; do not authorize execution."""
    count = len(guest32_state_guest32_typed_state_original_script_names(game))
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


def guest32_state_guest32_typed_state_plans(rows,game):
    import hashlib
    for source,digest in guest32_state_guest32_typed_state_ROLE_INPUTS.items():
        if hashlib.sha256((game/source).read_bytes()).hexdigest()!=digest:raise ValueError('Typed field role source drift: '+source)
    result=[]
    for row in rows:
        if row['status']=='byte-compatible' or not row.get('native_shapes'):continue
        entry=dict(name=row['name'],original_member=row['original_member'],admitted=False)
        result.append(entry)
        try:
            native=row['native_shapes'][0];guest=row['guest_shape']
            fields=guest32_state_guest32_typed_state_flat(guest,native)
            # These roles come from the original System and MainOverlayState
            # declarations. Their callbacks still need actual callable adapters.
            if row['name']=='gScriptCmdTable':
                entry['script_callback_count'] = guest32_state_guest32_typed_state_prove_script_command_roles(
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
guest32_state_plans = guest32_state_guest32_typed_state_plans


def guest32_state_guest32_typed_state_emit(selected,placements):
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
guest32_state_emit = guest32_state_guest32_typed_state_emit

import re
import shlex

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'compiler/guest32'))
from image import incremental_dependency_paths as guest32_state_guest32_sdk_storage_dependency_paths


def guest32_state_guest32_sdk_storage_recover(build,names,out):
    from functools import cache
    resolve_text=cache(lambda path: Path(path).resolve())
    resolve=lambda path: resolve_text(str(path))
    out=resolve(out)
    registry=json.loads((build/'native-overlays/provider-registry.json').read_text())
    providers={r['original_identity']:Path(r['artifact']) for r in registry['definitions']
               if r['image_owner']=='main' and r['abi_representation']=='native-arm64'
               and r['original_identity'] in names and '/libntr/' in r['artifact']}
    database=json.loads((build/'compile_commands.json').read_text())
    groups={};inputs={str(build/'compile_commands.json'):hashlib.sha256((build/'compile_commands.json').read_bytes()).hexdigest()}
    for archive in sorted(set(providers.values())):
        inputs[str(archive)]=hashlib.sha256(archive.read_bytes()).hexdigest()
        r=subprocess.run(['nm','-A','-gU','-P',str(archive)],check=True,capture_output=True,text=True)
        for line in r.stdout.splitlines():
            m=re.match(r'^.*\[([^]]+)\]: _([^ ]+) ([A-Za-z]) ',line)
            if m and providers.get(m[2])==archive:
                groups.setdefault((archive,m[1]),[]).append(m[2])
    rows=[];out.mkdir(parents=True,exist_ok=True)
    commands={}
    for row in database:
        args=row.get('arguments')
        obj=row.get('output')
        if obj is None:
            args=args or shlex.split(row['command'])
            if '-o' not in args:continue
            obj=args[args.index('-o')+1]
        for owner in {part[:-4] for part in Path(obj).parts if part.endswith('.dir')}:
            commands.setdefault((owner,Path(obj).name),[]).append((row,args))
    for (archive,member),identities in groups.items():
        target=archive.stem.removeprefix('lib')
        matches=commands.get((target,member),[])
        if len(matches)!=1:raise ValueError('Nonunique actual SDK compilation owner: '+str((archive,member)))
        row,args=matches[0];args=args or shlex.split(row['command'])
        actual=args[args.index('-o')+1] if '-o' in args else ''
        if Path(actual).name!=member or '/'+target+'.dir/' not in '/'+actual:
            raise ValueError('SDK command/output ownership differs: '+str((archive,member)))
        source=resolve(row['file']);inputs[str(source)]=hashlib.sha256(source.read_bytes()).hexdigest()
        ir=out/(target+'-'+member+'.bc');command=[];i=0
        while i<len(args):
            arg=args[i]
            if arg in ('-o','-MF','-MT','-MQ'):i+=2;continue
            if arg not in ('-c','-MD','-MMD','-MP'):command.append(arg)
            i+=1
        depfile=ir.with_suffix('.d')
        command+=['-c','-emit-llvm','-o',str(ir),'-MD','-MF',str(depfile)]
        result=subprocess.run(command,cwd=row['directory'],capture_output=True,text=True)
        (ir.with_suffix('.log')).write_text(result.stdout+result.stderr)
        if result.returncode:raise ValueError('Actual SDK storage frontend failed: '+str(source)+'\n'+result.stderr)
        for dependency in [command[0],*guest32_state_guest32_sdk_storage_dependency_paths(depfile.read_text())]:
            path=str(resolve(Path(row['directory'])/dependency))
            if path not in inputs:inputs[path]=hashlib.sha256(Path(path).read_bytes()).hexdigest()
        rows.append(dict(ir=str(ir),source=str(source),artifact=str(archive),member=member,identities=identities,command=command))
    (out/'providers.json').write_text(json.dumps(dict(providers=rows,inputs=inputs),indent=2))
    return rows,inputs



"""Actual complete guest-image link attempts using the existing global linker."""
sys.path.insert(0, str(Path(__file__).resolve().parent))
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from native_overlay_link import generate_contracts, interface, object_symbol_reader


def hardware_identities(game, codes, manifest=None):
    """Check current consumer ABI against pinned, main-owned SDK definitions."""
    from native_image_graph import parse_manifest
    if manifest is None:manifest = parse_manifest(game / 'main.lsf')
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
        if hashlib.sha256(source.read_bytes()).hexdigest() != digest:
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


def main(argv=None, *, snapshot=None, overlays=None):
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--build',type=Path,required=True);p.add_argument('--compiler',required=True)
    p.add_argument('--image-root',type=Path,help='Jointly planned image directories named OVY_<id>')
    p.add_argument('--out',type=Path);p.add_argument('--lowerer',type=Path,required=True)
    p.add_argument('--diagnostic-stages',action='store_true',help='Reproduce the historical incomplete-provider link experiments')
    p.add_argument('--provider-manifest',type=Path,action='append',default=[],help='Additional source-owned guest providers for measured link experiments')
    a=p.parse_args(argv);b=a.build.resolve();out=(a.out or b/'guest32-closure').resolve();out.mkdir(parents=True,exist_ok=True)
    native_registry=json.loads((b/'native-overlays/provider-registry.json').read_text())
    native_paths=sorted({Path(d['artifact']) for d in native_registry['definitions'] if d['image_owner']=='main' and d['abi_representation']=='native-arm64'})
    account=b/'guest32-account/provider.a';crc=b/'guest32-crc/provider.a'
    mi=b/'libheartgold_guest32_mi.a'
    std=b/'guest32-std/provider.a'
    archives=[(a.image_root/f'OVY_{i}' if a.image_root else b/f'guest32-ovy{i}-image')/f'libheartgold_overlay_{i}.a' for i in (0,38)]
    archives=[path.resolve() for path in archives]
    image_catalogs={archive:overlays[ident]['catalog'] if overlays is not None else json.loads((archive.parent/'image.json').read_text()) for ident,archive in zip((0,38),archives)}
    if a.image_root:
        shared=snapshot['catalog'] if snapshot is not None else json.loads((a.image_root/'shared.json').read_text())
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
    game = Path(__file__).resolve().parents[1].parents[1] / 'upstream/pokeheartgold'
    codes = [f for archive in archives
             for f in image_catalogs[archive]['codes']]
    required = hardware_identities(game, codes,snapshot['manifest'] if snapshot is not None else None)
    common=[str(b/'libheartgold_guest32_runtime.a'),str(b/'libheartgold_guest32_scalar_bridges.a'),str(b/'libheartgold_guest32_libc_memory.a')]
    native_interface=out/'native-main.tbd'
    manifests=[b/'guest32-account/providers.json',b/'guest32-crc/providers.json',b/'guest32-std/providers.json',b/'guest32-mi/providers.json'];catalogs=[]
    additional=[]
    for path in a.provider_manifest:
        manifests.append(path.resolve())
        for family in json.loads(path.read_text())['families'].values():
            if family.get('link_into_image',False):runtime.append(str(Path(family['archive']).resolve()))
            if family['abi_representation']!='guest32':raise ValueError('experimental manifest requires guest32 representation')
            additional.append(Path(family['archive']).resolve())
    runtime.sort(key=lambda path: 'thread-entry' in path)
    runtime.extend(str(archive.resolve()) for archive in hardware)
    coverages={archive:overlays[ident]['coverage'] if overlays is not None else json.loads((archive.parent/'coverage.json').read_text()) for ident,archive in zip((0,38),archives)}
    scan_paths=[*native_paths,account,crc,mi,std,*hardware,*archives,*additional,
                *map(Path,common),*map(Path,runtime)]
    scan_paths.extend(archive.parent/m['object']/'native.o'
                      for archive in archives for m in coverages[archive]['members'])
    read_symbols,hardware_rows=object_symbol_reader(scan_paths,a.lowerer,out,required)
    demanded=set().union(*(read_symbols(archive,True) for archive in archives))
    if not required<=demanded:raise ValueError('hardware identities absent from current image imports')
    exported={}
    for archive in hardware:
        for row in hardware_rows[archive]:
            if row['name'] in required and row['kind'] in ('T','D','S'):
                exported.setdefault(row['name'],[]).append(str(archive))
    for symbol in sorted(required):
        if len(exported.get(symbol,[]))!=1:
            raise ValueError('hardware export ownership violation: '+symbol+' '+str(exported.get(symbol,[])))
    print('PASS source-verified hardware provider contract:',len(required),'unique identities')
    interface(native_interface,'@executable_path/heartgold',set().union(*(read_symbols(path) for path in native_paths)))
    for ident,archive in zip((0,38),archives):
        directory=archive.parent;coverage=coverages[archive];catalog=image_catalogs[archive];catalogs.append(catalog)
        assert coverage['summary']['complete_compilation'] and [m['object'] for m in coverage['members']]==coverage['image']['objects']
        owners={}
        for m in coverage['members']:
            for symbol in read_symbols(directory/m['object']/'native.o'):owners[symbol]=m['object']
        actual=read_symbols(archive);assert actual==owners.keys()
        names={'_'+f['native']:f['name'] for f in catalog['codes']}
        names.update({'_guest32_address_'+n:n for n in catalog['assembly_globals']})
        names.update({'_guest32_address_'+n:n for n in catalog['c_globals'] if '|' not in n})
        family=dict(archive=str(archive),sha256=hashlib.sha256(archive.read_bytes()).hexdigest(),symbols=owners,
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
    candidate_archives=set(hardware)
    candidate_archives.update((account,crc,mi,std))
    candidate_archives.update(additional)
    candidate_archives.update(archives)
    candidate_archives.update(Path(path) for path in common)
    candidate_archives.update(Path(path) for path in runtime)
    candidate_archives.update(native_paths)

    def hardware_definitions(paths):
        found={}
        for archive in sorted({Path(path).resolve() for path in paths if Path(path).is_file()}):
            for row in hardware_rows[archive]:
                symbol,kind=row['name'],row['kind']
                if symbol in required and kind.upper() in ('T','D','S','B'):
                    found.setdefault(symbol,[]).append(str(archive))
        return found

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

    print('PASS global hardware provider uniqueness:',
          len(candidate_archives),'candidate artifacts')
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

    contracts=out/'contracts'
    results={}
    def link(job):
            phase,ident,archive=job
            destination=out/f'OVY_{ident}-{phase}.dylib'
            args=[a.compiler,'-isysroot',sdk,'-dynamiclib','-Wl,-force_load,'+str(archive)]
            # Prefer the verified original guest providers before optional
            # native scalar adapters; otherwise a pulled adapter object can
            # reintroduce native copies of state already owned by guest main.
            if phase=='global':
                args+=runtime
                args+=['@'+str(contracts/f'image_{ident}.rsp')]
            args+=common
            if phase!='global':args+=[str(native_interface)]
            if phase in ('providers','admitted','source'):args += [str(account),str(crc)]
            if phase in ('admitted','source'):args += [str(mi)]
            if phase=='source':args += [str(std)]
            args+=['-o',str(destination)]
            r=subprocess.run(args,capture_output=True,text=True);log=out/f'OVY_{ident}-{phase}.log';log.write_text(r.stdout+r.stderr)
            missing=sorted(set(re.findall(r'^\s+"([^"]+)", referenced from:',r.stderr,re.M)))
            if r.returncode and not missing:raise RuntimeError('link failed without symbol diagnostic: '+str(log))
            record=dict(command=args,returncode=r.returncode,unresolved=missing,log=str(log),
                        preflight='not run: image link failed' if r.returncode else 'not run by diagnostic driver')
            (out/f'OVY_{ident}-{phase}.json').write_text(json.dumps(record,indent=2)+'\n');results[(phase,ident)]=record
    phases=('before','providers','admitted','source','global') if a.diagnostic_stages else ('global',)
    jobs=[(phase,ident,archive) for phase in phases
          for ident,archive in zip((0,38),archives)]
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures=[]
        def ready():
            read_symbols.validate()
            futures.extend(pool.submit(link,job) for job in jobs)
        generate_contracts([*native_paths,account,crc,mi,std,*additional,*hardware],archives,contracts,
            provider_manifests=manifests,image_names={0:'OVY_0',38:'OVY_38'},
            read_symbols=read_symbols,on_interfaces_ready=ready)
        for future in futures:future.result()
    read_symbols.validate()
    if not a.diagnostic_stages:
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
    if a.image_root:
        summary['scope']='Jointly planned original guest data and code identities; complete separate archives. Actual linker failures remain authoritative. Runtime residency, native call boundaries and executable closure are unproven; no game image admission.'
    (out/'summary.json').write_text(json.dumps(summary,indent=2)+'\n')
    print(json.dumps(summary,indent=2))

def cli_guest32_closure():
    main()


import copy
import sys as guest32_admission_sys

guest32_admission_ROOT = Path(__file__).resolve().parents[1]
guest32_admission_sys.path[:0] = [str(guest32_admission_ROOT/'compiler'), str(guest32_admission_ROOT/'compiler/guest32')]
from native_overlay_link import overlay_bindings_bindings as guest32_admission_bindings
from native_image_graph import parse_manifest as guest32_admission_parse_manifest, source_record as guest32_admission_source_record, source_records as guest32_admission_source_records
from image import shared_extend as guest32_admission_extend
from native_image_graph import link_evidence_recorded_link_tokens as guest32_admission_recorded_link_tokens



def guest32_admission_admit(a, report):
    b, closure, out = a.build.resolve(), a.closure.resolve(), a.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    game = guest32_admission_ROOT.parents[1]/'upstream/pokeheartgold'

    def run(args, log):
        r = subprocess.run(list(map(str,args)), capture_output=True, text=True)
        (out/log).write_text(r.stdout+r.stderr)
        return r

    # Reuse actual compiled provider contracts, not a handwritten export list.
    registry = json.loads((closure/'links/contracts/provider-registry.json').read_text())
    owners = {}
    for row in registry['definitions']:
        owner = -1 if row['image_owner'] == 'main' else int(row['image_owner'].removeprefix('OVY_'))
        symbol = row['native_exported_identity']
        if symbol in owners and owners[symbol] != owner:
            raise ValueError('nonunique emitted provider: '+symbol)
        owners[symbol] = owner
    manifest = guest32_admission_parse_manifest(game/'main.lsf')
    sources={row['object']:row for row in guest32_admission_source_records(game,
             [member for ident in (0,38) for member in manifest['OVY_'+str(ident)]['objects']],
             b/'native-graph/source-records.json')}
    for ident in (0,38):
        owner = 'OVY_'+str(ident)
        coverage = json.loads((closure/owner/'coverage.json').read_text())
        assert coverage['summary']['complete_compilation']
        assert [m['object'] for m in coverage['members']] == manifest[owner]['objects']
        for member in coverage['members']:
            source = game/sources[member['object']]['source']
            assert hashlib.sha256(source.read_bytes()).hexdigest() == member['sha256']
        previous = json.loads((closure/f'links/OVY_{ident}-global.json').read_text())
        assert not previous['returncode'] and not previous['unresolved']
        image = out/f'libheartgold_image_{ident}.dylib'
        args = previous['command'][:]
        args[args.index('-o')+1] = str(image)
        args += ['-Wl,-install_name,@rpath/'+image.name]
        r = run(args, f'{owner}-link.log')
        if r.returncode:
            report['barriers'].append(dict(image=owner, cause='strict-link', diagnostic=r.stderr))
        else:
            run([guest32_admission_sys.executable,guest32_admission_ROOT.parent/'common/overlays/native_overlay_link.py', "--task", 'native_overlay_preflight','--otool','/usr/bin/otool',image],f'{owner}-preflight.log').check_returncode()
            actual = guest32_admission_bindings(image, owners)
            report['images'][owner] = dict(path=str(image), sha256=hashlib.sha256(image.read_bytes()).hexdigest(),summary=coverage['summary'],bindings=actual,exact_members=True)

    # Whole original consumer images, including C++, go through the same compiler.
    # A standalone synthetic storage plan is never accepted for production.
    base = json.loads((closure/'catalog.json').read_text())
    report['native_partial_links'] = {}
    definitions = {f['name']:f for f in base['codes'] if f['definition'] and not f['local']}
    storage = dict(base['globals'])
    storage.update({k:v for image in base['images'].values() for k,v in image['assembly_globals'].items()})
    for target in ('hg_dwc_status','hg_ovy0_wifi_subset'):
        args = guest32_admission_recorded_link_tokens(b, target)
        args[args.index('-o')+1] = str(out/(target+'.dylib'))
        r = subprocess.run(args,cwd=b,capture_output=True,text=True)
        (out/(target+'-link.log')).write_text(r.stdout+r.stderr)
        missing = sorted(set(re.findall(r'^\s+"([^"]+)", referenced from:',r.stderr,re.M)))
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
        command = [guest32_admission_sys.executable, '-B', guest32_admission_ROOT/'compiler/guest32/image.py',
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
            run([guest32_admission_sys.executable,guest32_admission_ROOT/'compiler/guest32/closure.py', "--task", 'archive','--coverage',directory/'coverage.json','--image-dir',directory,'--archive',archive,'--ar',a.llvm_bin/'llvm-ar','--image-name',owner],f'{owner}-archive.log').check_returncode()
            row.update(archive=str(archive),cause='native-entry-and-state-ownership-not-admitted')
            # Strictly link the complete original caller image with the same
            # main/peer contracts. This does not authorize native callers to
            # call the resulting guest entries or instantiate their state.
            previous = json.loads((closure/'links/OVY_0-global.json').read_text())
            image = out/f'libheartgold_image_{ident}.dylib'
            args = [('-Wl,-force_load,'+str(archive)) if x.startswith('-Wl,-force_load,') else x for x in previous['command']]
            args[args.index('-o')+1] = str(image)
            args += [str(closure/'links/contracts/interfaces/image_0.tbd'),'-Wl,-install_name,@rpath/'+image.name]
            linked = run(args,f'{owner}-link.log')
            row['link_returncode'] = linked.returncode
            row['unresolved'] = sorted(set(re.findall(r'^\s+"([^"]+)", referenced from:',linked.stderr,re.M)))
            if not linked.returncode:
                run([guest32_admission_sys.executable,guest32_admission_ROOT.parent/'common/overlays/native_overlay_link.py', "--task", 'native_overlay_preflight','--otool','/usr/bin/otool',image],f'{owner}-preflight.log').check_returncode()
                from native_overlay_link import symbols
                actual = guest32_admission_bindings(image,dict(owners,**{s:ident for s in symbols(archive)}))
                row.update(image=str(image),bindings=actual)
        coverage = directory/'coverage.json'
        if coverage.is_file():
            row['coverage'] = str(coverage)
            row['summary'] = json.loads(coverage.read_text())['summary']

    # The completed overlay links cannot authorize copies of native main state.
    conflicts = globals()['guest32_state_conflicts']
    state=conflicts(b,closure)
    proof_path=b/'execution-boundary/state/state.json'
    if proof_path.exists():
        proof=json.loads(proof_path.read_text())
        fresh=all(Path(path).is_file() and hashlib.sha256(Path(path).read_bytes()).hexdigest()==digest
                  for path,digest in proof['inputs'].items())
        report['shared_state_proof']=dict(fresh=fresh,path=str(proof_path),
            byte_compatible=proof['byte_compatible'] if fresh else 0,
            blocked=proof['blocked'] if fresh else len(state),
            execution_admitted=False,
            requirement='Byte layout alone does not admit native callers, threads or image callbacks')
    report['barriers'].append(dict(cause='shared-main-state-ownership',potential_conflicts=state,requirement='lower participating native caller/state closure or prove typed boundaries; never instantiate a second main state'))
    report['barriers'].append(dict(cause='production-entry-and-lifecycle',requirement='native callers do not supply a guest arena; original guest initializers, per-image reset, callback and thread-entry admission remain required'))


def guest32_admission_main():
    p = argparse.ArgumentParser(description=__doc__)
    for n in ('build','closure','out','llvm-bin','lowerer'):
        p.add_argument('--'+n, type=Path, required=True)
    a = p.parse_args()
    out=a.out.resolve();out.mkdir(parents=True,exist_ok=True)
    report=dict(admitted=False, images={}, consumers={}, barriers=[],
                scope='production admission, not name-based ABI substitution')
    try:
        guest32_admission_admit(a,report)
    finally:
        # Publish once, preserving partial diagnostics on failure. A write
        # failure must propagate before emitting the expected rejection.
        (out/'admission.json').write_text(json.dumps(report,indent=2)+'\n')
    raise SystemExit('Production guest32 admission rejected; see '+str(out/'admission.json'))

def cli_guest32_admission():
    guest32_admission_main()





if __name__ == "__main__":
    import sys
    tasks = {'guest32_closure': 'cli_guest32_closure', 'guest32_admission': 'cli_guest32_admission', 'guest32_state': 'guest32_state_cli_guest32_state'}
    if len(sys.argv)>2 and sys.argv[1]=="--task":
        task=sys.argv[2]
        del sys.argv[1:3]
    else:
        task='guest32_closure'
    globals()[tasks[task]]()
