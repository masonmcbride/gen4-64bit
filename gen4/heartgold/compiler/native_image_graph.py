"""Original image membership and native source provenance, shared by build and audits.

After is original placement metadata, never a native symbol dependency.
"""
from __future__ import annotations
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'common/overlays'))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'common/compiler'))
import argparse
import json
import re

from source_rules import (SDK_RECIPES, cmake_overlay_index, cmake_quote, cmake_set, file_sha256,
                          image_manifest, image_owners, load_catalogue, overlay_definitions,
                          path_parser, source_identity, source_record, source_records, write_if_changed as write)


def read_catalogue(path=None):
    return load_catalogue(path if path is not None else Path(__file__).parent / 'data/catalogue.json')


def image_policy(image):
    import hashlib
    policies=read_catalogue()['native_image_policy']
    policy=policies.get(image['name'])
    if policy and hashlib.sha256('\n'.join(image['objects']).encode()).hexdigest()!=policy['membership_sha256']:
        raise ValueError('Native image policy membership changed: '+image['name'])
    return policy


def native_source(game, record, native_dir, adapted_dir):
    if record['kind'] == 'assembly':
        return native_dir / (record['object'][:-2] + '.S') if native_dir else None
    from native_sources import OVERLAY_NATIVE_SOURCES
    relative = record['source']
    root = adapted_dir if adapted_dir and relative in OVERLAY_NATIVE_SOURCES else game
    return root / relative


def representation(game, original, native_dir=None, adapted_dir=None):
    """One source-to-native decision used by selection and whole-graph diagnostics."""
    import native_data_ir as assembly
    record = source_record(game, original)
    kind = record['kind']
    if kind in ('C','C++'):
        source = game / record['source']
        native = native_source(game, record, native_dir, adapted_dir)
        conversion = 'original ' + kind if native == source else 'validated C adaptation'
        record.update(status='available', conversion=conversion, native_source=str(native), dependencies=[str(source)])
    elif kind == 'assembly':
        try:
            assembly.assembly_data_recipe(game, original)
        except (ValueError, FileNotFoundError) as error:
            record.update(status='blocked', conversion='unavailable assembly representation', reason=str(error),
                          classification=assembly.assembly_data_classify(game/record['source']))
        else:
            native = native_source(game, record, native_dir, adapted_dir)
            record.update(status='available', conversion='source-validated data',
                          native_source=str(native) if native else None,
                          dependencies=[str(game/dep) for dep in assembly.assembly_data_recipe_dependencies(original)],
                          conversion_dependencies=assembly.assembly_data_recipe_script_dependencies(original))
    else:
        record.update(status='blocked', reason='Native representation requires review: '+kind)
    return record


# These identities have no object/library directives in the original LSF.
# The independently checked ROM checksums prove linker-generated padding only.
EMPTY_OVERLAYS = {9: 'OVY_6', 11: 'main', 66: 'main', 77: 'main',
                  79: 'OVY_42', 107: 'main', 125: 'ds_protect',
                  126: 'ds_protect', 127: 'ds_protect', 128: 'ds_protect'}


def original_membership(game, image):
    if image['objects']:
        return dict(classification='nonempty original', verified_empty=False)
    result = dict(classification='unverified empty membership', verified_empty=False)
    if image['id'] not in EMPTY_OVERLAYS or image['kind'] != 'Overlay':
        return result
    # Synthetic/partial manifests are not authoritative original checkouts.
    if not (game/'heartgold.us/main.sha1').exists():
        return result
    import hashlib
    name = image['name']
    if name != f"OVY_{image['id']}" or image['after'] != [EMPTY_OVERLAYS[image['id']]]:
        raise ValueError('Empty overlay identity/placement changed: '+name)
    evidence = ['main.lsf', 'global.inc']
    if (game/'global.inc').read_text().splitlines().count(f'FS_EXTERN_OVERLAY({name})') != 1:
        raise ValueError('Missing/duplicate original overlay declaration: '+name)
    digest = hashlib.sha1(bytes(32)).hexdigest()
    for variant in ('heartgold.us', 'soulsilver.us'):
        relative = variant+'/main.sha1'
        expected = f'{digest} *build/{variant}/{name}.sbin'
        if (game/relative).read_text().splitlines().count(expected) != 1:
            raise ValueError('Empty overlay original checksum changed: '+name)
        evidence.append(relative)
    return dict(classification='verified empty original overlay', verified_empty=True,
                evidence=evidence, overlay_table_role=dict(id=image['id'], file_id=image['id'], after=image['after']),
                original_file_size=32, original_file_sha1=digest,
                original_file_content='null static-initializer terminator and alignment padding',
                native_representation='identity metadata only; no executable image',
                runtime_validation='not exercised; original ROM retains table entry and file')


