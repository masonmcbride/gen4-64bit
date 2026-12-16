"""Derive explicit Mach-O and PE import contracts from actual native archives.

No undefined dynamic lookup fallback: only emitted providers may be imported.
The final executable linker must still satisfy the complete dependency closure.
"""
from __future__ import annotations
import sys
from pathlib import Path
import argparse
from functools import partial
import csv
from dataclasses import dataclass, field
import shlex
import tempfile
import shutil
from collections import Counter, defaultdict
import struct
import subprocess
import json
import re
import hashlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "compiler"))
from compilation import compiler_output, verify_tools
from source_rules import (dispatch, file_identity, file_sha256, image_manifest, image_owners,
                          path_parser, replace_if_changed, write_if_changed)


def checked_symbol_reader(paths,tables,hashes):
    tables={p:tuple(map(frozenset,table)) for p,table in tables.items()}
    identities = {}
    def validate():
        for p in paths:
            before=file_identity(p)
            if file_sha256(p)!=hashes[p] or file_identity(p)!=before:
                raise ValueError('symbol inventory artifact changed: '+str(p))
            identities[p]=before
    validate()
    def read(path, undefined=False, nm='nm'):
        path=Path(path)
        if path not in tables:path=path.resolve()
        if file_identity(path)!=identities[path]:
            raise ValueError('symbol inventory artifact changed: '+str(path))
        return tables[path][bool(undefined)]
    read.validate=validate
    return read


def object_symbol_reader(paths,lowerer,out,hardware,archives=None):
    resolved={Path(p):Path(p).resolve() for p in set(paths)}
    paths=sorted(set(resolved.values()))
    hashes={p:file_sha256(p) for p in paths}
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


def provider_identities(description, *, catalog=None, placements=None):
    """Map native exports and unresolved coordinates back to original identities."""
    exports, imports = {}, {}
    for f in description['functions']:
        name = f['name']
        defined = f['definition']
        target = exports if defined else imports
        if catalog is None:
            if not defined or not f['local']:
                target['_guest32_' + name] = name
        else:
            target['_' + catalog[f['key']]['native']] = name
    # Preserve the original manifest order of functions, code handles, then data.
    if catalog is not None:
        for f in description['functions']:
            key = '_guest32_code_address_' + f['name']
            if f['definition'] and not f['local']:
                exports[key] = f['name']
            elif not f['definition'] and f['address_taken']:
                imports[key] = f['name']
    for g in description['globals']:
        name = g['name']
        symbol = '_guest32_address_' + name
        if not g['definition']:
            imports[symbol] = name
        elif not g['local'] and (placements is None or name in placements):
            exports[symbol] = name
    return exports, imports


def provider_family(game, archive, member, source, symbols, headers, *, digest=file_sha256, **contract):
    """Record the same source and inline ABI evidence for isolated and batch providers."""
    inline = {}
    for f in headers:
        path = Path(f['origin'])
        inline[f['name']] = dict(origin=str(path.relative_to(game)), line=f['origin_line'],
                                 body_hash=f['body_hash'], params=f['params'], result=f['return'],
                                 header_sha256=digest(path))
    return dict(archive=str(archive), sha256=file_sha256(archive), original_members={member: digest(source)},
                symbols=dict.fromkeys(sorted(symbols), member), inline_definitions=inline,
                abi_representation='guest32', **contract)


def package_providers(game, out, lowerer, results, discovered, functions, inputs):
    """Build individual resident archives from the emitted symbols and source receipts."""
    descriptions = {member: row['description'] for member, row in discovered.items() if 'description' in row}
    # Package each declared member with its actual emitted-symbol evidence.
    compiled_results=[r for r in results if r['compiled']]
    objects=[out/r['member']/'native.o' for r in compiled_results]
    archive_outputs={obj:obj.with_name('provider.a') for obj in objects}
    artifacts=out/'provider-artifacts';artifacts.mkdir(exist_ok=True)
    # One LLVM invocation reads each object and writes its deterministic archive.
    # This preserves per-member ownership without 595 nm/ar subprocess pairs.
    read_symbols,_=object_symbol_reader(objects,lowerer,artifacts,set(),archive_outputs)
    source_paths={game/discovered[r['member']]['source'] for r in compiled_results}
    source_paths.update(Path(f['origin']) for r in compiled_results
        for f in descriptions[r['member']]['functions']
        if f['definition'] and not f['local'] and Path(f.get('origin','')).suffix=='.h')
    for path in sorted(source_paths):inputs.fingerprint(path)
    source_evidence={str(path):inputs[str(path)] for path in source_paths}
    families={}
    for r in compiled_results:
        member = r['member']
        work, desc = out / member, descriptions[member]
        source = game / discovered[member]['source']
        archive=work/'provider.a'
        identities, imports = provider_identities(desc, catalog=functions)
        headers=[f for f in desc['functions'] if f['definition'] and not f['local'] and Path(f.get('origin','')).suffix=='.h']
        families[member] = provider_family(game, archive, member, source, read_symbols(work / 'native.o'),
            headers, digest=inputs.fingerprint, original_identities=identities, import_identities=imports)
    read_symbols.validate()
    verify_tools(source_evidence, kind='provider source')
    return families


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


def interface(path, install_name, exports):
    """Text-only ld64 interface. Contains no executable placeholder code/data."""
    text=('--- !tapi-tbd\ntbd-version: 4\n'
        'targets: [ arm64-macos ]\ninstall-name: ' + json.dumps(install_name) +
        '\nexports:\n  - targets: [ arm64-macos ]\n    symbols: [ ' +
        ', '.join(json.dumps(s) for s in sorted(exports)) + ' ]\n...\n')
    write_if_changed(path,text)
    return hashlib.sha256(text.encode()).hexdigest()


def archive_id(path, executable_name='heartgold'):
    match = re.fullmatch(rf'lib{re.escape(executable_name)}_overlay_(\d+)\.a', path.name)
    if match: return int(match[1])
    raise ValueError('Unknown original image archive: ' + str(path))


def symbol_owners(definitions):
    """Assign each strong symbol to exactly one image before writing any interfaces."""
    owners = {}
    for image, names in definitions.items():
        competing = owners.keys() & names
        if competing:
            raise ValueError('Competing strong providers: ' + str(sorted(competing)))
        owners.update(dict.fromkeys(names, image))
    return owners


def image_imports(owners, image, required):
    """Group cross-image references by provider. The system linker resolves the rest."""
    edges = defaultdict(set)
    for name in required:
        owner = owners.get(name)
        if owner is not None and owner != image:
            edges[owner].add(name)
    return edges


def response_file(path, inputs):
    text = ''.join(json.dumps(str(p)) + '\n' for p in inputs)
    write_if_changed(path, text)
    return hashlib.sha256(text.encode()).hexdigest()


def generate_contracts(main_paths, overlay_paths, out, nm='nm', executable_name='heartgold',
                       imports_path=None, exports_path=None, contracts_path=None, identities=None, image_names=None,
                       provider_manifests=(), resident_owners=None, resident_roots=(), resident_consumers=(),
                       read_symbols=None, on_interfaces_ready=None, relative_responses=False):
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
            if file_sha256(path)!=family['sha256'] or read_symbols(path,nm=nm)!=set(family['symbols']):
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
    # Cross-calls within the resident service group do not make its private
    # helpers part of the executable's overlay ABI.
    local_services = set().union(*(read_symbols(obj, nm=nm) for obj in resident_consumers))
    main.difference_update(local_services - resident_exports)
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
    identity = lambda path: identities[str(path)] if identities is not None else archive_id(path, executable_name)
    definitions = {identity(p): read_symbols(p, nm=nm) for p in overlay_paths}
    if len(definitions) != len(overlay_paths): raise ValueError('Duplicate original image ID')
    providers = symbol_owners({-1: main, **definitions})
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
        dependencies = sorted(image_imports(providers, ident, required))
        response = out / f'image_{ident}.rsp'
        # An atomic publication renames the workspace. Keep guest response bytes
        # (and therefore their recorded hashes) independent of that temporary path.
        paths = [interfaces[d] for d in dependencies]
        if relative_responses:
            paths = [path.relative_to(out) for path in paths]
        published_hashes[response] = response_file(response, paths)
        # ld64 reads these interfaces through the response file. Publish their
        # content identities from this same global ownership decision so CMake
        # need not reconstruct providers or depend on every image's interface.
        link_inputs = [response, *(interfaces[d] for d in dependencies)]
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


