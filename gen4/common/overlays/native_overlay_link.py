"""Derive explicit Mach-O import contracts from actual native archives.

No undefined dynamic lookup fallback: only emitted providers may be imported.
The final executable linker must still satisfy the complete dependency closure.
"""
from __future__ import annotations
import sys
from pathlib import Path
import argparse
from collections import Counter, defaultdict
import struct
import subprocess
import json
import re
import hashlib

def checked_symbol_reader(paths,tables,hashes):
    tables={p:tuple(map(frozenset,table)) for p,table in tables.items()}
    def identity(path):
        s=path.stat();return s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns
    identities={p:identity(p) for p in paths}
    def validate():
        for p in paths:
            before=identity(p)
            if hashlib.sha256(p.read_bytes()).hexdigest()!=hashes[p] or identity(p)!=before:
                raise ValueError('symbol inventory artifact changed: '+str(p))
            identities[p]=before
    validate()
    def read(path, undefined=False, nm='nm'):
        path=Path(path)
        if path not in tables:path=path.resolve()
        if identity(path)!=identities[path]:
            raise ValueError('symbol inventory artifact changed: '+str(path))
        return tables[path][bool(undefined)]
    read.validate=validate
    return read


def object_symbol_reader(paths,lowerer,out,hardware,archives=None):
    resolved={Path(p):Path(p).resolve() for p in set(paths)}
    paths=sorted(set(resolved.values()))
    hashes={p:hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}
    request=out/'symbol-inputs.json';result=out/'symbols.json'
    spec=dict(paths=list(map(str,paths)),hardware_symbols=sorted(hardware))
    if archives is not None:
        spec['archives']={str(resolved[Path(p)]):str(Path(a).absolute()) for p,a in archives.items()}
    request.write_text(json.dumps(spec))
    subprocess.run([str(lowerer),'--object-symbols',str(request),str(result)],check=True)
    records=json.loads(result.read_text())
    if set(records)!=set(map(str,paths)):raise ValueError('incomplete object inventory')
    for path,archive in spec.get('archives',{}).items():
        if records[path].get('archive')!=archive or not Path(archive).is_file():
            raise ValueError('Tool did not produce declared provider archive: '+archive)
    tables={p:(set(records[str(p)]['defined']),set(records[str(p)]['undefined'])) for p in paths}
    return checked_symbol_reader(paths,tables,hashes),{p:records[str(p)]['hardware'] for p in paths}


def symbols(path, undefined=False, nm="nm"):
    """Only strong public definitions authorize a provider contract."""
    result = subprocess.run([nm, *(['-u'] if undefined else ['-gU', '-m']), str(path)],
                            capture_output=True, text=True, check=True)
    names = set()
    for line in result.stdout.splitlines():
        words = line.split()
        if undefined:
            if len(words) == 1 and words[0].startswith('_'):
                names.add(words[0])
        elif 'external' in words and 'weak' not in words and 'private' not in words and '(undefined)' not in words:
            names.add(words[-1])
    return names