def graph(game, binary=None):
    images = image_manifest(game / 'main.lsf')
    owners = image_owners(images)
    for image in images.values():
        image['original_membership'] = original_membership(game, image)
    return dict(schema=1, source_root=str(game), images=images, ownership=owners,
                members={obj:representation(game,obj,
                    (binary/('native-data' if owners[obj]==['main'] else 'native-overlays/data')) if binary else None,
                    binary/'native' if binary else None) for obj in owners})


def cmake_path(value):
    # Inputs include native path strings read back from the source records.
    path = Path(value).as_posix()
    if any(c in path for c in (';', '"', '\n', '$', '\\')):
        raise ValueError('Unsupported CMake path delimiter: ' + path)
    return path


def data_commands(game, output_root, originals, object_format='macho', resettable=False):
    import native_data_ir as assembly
    script = Path(__file__).with_name('native_data_ir.py').resolve()

    def quote(value):
        return cmake_quote(cmake_path(value))

    originals=list(dict.fromkeys(originals));lines=[];outputs=[]
    # Bound edit/deletion recovery to 128 recipes, while amortizing Python
    # imports and declarative layout loading across every member in the group.
    for index in range(0,len(originals),128):
        group=originals[index:index+128];jobs=[];dependencies=set()
        for original in group:
            output=(output_root/(original[:-2]+'.S')).resolve()
            outputs.append(str(output));jobs.append(dict(object=original,output=str(output)))
            dependencies.update(assembly.assembly_data_recipe_script_dependencies(original))
            dependencies.update(str(game/dep) for dep in assembly.assembly_data_recipe_dependencies(original))
        manifest=output_root/f'assembly-batch-{index//128}.json'
        plan=dict(game=str(game),output_root=str(output_root),jobs=jobs)
        if object_format != 'macho':
            plan['object_format'] = object_format
        if resettable:
            plan['resettable'] = True
        write(manifest,json.dumps(plan,sort_keys=True)+'\n')
        group_outputs=' '.join(quote(job['output']) for job in jobs)
        lines += ['add_custom_command(OUTPUT '+group_outputs,
                  'COMMAND "${Python3_EXECUTABLE}" -B '+quote(script)+' --task native_assembly_batch --manifest '+quote(manifest),
                  'COMMAND "${CMAKE_COMMAND}" -E touch_nocreate '+group_outputs,
                  'DEPENDS '+quote(manifest)+' '+' '.join(quote(p) for p in sorted(dependencies))+' VERBATIM)']
    return lines,outputs