def pe_symbols(nm, rows, include_weak=False):
    owners = {Path(path).as_posix(): owner for owner, path in rows}
    definitions = defaultdict(dict)
    undefined = defaultdict(set)
    if not owners:
        return definitions, undefined
    # Archive inventories can exceed the Windows CreateProcess command limit.
    paths = list(owners)
    batches = (subprocess.check_output([nm, '-g', '-P', '-A', *paths[i:i + 32]], text=True)
               for i in range(0, len(paths), 32))
    for line in (line for output in batches for line in output.splitlines()):
        origin, sep, record = line.partition(': ')
        fields = record.split()
        if not sep or len(fields) < 2:
            continue
        path = origin.split('[', 1)[0] if '.a[' in origin else origin
        owner = owners[Path(path).as_posix()]
        name, kind = fields[:2]
        # COFF emits these externally visible COMDATs for MinGW data references.
        # They belong to the importing object's relocation, never to an image API.
        if name.startswith(('.', '__imp_')) and kind != 'U':
            continue
        if kind == 'U':
            undefined[owner].add(name.removeprefix('__imp_'))
        elif kind in ('T', 'D', 'R', 'B', 'S', 'G') or (include_weak and kind in ('W', 'V')):
            symbol_is_code = kind in ('T', 'W')
            prior = definitions[owner].setdefault(name, symbol_is_code)
            if prior != symbol_is_code:
                raise ValueError(f'Incompatible COFF declarations of {name} in {owner}')
    return definitions, undefined


def cpp_runtime_symbol(name):
    return name.startswith(('_ZSt', '_ZNSt', '_ZTISt', '_ZTSSt', '_ZTVSt', '_ZTTSt',
                            '_ZTVN10__cxxabiv1', '_Zn', '_Zd', '__cxa_', '__gxx_', '_Unwind_'))


def pe_contract(args):
    args.output = args.output.resolve()
    modules = {}
    rows = []
    for line in args.manifest.read_text().splitlines():
        owner, filename, *archives = line.split('\t')
        modules[owner] = filename
        rows.extend((owner, path) for path in archives if path)
    definitions, undefined = pe_symbols(args.nm, rows)
    standard, _ = pe_symbols(args.nm, [('main', path) for path in args.cxx_runtime], include_weak=True)
    # Keep exception TLS and C++ allocator state in the launcher. Only actual
    # symbols from the selected C++ runtime archives may be supplied this way.
    available = {owner: {name: code for name, code in definitions[owner].items()
                         if name != '__clang_call_terminate' and not cpp_runtime_symbol(name)}
                 for owner in modules}
    available['main'].update((name, code) for name, code in standard['main'].items()
                             if cpp_runtime_symbol(name))
    providers = symbol_owners(available)
    imports = {owner: image_imports(providers, owner, undefined[owner] - definitions[owner].keys())
               for owner in modules}
    exports = defaultdict(dict)
    for edges in imports.values():
        for owner, names in edges.items():
            exports[owner].update((name, available[owner][name]) for name in names)
    for owner in modules.keys() - {'main'}:
        markers = (f'HG_NativeOverlay{owner}_ID', 'HG_OverlayCRTBegin', 'HG_OverlayCRTEnd', 'HG_OverlayLinkABI')
        exports[owner].update(dict.fromkeys(markers, False))

    args.output.mkdir(parents=True, exist_ok=True)
    for owner, filename in modules.items():
        definition = args.output / f'{owner}.def'
        functions = [f'    {name}' if code else f'    {name} DATA'
                     for name, code in sorted(exports[owner].items())]
        write_if_changed(definition, '\n'.join(['EXPORTS', *functions, '']))
        output = args.output / f'{owner}.lib'
        with tempfile.TemporaryDirectory(dir=args.output) as temp:
            staged = Path(temp) / output.name
            subprocess.run([args.dlltool, '-m', args.machine, '-D', filename,
                            '-d', definition, '-l', staged], check=True)
            replace_if_changed(staged, output)
        links = sorted(imports[owner])
        if owner == 'main':
            # The reference registers every original logical image, including
            # archives that are reached only through the cartridge overlay ID.
            links.extend(key for key in modules if key != 'main' and key not in links)
        paths = [definition, *(args.output / f'{key}.lib' for key in links)]
        response_file(args.output / f'{owner}.rsp', paths)

    write_if_changed(args.output / 'providers.json', json.dumps({
        'modules': modules,
        'imports': {owner: {dep: sorted(names) for dep, names in edges.items()}
                    for owner, edges in imports.items()},
        'exports': {owner: sorted(values) for owner, values in exports.items()},
    }, indent=2, sort_keys=True) + '\n')
    print(f'PE import contracts for {len(modules) - 1} overlay images, '
          f'{sum(len(names) for edges in imports.values() for names in edges.values())} symbol bindings')


def pe_sections(path):
    data = path.read_bytes()
    header = struct.unpack_from('<I', data, 0x3c)[0]
    if data[header:header + 4] != b'PE\0\0':
        raise ValueError(f'Invalid PE image: {path}')
    coff = header + 4
    count = struct.unpack_from('<H', data, coff + 2)[0]
    optional_size = struct.unpack_from('<H', data, coff + 16)[0]
    first = coff + 20 + optional_size
    for offset in range(first, first + count * 40, 40):
        name, size, *_, flags = struct.unpack_from('<8sIIIIIIHHI', data, offset)
        if size:
            yield name.rstrip(b'\0').decode(), size, flags


def audit_runtime_data(path):
    crt_storage = {
        'lib64_libmingw32_a-pseudo-reloc.o:(.bss)',
        'lib64_libmingw32_a-pseudo-reloc-list.o:(.bss)',
        'lib64_libucrt_extra_a-ucrt___local_stdio_printf_options.o:(.data)',
        'lib64_libucrt_extra_a-ucrt___local_stdio_scanf_options.o:(.data)',
    }
    in_data = False
    for line in path.read_text().splitlines():
        output = re.fullmatch(r'[0-9a-f]+ [0-9a-f]+ +\d+ (\.[\w.]+)', line)
        if output:
            in_data = output[1] == '.data'
        elif in_data and ':(' in line:
            _, size, _, member = line.split(maxsplit=3)
            if int(size, 16) and member not in crt_storage:
                raise ValueError(f'{path.name} has writable storage outside the overlay reset ranges: {member}')


def audit_pe(args):
    providers = json.loads((args.output / 'providers.json').read_text())
    names = {filename: owner for owner, filename in providers['modules'].items()}
    initializers = json.loads(args.initializers.read_text()) if args.initializers else {}
    inputs = {args.bin / name: owner for name, owner in names.items() if owner != 'main'}
    for image, owner in inputs.items():
        count = 0
        for name, size, flags in pe_sections(image):
            if name == '.ntrinit':
                if size % 8:
                    raise ValueError(f'{image.name} has a partial initializer pointer')
                count = size // 8
            if flags & 0x80000000 and name not in {'.data', '.idata', '.ntrdata', '.ntrbss'}:
                raise ValueError(f'{image.name} has unsupported writable PE section {name}')
            if name == '.data':
                audit_runtime_data(args.maps / f'{image.stem}.map')
        expected = initializers.get(owner, 0)
        if args.initializers and count != expected:
            raise ValueError(f'{image.name} has {count} initializers, expected {expected}')

    output = subprocess.check_output([args.readobj, '--coff-imports', *inputs], text=True)
    actual_count = 0
    owner = provider = None
    for line in output.splitlines():
        if line.startswith('File: '):
            owner = inputs[Path(line.removeprefix('File: '))]
        elif line.startswith('  Name: '):
            provider = names.get(line.removeprefix('  Name: '))
        elif provider is not None and line.startswith('  Symbol: '):
            name = line.removeprefix('  Symbol: ').rsplit(' (', 1)[0]
            if name not in providers['imports'].get(owner, {}).get(provider, ()):
                raise ValueError(f'Unexpected PE provider for {name}: image {owner} imports it from {provider}')
            actual_count += 1
    print(f'Validated {len(inputs)} PE overlays and {actual_count} live cross-image imports')


def cli_pe():
    p = path_parser(__doc__, 'output', optional=('manifest',))
    p.add_argument('--nm')
    p.add_argument('--dlltool')
    p.add_argument('--machine')
    p.add_argument('--cxx-runtime', action='append', default=[])
    p.add_argument('--bin', type=Path)
    p.add_argument('--maps', type=Path)
    p.add_argument('--readobj')
    p.add_argument('--initializers', type=Path)
    args = p.parse_args()
    if args.bin:
        audit_pe(args)
    else:
        pe_contract(args)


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