def write_if_changed(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists() or path.read_text() != text:
        path.write_text(text)


def interface(path, install_name, exports):
    """Text-only ld64 interface. Contains no executable placeholder code/data."""
    text=('--- !tapi-tbd\ntbd-version: 4\n'
        'targets: [ arm64-macos ]\ninstall-name: ' + json.dumps(install_name) +
        '\nexports:\n  - targets: [ arm64-macos ]\n    symbols: [ ' +
        ', '.join(json.dumps(s) for s in sorted(exports)) + ' ]\n...\n')
    write_if_changed(path,text)
    return hashlib.sha256(text.encode()).hexdigest()


def archive_id(path):
    match = re.fullmatch(r'libheartgold_overlay_(\d+)\.a', path.name)
    if match: return int(match[1])
    raise ValueError('Unknown original image archive: ' + str(path))


def generate_contracts(main_paths, overlay_paths, out, nm='nm', executable_name='heartgold',
                       imports_path=None, exports_path=None, contracts_path=None, identities=None, image_names=None,
                       provider_manifests=(), resident_owners=None, resident_roots=(), resident_consumers=(),
                       read_symbols=None,on_interfaces_ready=None):
    read_symbols = read_symbols or symbols
    from functools import cache
    resolve_text=cache(lambda path: Path(path).resolve())
    resolve=lambda path: resolve_text(str(path))
    resolved = {p: resolve(p) for p in [*main_paths, *overlay_paths]}
    resident_owners = {resolve(p): owner for p, owner in (resident_owners or {}).items()}
    if set(resident_owners) - {resolved[p] for p in main_paths}:
        raise ValueError("Resident owner must name a linked main archive")
    metadata={};inline_definitions={}
    for manifest in provider_manifests:
        for family in json.loads(Path(manifest).read_text())['families'].values():
            path=resolve(family['archive'])
            if hashlib.sha256(path.read_bytes()).hexdigest()!=family['sha256'] or read_symbols(path,nm=nm)!=set(family['symbols']):
                raise ValueError('Provider archive evidence changed: '+str(path))
            if path in metadata:raise ValueError('Duplicate provider metadata: '+str(path))
            for name,definition in family.get('inline_definitions',{}).items():
                if name in inline_definitions and inline_definitions[name]!=definition:
                    raise ValueError('Conflicting original header inline: '+name)
                inline_definitions[name]=definition
            metadata[path]=family
    def row(path,symbol,owner):
        canonical=resolved[path]
        info=metadata.get(canonical,{})
        return provider(info.get('original_identities',{}).get(symbol,symbol[1:]),symbol,
                        resident_owners.get(canonical, owner),path,
                        info.get('abi_representation','native-arm64'),
                        **({'original_member':info['symbols'][symbol]} if symbol in info.get('symbols',{}) else {}))
    main_definitions = {p: read_symbols(p, nm=nm) for p in main_paths}
    main = set().union(*main_definitions.values())
    resident_available = set().union(*(main_definitions[p] for p in main_paths
                                    if resolved[p] in resident_owners))
    resident_exports = set(resident_roots)
    for consumer in resident_consumers:
        # Partial resident overlays also call main/SDK providers. Restricting
        # this to resident-owned archives omitted genuine SDK exports (MIC).
        resident_exports.update(read_symbols(consumer, True, nm=nm) & main)
    if set(resident_roots) - resident_available:
        raise ValueError('Resident root has no emitted definition: ' +
                         str(sorted(set(resident_roots) - resident_available)))
    definition_counts=Counter(symbol for names in main_definitions.values() for symbol in names)
    for p in main_paths:
        if resolved[p] in resident_owners:
            competing = {symbol for symbol in main_definitions[p] if definition_counts[symbol]>1}
            if competing:
                raise ValueError('Competing resident providers: ' + str(sorted(competing)))
    identity = lambda path: identities[str(path)] if identities is not None else archive_id(path)
    definitions = {identity(p): read_symbols(p, nm=nm) for p in overlay_paths}
    if len(definitions) != len(overlay_paths): raise ValueError('Duplicate original image ID')
    providers = {s: -1 for s in main}
    for ident, names in sorted(definitions.items()):
        overlap = names & providers.keys()
        if overlap: raise ValueError('Competing strong providers: ' + str(sorted(overlap)))
        providers.update({s: ident for s in names})
    interfaces = {-1: out/'interfaces/main.tbd'}
    published_hashes={interfaces[-1]:interface(interfaces[-1], '@executable_path/' + executable_name, main)}
    for ident, names in sorted(definitions.items()):
        interfaces[ident] = out/f'interfaces/image_{ident}.tbd'
        published_hashes[interfaces[ident]]=interface(interfaces[ident], f'@rpath/lib{executable_name}_image_{ident}.dylib',
                  names)
    owner = lambda ident: image_names.get(ident, str(ident)) if image_names else str(ident)
    records = [row(p,s,'main')
               for p in main_paths for s in sorted(main_definitions[p])]
    for p in overlay_paths:
        records.extend(row(p,s,owner(identity(p)))
                       for s in sorted(definitions[identity(p)]))
    requests = []
    for path in main_paths:
        info=metadata.get(resolved[path])
        if not info:continue
        requests.append(('main',path,info['abi_representation'],info.get('import_identities',{}),
                         sorted(read_symbols(path,True,nm=nm)-main_definitions[path])))
    imports = set()
    for path in overlay_paths:
        ident = identity(path)
        required = read_symbols(path, True, nm=nm) - definitions[ident]
        imports.update(required)
        info=metadata.get(resolved[path],{})
        requests.append((owner(ident),path,info.get('abi_representation','native-arm64'),
                         info.get('import_identities',{}),sorted(required)))
        dependencies = sorted({providers[s] for s in required if s in providers})
        # Unknown imports are deliberately left to ld64 (including libSystem).
        # No -U, flat namespace, dynamic lookup or partial-image fallback.
        response=out/f'image_{ident}.rsp'
        response_text=''.join(json.dumps(str(interfaces[d])) + '\n' for d in dependencies)
        write_if_changed(response,response_text)
        published_hashes[response]=hashlib.sha256(response_text.encode()).hexdigest()
        # ld64 reads these interfaces through the response file. Publish their
        # content identities from this same global ownership decision so CMake
        # need not reconstruct providers or depend on every image's interface.
        link_inputs = [out/f'image_{ident}.rsp', *(interfaces[d] for d in dependencies)]
        write_if_changed(out/f'image_{ident}.link.json', json.dumps(
            {str(p): published_hashes[p] for p in link_inputs},
            sort_keys=True, indent=2)+'\n')
    if imports_path: write_if_changed(imports_path, '# Explicit interfaces are in image_<id>.rsp\n')
    if exports_path:
        exported = sorted((imports & main) | resident_exports | {'_main'})
        write_if_changed(exports_path, '\n'.join(exported)+'\n')
    if contracts_path: write_if_changed(contracts_path, json.dumps(providers,sort_keys=True,indent=2)+'\n')
    if on_interfaces_ready:on_interfaces_ready()
    write_if_changed(out/'provider-registry.json', json.dumps(
        registry(list(dict.fromkeys(['main', *resident_owners.values(), *map(owner, sorted(definitions))])), records, [],requests),
        sort_keys=True, separators=(',',':'))+'\n')
    return providers


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--nm', required=True)
    p.add_argument('--lowerer',type=Path,help='Bulk native symbol inventory instead of one nm process per artifact')
    p.add_argument('--image-graph', type=Path)
    p.add_argument('--provider-manifest', type=Path, action='append', default=[])
    p.add_argument('--resident-consumer', type=Path, action='append', default=[], help='Native consumer object whose resident imports must be exported')
    p.add_argument('--resident-root', action='append', default=[], help='Required resident export from a partial native consumer')
    p.add_argument('--resident-owner', action='append', default=[], help='Linked main archive=original logical image owner')
    p.add_argument('--main', action='append', default=[], type=Path)
    p.add_argument('--overlay', action='append', default=[], help='Original numeric ID=archive path')
    p.add_argument('--imports', required=True, type=Path)
    p.add_argument('--exports', required=True, type=Path)
    p.add_argument('--contracts', type=Path)
    p.add_argument('--executable-name', default='heartgold')
    a = p.parse_args()

    identities={}
    archives=[]
    for value in a.overlay:
        ident,path=value.split('=',1)
        archive=Path(path)
        if not ident.isdecimal(): raise ValueError('Invalid original image ID: '+ident)
        if str(archive) in identities: raise ValueError('Duplicate archive path: '+path)
        identities[str(archive)]=int(ident);archives.append(archive)
    image_names = ({i['id']: n for n, i in json.loads(a.image_graph.read_text())['images'].items()
                    if i['kind'] == 'Overlay'} if a.image_graph else None)
    read_symbols=None
    if a.lowerer is not None:
        paths=[*a.main,*archives,*map(Path,a.resident_consumer)]
        for manifest in a.provider_manifest:
            paths.extend(Path(family['archive']) for family in json.loads(manifest.read_text())['families'].values())
        read_symbols,_=object_symbol_reader(paths,a.lowerer,a.imports.parent,set())
    generate_contracts(a.main, archives, a.imports.parent, a.nm,
                       a.executable_name, a.imports, a.exports, a.contracts, identities, image_names,a.provider_manifest,
                       dict(value.rsplit('=', 1) for value in a.resident_owner), a.resident_root, a.resident_consumer,
                       read_symbols=read_symbols)
    if read_symbols is not None:read_symbols.validate()

def cli_native_overlay_link():
    main()



def provider_registry_provider(original, exported, owner, artifact, representation, **evidence):
    evidence.setdefault('signature_validation', 'not established by symbol inventory')
    return dict(original_identity=original, native_exported_identity=exported,
                image_owner=owner, artifact=str(artifact),
                abi_representation=representation, **evidence)
provider = provider_registry_provider


def provider_registry_registry(images, definitions, imports, import_groups=()):
    """Keep alternatives and image lifetimes, including mutually exclusive owners.

    Imports resolve by exported identity only within one ABI representation.
    Cross-representation candidates are evidence of an ABI obligation, never
    permission to emit a linker interface or rename a symbol.
    """
    exported = defaultdict(list)
    original = defaultdict(list)
    canonical, seen = [], set()
    for row in definitions:
        key = json.dumps(row, sort_keys=True)
        if key in seen:
            continue
        seen.add(key)
        index = len(canonical)
        canonical.append(row)
        exported[row['native_exported_identity']].append(index)
        original[row['original_identity']].append(index)
    # Resolve a symbol/ABI/owner once. Keep every request occurrence as two
    # indices, instead of copying resolution lists and artifact paths per edge.
    edges, templates, artifacts = [], [], []
    template_ids, artifact_ids = {}, {}
    impact = defaultdict(set)
    def add_template(key,request):
        candidates = [p for p in exported[request['native_exported_identity']]
                      if canonical[p]['abi_representation'] == request['abi_representation']]
        alternatives = original[request['original_identity']]
        owners = {canonical[p]['image_owner'] for p in candidates}
        edge={k:v for k,v in request.items() if k!='artifact'}
        edge.update(providers=candidates,original_candidates=alternatives,
                    status=('ambiguous-ownership' if len(owners)>1 else
                            'emitted-provider' if candidates else
                            'abi-boundary' if alternatives else 'missing-provider'))
        index=len(templates);template_ids[key]=index;templates.append(edge)
        if edge['status']!='emitted-provider':
            impact[(edge['status'],edge['original_identity'])].add(edge['image_owner'])
        return index
    def artifact_id(artifact):
        index=artifact_ids.get(artifact)
        if index is None:
            index=len(artifacts);artifact_ids[artifact]=index;artifacts.append(artifact)
        return index
    for request in imports:
        try:
            key=tuple(request[k] for k in ('original_identity','native_exported_identity',
                'image_owner','abi_representation','signature_validation'))
            if len(request)!=6 or not all(isinstance(v,str) for v in key):raise TypeError
        except (KeyError,TypeError):
            key=json.dumps({k:v for k,v in request.items() if k!='artifact'},sort_keys=True)
        index=template_ids.get(key)
        if index is None:
            index=add_template(key,request)
        edges.append([index,artifact_id(request['artifact'])])
    # Producers already have one owning archive and a set of emitted imports.
    # Consume those blocks directly instead of allocating a dict per occurrence.
    for owner,path,representation,identities,symbols in import_groups:
        if not symbols:continue
        artifact_index=artifact_id(str(path))
        for symbol in symbols:
            original_identity=identities.get(symbol,symbol[1:])
            key=(original_identity,symbol,owner,representation,'not established by symbol inventory')
            index=template_ids.get(key)
            if index is None:
                index=add_template(key,provider_registry_provider(original_identity,symbol,owner,path,representation))
            edges.append([index,artifact_index])
    blockers = [dict(cause=k[0], original_identity=k[1], images=sorted(v), image_count=len(v))
                for k, v in impact.items()]
    blockers.sort(key=lambda r: (-r['image_count'], r['cause'], r['original_identity']))
    return dict(schema=2, images=images, definitions=canonical, definition_references='indices into definitions',
                imports=edges,import_templates=templates,import_artifacts=artifacts,
                blockers_by_global_impact=blockers,
                scope='Emitted provider evidence. Signatures, ownership effects and runtime lifecycle require independent validation; missing original members have unknown imports.')
registry = provider_registry_registry


def provider_registry_import_records(report):
    """Expand requests in their original order, including repeated occurrences."""
    if report['schema']==1:
        yield from report['imports'];return
    if report['schema']!=2:raise ValueError('unknown provider registry schema')
    templates,artifacts=report['import_templates'],report['import_artifacts']
    for template,artifact in report['imports']:
        if type(template) is not int or type(artifact) is not int or not (0<=template<len(templates) and 0<=artifact<len(artifacts)):
            raise ValueError('invalid provider registry import reference')
        yield dict(templates[template],artifact=artifacts[artifact])


def overlay_preflight_validate(image):
    data = image.read_bytes()
    if len(data)<32:
        raise SystemExit('Truncated Mach-O header')
    magic, cpu, subtype, kind, commands, command_bytes, flags, reserved = struct.unpack_from('<8I',data)
    if magic != 0xfeedfacf or cpu != 0x0100000c or kind != 6:
        raise SystemExit('Expected an ARM64 Mach-O dylib')
    end=32+command_bytes
    if end>len(data):raise SystemExit('Truncated Mach-O load commands')
    cursor=32
    for _ in range(commands):
        if cursor+8>end:raise SystemExit('Truncated Mach-O load command')
        command,size=struct.unpack_from('<II',data,cursor)
        if size<8 or cursor+size>end:raise SystemExit('Invalid Mach-O load command size')
        if command==0x19: # LC_SEGMENT_64; section_64 flags describe init/fini/TLS.
            if size<72:raise SystemExit('Truncated Mach-O segment')
            count=struct.unpack_from('<I',data,cursor+64)[0]
            if 72+count*80>size:raise SystemExit('Truncated Mach-O sections')
            for index in range(count):
                kind=struct.unpack_from('<I',data,cursor+72+index*80+64)[0]&255
                if kind in (9,10) or 0x11<=kind<=0x16:
                    raise SystemExit('Native overlay has automatic initialization/termination or TLS')
        cursor+=size
    if cursor!=end:raise SystemExit('Mach-O load command size mismatch')
    print('Native overlay preflight passed:', image.name)

def cli_native_overlay_preflight():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--otool',required=True) # compatibility with existing callers
    p.add_argument('image',type=Path)
    a=p.parse_args()
    overlay_preflight_validate(a.image)





overlay_bindings_NATIVE_SUPPORT_PROVIDERS = {
    "libheartgold_dwc_status": -3,
    "libheartgold_wm_arm9": -4,
    "libheartgold_ovy0_wifi_subset": -5,
    "libc++": -6,
}

overlay_bindings__native_support_exports = {}

def overlay_bindings_verified_native_support(path, library, symbol):

    if library not in overlay_bindings_NATIVE_SUPPORT_PROVIDERS:
        raise ValueError("Unknown support provider: " + library)

    if library == "libc++":
        import ctypes
        dylib = ctypes.CDLL("/usr/lib/libc++.1.dylib")
        try:
            getattr(dylib, symbol[1:])
        except AttributeError:
            raise ValueError("libc++ does not export " + symbol)
        return overlay_bindings_NATIVE_SUPPORT_PROVIDERS[library]

    dylib = path.parent / (library + ".dylib")
    if not dylib.is_file():
        raise ValueError("Missing support dylib: " + str(dylib))

    if dylib not in overlay_bindings__native_support_exports:
        result = subprocess.run(
            ["nm", "-gU", str(dylib)],
            text=True, capture_output=True, check=True
        )
        overlay_bindings__native_support_exports[dylib] = {
            fields[-1]
            for line in result.stdout.splitlines()
            if (fields := line.split())
            and len(fields) >= 3
            and fields[-2] != "U"
        }

    if symbol not in overlay_bindings__native_support_exports[dylib]:
        raise ValueError(
            "Support library does not export " + symbol
            + ": " + str(dylib)
        )

    return overlay_bindings_NATIVE_SUPPORT_PROVIDERS[library]



overlay_bindings__weak_definition_cache = {}

def overlay_bindings_weak_overlay_owners(directory, images=None):
    """Actual exported definitions in the completed native images."""
    directory = Path(directory)
    key=(directory,tuple(images) if images is not None else None)
    if key not in overlay_bindings__weak_definition_cache:

        owners = defaultdict(set)
        if images is None:
            raise ValueError('Weak ownership requires the declared image set')
        canonical_directory=directory.resolve()
        parents={parent:parent.resolve() for parent in {path.parent for path in images}}
        images=sorted(path for path in images if parents[path.parent]==canonical_directory)
        if images:
            result=subprocess.run(["nm","-g","-P",*map(str,images)],
                text=True,capture_output=True,check=True)
            headings={str(image)+":":image.name for image in images}
            current=images[0].name if len(images)==1 else None
            seen=set()
            for line in result.stdout.splitlines():
                if line.strip() in headings:
                    current=headings[line.strip()];seen.add(current);continue
                fields=line.split()
                if fields and current is None:
                    raise ValueError('Missing image identity in batch symbol evidence')
                if len(fields)>=2 and fields[1].upper()!="U":
                    owners[fields[0]].add(current)
            if len(images)>1 and seen!={image.name for image in images}:
                raise ValueError('Incomplete batch weak-definition evidence')
        overlay_bindings__weak_definition_cache[key] = owners

    return overlay_bindings__weak_definition_cache[key]


def overlay_bindings_bindings(path, providers, *, fixups=None, undefined=None, images=None):
    data=path.read_bytes()
    header=struct.unpack_from('<8I',data)
    if header[:2]!=(0xfeedfacf,0x0100000c) or header[3]!=6:
        raise ValueError('Expected actual ARM64 dylib')
    if not header[6] & 0x80 or header[6] & 0x100:
        raise ValueError('Image does not use two-level namespace')
    cursor=32; ranges=[]; preferred=None
    dependencies=[]; identity=None
    for _ in range(header[4]):
        command,size=struct.unpack_from('<II',data,cursor)
        if command==0x19:
            name,address,length=struct.unpack_from('<16sQQ',data,cursor+8)
            if name.rstrip(b'\0')==b'__TEXT': preferred=address
            ranges.append((address,length))
        if command in (0xc,0xd,0x80000018,0x8000001f,0x80000023):
            offset=struct.unpack_from('<I',data,cursor+8)[0]
            name=data[cursor+offset:cursor+size].split(b'\0',1)[0].decode()
            if command==0xd: identity=name
            else: dependencies.append(name)
        cursor+=size
    expected_identity='@rpath/'+path.name
    if identity != expected_identity:
        raise ValueError('Incorrect native install name: '+str(identity))
    image_name = re.fullmatch(r'lib(heartgold|platinum)_image_[0-9]+\.dylib', path.name)
    if not image_name:
        raise ValueError(f'Unexpected game overlay {path.name}')
    game = image_name[1]
    allowed = {f'@executable_path/{game}', '/usr/lib/libSystem.B.dylib'}
    allowed.update(f'@rpath/lib{game}_image_{i}.dylib' for i in providers.values() if i>=0)
    if set(dependencies) - (allowed | {'@rpath/libheartgold_dwc_status.dylib', '@rpath/libheartgold_wm_arm9.dylib', '@rpath/libheartgold_ovy0_wifi_subset.dylib', '/usr/lib/libc++.1.dylib'}):
        raise ValueError('Unverified runtime dependencies: '+str(set(dependencies)-allowed))
    if preferred!=0: raise ValueError('Binding checks require zero preferred TEXT address')
    report = fixups if fixups is not None else subprocess.run(
        ['xcrun','dyld_info','-fixups',str(path)],
        text=True,capture_output=True,check=True).stdout
    rows=[]
    local_weak_symbols=set()
    for line in report.splitlines():
        if not re.search(r'\sbind\s',line): continue
        match=re.fullmatch(r'\s*\S+\s+\S+\s+(0x[0-9A-Fa-f]+)\s+bind\s+(\S+?)/(_\S+?)(?:\s*\+\s*(0x[0-9A-Fa-f]+|\d+))?\s*',line)
        if not match: raise ValueError('Unreviewed Mach-O binding: '+line)
        address,library,symbol,addend=match.groups()
        if not any(base<=int(address,16) and int(address,16)+8<=base+length for base,length in ranges):
            raise ValueError('Binding slot outside mapped image: '+line)
        if library=='libSystem': provider=-2
        elif library in overlay_bindings_NATIVE_SUPPORT_PROVIDERS:
            provider=overlay_bindings_verified_native_support(path,library,symbol)
        elif library=='<weak-def-coalesce>':
            match_id = re.fullmatch(
                rf'lib{game}_image_([0-9]+)\.dylib', path.name
            )
            if not match_id:
                raise ValueError("Unknown weak-binding importer: "+str(path))

            owners = overlay_bindings_weak_overlay_owners(path.parent,images).get(symbol,set())

            if owners == {path.name}:
                # Mach-O emitted a weak-coalescing fixup for a
                # genuine definition in this original overlay image.
                provider=int(match_id.group(1))
                local_weak_symbols.add(symbol)
            elif not owners:
                # An external C++ weak import must resolve to the
                # verified Apple C++ runtime, never an invented owner.
                provider=overlay_bindings_verified_native_support(path,"libc++",symbol)
            else:
                raise ValueError(
                    "Ambiguous weak binding owner for "+symbol+
                    ": "+str(sorted(owners))
                )
        elif symbol in providers:
            provider=providers[symbol]
            expected=game if provider == -1 else f'lib{game}_image_{provider}'
            if library != expected:
                raise ValueError('Incorrect two-level provider (expected '+expected+'): '+line)
        else: raise ValueError('No unique emitted owner for actual binding: '+line)
        rows.append(dict(offset=int(address,16),symbol=symbol,provider=provider,addend=int(addend or '0',0)))
    # Local weak definitions may have dyld binding slots without
    # being Mach-O undefined symbols. All actual undefined imports
    # must still correspond exactly to verified binding slots.
    verified_imports = {row['symbol'] for row in rows}
    if (symbols(path,undefined=True) if undefined is None else undefined) != verified_imports - local_weak_symbols:
        raise ValueError('Imports without verified binding slots: '+str(path))
    return rows


def overlay_bindings_generate(images, providers, output, report):
    # Tools accept multiple images. Keep per-image evidence while paying launch
    # and xcrun discovery costs once, rather than once for each overlay.
    paths=list(images.values())
    validate = overlay_preflight_validate
    for path in paths:validate(path)
    def batch(command, suffix):
        report=subprocess.run([*command,*map(str,paths)],text=True,capture_output=True,check=True).stdout
        sections={};current=None
        headings={str(path)+suffix:path for path in paths}
        for line in report.splitlines(keepends=True):
            heading=line.strip()
            if heading in headings:
                current=headings[heading];sections[current]=[]
            elif current is not None:
                sections[current].append(line)
            elif line.strip():
                raise ValueError('Unexpected batch tool output: '+line)
        if set(sections)!=set(paths):raise ValueError('Incomplete batch image evidence')
        return {path:''.join(lines) for path,lines in sections.items()}
    if len(paths)>1:
        fixups=batch(['xcrun','dyld_info','-fixups'],' [arm64]:')
        undefined=batch(['nm','-u'],':')
        result={ident:overlay_bindings_bindings(path,providers,fixups=fixups[path],images=paths,
            undefined={line.strip() for line in undefined[path].splitlines()
                       if len(line.split())==1 and line.strip().startswith('_')})
            for ident,path in images.items()}
    else:
        result={ident:overlay_bindings_bindings(path,providers,images=paths) for ident,path in images.items()}
    text='/* Generated from actual ARM64 Mach-O fixups; checked after dyld binding, before FS activation. */\n'
    # Adjacent slots for one target share a lookup and owner check at runtime.
    # Every actual slot is still read and compared independently.
    ordered=sorted(((ident,row) for ident,rows in result.items() for row in rows),
                   key=lambda item:(item[1]['provider'],item[1]['symbol'],item[0],item[1]['offset']))
    for ident,row in ordered:
        text += 'HG_NATIVE_BINDING(%d, 0x%x, %s, %d, 0x%x)\n' % (ident,row['offset'],json.dumps(row['symbol'][1:]),row['provider'],row['addend'])
    if not output.exists() or output.read_text()!=text: output.write_text(text)
    report.write_text(json.dumps(result,indent=2)+'\n')
    return result

def cli_native_overlay_bindings():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--contracts',type=Path,required=True)
    p.add_argument('--image',action='append',required=True,help='Original numeric ID=actual dylib path')
    p.add_argument('--output',type=Path,required=True)
    p.add_argument('--report',type=Path,required=True)
    a=p.parse_args()
    images={}
    for item in a.image:
        ident,path=item.split('=',1)
        if int(ident) in images: raise ValueError('Duplicate image ID')
        images[int(ident)]=Path(path)
    overlay_bindings_generate(images,json.loads(a.contracts.read_text()),a.output,a.report)


def dynamic_closure_run(*args):
    return subprocess.check_output(list(map(str, args)), text=True)


def dynamic_closure_load_commands(path):
    data = path.read_bytes()
    magic, cpu, _, _, count, _, flags, _ = struct.unpack_from('<8I', data)
    if magic != 0xfeedfacf or cpu != 0x100000c or not flags & 0x80 or flags & 0x100:
        raise ValueError('Expected ARM64 two-level Mach-O: '+str(path))
    dependencies, rpaths = [], []
    cursor = 32
    for _ in range(count):
        command, size = struct.unpack_from('<II', data, cursor)
        if command in (0xc, 0x80000018, 0x8000001f, 0x80000023, 0x8000001c):
            offset = struct.unpack_from('<I', data, cursor+8)[0]
            name = data[cursor+offset:cursor+size].split(b'\0')[0].decode()
            (rpaths if command == 0x8000001c else dependencies).append(name)
        cursor += size
    return dependencies, rpaths




def dynamic_closure_inspect_images(paths):
    """One dyld inspection, with complete evidence for every declared image."""
    names = {str(path): path for path in paths}
    result, current, section = {}, None, None
    text = dynamic_closure_run('xcrun', 'dyld_info', '-exports', '-imports', *paths)
    for line in text.splitlines():
        if line.endswith(' [arm64]:'):
            name = line[:-len(' [arm64]:')]
            if name not in names or names[name] in result:
                raise ValueError('Unexpected or duplicate inspected image: '+name)
            current, section = names[name], None
            result[current] = {}
        elif line.strip() in ('-exports:', '-imports:'):
            section = line.strip()[1:-1]
            if current is None or section in result[current]:
                raise ValueError('Unexpected or duplicate inspection section')
            result[current][section] = []
        elif line.strip():
            if current is None or section is None:
                raise ValueError('Unassigned image inspection output: '+line)
            result[current][section].append(line)
    if set(result) != set(paths) or any(set(row) != {'exports', 'imports'} for row in result.values()):
        raise ValueError('Incomplete image inspection evidence')
    return {path: {key: '\n'.join(lines) for key, lines in row.items()}
            for path, row in result.items()}


def dynamic_closure_audit(executable):
    executable = executable.resolve()
    graph, pending = {}, [executable]
    main_paths = dynamic_closure_load_commands(executable)[1]

    def expand(name, loader):
        return Path(name.replace('@loader_path', str(loader.parent)).replace(
            '@executable_path', str(executable.parent)))

    def resolve(name, loader, rpaths):
        # These are OS-owned shared-cache images, not application providers.
        if name.startswith(('/usr/lib/', '/System/Library/')):
            return name
        if name.startswith('@executable_path/') and Path(name).name == executable.name:
            return executable
        if name.startswith('@rpath/'):
            candidates = [expand(p, owner)/name[7:] for owner, paths in
                          [(loader, rpaths), (executable, main_paths)] for p in paths]
        else:
            candidates = [expand(name, loader)]
        for path in candidates:
            if path.is_file():
                return path.resolve()
        raise ValueError('Missing dependency '+name+' from '+str(loader))

    while pending:
        path = pending.pop()
        if path in graph:
            continue
        dependencies, rpaths = dynamic_closure_load_commands(path)
        # Keep the provider label emitted by dyld_info; reject ambiguities.
        providers = {}
        for dependency in dependencies:
            target = resolve(dependency, path, rpaths)
            label = Path(dependency).name.split('.dylib')[0]
            if label == 'libSystem.B': label = 'libSystem'
            if label == 'libc++.1': label = 'libc++'
            if label == 'libobjc.A': label = 'libobjc'
            if label in providers and providers[label] != target:
                raise ValueError('Ambiguous provider label '+label)
            providers[label] = target
            if isinstance(target, Path): pending.append(target)
        graph[path] = providers

    inspection = dynamic_closure_inspect_images(sorted(graph))
    definitions = {p: set(re.findall(r'^\s*0x[0-9A-Fa-f]+\s+(_\S+)',
                                    inspection[p]['exports'], re.M)) for p in graph}
    local_definitions = {}
    missing, edges, system, weak, required = [], 0, 0, 0, set()
    for path, providers in sorted(graph.items()):
        text = inspection[path]['imports']
        for line in text.splitlines():
            if not re.match(r'\s*0x[0-9A-Fa-f]+\s', line): continue
            match = re.fullmatch(r'\s*0x\w+\s+(_\S+)\s+\(from ([^)]+)\)(.*)', line)
            if not match: raise ValueError('Unparsed import: '+line)
            symbol, label, attributes = match.groups()
            if label == '<weak-def-coalesce>':
                # A defined weak symbol can have an import-table coalescing
                # entry. Use the existing binding verifier for OS C++ symbols.
                if path not in local_definitions:
                    local_definitions[path] = dynamic_closure_run('nm', '-gU', path)
                local = local_definitions[path]
                if not re.search(r'\s'+re.escape(symbol)+r'$', local, re.M) and not any(
                        symbol in names for names in definitions.values()):
                    verified_native_support = overlay_bindings_verified_native_support
                    verified_native_support(path, 'libc++', symbol)
                weak += 1
                continue
            if 'weak' in attributes:
                weak += 1
                continue
            if label not in providers:
                raise ValueError('Unresolved provider label '+label+' in '+str(path))
            target = providers[label]
            if isinstance(target, str):
                system += 1
                continue
            edges += 1
            if target == executable: required.add(symbol)
            if symbol not in definitions[target]:
                missing.append(dict(consumer=str(path), provider=str(target), symbol=symbol))
    return dict(executable=str(executable), application_images=len(graph),
                strong_application_imports=edges, system_imports=system,
                weak_imports=weak, missing=missing,
                main_required=sorted(required),
                dependencies={str(p): {k: str(v) for k, v in d.items()} for p, d in graph.items()})




def dynamic_closure_closure_cache_fingerprint(dependencies):
    """Verify contents of every application image and verifier dependency."""
    import hashlib
    import shutil

    try:
        dyld_info = subprocess.check_output(
            ['xcrun', '-f', 'dyld_info'], text=True).strip()
        nm = shutil.which('nm')
        if not dyld_info or not nm:
            return None

        paths = set(dependencies)
        paths.update((
            str(Path(__file__).resolve()),
            dyld_info,
            nm,
        ))

        result = {}
        for name in sorted(paths):
            path = Path(name)
            if not path.is_file():
                return None
            h = hashlib.sha256()
            with path.open('rb') as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b''):
                    h.update(block)
            result[name] = h.hexdigest()
        return result
    except (OSError, subprocess.CalledProcessError):
        return None