def configure(game, out, object_format='macho'):
    model = graph(game, out.parent)
    images, members = model['images'], model['members']
    source_index = {obj: source_identity(row) for obj, row in members.items()}
    write(out/'source-records.json', json.dumps(dict(source_root=model['source_root'], members=source_index),
                                                separators=(',', ':')) + '\n')
    write(out/'images.json', json.dumps(model, indent=2, sort_keys=True) + '\n')
    policy = image_policy(images['main'])
    prefixes = tuple(policy['c_source_prefixes'])
    allowed = set(policy['c_sources'])
    main_sources = {}
    windows_members = set()
    inventory = ['group\tobject\timplementation']
    windows = object_format == 'coff'
    if windows:
        from native_sources import WINDOWS_SOURCES as overrides
    else:
        overrides = ()
    lines = ['# Generated from main.lsf by native_image_graph.py']

    def declare(name, values):
        lines.extend(cmake_set(name, map(cmake_path, values)))

    for name, image in images.items():
        objects = image['objects']
        sources = []
        for obj in objects:
            row = members[obj]
            base = obj[:-2]
            if row['kind'] == 'C' and (base.startswith(prefixes) or base+'.c' in allowed):
                kind = 'original C'
                if name == 'main':
                    main_sources[(game / row['source']).resolve()] = None
            elif base.startswith('lib/NitroSDK/'):
                kind = 'SDK: supplied separately by libntr; verify symbol coverage'
            else:
                kind = row['kind'] + ': requires native representation/ABI review'
            inventory.append(f'{name}\t{obj}\t{kind}')
            if row['kind'] in ('C', 'C++') and row['status'] == 'available':
                source = row['source']
                if source in overrides and (image['kind'] == 'Overlay' or
                                             name == 'main' and game/source in main_sources):
                    windows_members.add(source)
                    sources.append(out.parent/'native'/source)
                else:
                    sources.append(row['native_source'])
        prefix = f'hg_original_image_{name}_'
        if windows and image['kind'] == 'Overlay':
            key = f"hg_overlay_{image['id']}_"
            declare(key+'target', ['heartgold_image_' + name])
            declare(key+'sources', sources)
        if name in ('main', 'OVY_0', 'OVY_38'):
            declare(prefix+'objects', objects)
            declare(prefix+'C_objects', (obj for obj in objects if members[obj]['kind'] == 'C'))
            declare(prefix+'inputs', (game / members[obj]['source'] for obj in objects if name != 'main'))

    ids = {name: row['id'] for name, row in images.items() if row['kind'] == 'Overlay'}
    if len(ids) != 129 or ids.get('OVY_36') != 36 or ids.get('intro_title') != 60:
        raise ValueError('Original overlay count or boot identities changed')
    if windows:
        lines.extend(cmake_overlay_index('hg', ids))
    lines += ['file(CONFIGURE OUTPUT "${hg_native_overlay_header}" CONTENT [==[',
              '#ifndef HG_NATIVE_OVERLAY_IDS_H', '#define HG_NATIVE_OVERLAY_IDS_H',
              '#include <cw/function_target.h>', '#include <nitro/fs/file.h>', '#include <nitro/fs/overlay.h>',
              *overlay_definitions(ids, 'HG'), '#endif', ']==] @ONLY)']

    catalogue = read_catalogue()
    metadata = catalogue['adaptation_metadata']
    sdk = load_catalogue(SDK_RECIPES)['middleware'].keys()
    local = catalogue['native_patches'].keys()
    registered = sdk | local
    declare('sdk_members', sorted(sdk - local))
    declare('game_sources', main_sources)
    declare('windows_adaptations', overrides)
    declare('windows_members', (path for path in overrides if path in windows_members))
    declare('native_headers', sorted(name for name in registered.union(overrides) if name.endswith('.h')))
    declare('native_sources', metadata['MAIN_NATIVE_SOURCES'])
    declare('overlay_adaptations', metadata['OVERLAY_NATIVE_SOURCES'])
    declare('hg_dwc_data_inputs', (game / name for name in catalogue['dwc_native_inputs']))

    # VCT keeps its dedicated packet allocator first. PE also places all
    # adapted members before originals to preserve the archive search order.
    packet = out.parent/'native/lib/libVCT/src/vct_packet_buffer.c'
    voice = [Path(members[obj]['native_source']) for obj in images['main']['objects']
             if obj.startswith('lib/libVCT/src/vct_') and members[obj]['kind'] == 'C']
    if len(voice) != 12 or packet not in voice or any(game/'lib/libVCT/src'/p.name in main_sources for p in voice):
        raise ValueError('Unexpected or duplicate voice-chat membership in main.lsf')
    declare('hg_voice_chat', sorted(voice, key=lambda p: (p != packet, windows and p.parent != packet.parent, p.name)))

    plan = read_catalogue(Path(__file__).parent / 'guest32/catalogue.json')['main_provider_plan']
    providers = plan['compiled_members']
    main_c = {obj for obj in images['main']['objects'] if members[obj]['kind'] == 'C'}
    for label, variable, objects in (
            ('provider', 'provider', providers),
            ('guest IR', 'guest_ir', sorted(set(providers).union(plan['proof_ir_members'])))):
        for obj in objects:
            if obj not in main_c:
                raise ValueError(f'Declared {label} is not original main C: {obj}')
        declare(f'hg_declared_{variable}_objects', objects)

    def data_sources(name, directory, variable):
        objects = (obj for obj in images[name]['objects']
                   if members[obj]['kind'] == 'assembly' and members[obj]['status'] == 'available')
        commands, outputs = data_commands(game, out.parent/directory, objects, object_format, name != 'main')
        return commands + cmake_set(variable, map(cmake_path, outputs))

    main = data_sources('main', 'native-data', 'hg_main_data_sources')
    write(out/'main-data.cmake', '\n'.join(main)+'\n')
    if windows:
        overlays = [line for name in ids for line in
                    data_sources(name, 'overlay-data/'+name, f'hg_overlay_{ids[name]}_data')]
        write(out/'overlay-data.cmake', '\n'.join(overlays)+'\n')
    write(out/'sources.cmake', '\n'.join(lines)+'\n')
    write(out.parent/'arm9-sources.tsv', '\n'.join(inventory)+'\n')
    return model