class MachO:
    """Decode ARM64 load commands once for the linker and object layout checks."""

    OBJECT, DYLIB = 1, 6

    def __init__(self, path, kind=None, *, two_level=False):
        self.path = Path(path)
        data = self.path.read_bytes()
        if len(data) < 32:
            raise ValueError(f'Truncated Mach-O header: {path}')
        magic, cpu, self.subtype, actual, count, length, flags, _ = struct.unpack_from('<8I', data)
        if (magic, cpu) != (0xfeedfacf, 0x100000c) or kind is not None and kind != actual:
            raise ValueError(f'Unexpected ARM64 Mach-O type: {path}')
        self.two_level = flags & 0x180 == 0x80
        if two_level and not self.two_level:
            raise ValueError(f'Expected a two-level namespace: {path}')
        self.sections, self.segments = [], {}
        self.dependencies, self.rpaths = [], []
        self.identity = self.symtab = None
        # Retain payload bytes only for relocatable object inspection.
        if actual == self.OBJECT:
            self.data = data
        cursor, end = 32, 32 + length
        if end > len(data):
            raise ValueError(f'Truncated Mach-O commands: {path}')
        for _ in range(count):
            if cursor + 8 > end:
                raise ValueError(f'Truncated Mach-O load command: {path}')
            cmd, size = struct.unpack_from('<II', data, cursor)
            if size < 8 or size % 8 or cursor + size > end:
                raise ValueError(f'Invalid Mach-O command size: {path}')
            if cmd == 0x19:  # LC_SEGMENT_64
                if size < 72:
                    raise ValueError(f'Truncated Mach-O segment: {path}')
                name, address, length, nsects = struct.unpack_from('<16sQQ24xI', data, cursor + 8)
                if 72 + 80 * nsects > size:
                    raise ValueError(f'Truncated Mach-O sections: {path}')
                self.segments[name.rstrip(b'\0')] = (address, length)
                for i in range(nsects):
                    fields = struct.unpack_from('<16s16sQQ8I', data, cursor + 72 + 80 * i)
                    section, segment = (s.rstrip(b'\0').decode() for s in fields[:2])
                    self.sections.append(dict(name=section, segment=segment, address=fields[2],
                        size=fields[3], offset=fields[4], align=fields[5], reloc=fields[6],
                        nreloc=fields[7], flags=fields[8]))
            elif cmd == 2:  # LC_SYMTAB
                if size < 24 or self.symtab is not None:
                    raise ValueError(f'Invalid Mach-O symbol table: {path}')
                self.symtab = struct.unpack_from('<4I', data, cursor + 8)
            elif cmd in (0xc, 0xd, 0x80000018, 0x8000001c, 0x8000001f, 0x80000023):
                minimum = 12 if cmd == 0x8000001c else 24
                if size < minimum:
                    raise ValueError(f'Truncated Mach-O path command: {path}')
                offset = struct.unpack_from('<I', data, cursor + 8)[0]
                if not minimum <= offset < size:
                    raise ValueError(f'Invalid Mach-O path offset: {path}')
                stop = data.index(b'\0', cursor + offset, cursor + size)
                value = data[cursor + offset:stop].decode()
                if cmd == 0xd:
                    self.identity = value
                elif cmd == 0x8000001c:
                    self.rpaths.append(value)
                else:
                    self.dependencies.append(value)
            cursor += size
        if cursor != end:
            raise ValueError(f'Mach-O load command size mismatch: {path}')

    @classmethod
    def storage(cls, path):
        obj = cls(path, cls.OBJECT)
        if obj.subtype:
            raise ValueError('Expected little-endian ARM64 Mach-O relocatable object')
        if any(s['name'] == '__text' and s['size'] for s in obj.sections):
            raise ValueError('Executable instructions in data object')
        return obj

    def symbols(self):
        if not self.symtab:
            raise ValueError(f'Missing Mach-O symbol table: {self.path}')
        base, count, start, length = self.symtab
        if base + 16 * count > len(self.data) or start + length > len(self.data):
            raise ValueError(f'Truncated Mach-O symbol table: {self.path}')
        for i in range(count):
            index, kind, section, _, value = struct.unpack_from('<IBBHQ', self.data, base + 16 * i)
            end = self.data.index(b'\0', start + index, start + length)
            yield dict(name=self.data[start + index:end].decode(), kind=kind, section=section, value=value)

    def initializer_count(self):
        sizes = [s['size'] for s in self.sections if s['name'] == '__ntr_sinit']
        if len(sizes) > 1 or sum(sizes) % 8:
            raise ValueError(f'Duplicate or misaligned native initializer section: {self.path}')
        return sum(sizes) // 8


def overlay_preflight_validate(image):
    binary = MachO(image, MachO.DYLIB)
    for section in binary.sections:
        kind = section['flags'] & 255
        if kind in (9, 10) or 0x11 <= kind <= 0x16:
            raise SystemExit('Native overlay has automatic initialization/termination or TLS')
    print('Native overlay preflight passed:', image.name)
    return binary


def cli_native_overlay_preflight():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--otool',required=True) # compatibility with existing callers
    p.add_argument('image',type=Path)
    a=p.parse_args()
    overlay_preflight_validate(a.image)


def verified_libcxx(symbol):
    """Only the system C++ runtime may supply a non-game weak definition."""
    import ctypes
    try:
        getattr(ctypes.CDLL('/usr/lib/libc++.1.dylib'), symbol[1:])
    except AttributeError as error:
        raise ValueError("libc++ does not export " + symbol) from error
    return -6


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


def overlay_bindings_bindings(path, providers, *, fixups=None, undefined=None, images=None, binary=None):
    binary = binary or MachO(path, MachO.DYLIB)
    if not binary.two_level:
        raise ValueError('Image does not use two-level namespace')
    if binary.identity != '@rpath/' + path.name:
        raise ValueError('Incorrect native install name: ' + str(binary.identity))
    image_name = re.fullmatch(r'lib(heartgold|platinum)_image_([0-9]+)\.dylib', path.name)
    if not image_name:
        raise ValueError(f'Unexpected game overlay {path.name}')
    game, ident = image_name.groups()
    allowed = {f'@executable_path/{game}', '/usr/lib/libSystem.B.dylib', '/usr/lib/libc++.1.dylib'}
    allowed.update(f'@rpath/lib{game}_image_{i}.dylib' for i in providers.values() if i >= 0)
    unexpected = set(binary.dependencies) - allowed
    if unexpected:
        raise ValueError(f'Unverified runtime dependencies for {game}: {sorted(unexpected)}')
    if binary.segments.get(b'__TEXT', (None,))[0] != 0:
        raise ValueError('Binding checks require zero preferred TEXT address')
    ranges = binary.segments.values()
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
        elif library == 'libc++':
            provider=verified_libcxx(symbol)
        elif library=='<weak-def-coalesce>':
            owners = overlay_bindings_weak_overlay_owners(path.parent,images).get(symbol,set())

            if owners == {path.name}:
                # Mach-O emitted a weak-coalescing fixup for a
                # genuine definition in this original overlay image.
                provider=int(ident)
                local_weak_symbols.add(symbol)
            elif not owners:
                # An external C++ weak import must resolve to the
                # verified Apple C++ runtime, never an invented owner.
                provider=verified_libcxx(symbol)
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


def binding_evidence(paths):
    if len(paths) <= 1:
        return {path: {} for path in paths}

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

    fixups = batch(['xcrun', 'dyld_info', '-fixups'], ' [arm64]:')
    undefined = batch(['nm', '-u'], ':')
    return {path: dict(fixups=fixups[path],
                       undefined={line.strip() for line in undefined[path].splitlines()
                                  if len(line.split()) == 1 and line.strip().startswith('_')})
            for path in paths}