def dynamic_closure_main():
    import hashlib
    import os
    import tempfile

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('executable', type=Path)
    parser.add_argument('--report', required=True, type=Path)
    args = parser.parse_args()

    executable = args.executable.resolve()
    receipt_path = args.report.with_suffix(args.report.suffix + '.cache.json')

    if args.report.is_file() and receipt_path.is_file():
        try:
            report_bytes = args.report.read_bytes()
            previous = json.loads(report_bytes)
            receipt = json.loads(receipt_path.read_text())

            valid = (
                previous.get('executable') == str(executable)
                and previous.get('application_images', 0) > 0
                and previous.get('missing') == []
                and isinstance(previous.get('dependencies'), dict)
                and len(previous['dependencies']) ==
                    previous['application_images']
                and str(executable) in previous['dependencies']
                and receipt.get('report_sha256') ==
                    hashlib.sha256(report_bytes).hexdigest()
            )

            if valid:
                current = dynamic_closure_closure_cache_fingerprint(
                    previous['dependencies'].keys())

                if current is not None and current == receipt.get('inputs'):
                    print(
                        f"{previous['application_images']} images, "
                        f"{previous['strong_application_imports']} "
                        "strong application imports, 0 missing "
                        "(content-verified cache hit)"
                    )
                    return
        except (OSError, ValueError, TypeError, KeyError):
            pass

    # The original complete audit remains authoritative.
    receipt_path.unlink(missing_ok=True)
    result = dynamic_closure_audit(args.executable)

    args.report.parent.mkdir(parents=True, exist_ok=True)
    report_bytes = (json.dumps(result, indent=2) + '\n').encode()
    args.report.write_bytes(report_bytes)

    if not result['missing']:
        inputs = dynamic_closure_closure_cache_fingerprint(result['dependencies'].keys())
        if inputs is not None:
            receipt = {
                'report_sha256': hashlib.sha256(report_bytes).hexdigest(),
                'inputs': inputs,
            }

            fd, temporary = tempfile.mkstemp(
                prefix=receipt_path.name + '.',
                dir=receipt_path.parent,
            )
            try:
                with os.fdopen(fd, 'w') as stream:
                    json.dump(receipt, stream, indent=2)
                    stream.write('\n')
                os.replace(temporary, receipt_path)
            finally:
                Path(temporary).unlink(missing_ok=True)

    print(
        f"{result['application_images']} images, "
        f"{result['strong_application_imports']} "
        f"strong application imports, {len(result['missing'])} missing"
    )
    raise SystemExit(bool(result['missing']))

def cli_native_dynamic_closure():
    dynamic_closure_main()



if __name__ == "__main__":
    import sys
    tasks = {'native_overlay_link': 'cli_native_overlay_link', 'native_overlay_preflight': 'cli_native_overlay_preflight', 'native_overlay_bindings': 'cli_native_overlay_bindings', 'native_dynamic_closure': 'cli_native_dynamic_closure'}
    if len(sys.argv)>2 and sys.argv[1]=="--task":
        task=sys.argv[2]
        del sys.argv[1:3]
    else:
        task='native_overlay_link'
    globals()[tasks[task]]()