def cli_native_image_graph():
    parser = path_parser(__doc__, 'game', 'out')
    parser.add_argument('--object-format', choices=('macho', 'coff'), default='macho')
    parser.add_argument('--select', nargs='+', help='Required native images alongside all supported overlays')
    args = parser.parse_args()
    game, out = args.game.resolve(), args.out.resolve()
    model = configure(game, out, args.object_format)
    if args.select:
        overlay_manifest_generate(game, out.parent / 'native-overlays', args.select,
                                  out.parent / 'native', supported=True, model=model)


def overlay_manifest_select(images, names, game, native_dir=None, adapted_dir=None, representations=None):
    selected = []
    owners = image_owners(images)
    for name in names:
        if name not in images or images[name]['kind'] != 'Overlay':
            raise ValueError('Unknown overlay: ' + name)
        image = dict(images[name])
        policy=image_policy(image)
        image['archive_target']=(policy or {}).get('archive_target',f"heartgold_overlay_{image['id']}")
        if policy and 'source' in policy:
            image['native_replacement']=policy['reason']
            image['sources']=[str((Path(__file__).resolve().parents[1]/policy['source']).resolve())]
            selected.append(image)
            continue
        sources = []
        data_members = []
        for obj in image['objects']:
            record = (representations[obj] if representations is not None else
                      representation(game, obj, native_dir, adapted_dir))
            if record['status'] != 'available':
                raise ValueError(f"{name}: missing native C provider for {obj}; {record['reason']}")
            source = native_source(game, record, native_dir, adapted_dir)
            if representations is not None and (record['object'] != obj or record['native_source'] != str(source)):
                raise ValueError('Native model output roots differ: ' + obj)
            if source is None:
                source = game / (obj[:-2] + '.S')
            if record['kind'] == 'assembly': data_members.append(obj)
            other = [owner for owner in owners[obj] if owner != name]
            if other:
                raise ValueError(f'{name}: shared original object ownership {obj}: {other}')
            sources.append(str(source.resolve()))
        if not sources:
            raise ValueError('No native providers in selected image: ' + name)
        image['sources'] = sources
        if data_members:
            image['data_members'] = data_members
        selected.append(image)
    return sorted(selected, key=lambda i: i['id'])