def overlay_bindings_generate(images, providers, output, report, *, initializers=None):
    # Parse each image once. Keep the metadata while external tools inspect all images in bulk.
    paths = list(images.values())
    binaries = {path: overlay_preflight_validate(path) for path in paths}
    if initializers is not None:
        verify_initializers({str(i): binaries[path] for i, path in images.items()}, initializers)

    evidence = binding_evidence(paths)
    result = {ident: overlay_bindings_bindings(path, providers, binary=binaries[path],
                                                images=paths, **evidence[path])
              for ident, path in images.items()}
    text='/* Generated from actual ARM64 Mach-O fixups; checked after dyld binding, before FS activation. */\n'
    # Adjacent slots for one target share a lookup and owner check at runtime.
    # Every actual slot is still read and compared independently.
    ordered=sorted(((ident,row) for ident,rows in result.items() for row in rows),
                   key=lambda item:(item[1]['provider'],item[1]['symbol'],item[0],item[1]['offset']))
    for ident,row in ordered:
        text += 'HG_NATIVE_BINDING(%d, 0x%x, %s, %d, 0x%x)\n' % (ident,row['offset'],json.dumps(row['symbol'][1:]),row['provider'],row['addend'])
    write_if_changed(output, text)
    report.write_text(json.dumps(result,indent=2)+'\n')
    return result

def verify_initializers(images, expected):
    if images.keys() != expected.keys():
        raise ValueError("Registered native overlay IDs differ from the original image graph")
    for ident, binary in images.items():
        actual = binary.initializer_count()
        if actual != expected[ident]:
            raise ValueError(f"Overlay {ident} has {actual} native initializers, expected {expected[ident]}")


def cli_native_overlay_bindings():
    p = path_parser(__doc__, 'contracts', optional=('verify',))
    p.add_argument('--image',action='append',required=True,help='Original numeric ID=actual dylib path')
    p.add_argument('--output',type=Path,required=True)
    p.add_argument('--report',type=Path,required=True)
    a=p.parse_args()
    images={}
    for item in a.image:
        ident,path=item.split('=',1)
        if int(ident) in images: raise ValueError('Duplicate image ID')
        images[int(ident)]=Path(path)
    expected = json.loads(a.verify.read_text()) if a.verify else None
    overlay_bindings_generate(images, json.loads(a.contracts.read_text()), a.output, a.report, initializers=expected)


def dynamic_closure_run(*args):
    return subprocess.check_output(list(map(str, args)), text=True)


def dynamic_closure_load_commands(path):
    binary = MachO(path, two_level=True)
    return binary.dependencies, binary.rpaths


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
                    verified_libcxx(symbol)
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
            result[name] = file_sha256(path)
        return result
    except (OSError, subprocess.CalledProcessError):
        return None


def dynamic_closure_main():
    import os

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


# Optional static archive diagnostics. Production binding checks remain independent.
def graph_report_executable_diagnostic(text, executable):
    """A parallel build's last undefined block need not belong to the game."""
    links=re.findall(r'^.*\bLinking (?:C|CXX) (executable|shared library) (.+)$', text, re.M)
    if links and (len(links)!=1 or links[0][0]!='executable' or
                  Path(links[0][1]).name!=executable.name):
        return None, 'failed before isolated executable-link inventory'
    chunks=text.split('Undefined symbols for architecture arm64:')
    if len(chunks)!=2:
        return None, 'failed before undefined-symbol inventory'
    return sorted(set(re.findall(r'^\s+"([^"]+)", referenced from:',chunks[1],re.M))), 'actual undefined-symbol diagnostic'


def graph_report_collect(target, build, model, supplemental):
    # A tool, test or SDK can also compile src/main.c. Require the original
    # or generated path and an object used to produce this particular game.
    candidates = defaultdict(set)
    root = Path(model['source_root'])
    originals = {record['source']: obj for obj, record in model['members'].items() if 'source' in record}
    sources = {root / relative: obj for relative, obj in originals.items()}
    for directory in model.get('source_copies', ()):
        sources.update({directory / relative: obj for relative, obj in originals.items()})
    sources.update({Path(r['native_source']): obj for obj, r in model['members'].items() if r.get('native_source')})
    commands = build / 'compile_commands.json'
    inputs = None
    if (build / 'build.ninja').is_file():
        rows = subprocess.check_output(['ninja', '-C', build, '-t', 'inputs', target], text=True)
        # Ninja shell-quotes one path per line. Most rows are headers or
        # resources and can be discarded without parsing their full paths.
        inputs = {build / shlex.split(row)[0] for row in rows.splitlines()
                  if row.rstrip("'").endswith(('.o', '.dylib', '.a'))}
    if commands.exists():
        for entry in json.loads(commands.read_text()):
            directory = Path(entry['directory'])
            obj = sources.get(directory / entry['file'])
            if not obj:
                continue
            output = compiler_output(entry)
            if not output:
                continue
            path = directory / output
            if (inputs is None or path in inputs) and path.is_file():
                candidates[obj].add(path.resolve())
    for directory in supplemental:
        # A supplemental inventory is provenance, not a successful-compilation claim.
        inventory = json.loads((directory/'results.json').read_text())
        for relative, record in inventory['sources'].items():
            obj = originals.get(relative) or sources.get(Path(relative))
            if not obj and relative.endswith('.S'):
                obj = relative[:-2]+'.o' if relative[:-2]+'.o' in model['members'] else None
            path = directory/(relative+'.o')
            if obj and record['passed'] and path.is_file(): candidates[obj].add(path.resolve())
    return candidates, inputs


def image_accounting(images, special):
    nonempty = [i for i in images.values() if i['objects']]
    linked = [i for i in nonempty if i['link_status']=='linked']
    overlays = [i for n,i in images.items() if n not in special and i['objects']]
    return dict(original_nonempty_images=len(nonempty),
                ordinary_nonempty_overlays=len(overlays),
                linked_ordinary_nonempty_overlays=sum(i['link_status']=='linked' for i in overlays),
                linked_nonempty_images=len(linked),
                verified_empty_original_identities=sum(i['original_membership']['verified_empty'] for i in images.values()),
                unverified_empty_identities=sum(not i['objects'] and not i['original_membership']['verified_empty'] for i in images.values()),
                nonempty_images_not_linked=len(nonempty)-len(linked),
                special_core_images={n: images[n]['link_status'] for n in special if n in images},
                linked_images_not_fully_runtime_validated=len(linked))