def overlay_manifest_generate(game, out, names, adapted_dir=None, supported=False, model=None):
    images = image_manifest(game / 'main.lsf')
    representations = None
    if model is not None:
        described = {name:{k:v for k,v in image.items() if k!='original_membership'}
                     for name,image in model['images'].items()}
        if described != images:
            raise ValueError('Native model original image membership differs')
        representations = model['members']
    if supported:
        # Keep every exclusion explicit; unsupported members never become empty objects.
        excluded = {}
        for name,image in images.items():
            if image['kind']!='Overlay' or name in names: continue
            records = [representations[obj] if representations is not None else representation(game,obj)
                       for obj in image['objects']]
            failures = [r for r in records if r['status']!='available']
            if not records:
                excluded[name]=[dict(status='no original members', **original_membership(game,image))]
                continue
            if failures: excluded[name]=failures
            else: names.append(name)
        out.mkdir(parents=True,exist_ok=True)
        write(out/'blocked-images.json',json.dumps(excluded,indent=2,sort_keys=True)+'\n')
    selected = overlay_manifest_select(images, list(dict.fromkeys(names)), game, out / 'data', adapted_dir, representations)
    out.mkdir(parents=True, exist_ok=True)
    write(out / 'selection.json', json.dumps(selected, indent=2) + '\n')
    ids = {image['name']: image['id'] for image in selected}
    cmake = ['# Generated from original main.lsf', *cmake_overlay_index('hg', ids)]
    commands,_=data_commands(game,out/'data',[member for image in selected for member in image.get('data_members',[])])
    cmake+=commands
    for image in selected:
        cmake += [f"set(hg_overlay_{image['id']}_target {image['archive_target']})",
                  f"set(hg_overlay_{image['id']}_after {' '.join(image['after'])})",
                  *cmake_set(f"hg_overlay_{image['id']}_sources", map(cmake_path, image['sources']))]
    write(out / 'selection.cmake', '\n'.join(cmake) + '\n')
    write(out / 'registry.inc', ''.join(f"HG_NATIVE_OVERLAY({i['id']}) /* {i['name']}, After {' '.join(i['after'])} */\n" for i in selected))
    return selected

def cli_native_overlay_manifest():
    p = path_parser(__doc__, 'game', 'out')
    p.add_argument('--select', action='append', required=True)
    p.add_argument('--adapted-dir', type=Path)
    p.add_argument('--model', type=Path, help='Model freshly produced by native_image_graph in this configuration')
    p.add_argument('--supported', action='store_true', help='Include every image with complete reviewed native representations')
    a = p.parse_args()
    overlay_manifest_generate(a.game, a.out, a.select, a.adapted_dir, a.supported,
             json.loads(a.model.read_text()) if a.model else None)


from collections import defaultdict
from native_overlay_link import (symbols as graph_report_symbols, parse_link_diagnostic, cli_native_link_evidence,
                                 provider_registry_provider as graph_report_provider, run_image_report)


def guest_providers(game, args, model, records, requests):
    guest_summary = []
    for directory in args.guest32_image:
        directory = directory.resolve()
        coverage = json.loads((directory/'coverage.json').read_text())
        catalog = json.loads((directory/'image.json').read_text())
        name = coverage['image']['name']
        if (name not in model['images'] or
            coverage['image']['objects'] != model['images'][name]['objects'] or
            not coverage['summary']['complete_compilation']):
            raise ValueError('Guest image does not have complete original membership: '+str(directory))
        archive = directory/('libheartgold_overlay_'+str(coverage['image']['id'])+'.a')
        defined = graph_report_symbols(archive, nm=args.nm)
        # Catalog mappings are authoritative; prefix stripping alone would
        # confuse code, four-byte address metadata and native data pointers.
        function_catalog = {'_'+f['native']: f for f in catalog['codes'] if not f['local']}
        mappings = {s: f['name'] for s, f in function_catalog.items()}
        for symbol in sorted(defined):
            original = mappings.get(symbol, symbol[1:])
            records.append(graph_report_provider(original, symbol, name, archive, 'guest32',
                                    signature_validation='not admitted by inventory',
                                    original_llvm_signature=({k: function_catalog[symbol][k] for k in ('params', 'return', 'varargs')}
                                                             if symbol in function_catalog else None)))
        for group in ('c_globals', 'assembly_globals'):
            for identity, placement in catalog[group].items():
                records.append(graph_report_provider(identity, None, name, directory/'image.json',
                                        'guest32-arena', guest_address=placement['offset'],
                                        guest_size=placement['size']))
        required = graph_report_symbols(archive, True, nm=args.nm)-defined
        requests.extend(graph_report_provider(mappings.get(s, s[len('_guest32_'):] if s.startswith('_guest32_') else s[1:]), s,
                                 name, archive, 'guest32') for s in sorted(required))
        guest_summary.append(dict(image=name, emitted_definitions=len(defined),
                                  unresolved_exported_identities=len(required),
                                  c_global_addresses=len(catalog['c_globals']),
                                  assembly_global_addresses=len(catalog['assembly_globals']),
                                  scope='Private guest arena coordinates; no native ABI or lifecycle admission'))
    for manifest_path in args.provider_manifest:
        manifest = json.loads(manifest_path.read_text())
        for family in manifest['families'].values():
            archive = Path(family['archive'])
            if file_sha256(archive) != family['sha256']:
                raise ValueError('Provider archive changed: '+str(archive))
            actual = graph_report_symbols(archive, nm=args.nm)
            if actual != set(family['symbols']):
                raise ValueError('Provider symbol inventory changed: '+str(archive))
            for member, expected in family['original_members'].items():
                source = game/Path(member).with_suffix('.c')
                if file_sha256(source) != expected:
                    raise ValueError('Provider original source changed: '+str(source))
            for symbol, member in family['symbols'].items():
                owners = [n for n, i in model['images'].items() if member in i['objects']]
                if len(owners) != 1:
                    raise ValueError('Ambiguous original provider ownership: '+member)
                original=family.get('original_identities',{}).get(symbol,symbol[1:])
                records.append(graph_report_provider(original, symbol, owners[0], archive,
                                        family['abi_representation'], original_member=member,
                                        abi_admission=False))
            if family['abi_representation']=='guest32':
                member_owners={n for n,i in model['images'].items() if any(m in i['objects'] for m in family['original_members'])}
                if len(member_owners)!=1:raise ValueError('Ambiguous guest provider ownership')
                for symbol in sorted(graph_report_symbols(archive,True,nm=args.nm)-actual):
                    original=family.get('import_identities',{}).get(symbol,symbol[1:])
                    requests.append(graph_report_provider(original,symbol,next(iter(member_owners)),archive,'guest32'))
    return guest_summary


def cli_native_graph_report():
    def report_model(game, build):
        return dict(graph(game, build), source_copies=[build / 'native'])

    run_image_report('heartgold', 'main.lsf', report_model, ('main', 'ds_protect', 'ITCM', 'DTCM'), guest_providers)


from collections import Counter
import csv
import os


def link_symbols_image_groups(game):
    groups = defaultdict(list)
    for image in image_manifest(game / 'main.lsf').values():
        for obj in image['objects']:
            groups[obj.removesuffix('.o')].append(f"{image['kind']} {image['name']}")
    return groups


def link_symbols_definitions(root, names):
    """Find definition syntax, never plain declarations or call-site matches."""
    alternatives = "|".join(re.escape(name) for name in sorted(names))
    function = re.compile(
        r"(?m)^[ \t]*(?P<type>[A-Za-z_][\w \t\r\n*]*?)\b(?P<name>" + alternatives
        + r")\s*\([^;{}]*\)\s*\{"
    )
    data = re.compile(
        r"(?m)^[ \t]*(?!extern\b|typedef\b)[A-Za-z_][\w \t*]*?\b(?P<name>"
        + alternatives + r")\s*(?:\[[^\]\n]*\]\s*)*(?:=|;)"
    )
    label = re.compile(r"(?m)^[ \t]*(?P<name>" + alternatives + r")\s*:")
    result = defaultdict(list)
    for repository in (root.parents[1] / "upstream/pokeheartgold", root.parents[1] / "upstream/libntr"):
        for directory, children, files in os.walk(repository):
            children[:] = sorted(child for child in children if child not in (".git", "build"))
            for filename in sorted(files):
                path = Path(directory) / filename
                if path.suffix not in (".c", ".cpp", ".h", ".s", ".inc"):
                    continue
                text = path.read_text(errors="replace")
                if not any(name in text for name in names):
                    continue
                # Keep newlines for diagnostics while removing commented-out code.
                code = re.sub(r"/\*.*?\*/|//[^\n]*", lambda m: "\n" * m[0].count("\n"), text, flags=re.S)
                patterns = ((label, "ARM32 assembly/data"),) if path.suffix in (".s", ".inc") else (
                    (function, "C/C++ function"), (data, "C/C++ data"))
                for pattern, kind in patterns:
                    for match in pattern.finditer(code):
                        actual_kind = "ARM32 assembly" if kind.endswith("function") and re.search(r"\basm\b", match["type"]) else kind
                        line = code.count("\n", 0, match.start("name")) + 1
                        entry = (path.relative_to(root.parents[1]), line, actual_kind)
                        if entry not in result[match["name"]]:
                            result[match["name"]].append(entry)
    return result