def image_report(target, model, lsf, build, out, *, nm='nm', lowerer=None, diagnostic=None,
                 supplemental=(), special=(), extra=None):
    """Audit actual native objects and linked images against the original linker inventory."""
    candidates, graph_inputs = graph_report_collect(target, build, model, supplemental)
    paths = sorted(set().union(*candidates.values()))
    for path in paths:
        with path.open('rb') as stream:
            header = stream.read(16)
        if len(header) != 16 or struct.unpack('<4I', header)[:2] != (0xfeedfacf, 0x0100000c) or struct.unpack('<4I', header)[3] != 1:
            raise ValueError('Expected actual ARM64 Mach-O object: ' + str(path))
    # Only actual main-link inputs authorize host/SDK provider evidence.
    main_link=build / 'CMakeFiles' / f'{target}.dir' / 'link.txt'
    main_inputs,_=parse_link_command(main_link,build)
    main_command=(shlex.split(main_link.read_text()) if main_link.is_file()
                  else recorded_link_tokens(build, target))
    executable=Path(main_command[main_command.index('-o')+1]) if '-o' in main_command else build/target
    if not executable.is_absolute():executable=build/executable
    inputs = [Path(row.file) for row in main_inputs if Path(row.file).suffix in {'.a', '.o'} and Path(row.file).is_file()]
    directory = build / 'native-overlays'
    linked = {i['name']: directory / f"lib{target}_image_{i['id']}.dylib"
              for i in model['images'].values() if i['kind'] == 'Overlay'}
    if graph_inputs is not None:
        linked = {key: p for key, p in linked.items() if p in graph_inputs}
    dylibs = [path for path in linked.values() if path.is_file()]
    archives = {}
    manifest = directory / 'archives.tsv'
    if manifest.exists():
        for line in manifest.read_text().splitlines():
            number, archive = line.split('\t', 1)
            path = Path(archive)
            if path.is_file() and (graph_inputs is None or path in graph_inputs):
                archives[int(number)] = path
    read = symbols
    if lowerer:
        out.mkdir(parents=True, exist_ok=True)
        files = [*paths, *inputs, *dylibs, *archives.values()]
        if executable.is_file():
            files.append(executable)
        read, _ = object_symbol_reader(files, lowerer, out, set())
    artifacts = {str(p): dict(definitions=sorted(read(p, nm=nm)), references=sorted(read(p, True, nm=nm)))
                 for p in paths}
    external = defaultdict(list)
    for path in inputs:
        for symbol in read(path, nm=nm):
            external[symbol].append(str(path))
    system = defaultdict(set)
    if dylibs:
        listing = subprocess.check_output([nm, '-m', '-u', *dylibs], text=True)
        for symbol, library in re.findall(r'(_[^ \n]+) \(from (libSystem|libc\+\+)\)', listing):
            system[symbol].add(library)
    providers = defaultdict(set)
    images = {}
    for name,image in model['images'].items():
        records, definitions, references = [], set(), set()
        for obj in image['objects']:
            record = dict(model['members'][obj], artifacts=sorted(map(str,candidates[obj])))
            records.append(record)
            for path in candidates[obj]:
                evidence = artifacts[str(path)]
                definitions.update(evidence['definitions']); references.update(evidence['references'])
        # The original image may also link SDK archives or a native provider.
        # Verify the archive itself before crediting these definitions.
        archive = archives.get(image['id']) if image['kind'] == 'Overlay' else None
        if archive:
            for symbol in read(archive, nm=nm):
                providers[symbol].add(name)
        for symbol in definitions:
            providers[symbol].add(name)
        images[name] = dict(image, members=records, definitions=sorted(definitions),
                            imports=sorted(references-definitions),
                            missing_members=[r['object'] for r in records if not r['artifacts']])
    # Establish host-runtime exports from the actual system library, never from
    # a generated game TBD. This lookup is reporting evidence, not a link fallback.
    if sys.platform=='darwin':
        import ctypes
        runtime=ctypes.CDLL('/usr/lib/libSystem.B.dylib')
        for symbol in {s for i in images.values() for s in i['imports']}:
            if not symbol.startswith('_'): continue
            try: getattr(runtime,symbol[1:])
            except AttributeError: continue
            system[symbol].add('/usr/lib/libSystem.B.dylib (runtime export)')
    for name,image in images.items():
        image['providers'] = {s:sorted(providers[s]) for s in image['imports']}
        image['symbol_dependencies'] = sorted({p for ps in image['providers'].values() for p in ps if p!=name})
        image['native_main_providers'] = {s:external[s] for s in image['imports'] if external[s]}
        image['system_providers'] = {s:sorted(system[s]) for s in image['imports'] if system[s]}
        image['unknown_imports'] = [s for s in image['imports'] if not providers[s] and not external[s] and not system[s]]
        image['ambiguous_imports'] = {s:ps for s,ps in image['providers'].items() if len(ps)>1}
        image['blocked_dependencies'] = [n for n in image['symbol_dependencies'] if images[n]['missing_members']]
        diagnostic_path=build/'native-graph/link-failures'/f"image_{image['id']}.log"
        if image['kind']=='Overlay' and diagnostic_path.exists():
            diagnostic_text=diagnostic_path.read_text()
            chunks=diagnostic_text.split('Undefined symbols for architecture arm64:')
            image['link_diagnostic']=str(diagnostic_path)
            image['actual_link_undefined_symbols']=(sorted(set(re.findall(r'^\s+"([^"]+)", referenced from:',chunks[-1],re.M))) if len(chunks)>1 else None)
        path = executable if image['kind'] == 'Static' else linked.get(name)
        image['linked_artifact'] = None
        image['link_status'] = ('verified empty original' if image['original_membership']['verified_empty'] else 'absent')
        if path and path.is_file() and image['objects']:
            exported = read(path, nm=nm)
            definitions = set(image['definitions'])
            required = definitions
            if path == executable and (directory / 'main-exports.txt').is_file():
                # The executable exports a selected API. Keep the full object
                # comparison below so its private definitions remain auditable.
                required = set((directory / 'main-exports.txt').read_text().splitlines())
            image['missing_required_exports'] = sorted(required - exported)
            newest = max([lsf.stat().st_mtime]+[
                Path(p).stat().st_mtime for r in image['members'] for p in r['artifacts']
                if Path(p).is_relative_to(build/'CMakeFiles')])
            image['link_status'] = ('incomplete membership' if image['missing_members'] else
                'stale' if path.stat().st_mtime<newest else
                'missing exports' if image['missing_required_exports'] else 'linked')
            image['linked_artifact'] = str(path)
            image['missing_exports'] = sorted(definitions - exported)
            image['runtime_validation'] = 'not fully runtime-validated'
            if (image['link_status']=='linked' and diagnostic_path.exists() and
                    path.stat().st_mtime_ns>=diagnostic_path.stat().st_mtime_ns):
                image['superseded_link_diagnostic']=image.pop('link_diagnostic',None)
                image['actual_link_undefined_symbols']=[]
    full_unknown = sorted({s for image in images.values() for s in image['unknown_imports']})
    default = None
    default_link_status='not measured'
    default_link_error=None
    if diagnostic:
        text = diagnostic.read_text()
        default,default_link_status=graph_report_executable_diagnostic(text,executable)
        if default is None:
            default_link_error=next((line for line in text.splitlines() if line.startswith('ld:')),'See '+str(diagnostic))
    contracts_path=build/'native-overlays/providers.json'
    invalid=[]
    if contracts_path.exists():
        contracts = json.loads(contracts_path.read_text())
        try:
            evidence = binding_evidence(dylibs)
        except (ValueError, subprocess.CalledProcessError):
            # A damaged image must not prevent diagnostics on the remaining images.
            evidence = {}
        for name, path in linked.items():
            if not path.is_file():
                continue
            image = images[name]
            try:
                slots = overlay_bindings_bindings(path, contracts, images=dylibs, **evidence.get(path, {}))
            except (ValueError, subprocess.CalledProcessError) as error:
                image['binding_validation'] = dict(validated=False, error=str(error))
                invalid.append(name)
            else:
                image['binding_validation'] = dict(validated=True, slots=len(slots))
    accounting = image_accounting(images, special)
    summary = dict(**accounting, original_images=len(images), complete_object_images=sum(bool(i['objects']) and not i['missing_members'] for i in images.values()),
                   empty_original_images=sum(not i['objects'] for i in images.values()),
                   linked_images=sum(bool(i['objects']) and i['link_status']=='linked' for i in images.values()),
                   represented_original_members=sum(bool(candidates[o]) for o in model['members']),
                   original_members=len(model['members']),
                   original_member_placements=sum(len(i['objects']) for i in images.values()),
                   invalid_binding_images=len(invalid),
                   validated_linked_artifacts=sum(i.get('binding_validation',{}).get('validated',False) for i in images.values()),
                   missing_native_members=sum(not candidates[o] for o in model['members']),
                   missing_assembly_conversions=sum(not candidates[o] and r['kind']=='assembly' and r['status']=='blocked' for o,r in model['members'].items()),
                   observed_full_graph_import_symbols=len({s for i in images.values() for s in i['imports']}),
                   observed_import_symbols_with_compiled_providers=len({s for i in images.values() for s in i['imports'] if providers[s] or external[s]}),
                   emitted_artifacts=len(artifacts),
                   observed_full_graph_unknown_symbols=len(full_unknown),
                   default_executable_unresolved=None if default is None else len(default))
    result = dict(schema=1, supplemental_inventories=[str(p.resolve()) for p in supplemental], scope='Imports observed in inventoried native objects only; missing members have unknown imports. Host/SDK provider evidence comes only from actual main-link inputs; system provider evidence comes from actual dylib bindings.',
                  summary=summary, images=images, artifacts=artifacts,
                  unknown_symbols=full_unknown, default_executable_symbols=default, native_main_providers={s:paths for s,paths in external.items() if paths},
                  system_providers={s:sorted(ps) for s,ps in system.items() if ps},
                  default_executable_link_status=default_link_status,default_executable_link_error=default_link_error)
    records, requests = [], []
    for name, image in images.items():
        archive = archives.get(image['id']) if image['kind'] == 'Overlay' else None
        if archive:
            for symbol in sorted(read(archive, nm=nm) - set(image['definitions'])):
                records.append(provider_registry_provider(symbol[1:], symbol, name, archive, 'native-arm64'))
        for member in image['members']:
            for path in member['artifacts']:
                for symbol in artifacts[path]['definitions']:
                    records.append(provider_registry_provider(symbol[1:], symbol, name, path, 'native-arm64',
                                            original_member=member['object']))
        requests.extend(provider_registry_provider(s[1:], s, name, 'observed image members', 'native-arm64')
                        for s in image['imports'])
    for symbol, paths in sorted(external.items()):
        for path in paths:
            records.append(provider_registry_provider(symbol[1:], symbol, 'main', path, 'native-arm64'))
    for symbol, paths in sorted(system.items()):
        for path in sorted(paths):
            records.append(provider_registry_provider(symbol[1:], symbol, 'host-system', path, 'native-arm64'))
    guest_summary = extra(model, records, requests) if extra else []
    if lowerer:
        read.validate()
    inventory = provider_registry_registry(list(images), records, requests)
    inventory['guest32'] = guest_summary
    write_if_changed(out/'provider-registry.json',json.dumps(inventory,indent=2,sort_keys=True)+'\n')
    write_if_changed(out/'graph.json' ,json.dumps(result,indent=2,sort_keys=True)+'\n')
    lines = ['# Native whole-image artifact inventory', '', result['scope'], '',
             'Counts describe this invocation and its explicit object evidence. A TBD or an empty identity is never a linked executable image. Special core status is reported separately; linked counts include nonempty core images. Runtime validation is separate from link and binding validation.', '',
             *[f'- {k}: {v}' for k,v in summary.items()], '',
             '| Image | Original members | Membership classification | Members missing | Observed imports | Unknown providers | Link status |',
             '| --- | ---: | --- | ---: | ---: | ---: | --- |']
    lines += [f"| {n} | {len(i['objects'])} | {i['original_membership']['classification']} | {len(i['missing_members'])} | {len(i['imports'])} | {len(i['unknown_imports'])} | {i['link_status']} |" for n,i in images.items()]
    lines += ['', 'The JSON contains every missing member, emitted definition, reference, provider and symbol dependency.',
              'Binding validation inspects actual Mach-O fixups using the existing validator; JSON records every failure.', '']
    write_if_changed(out/'report.md','\n'.join(lines))
    return summary