def link_symbols_classification(name, found, groups):
    locations = [path.as_posix() for path, _, _ in found]
    if any(path.endswith("libntr/libraries/sim/src/sim_vars.c") for path in locations):
        return "Existing libntr state", "Inspect state source/library inclusion and compile-time branches"
    if any("libntr/libraries/sim/" in path for path in locations):
        if name.startswith(("G3SIM_", "SIM_Render", "SIM_PreRender", "SIM_PostRender", "s_G3", "s_g3", "s_prim", "s_SIM_GX")):
            return "Future Metal graphics", "Preserve DS state/command semantics; do not link SDL/OpenGL renderer"
        return "Simulator platform service", "Inspect host dependencies and provide a real native service"
    if any("libntr/libraries/wm/" in path or "libntr/libraries/wvr/" in path for path in locations):
        return "Wireless service", "Audit existing SDK_PORT behavior and native wireless/peer dependencies before linking"
    if any(kind.startswith("ARM32") for _, _, kind in found):
        if name.startswith(("gSnd", "gFnd", "_021")):
            return "Original ARM32 global data", "Audit native runtime layout versus serialized data; preserve initializer values"
        return "Original ARM32 implementation", "Needs faithful native handling; a source definition is not native object code"
    if any("/lib/NitroDWC/" in path for path in locations):
        return "Original NitroDWC", "Review ABI, original globals and networking dependency closure before adding source"
    if any("/lib/NitroSystem/" in path for path in locations):
        return "Original NitroSystem", "Inspect source inclusion and native ABI before linking original definition"
    if any("libntr/" in path for path in locations):
        if name == "OSi_ReferSymbol":
            return "Existing libntr implementation", "Link OS component; metadata marker intentionally has no runtime work"
        return "Existing libntr implementation", "Inspect selected component sources and compile-time branches"
    if any(group.startswith("Overlay ") for group in groups):
        return "Original game overlay", "Preserve overlay lifecycle and code/data ABI; do not globally merge overlay objects"
    if any("pokeheartgold/src/" in path for path in locations):
        return "Original game source", "Inspect source selection and declarations; link original definition if ABI permits"
    return "Unknown / further investigation", "No definition indexed; inspect declarations, generated data and original link rules"


def link_symbols_main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    root = args.root.resolve()
    try:
        symbols = parse_link_diagnostic(args.log.read_text(errors="replace"))
    except ValueError as error:
        parser.error(str(error))
    names = {symbol.removeprefix("_") for symbol in symbols}
    found = link_symbols_definitions(root, names)
    images = link_symbols_image_groups(root.parents[1] / "upstream/pokeheartgold")
    counts = Counter()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", newline="") as output:
        writer = csv.writer(output, delimiter="\t")
        writer.writerow(("symbol", "originating reference", "definition source", "owner/category", "original image", "next action"))
        for symbol, references in symbols.items():
            name = symbol.removeprefix("_")
            entries = found[name]
            groups = sorted({group for path, _, _ in entries if path.parts[1] == "pokeheartgold"
                             for group in images[path.relative_to("upstream/pokeheartgold").with_suffix("").as_posix()]})
            category, action = link_symbols_classification(name, entries, groups)
            counts[category] += 1
            writer.writerow((symbol, " | ".join(dict.fromkeys(references)),
                             " | ".join(f"{path}:{line} ({kind})" for path, line, kind in entries) or "not indexed",
                             category, " | ".join(groups), action))
    print(f"{len(symbols)} unresolved symbols; inventory: {args.output}")
    for category, count in sorted(counts.items()):
        print(f"  {count:3} {category}")


def cli_catalogue():
    print(json.dumps(read_catalogue(), separators=(',', ':')))


if __name__ == "__main__":
    from source_rules import dispatch
    dispatch('native_image_graph',
             link_symbols=link_symbols_main,
             native_link_evidence=cli_native_link_evidence,
             catalogue=cli_catalogue,
             native_image_graph=cli_native_image_graph,
             native_overlay_manifest=cli_native_overlay_manifest,
             native_graph_report=cli_native_graph_report)