def run_image_report(target, manifest, load_model, special, extra=None):
    p = path_parser(__doc__, 'game', 'build', 'out')
    p.add_argument('--objects',type=Path,action='append',default=[])
    p.add_argument('--diagnostic',type=Path)
    p.add_argument('--nm',default='nm')
    p.add_argument('--lowerer', type=Path)
    if extra:
        p.add_argument('--guest32-image', type=Path, action='append', default=[])
        p.add_argument('--provider-manifest', type=Path, action='append', default=[])
    args = p.parse_args()
    game, build = args.game.resolve(), args.build.resolve()
    summary = image_report(target, load_model(game, build), game / manifest, build, args.out.resolve(),
                           nm=args.nm, lowerer=args.lowerer, diagnostic=args.diagnostic, supplemental=args.objects,
                           special=special, extra=partial(extra, game, args) if extra else None)
    print(json.dumps(summary, sort_keys=True))


def parse_link_diagnostic(text, target="heartgold"):
    symbols = None
    current = None
    for line in text.splitlines():
        if re.fullmatch(r"(?:\[\s*\d+%\]\s*)?Built target " + re.escape(target), line.strip()):
            symbols, current = {}, None
        if line.startswith("Undefined symbols for architecture "):
            symbols, current = {}, None
        elif symbols is not None:
            match = re.match(r'^\s+"([^"]+)", referenced from:$', line)
            if match:
                current = match[1]
                symbols.setdefault(current, [])
            elif current and line.startswith("      ") and line.strip() != "...":
                symbols[current].append(line.strip())
            elif line.startswith(("ld:", "clang")):
                current = None
    if symbols is None:
        raise ValueError("No undefined-symbol linker report found; compiler failure is not a successful link")
    return symbols


@dataclass
class LinkObject:
    key: str
    file: str
    member: str | None = None
    defs: dict[str, str] = field(default_factory=dict)
    undefs: set[str] = field(default_factory=set)
    weak_undefs: set[str] = field(default_factory=set)
    owner: str = "unknown"

    def display(self, base: Path) -> str:
        try:
            name = str(Path(self.file).relative_to(base))
        except ValueError:
            name = self.file
        return f"{name}[{self.member}]" if self.member else name


@dataclass(frozen=True)
class LinkInput:
    file: str
    kind: str  # object / archive
    force: bool = False


def normalize_symbol(s: str) -> str:
    # Keep Mach-O's leading underscore; C++ mangling / asm aliases are exact.
    return s.strip().strip('"')


def is_strong(kind: str) -> bool:
    return kind.upper() not in {"W", "V", "C", "I"}


def parse_nm(text: str, files: list[Path]) -> dict[str, LinkObject]:
    """Parse 'nm -g -P -A' from GNU nm, llvm-nm, and Darwin nm.

    Archive: /path/lib.a[member.o]: symbol T 0 0
    Object:  /path/main.o: symbol U
    """
    result: dict[str, LinkObject] = {}
    for raw in text.splitlines():
        if ": " not in raw:
            continue
        origin, payload = raw.split(": ", 1)
        match = re.match(r"^(.*\.a)\[(.*)\]$", origin)
        if not match:
            match = re.match(r"^(.*\.a)\((.*)\)$", origin)
        if match:
            file, member = match.group(1), match.group(2)
        else:
            file, member = origin, None
        # llvm-nm may return a file name without full path. Do not invent a
        # mapping if this is ambiguous: the scanner passes absolute paths.
        fp = Path(file)
        if not fp.is_absolute():
            candidates = [x for x in files if x.name == file]
            if len(candidates) == 1:
                file = str(candidates[0])
        pieces = payload.strip().split()
        if len(pieces) < 2:
            continue
        symbol, kind = normalize_symbol(pieces[0]), pieces[1]
        if len(kind) != 1 or not symbol or kind in {"-", "?"}:
            continue
        key = f"{file}::{member}" if member is not None else file
        obj = result.setdefault(key, LinkObject(key=key, file=file, member=member))
        if kind.upper() == "U":
            obj.undefs.add(symbol)
        elif kind in {"w", "v"}:
            obj.weak_undefs.add(symbol)
        else:
            obj.defs[symbol] = kind
    return result


def scan_binary_files(files: list[Path], nm: str, arch: str | None) -> tuple[dict[str, LinkObject], list[str]]:
    output: dict[str, LinkObject] = {}
    errors: list[str] = []
    archives = [p for p in files if p.suffix == ".a"]
    objects = [p for p in files if p.suffix == ".o"]
    # Use absolute paths with -A so every member retains its archive identity.
    batches = [archives[i:i + 16] for i in range(0, len(archives), 16)]
    batches += [objects[i:i + 60] for i in range(0, len(objects), 60)]
    basename = Path(nm).name
    arch_opts = []
    if arch and sys.platform == "darwin":
        arch_opts = [f"--arch={arch}"] if "llvm-nm" in basename else ["-arch", arch]
    for paths in batches:
        cmd = [nm, "-g", "-P", "-A", *arch_opts, *map(str, paths)]
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
        except OSError as exc:
            raise RuntimeError(f"Cannot execute {nm}: {exc}") from exc
        if p.returncode:
            errors.append(f"nm failed on {', '.join(x.name for x in paths[:2])}: {p.stderr[:260]}")
        output.update(parse_nm(p.stdout, paths))
    return output, errors


def original_object_name(path: str) -> str:
    p = path.replace("\\", "/")
    for extension in (".cpp.o", ".cc.o", ".c.o", ".s.o", ".S.o", ".asm.o"):
        if p.endswith(extension):
            return p[: -len(extension)] + ".o"
    return p


def load_owners(lsf: Path | None) -> dict[str, str]:
    if not lsf or not lsf.is_file():
        return {}
    tracked = None
    if lsf.suffix == ".in":
        tree = ["git", "-C", str(lsf.parent.parent), "ls-files", "-z"]
        tracked = set(subprocess.check_output(tree, text=True).split("\0"))
    images = image_manifest(lsf, tracked, validate_ids=False)
    return {str(Path(name).with_suffix(".o")): owners[0] if len(owners) == 1 else "ambiguous"
            for name, owners in image_owners(images).items()}


def assign_owners(objects: dict[str, LinkObject], owners: dict[str, str]) -> None:
    candidates = defaultdict(list)
    for name, owner in owners.items():
        candidates[Path(name).name].append((name, owner))
    for obj in objects.values():
        name = original_object_name(obj.member or obj.file)
        hits = {owner for path, owner in candidates[Path(name).name]
                if name == path or name.endswith("/" + path) or "/" not in name}
        if len(hits) == 1:
            obj.owner = hits.pop()


def resolve_path(token: str, base: Path) -> Path:
    p = Path(token)
    return p.resolve() if p.is_absolute() else (base / p).resolve()


def expand_response(tokens: list[str], cwd: Path, depth: int = 0) -> list[str]:
    if depth > 8:
        raise ValueError("Nested linker response files exceed depth 8")
    out: list[str] = []
    for token in tokens:
        # dyld install names are literal linker inputs, never response files.
        if token.startswith("@") and token.partition("/")[0] not in ("@executable_path", "@loader_path", "@rpath"):
            response = resolve_path(token[1:], cwd)
            if not response.is_file():
                raise FileNotFoundError(f"Linker response file not found: {response}")
            out.extend(expand_response(shlex.split(response.read_text()), cwd, depth + 1))
        else:
            out.append(token)
    return out


def recorded_link_tokens(build: Path, target: str) -> list[str]:
    """One authoritative Ninja link command, with no Make link.txt dependency.

    Ninja emits the final link action last among a target's prerequisite rules.
    Only a real link action with an output, not a compile/phony command, qualifies.
    """
    build = Path(build).resolve()
    if not (build/'build.ninja').is_file():
        raise FileNotFoundError('Expected configured Ninja build: '+str(build))
    output = subprocess.run(['ninja', '-C', str(build), '-t', 'commands', target],
                            capture_output=True, text=True, check=True).stdout
    # The last qualifying action is authoritative. Do not tokenize thousands
    # of unrelated prerequisite compile commands to rediscover it.
    for line in reversed(output.splitlines()):
        tokens = shlex.split(line)
        if tokens[:2] == [':', '&&']:
            tokens = tokens[2:]
        if '&&' in tokens:
            tokens = tokens[:tokens.index('&&')]
        if '-o' in tokens and '-c' not in tokens:
            index = tokens.index('-o')
            if index+1 < len(tokens):
                return tokens
    raise ValueError('No Ninja linker invocation for '+target)


def parse_link_command(link: Path, build: Path) -> tuple[list[LinkInput], list[str]]:
    """Only models explicit .o/.a inputs, in command order.

    Framework/dylib/system library resolution is intentionally out of scope.
    """
    if link.is_file():
        # Historical isolated Make fixture; production builds use Ninja.
        tokens = shlex.split(link.read_text(errors='replace'))
    else:
        target = link.parent.name.removesuffix('.dir')
        tokens = recorded_link_tokens(build, target)
    tokens = expand_response(tokens, build)
    result: list[LinkInput] = []
    missing: list[str] = []
    all_load = False
    force_loads: set[str] = set()
    for i, tok in enumerate(tokens):
        if tok in {"-all_load", "-Wl,-all_load"} or "-all_load" in tok.split(","):
            all_load = True
        if tok == "-force_load" and i + 1 < len(tokens):
            force_loads.add(str(resolve_path(tokens[i + 1], build)))
        if tok.startswith("-Wl,-force_load,"):
            force_loads.add(str(resolve_path(tok.split(",", 2)[-1], build)))
    for i, tok in enumerate(tokens):
        if tok.startswith("-"):
            continue
        # Prevent double-counting the argument to -force_load.
        if i > 0 and tokens[i-1] == "-force_load":
            continue
        if not tok.endswith((".o", ".a")):
            continue
        p = resolve_path(tok, build)
        if not p.is_file():
            missing.append(str(p))
            continue
        kind = "archive" if p.suffix == ".a" else "object"
        result.append(LinkInput(str(p), kind, all_load or str(p) in force_loads))
    for p in sorted(force_loads):
        if Path(p).is_file() and not any(x.file == p for x in result):
            result.append(LinkInput(p, "archive", True))
    return result, missing


def provider_index(objects: dict[str, LinkObject]) -> dict[str, list[str]]:
    index: dict[str, list[str]] = defaultdict(list)
    for key, obj in objects.items():
        for symbol in obj.defs:
            index[symbol].append(key)
    return index


def model_extraction(inputs, objects):
    """Follow the explicit link order, scanning each archive to a fixed point.

    Keep the unresolved set current as members enter the link. Frameworks,
    dead stripping and dynamic imports belong to the final linker.
    """
    members = defaultdict(list)
    for key, obj in objects.items():
        if obj.member is not None:
            members[obj.file].append(key)
    selected, defined, missing, trace = set(), set(), set(), []

    def include(key, reason, **details):
        obj = objects[key]
        selected.add(key)
        defined.update(obj.defs)
        missing.difference_update(obj.defs)
        missing.update(obj.undefs - defined)
        trace.append(dict(file=key, why=reason, **details))

    for item in inputs:
        if item.kind == "object":
            if item.file in objects:
                include(item.file, "explicit object")
            continue
        archive = members[item.file]
        while True:
            before = len(selected)
            for key in archive:
                if key in selected:
                    continue
                if item.force:
                    include(key, "force-loaded archive")
                elif covered := missing.intersection(objects[key].defs):
                    include(key, "archive demand", satisfies=sorted(covered)[:12])
            if item.force or before == len(selected):
                break
    return selected, trace, missing


def load_ledger(path: Path | None) -> dict[str, dict[str, str]]:
    if path is None or not path.is_file():
        return {}
    rows: dict[str, dict[str, str]] = {}
    if path.suffix.lower() == ".csv":
        with path.open(newline="") as fh:
            for row in csv.DictReader(fh):
                symbol = row.get("symbol", "") or row.get("Linker symbol", "")
                if symbol:
                    rows[normalize_symbol(symbol)] = row
    else:
        for line in path.read_text(errors="replace").splitlines():
            if not re.match(r"^\|\s*S\d+\s*\|", line):
                continue
            cells = [x.strip() for x in line.strip().strip("|").split("|")]
            if len(cells) >= 6:
                rows[normalize_symbol(cells[1].strip("`"))] = {
                    "id": cells[0], "pkg": cells[2], "change": cells[3],
                    "test": cells[4], "status": cells[5]
                }
    return rows


def strong_components(graph):
    """Deterministic iterative Kosaraju; whole games exceed Python's stack."""
    graph = {k: sorted(v) for k, v in sorted(graph.items())}
    reverse = {k: [] for k in graph}
    for k, peers in graph.items():
        for peer in peers:
            reverse[peer].append(k)
    seen, order = set(), []
    for root in graph:
        if root in seen:
            continue
        seen.add(root)
        stack = [(root, iter(graph[root]))]
        while stack:
            node, children = stack[-1]
            child = next(children, None)
            if child is None:
                order.append(node)
                stack.pop()
            elif child not in seen:
                seen.add(child)
                stack.append((child, iter(graph[child])))
    seen, result = set(), []
    for root in reversed(order):
        if root in seen:
            continue
        group, stack = [], [root]
        seen.add(root)
        while stack:
            node = stack.pop()
            group.append(node)
            for child in reverse[node]:
                if child not in seen:
                    seen.add(child)
                    stack.append(child)
        result.append(sorted(group))
    return sorted(result)


def graph_for_selected(selected: set[str], objects: dict[str, LinkObject]) -> dict[str, set[str]]:
    defs = provider_index({k: objects[k] for k in selected})
    graph: dict[str, set[str]] = {key: set() for key in selected}
    for key in selected:
        for symbol in objects[key].undefs:
            for provider in defs.get(symbol, ()):
                if provider != key:
                    graph[key].add(provider)
    return graph


def rank_provider(obj: LinkObject, selected: set[str], linked_archives: set[str]) -> str:
    if obj.key in selected:
        return "selected by modeled link"
    if obj.member is not None:
        return "linked archive, unextracted member" if obj.file in linked_archives else "unlinked archive"
    return "loose compiled object (not linked)"


def recommendation(providers: list[LinkObject], selected: set[str], linked_archives: set[str]) -> str:
    if not providers:
        return "NO EMITTED DEFINITION — inspect original source, ABI, or missing native implementation"
    if any(obj.key in selected for obj in providers):
        return "MODEL ALREADY HAS DEFINITION — inspect actual ld, architecture, visibility, or ABI"
    if any(obj.member is not None and obj.file in linked_archives for obj in providers):
        return "ARCHIVE EXTRACTION / ORDER — inspect ld's actual archive membership and extraction"
    owners = {p.owner for p in providers if p.owner != "unknown"}
    if owners and "main" not in owners and "Static" not in owners:
        return "CROSS-IMAGE BINDING — verify original overlay ownership and logical lifetime"
    if any(p.member is not None for p in providers):
        return "OMITTED ARCHIVE — inspect build target and native ABI before selecting"
    return "OMITTED OBJECT — verify ownership / add correct link selection, do not force-link whole overlay"


def output_table(path: Path, rows: list[dict]) -> None:
    if not rows:
        path.write_text("symbol,package,action\n")
        return
    with path.open("w", newline="") as stream:
        w = csv.DictWriter(stream, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def write_link_report(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    build = resolve_path(args.build, project)
    link = resolve_path(args.link, project) if args.link else build / f"CMakeFiles/{args.target}.dir/link.txt"
    lsf = resolve_path(args.lsf, project) if args.lsf else None
    ledger = resolve_path(args.ledger, project) if args.ledger else None
    diagnostic = resolve_path(args.diagnostic, project) if args.diagnostic else None
    out = resolve_path(args.out, project)
    if not build.is_dir():
        raise FileNotFoundError(f"Build directory missing: {build}")
    if not link.is_file() and not (build/'build.ninja').is_file():
        raise FileNotFoundError(f"Actual link command missing: {link}")
    nm = args.nm or shutil.which("llvm-nm") or shutil.which("nm")
    if not nm:
        raise RuntimeError("Neither llvm-nm nor nm found. Supply --nm PATH")
    inputs, missing_link = parse_link_command(link, build)
    files = sorted((p.resolve() for p in build.rglob("*") if p.is_file() and p.suffix in {".a", ".o"}), key=str)
    # Link command can refer to archives outside build; always include them.
    files = sorted(set(files).union(Path(x.file) for x in inputs), key=str)
    print(f"Indexing {len(files)} build objects/archives using {nm} ...", flush=True)
    objects, nm_errors = scan_binary_files(files, nm, args.arch)
    assign_owners(objects, load_owners(lsf))
    selected, trace, predicted = model_extraction(inputs, objects)
    providers = provider_index(objects)
    ledger_rows = load_ledger(ledger)
    actual = (set(parse_link_diagnostic(diagnostic.read_text(errors="replace"), args.target))
              if diagnostic and diagnostic.is_file() else set())
    if diagnostic is not None and not actual:
        print("WARNING: no unresolved symbols parsed from supplied diagnostic; verify format", file=sys.stderr)
    if actual:
        tracked, basis = actual, "actual linker diagnostic"
    elif ledger_rows:
        tracked, basis = set(ledger_rows), "historical ledger (NOT verified current failures)"
    else:
        tracked, basis = predicted, "modeled undefineds (NOT actual linker results)"
    linked_archives = {t.file for t in inputs if t.kind == "archive"}
    all_references: dict[str, list[str]] = defaultdict(list)
    for key, obj in objects.items():
        for symbol in obj.undefs:
            if symbol in tracked:
                all_references[symbol].append(key)
    rows = []
    machine = []
    strong_selected: dict[str, list[str]] = defaultdict(list)
    for key in sorted(selected):
        for symbol, kind in objects[key].defs.items():
            if is_strong(kind):
                strong_selected[symbol].append(key)
    selected_conflicts = {s: ks for s, ks in strong_selected.items() if len(ks) > 1}
    for symbol in sorted(tracked):
        keys = sorted(providers.get(symbol, []), key=lambda k: (
            0 if k in selected else 1,
            0 if objects[k].file in linked_archives else 1,
            objects[k].display(project)))
        candidates = [objects[k] for k in keys]
        suggested = recommendation(candidates, selected, linked_archives)
        record = {
            "symbol": symbol,
            "package": ledger_rows.get(symbol, {}).get("pkg", ""),
            "owner_candidates": "; ".join(sorted({p.owner for p in candidates})),
            "reference_owners": "; ".join(sorted({objects[k].owner for k in all_references[symbol] if k in selected})),
            "potential_strong_definition_conflict": sum(is_strong(p.defs[symbol]) for p in candidates) > 1,
            "compiled_providers": len(candidates),
            "selected_providers": sum(p.key in selected for p in candidates),
            "linked_archive_candidates": sum(p.file in linked_archives for p in candidates),
            "proposed_action": suggested,
            "provider_paths": " | ".join(p.display(project) for p in candidates[:6]),
            "active_references": " | ".join(objects[k].display(project) for k in all_references[symbol] if k in selected)[:320],
            "ledger_action": ledger_rows.get(symbol, {}).get("change", "")[:450],
        }
        rows.append(record)
        machine.append({**record, "providers": [
            {"object": p.display(project), "owner": p.owner,
             "kind": p.defs[symbol], "link_state": rank_provider(p, selected, linked_archives),
             "extra_undefineds": sorted(p.undefs - predicted)[:100]}
            for p in candidates],
            "all_references": [objects[k].display(project) for k in all_references[symbol]]})
    graph = graph_for_selected(selected, objects)
    scc = sorted((g for g in strong_components(graph) if len(g) > 1), key=len, reverse=True)
    out.mkdir(parents=True, exist_ok=True)
    output_table(out / "symbols.csv", rows)
    (out / "analysis.json").write_text(json.dumps({
        "metadata": {"build": str(build), "link": str(link), "nm": nm,
                     "arch": args.arch, "tracked_source": basis,
                     "inputs": len(inputs), "indexed_files": len(files),
                     "indexed_objects": len(objects), "modeled_extracted": len(selected),
                     "modeled_unresolved": len(predicted), "tracked_symbols": len(tracked),
                     "nonmodeled_libraries": "system frameworks and dynamic imports not modeled"},
        "tracked_symbols": machine,
        "modeled_unresolved": sorted(predicted),
        "archive_selection_trace": trace,
        "cycles": [[objects[k].display(project) for k in g] for g in scc[:50]],
        "selected_strong_symbol_conflicts": {s: [objects[k].display(project) for k in ks]
                                             for s, ks in sorted(selected_conflicts.items())},
        "errors": {"nm": nm_errors, "missing_link_inputs": missing_link},
    }, indent=2) + "\n")
    categories = Counter(row["proposed_action"].split(" — ")[0] for row in rows)
    headings = [
        f"# Native symbol report for {args.target}", "",
        f"The model selected {len(selected)} of {len(objects)} objects from {len(files)} files.",
        f"It found {len(predicted)} unresolved names and {len(selected_conflicts)} possible definition conflicts.",
        f"Missing link inputs numbered {len(missing_link)}. Symbol scans reported {len(nm_errors)} errors.", "",
        f"## {len(tracked)} symbols from {basis}", "",
        "| Type | Tracked symbols |", "|---|---:|",
        *(f"| {name} | {count} |" for name, count in categories.most_common()), "",
        "The model follows static archive extraction. The real linker also handles system frameworks,",
        "dead stripping and dynamic imports. A matching name alone cannot establish ABI compatibility,",
        "image ownership, overlay lifetime or valid relocations.", "",
        f"## {len(scc)} groups of mutually dependent objects", "",
        *(f"- {len(group)} objects including " + ", ".join(objects[key].display(project) for key in group[:4])
          for group in scc[:10]), "",
        "See `symbols.csv` for candidate providers and `analysis.json` for the full extraction trace.",
    ]
    (out / "summary.md").write_text("\n".join(headings) + "\n")
    print(f"{len(tracked)} tracked symbols ({basis}), {len(selected)} selected objects, "
          f"{len(predicted)} modeled unresolved symbols, {len(nm_errors)} scan failures. Reports in {out}")
    return 0 if not nm_errors and not missing_link else 2


def link_report_main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--project", default=".", help="project root (default current directory)")
    p.add_argument("--build", default="build", help="CMake build directory")
    p.add_argument("--target", default="heartgold", help="Ninja executable target")
    p.add_argument("--link", help="Optional recorded linker command for a Make build")
    p.add_argument("--lsf", help="Original object or source linker specification")
    p.add_argument("--ledger", help="historical 83-row CSV or Markdown ledger (not ground truth)")
    p.add_argument("--diagnostic", help="actual current ld diagnostic (supersedes ledger for tracked symbols)")
    p.add_argument("--out", default="build/link-closure", help="output directory")
    p.add_argument("--nm", help="llvm-nm or nm executable (auto-detect by default)")
    p.add_argument("--arch", default="arm64", help="Mach-O architecture selection (default arm64)")
    args = p.parse_args()
    try:
        return write_link_report(args)
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

def cli_native_link_evidence():
    raise SystemExit(link_report_main())


if __name__ == "__main__":
    dispatch('native_overlay_link',
             native_overlay_link=main,
             pe=cli_pe,
             native_link_evidence=cli_native_link_evidence,
             native_overlay_preflight=cli_native_overlay_preflight,
             native_overlay_bindings=cli_native_overlay_bindings,
             native_dynamic_closure=dynamic_closure_main)
