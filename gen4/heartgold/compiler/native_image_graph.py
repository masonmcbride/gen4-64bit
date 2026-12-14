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
from pathlib import Path, PurePosixPath
import re

from functools import lru_cache
import gzip


@lru_cache(maxsize=16)
def _read_catalogue(path, identity):
    raw = path.read_bytes()
    if path.suffix == '.gz':
        raw = gzip.decompress(raw)
    return json.loads(raw)


def read_catalogue(path=None):
    """Read-only metadata shared by consumers within one file-identity epoch."""
    path = Path(path) if path is not None else Path(__file__).parent / 'data/catalogue.json.gz'
    state = path.stat()
    identity = (state.st_dev, state.st_ino, state.st_size, state.st_mtime_ns, state.st_ctime_ns)
    return _read_catalogue(path, identity)


def parse_manifest(path, validate_ids=True):
    images = {}
    current = None
    next_id = 0
    for raw in path.read_text().splitlines():
        line = raw.split('#', 1)[0].strip()
        header = re.fullmatch(r'(Static|Overlay|Autoload)\s+(\w+)', line)
        if header:
            kind, name = header.groups()
            if name in images:
                raise ValueError('Duplicate image: ' + name)
            image_id = next_id if kind == 'Overlay' else None
            if kind == 'Overlay':
                if validate_ids and name.startswith('OVY_') and name != f'OVY_{next_id}':
                    raise ValueError('Original numeric ID mismatch: ' + name)
                next_id += 1
            current = images[name] = dict(name=name, kind=kind, id=image_id, objects=[], after=[])
        elif line.startswith('Object ' ) or re.match(r'Object\s', line):
            if current is None:
                raise ValueError('Object outside image')
            obj = line.split()[1:]
            if not obj or not obj[0].endswith('.o') or '..' in PurePosixPath(obj[0]).parts or obj[0].startswith('/'):
                raise ValueError('Unsupported object directive: ' + line)
            if len(obj) > 1:
                if current['kind'] == 'Overlay':
                    raise ValueError('Unsupported overlay section selection: ' + line)
                current.setdefault('section_directives', []).append(line)
            if obj[0] in current['objects']:
                if current['kind'] == 'Overlay':
                    raise ValueError('Duplicate object: ' + obj[0])
            else:
                current['objects'].append(obj[0])
        elif re.match(r'After\s', line):
            current['after'].extend(line.split()[1:])
        elif line == '}':
            current = None
        elif current and current['kind'] == 'Overlay' and line not in ('', '{'):
            raise ValueError('Unsupported overlay directive: ' + line)
    for image in images.values():
        if any(name not in images for name in image['after']):
            raise ValueError('Unknown After relationship: ' + image['name'])
    return images
overlay_manifest_parse_manifest = parse_manifest



def image_policy(image):
    import hashlib
    policies=read_catalogue()['native_image_policy']
    policy=policies.get(image['name'])
    if policy and hashlib.sha256('\n'.join(image['objects']).encode()).hexdigest()!=policy['membership_sha256']:
        raise ValueError('Native image policy membership changed: '+image['name'])
    return policy
overlay_manifest_image_policy = image_policy


def ownership(images):
    result = {}
    for image in images.values():
        for original in image['objects']:
            result.setdefault(original, []).append(image['name'])
    return result
overlay_manifest_ownership = ownership


def source_record(game, original):
    candidates = [game / (original[:-2] + suffix) for suffix in ('.c', '.cpp', '.s')]
    found = [p for p in candidates if p.is_file()]
    if len(found) != 1:
        return dict(object=original, kind='ambiguous' if found else 'missing',
                    candidates=[str(p.relative_to(game)) for p in found])
    path = found[0]
    kind = {'.c':'C', '.cpp':'C++', '.s':'assembly'}[path.suffix]
    return dict(object=original, source=str(path.relative_to(game)), kind=kind)


def source_records(game, originals, model_path=None, *, model=None):
    """Consume configure's source selection instead of probing three extensions.

    Synthetic fixtures without the production graph select their own sources
    once at their entry boundary. The public single-source query stays usable
    for configuration and standalone source-audit tools.
    """
    if model is None and model_path is not None and model_path.is_file():
        model=json.loads(model_path.read_text())
    if model is not None:
        if model.get('source_root')==str(game):
            return [{key:record[key] for key in ('object','source','kind','candidates') if key in record}
                    for original in originals for record in [model['members'][original]]]
    return [source_record(game,original) for original in originals]


def representation(game, original, native_dir=None, adapted_dir=None):
    """One source-to-native decision used by selection and whole-graph diagnostics."""
    import native_sources as native_sources
    import native_data_ir as assembly
    record = source_record(game, original)
    kind = record['kind']
    if kind in ('C','C++'):
        relative = record['source']
        adapted = adapted_dir and relative in native_sources.OVERLAY_NATIVE_SOURCES
        record.update(status='available', conversion='validated C adaptation' if adapted else 'original '+kind,
                      native_source=str((adapted_dir if adapted else game)/relative),
                      dependencies=[str(game/relative)])
    elif kind == 'assembly':
        try:
            assembly.assembly_data_recipe(game, original)
        except (ValueError, FileNotFoundError) as error:
            record.update(status='blocked', conversion='unavailable assembly representation', reason=str(error),
                          classification=assembly.assembly_data_classify(game/record['source']))
        else:
            record.update(status='available', conversion='source-validated data',
                          native_source=str(native_dir/(original[:-2]+'.S')) if native_dir else None,
                          dependencies=[str(game/dep) for dep in assembly.assembly_data_recipe_dependencies(original)],
                          conversion_dependencies=assembly.assembly_data_recipe_script_dependencies(original))
    else:
        record.update(status='blocked', reason='Native representation requires review: '+kind)
    return record
overlay_manifest_representation = representation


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
overlay_manifest_original_membership = original_membership


def graph(game, binary=None):
    images = parse_manifest(game / 'main.lsf')
    owners=ownership(images)
    for image in images.values():
        image['original_membership'] = original_membership(game, image)
    return dict(schema=1, source_root=str(game), images=images, ownership=owners,
                members={obj:representation(game,obj,
                    (binary/('native-data' if owners[obj]==['main'] else 'native-overlays/data')) if binary else None,
                    binary/'native' if binary else None) for obj in owners})
graph_report_graph = graph


def write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists() or path.read_text() != content:
        path.write_text(content)
graph_report_write = write


def data_commands(game, output_root, originals, object_format='macho', resettable=False):
    import native_data_ir as assembly
    script=Path(__file__).with_name('native_data_ir.py').resolve()
    def quote(value):
        value=str(value)
        if any(c in value for c in (';', '"', '\n', '$')):
            raise ValueError('Unsupported CMake path delimiter: '+value)
        return '"'+value+'"'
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
overlay_manifest_data_commands = data_commands


def configure(game, out, object_format='macho'):
    model = graph(game,out.parent)
    source_index=dict(source_root=model['source_root'],members={original:
        {key:row[key] for key in ('object','source','kind','candidates') if key in row}
        for original,row in model['members'].items()})
    write(out/'source-records.json',json.dumps(source_index,separators=(',',':'))+'\n')
    policy=image_policy(model['images']['main'])
    write(out / 'images.json', json.dumps(model, indent=2, sort_keys=True)+'\n')
    lines = ['# Generated from main.lsf by native_image_graph.py', 'set(game_sources']
    inventory = ['group\tobject\timplementation']
    for image in model['images'].values():
        for obj in image['objects']:
            record = model['members'][obj]
            base = obj[:-2]
            approved=(base.startswith(tuple(policy['c_source_prefixes'])) or
                      base+'.c' in policy['c_sources'])
            if record['kind'] == 'C' and approved:
                kind = 'original C'
                if image['name'] == 'main':
                    path = str((game / record['source']).resolve())
                    if any(c in path for c in (';', '"', '\n')):
                        raise ValueError('Unsupported CMake path: '+path)
                    lines.append('"'+path+'"')
            elif base.startswith('lib/NitroSDK/'):
                kind = 'SDK: supplied separately by libntr; verify symbol coverage'
            else:
                kind = record['kind'] + ': requires native representation/ABI review'
            inventory.append(image['name']+'\t'+obj+'\t'+kind)
    lines += [')', 'list(REMOVE_DUPLICATES game_sources)',
              'set(hg_overlay_names '+ ' '.join(i['name'] for i in model['images'].values()
                                             if i['kind']=='Overlay')+')']
    for name,image in model['images'].items():
        lines.append('set(hg_original_image_'+name+'_sources')
        for obj in image['objects']:
            record=model['members'][obj]
            if record['kind'] in ('C','C++') and record['status']=='available':
                source=record['native_source']
                if any(c in source for c in (';', '"', '\n', '$')):
                    raise ValueError('Unsupported CMake path delimiter: '+source)
                lines.append('"'+source+'"')
        lines.append(')')
    # The Python model owns these facts. Export lists once rather than making
    # CMake reparse the complete JSON model for every original member.
    for name in ('main', 'OVY_0', 'OVY_38'):
        objects = model['images'][name]['objects']
        for suffix, values in (
                ('objects', objects),
                ('C_objects', [obj for obj in objects if model['members'][obj]['kind'] == 'C']),
                ('inputs', [str(game / model['members'][obj]['source']) for obj in objects]
                           if name != 'main' else [])):
            lines.append('set(hg_original_image_'+name+'_'+suffix)
            for value in values:
                if any(c in value for c in (';', '"', '\n', '$', '\\')):
                    raise ValueError('Unsupported CMake path delimiter: '+value)
                lines.append('"'+value+'"')
            lines.append(')')
    provider_plan=json.loads((Path(__file__).resolve().parents[1]/'compiler/guest32/catalogue.json').read_text())['main_provider_plan']
    lines.append('set(hg_declared_provider_objects')
    for obj in provider_plan['compiled_members']:
        if obj not in model['images']['main']['objects'] or model['members'][obj]['kind']!='C':
            raise ValueError('Declared provider is not original main C: '+obj)
        lines.append('"'+obj+'"')
    lines.append(')')
    lines.append('set(hg_declared_guest_ir_objects')
    for obj in sorted(set(provider_plan['compiled_members'])|set(provider_plan['proof_ir_members'])):
        if obj not in model['images']['main']['objects'] or model['members'][obj]['kind']!='C':
            raise ValueError('Declared guest IR is not original main C: '+obj)
        lines.append('"'+obj+'"')
    lines.append(')')
    main_data=[obj for obj in model['images']['main']['objects']
               if model['members'][obj]['kind']=='assembly' and model['members'][obj]['status']=='available']
    commands,outputs=data_commands(game,out.parent/'native-data',main_data,object_format)
    commands+=['set(hg_main_data_sources '+' '.join('"'+p+'"' for p in outputs)+')']
    write(out/'main-data.cmake','\n'.join(commands)+'\n')
    if object_format == 'coff':
        overlay_data = []
        for name, image in model['images'].items():
            if image['kind'] != 'Overlay':
                continue
            originals = [obj for obj in image['objects'] if model['members'][obj]['kind'] == 'assembly'
                         and model['members'][obj]['status'] == 'available']
            commands, outputs = data_commands(game, out.parent/'overlay-data'/name, originals,
                                             object_format, resettable=True)
            overlay_data += commands
            overlay_data.append('set(hg_overlay_'+name+'_data '+ ' '.join('"'+p+'"' for p in outputs)+')')
        write(out/'overlay-data.cmake','\n'.join(overlay_data)+'\n')
    write(out/'sources.cmake', '\n'.join(lines)+'\n')
    write(out.parent/'arm9-sources.tsv', '\n'.join(inventory)+'\n')

def cli_native_image_graph():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--game', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--object-format', choices=('macho', 'coff'), default='macho')
    args = parser.parse_args()
    configure(args.game.resolve(), args.out.resolve(), args.object_format)


import native_data_ir as assembly_data




def overlay_manifest_select(images, names, game, native_dir=None, adapted_dir=None, representations=None):
    selected = []
    for name in names:
        if name not in images or images[name]['kind'] != 'Overlay':
            raise ValueError('Unknown overlay: ' + name)
        image = dict(images[name])
        policy=overlay_manifest_image_policy(image)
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
                      overlay_manifest_representation(game, obj, native_dir, adapted_dir))
            if record['status'] != 'available':
                raise ValueError(f"{name}: missing native C provider for {obj}; {record['reason']}")
            if representations is not None:
                import native_sources as native_sources
                if record['kind'] == 'assembly':
                    expected = native_dir / (obj[:-2]+'.S')
                else:
                    relative = record['source']
                    adapted = adapted_dir and relative in native_sources.OVERLAY_NATIVE_SOURCES
                    expected = (adapted_dir if adapted else game) / relative
                if record['native_source'] != str(expected):
                    raise ValueError('Native model output roots differ: '+obj)
            source = Path(record['native_source']) if record['native_source'] else game/(obj[:-2]+'.S')
            if record['kind'] == 'assembly': data_members.append(obj)
            other = [i['name'] for i in images.values() if obj in i['objects'] and i['name'] != name]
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
    images = overlay_manifest_parse_manifest(game / 'main.lsf')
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
            records = [representations[obj] if representations is not None else overlay_manifest_representation(game,obj)
                       for obj in image['objects']]
            failures = [r for r in records if r['status']!='available']
            if not records:
                excluded[name]=[dict(status='no original members', **overlay_manifest_original_membership(game,image))]
                continue
            if failures: excluded[name]=failures
            else: names.append(name)
        out.mkdir(parents=True,exist_ok=True)
        write = globals()['write']
        write(out/'blocked-images.json',json.dumps(excluded,indent=2,sort_keys=True)+'\n')
    selected = overlay_manifest_select(images, list(dict.fromkeys(names)), game, out / 'data', adapted_dir, representations)
    out.mkdir(parents=True, exist_ok=True)
    def write(name, text):
        path = out / name
        if not path.exists() or path.read_text() != text:
            path.write_text(text)
    write('selection.json', json.dumps(selected, indent=2) + '\n')
    cmake = ['# Generated from original main.lsf', 'set(hg_selected_overlay_ids ' + ' '.join(str(i['id']) for i in selected) + ')']
    commands,_=overlay_manifest_data_commands(game,out/'data',[member for image in selected for member in image.get('data_members',[])])
    cmake+=commands
    for image in selected:
        cmake += [f"set(hg_overlay_{image['id']}_target {image['archive_target']})",
                  f"set(hg_overlay_{image['id']}_name {image['name']})",
                  f"set(hg_overlay_{image['id']}_after {' '.join(image['after'])})",
                  f"set(hg_overlay_{image['id']}_sources"]
        for source in image['sources']:
            if ']====]' in source or ';' in source:
                raise ValueError('Unsupported CMake path delimiter')
            cmake.append('[====[' + source + ']====]')
        cmake.append(')')
    write('selection.cmake', '\n'.join(cmake) + '\n')
    write('registry.inc', ''.join(f"HG_NATIVE_OVERLAY({i['id']}) /* {i['name']}, After {' '.join(i['after'])} */\n" for i in selected))
    return selected

def cli_native_overlay_manifest():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--game', type=Path, required=True)
    p.add_argument('--out', type=Path, required=True)
    p.add_argument('--select', action='append', required=True)
    p.add_argument('--adapted-dir', type=Path)
    p.add_argument('--model', type=Path, help='Model freshly produced by native_image_graph in this configuration')
    p.add_argument('--supported', action='store_true', help='Include every image with complete reviewed native representations')
    a = p.parse_args()
    overlay_manifest_generate(a.game, a.out, a.select, a.adapted_dir, a.supported,
             json.loads(a.model.read_text()) if a.model else None)


from concurrent.futures import ThreadPoolExecutor
import shlex
import subprocess
from collections import defaultdict
from native_overlay_link import symbols as graph_report_symbols
from native_overlay_link import provider_registry_provider as graph_report_provider, provider_registry_registry as graph_report_registry


def graph_report_executable_diagnostic(text, executable):
    """A parallel build's last undefined block need not belong to the game."""
    import re
    links=re.findall(r'^.*\bLinking (?:C|CXX) (executable|shared library) (.+)$', text, re.M)
    if links and (len(links)!=1 or links[0][0]!='executable' or
                  Path(links[0][1]).name!=executable.name):
        return None, 'failed before isolated executable-link inventory'
    chunks=text.split('Undefined symbols for architecture arm64:')
    if len(chunks)!=2:
        return None, 'failed before undefined-symbol inventory'
    return sorted(set(re.findall(r'^\s+"([^"]+)", referenced from:',chunks[1],re.M))), 'actual undefined-symbol diagnostic'


def graph_report_collect(build, model, supplemental=()):
    candidates = defaultdict(set)
    original_sources = {v.get('source'):k for k,v in model['members'].items() if 'source' in v}
    def original(source):
        matches = [obj for relative,obj in original_sources.items()
                   if source.endswith('/'+relative)]
        if source.endswith('.S'):
            matches += [obj for obj in model['members'] if source.endswith('/'+obj[:-2]+'.S')]
        return matches[0] if len(matches)==1 else None
    commands = build/'compile_commands.json'
    if commands.exists():
        for entry in json.loads(commands.read_text()):
            obj = original(entry['file'])
            args = entry.get('arguments') or shlex.split(entry['command'])
            if obj and '-o' in args:
                path = Path(args[args.index('-o')+1])
                if not path.is_absolute(): path = Path(entry['directory'])/path
                if path and path.is_file(): candidates[obj].add(path.resolve())
    for directory in supplemental:
        # A supplemental inventory is provenance, not a successful-compilation claim.
        inventory = json.loads((directory/'results.json').read_text())
        for relative, record in inventory['sources'].items():
            obj = original('/'+relative)
            path = directory/(relative+'.o')
            if obj and record['passed'] and path.is_file(): candidates[obj].add(path.resolve())
    return candidates


graph_report_SPECIAL_CORE_IMAGES = ('main', 'ds_protect', 'ITCM', 'DTCM')


def graph_report_image_accounting(images):
    nonempty = [i for i in images.values() if i['objects']]
    linked = [i for i in nonempty if i['link_status']=='linked']
    overlays = [i for n,i in images.items() if n not in graph_report_SPECIAL_CORE_IMAGES and i['objects']]
    return dict(original_nonempty_images=len(nonempty),
                ordinary_nonempty_overlays=len(overlays),
                linked_ordinary_nonempty_overlays=sum(i['link_status']=='linked' for i in overlays),
                linked_nonempty_images=len(linked),
                verified_empty_original_identities=sum(i['original_membership']['verified_empty'] for i in images.values()),
                unverified_empty_identities=sum(not i['objects'] and not i['original_membership']['verified_empty'] for i in images.values()),
                nonempty_images_not_linked=len(nonempty)-len(linked),
                special_core_images={n: images[n]['link_status'] for n in graph_report_SPECIAL_CORE_IMAGES if n in images},
                linked_images_not_fully_runtime_validated=len(linked))


def graph_report_report(game, build, out, supplemental=(), diagnostic=None, nm='nm', guest32_images=(), provider_manifests=()):
    model = graph_report_graph(game,build)
    candidates = graph_report_collect(build, model, supplemental)
    paths = sorted(set().union(*candidates.values())) if candidates else []
    def inspect(path):
        # nm errors are fatal. An unreadable object is not an empty provider.
        import struct
        with path.open('rb') as stream: header=stream.read(16)
        if len(header)!=16 or struct.unpack('<4I',header)[0:2]!=(0xfeedfacf,0x0100000c) or struct.unpack('<4I',header)[3]!=1:
            raise ValueError('Expected actual ARM64 Mach-O object: '+str(path))
        return str(path), dict(definitions=sorted(graph_report_symbols(path,nm=nm)),
                               references=sorted(graph_report_symbols(path,True,nm=nm)))
    with ThreadPoolExecutor(max_workers=8) as pool:
        artifacts = dict(pool.map(inspect, paths))
    # Only actual main-link inputs authorize host/SDK provider evidence.
    main_link=build/'CMakeFiles/heartgold.dir/link.txt'
    main_inputs,_=link_evidence_parse_link_command(main_link,build)
    main_command=(shlex.split(main_link.read_text()) if main_link.is_file()
                  else link_evidence_recorded_link_tokens(build,'heartgold'))
    executable=Path(main_command[main_command.index('-o')+1]) if '-o' in main_command else build/'heartgold'
    if not executable.is_absolute():executable=build/executable
    external=defaultdict(list)
    for link_input in main_inputs:
        path=Path(link_input.file)
        if path.suffix not in {'.a','.o'} or not path.is_file(): continue
        for symbol in graph_report_symbols(path,nm=nm): external[symbol].append(str(path))
    import re
    system=defaultdict(set)
    for path in sorted((build/'native-overlays').glob('libheartgold_image_*.dylib')):
        listing=subprocess.run([nm,'-m','-u',str(path)],capture_output=True,text=True,check=True).stdout
        for line in listing.splitlines():
            match=re.search(r'(_[^ ]+) \(from (libSystem|libc\+\+)\)',line)
            if match: system[match[1]].add(match[2])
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
        for symbol in definitions: providers[symbol].add(name)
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
        path = build/'native-overlays'/f"libheartgold_image_{image['id']}.dylib" if image['kind']=='Overlay' else executable if image['kind']=='Static' else None
        image['linked_artifact'] = None
        image['link_status'] = ('verified empty original' if image['original_membership']['verified_empty'] else 'absent')
        if path and path.is_file() and image['objects']:
            exported = graph_report_symbols(path,nm=nm)
            missing_exports = sorted(set(image['definitions'])-exported)
            newest = max([game.joinpath('main.lsf').stat().st_mtime]+[
                Path(p).stat().st_mtime for r in image['members'] for p in r['artifacts']
                if Path(p).is_relative_to(build/'CMakeFiles')])
            image['link_status'] = ('incomplete membership' if image['missing_members'] else
                'stale' if path.stat().st_mtime<newest else
                'missing exports' if missing_exports else 'linked')
            image['linked_artifact'] = str(path)
            image['missing_exports'] = missing_exports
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
        from native_overlay_link import overlay_bindings_bindings as bindings
        contracts=json.loads(contracts_path.read_text())
        for image in images.values():
            if not image['linked_artifact'] or image['kind']!='Overlay': continue
            try:
                slots=bindings(Path(image['linked_artifact']),contracts)
            except (ValueError,subprocess.CalledProcessError) as error:
                image['binding_validation']=dict(validated=False,error=str(error))
                invalid.append(image['name'])
            else:
                image['binding_validation']=dict(validated=True,slots=len(slots))
    accounting = graph_report_image_accounting(images)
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
        for member in image['members']:
            for path in member['artifacts']:
                for symbol in artifacts[path]['definitions']:
                    records.append(graph_report_provider(symbol[1:], symbol, name, path, 'native-arm64',
                                            original_member=member['object']))
        requests.extend(graph_report_provider(s[1:], s, name, 'observed image members', 'native-arm64')
                        for s in image['imports'])
    for symbol, paths in external.items():
        for path in paths:
            records.append(graph_report_provider(symbol[1:], symbol, 'main', path, 'native-arm64'))
    for symbol, paths in system.items():
        for path in paths:
            records.append(graph_report_provider(symbol[1:], symbol, 'host-system', path, 'native-arm64'))
    guest_summary = []
    for directory in guest32_images:
        directory = directory.resolve()
        coverage = json.loads((directory/'coverage.json').read_text())
        catalog = json.loads((directory/'image.json').read_text())
        name = coverage['image']['name']
        if (name not in model['images'] or
            coverage['image']['objects'] != model['images'][name]['objects'] or
            not coverage['summary']['complete_compilation']):
            raise ValueError('Guest image does not have complete original membership: '+str(directory))
        archive = directory/('libheartgold_overlay_'+str(coverage['image']['id'])+'.a')
        defined = graph_report_symbols(archive, nm=nm)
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
        required = graph_report_symbols(archive, True, nm=nm)-defined
        requests.extend(graph_report_provider(mappings.get(s, s[len('_guest32_'):] if s.startswith('_guest32_') else s[1:]), s,
                                 name, archive, 'guest32') for s in sorted(required))
        guest_summary.append(dict(image=name, emitted_definitions=len(defined),
                                  unresolved_exported_identities=len(required),
                                  c_global_addresses=len(catalog['c_globals']),
                                  assembly_global_addresses=len(catalog['assembly_globals']),
                                  scope='Private guest arena coordinates; no native ABI or lifecycle admission'))
    import hashlib
    for manifest_path in provider_manifests:
        manifest = json.loads(manifest_path.read_text())
        for family in manifest['families'].values():
            archive = Path(family['archive'])
            if hashlib.sha256(archive.read_bytes()).hexdigest() != family['sha256']:
                raise ValueError('Provider archive changed: '+str(archive))
            actual = graph_report_symbols(archive, nm=nm)
            if actual != set(family['symbols']):
                raise ValueError('Provider symbol inventory changed: '+str(archive))
            for member, expected in family['original_members'].items():
                source = game/Path(member).with_suffix('.c')
                if hashlib.sha256(source.read_bytes()).hexdigest() != expected:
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
                for symbol in sorted(graph_report_symbols(archive,True,nm=nm)-actual):
                    original=family.get('import_identities',{}).get(symbol,symbol[1:])
                    requests.append(graph_report_provider(original,symbol,next(iter(member_owners)),archive,'guest32'))
    inventory = graph_report_registry(list(images), records, requests)
    inventory['guest32'] = guest_summary
    graph_report_write(out/'provider-registry.json',json.dumps(inventory,indent=2,sort_keys=True)+'\n')
    graph_report_write(out/'graph.json' ,json.dumps(result,indent=2,sort_keys=True)+'\n')
    lines = ['# Native whole-image artifact inventory', '', result['scope'], '',
             'Counts describe this invocation and its explicit object evidence. A TBD or an empty identity is never a linked executable image. Special core status is reported separately; linked counts include nonempty core images. Runtime validation is separate from link and binding validation.', '',
             *[f'- {k}: {v}' for k,v in summary.items()], '',
             '| Image | Original members | Membership classification | Members missing | Observed imports | Unknown providers | Link status |',
             '| --- | ---: | --- | ---: | ---: | ---: | --- |']
    lines += [f"| {n} | {len(i['objects'])} | {i['original_membership']['classification']} | {len(i['missing_members'])} | {len(i['imports'])} | {len(i['unknown_imports'])} | {i['link_status']} |" for n,i in images.items()]
    lines += ['', 'The JSON contains every missing member, emitted definition, reference, provider and symbol dependency.',
              'Binding validation inspects actual Mach-O fixups using the existing validator; JSON records every failure.', '']
    graph_report_write(out/'report.md','\n'.join(lines))
    return summary

def cli_native_graph_report():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--game',type=Path,required=True)
    p.add_argument('--build',type=Path,required=True)
    p.add_argument('--out',type=Path,required=True)
    p.add_argument('--objects',type=Path,action='append',default=[])
    p.add_argument('--diagnostic',type=Path)
    p.add_argument('--nm',default='nm')
    p.add_argument('--guest32-image', type=Path, action='append', default=[])
    p.add_argument('--provider-manifest', type=Path, action='append', default=[])
    a=p.parse_args()
    print(json.dumps(graph_report_report(a.game.resolve(),a.build.resolve(),a.out.resolve(),a.objects,a.diagnostic,a.nm,a.guest32_image,a.provider_manifest),sort_keys=True))



# HeartGold archive ownership and optional offline linker diagnostics.
from collections import Counter
import csv
import os


def link_symbols_unresolved(text):
    symbols = None
    current = None
    for line in text.splitlines():
        if re.fullmatch(r"(?:\[\s*\d+%\]\s*)?Built target heartgold", line.strip()):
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


def link_symbols_image_groups(game):
    groups = defaultdict(list)
    group = ""
    for line in (game / "main.lsf").read_text().splitlines():
        match = re.match(r"^(Static|Overlay|Autoload)\s+(\w+)", line)
        if match:
            group = " ".join(match.groups())
        match = re.match(r"\s*Object\s+(\S+)\.o(?:\s|$)", line)
        if match and group not in groups[match[1]]:
            groups[match[1]].append(group)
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
        symbols = link_symbols_unresolved(args.log.read_text(errors="replace"))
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

def cli_link_symbols():
    link_symbols_main()



import collections
from dataclasses import dataclass, field
import shutil


@dataclass
class link_evidence_Obj:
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
class link_evidence_LinkInput:
    file: str
    kind: str  # object / archive
    force: bool = False


def link_evidence_normalize_symbol(s: str) -> str:
    # Keep Mach-O's leading underscore; C++ mangling / asm aliases are exact.
    return s.strip().strip('"')


def link_evidence_is_strong(kind: str) -> bool:
    return kind.upper() not in {"W", "V", "C", "I"}


def link_evidence_parse_nm(text: str, files: list[Path]) -> dict[str, link_evidence_Obj]:
    """Parse 'nm -g -P -A' from GNU nm, llvm-nm, and Darwin nm.

    Archive: /path/lib.a[member.o]: symbol T 0 0
    Object:  /path/main.o: symbol U
    """
    result: dict[str, link_evidence_Obj] = {}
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
        symbol, kind = link_evidence_normalize_symbol(pieces[0]), pieces[1]
        if len(kind) != 1 or not symbol or kind in {"-", "?"}:
            continue
        key = f"{file}::{member}" if member is not None else file
        obj = result.setdefault(key, link_evidence_Obj(key=key, file=file, member=member))
        if kind.upper() == "U":
            obj.undefs.add(symbol)
        elif kind in {"w", "v"}:
            obj.weak_undefs.add(symbol)
        else:
            obj.defs[symbol] = kind
    return result


def link_evidence_scan_binary_files(files: list[Path], nm: str, arch: str | None) -> tuple[dict[str, link_evidence_Obj], list[str]]:
    output: dict[str, link_evidence_Obj] = {}
    errors: list[str] = []
    archives = [p for p in files if p.suffix == ".a"]
    objects = [p for p in files if p.suffix == ".o"]
    batches = [[p] for p in archives]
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
        output.update(link_evidence_parse_nm(p.stdout, paths))
    return output, errors


def link_evidence_original_object_name(path: str) -> str:
    p = path.replace("\\", "/")
    if "/upstream/pokeheartgold/" in p:
        p = p.split("/upstream/pokeheartgold/", 1)[-1]
    for extension in (".cpp.o", ".cc.o", ".c.o", ".s.o", ".S.o", ".asm.o"):
        if p.endswith(extension):
            return p[: -len(extension)] + ".o"
    return p


def link_evidence_load_owners(lsf: Path | None) -> dict[str, str]:
    owners: dict[str, str] = {}
    if not lsf or not lsf.is_file():
        return owners
    for original, images in ownership(parse_manifest(lsf, validate_ids=False)).items():
        owners[original] = images[0] if len(images) == 1 else 'ambiguous'
    return owners


def link_evidence_assign_owners(objects: dict[str, Obj], owners: dict[str, str]) -> None:
    for obj in objects.values():
        basename = link_evidence_original_object_name(obj.member or obj.file)
        hits = {name for path, name in owners.items()
                if basename == path or basename.endswith("/" + path)
                or ("/" not in basename and path.endswith("/" + basename))}
        if len(hits) == 1:
            obj.owner = next(iter(hits))


def link_evidence_resolve_path(token: str, base: Path) -> Path:
    p = Path(token)
    return p.resolve() if p.is_absolute() else (base / p).resolve()


def link_evidence_expand_response(tokens: list[str], cwd: Path, depth: int = 0) -> list[str]:
    if depth > 8:
        raise ValueError("Nested linker response files exceed depth 8")
    out: list[str] = []
    for token in tokens:
        if token.startswith("@"):
            response = link_evidence_resolve_path(token[1:], cwd)
            if not response.is_file():
                raise FileNotFoundError(f"Linker response file not found: {response}")
            out.extend(link_evidence_expand_response(shlex.split(response.read_text()), cwd, depth + 1))
        else:
            out.append(token)
    return out


def link_evidence_recorded_link_tokens(build: Path, target: str) -> list[str]:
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


def link_evidence_parse_link_command(link: Path, build: Path) -> tuple[list[link_evidence_LinkInput], list[str]]:
    """Only models explicit .o/.a inputs, in command order.

    Framework/dylib/system library resolution is intentionally out of scope.
    """
    if link.is_file():
        # Historical isolated Make fixture; production builds use Ninja.
        tokens = shlex.split(link.read_text(errors='replace'))
    else:
        target = link.parent.name.removesuffix('.dir')
        tokens = link_evidence_recorded_link_tokens(build, target)
    tokens = link_evidence_expand_response(tokens, build)
    result: list[link_evidence_LinkInput] = []
    missing: list[str] = []
    all_load = False
    force_loads: set[str] = set()
    for i, tok in enumerate(tokens):
        if tok in {"-all_load", "-Wl,-all_load"} or "-all_load" in tok.split(","):
            all_load = True
        if tok == "-force_load" and i + 1 < len(tokens):
            force_loads.add(str(link_evidence_resolve_path(tokens[i + 1], build)))
        if tok.startswith("-Wl,-force_load,"):
            force_loads.add(str(link_evidence_resolve_path(tok.split(",", 2)[-1], build)))
    for i, tok in enumerate(tokens):
        if tok.startswith("-"):
            continue
        # Prevent double-counting the argument to -force_load.
        if i > 0 and tokens[i-1] == "-force_load":
            continue
        if not tok.endswith((".o", ".a")):
            continue
        p = link_evidence_resolve_path(tok, build)
        if not p.is_file():
            missing.append(str(p))
            continue
        kind = "archive" if p.suffix == ".a" else "object"
        result.append(link_evidence_LinkInput(str(p), kind, all_load or str(p) in force_loads))
    for p in sorted(force_loads):
        if Path(p).is_file() and not any(x.file == p for x in result):
            result.append(link_evidence_LinkInput(p, "archive", True))
    return result, missing


def link_evidence_provider_index(objects: dict[str, Obj]) -> dict[str, list[str]]:
    index: dict[str, list[str]] = collections.defaultdict(list)
    for key, obj in objects.items():
        for symbol in obj.defs:
            index[symbol].append(key)
    return index


def link_evidence_undefined_of(selected: set[str], objects: dict[str, Obj]) -> set[str]:
    defined = set().union(*(objects[k].defs.keys() for k in selected)) if selected else set()
    used = set().union(*(objects[k].undefs for k in selected)) if selected else set()
    return used - defined


def link_evidence_model_extraction(inputs: list[LinkInput], objects: dict[str, Obj]) -> tuple[set[str], list[dict]]:
    """Simulate per-archive lazy member extraction to a least fixed point.

    Approximation: cross-archive extraction is link-order sensitive, and Darwin
    ld may rescan archives differently. This is not a replacement for ld.
    """
    members: dict[str, list[str]] = collections.defaultdict(list)
    for key, obj in objects.items():
        if obj.member is not None:
            members[obj.file].append(key)
    selected: set[str] = set()
    trace: list[dict] = []
    for link in inputs:
        if link.kind == "object":
            if link.file in objects:
                selected.add(link.file)
                trace.append({"file": link.file, "why": "explicit object"})
            continue
        archive_members = members[link.file]
        if link.force:
            for key in archive_members:
                if key not in selected:
                    selected.add(key)
                    trace.append({"file": key, "why": "force-loaded archive"})
            continue
        changed = True
        while changed:
            changed = False
            missing = link_evidence_undefined_of(selected, objects)
            for key in archive_members:
                if key in selected:
                    continue
                covered = missing.intersection(objects[key].defs)
                if covered:
                    selected.add(key)
                    trace.append({"file": key, "why": "archive demand", "satisfies": sorted(covered)[:12]})
                    changed = True
                    missing = link_evidence_undefined_of(selected, objects)
    return selected, trace


def link_evidence_load_ledger(path: Path | None) -> dict[str, dict[str, str]]:
    if path is None or not path.is_file():
        return {}
    rows: dict[str, dict[str, str]] = {}
    if path.suffix.lower() == ".csv":
        with path.open(newline="") as fh:
            for row in csv.DictReader(fh):
                symbol = row.get("symbol", "") or row.get("Linker symbol", "")
                if symbol:
                    rows[link_evidence_normalize_symbol(symbol)] = row
    else:
        for line in path.read_text(errors="replace").splitlines():
            if not re.match(r"^\|\s*S\d+\s*\|", line):
                continue
            cells = [x.strip() for x in line.strip().strip("|").split("|")]
            if len(cells) >= 6:
                rows[link_evidence_normalize_symbol(cells[1].strip("`"))] = {
                    "id": cells[0], "pkg": cells[2], "change": cells[3],
                    "test": cells[4], "status": cells[5]
                }
    return rows


def link_evidence_load_linker_diagnostic(path: Path | None) -> set[str]:
    if path is None or not path.is_file():
        return set()
    # Use the shared parser: only the final actual ld64 diagnostic is current.
    return set(link_symbols_unresolved(path.read_text(errors="replace")))


def link_evidence_components(graph: dict[str, set[str]]) -> list[list[str]]:
    """Tarjan strongly connected components of the selected-object graph."""
    indices: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    active: set[str] = set()
    result: list[list[str]] = []
    counter = 0
    sys.setrecursionlimit(max(sys.getrecursionlimit(), len(graph) * 2 + 100))

    def visit(v: str) -> None:
        nonlocal counter
        indices[v] = low[v] = counter
        counter += 1
        stack.append(v)
        active.add(v)
        for w in graph.get(v, ()):
            if w not in indices:
                visit(w)
                low[v] = min(low[v], low[w])
            elif w in active:
                low[v] = min(low[v], indices[w])
        if low[v] == indices[v]:
            group = []
            while True:
                x = stack.pop()
                active.remove(x)
                group.append(x)
                if x == v:
                    break
            result.append(group)

    for node in graph:
        if node not in indices:
            visit(node)
    return sorted((g for g in result if len(g) > 1), key=lambda g: -len(g))


def link_evidence_graph_for_selected(selected: set[str], objects: dict[str, Obj]) -> dict[str, set[str]]:
    defs = link_evidence_provider_index({k: objects[k] for k in selected})
    graph: dict[str, set[str]] = {key: set() for key in selected}
    for key in selected:
        for symbol in objects[key].undefs:
            for provider in defs.get(symbol, ()):
                if provider != key:
                    graph[key].add(provider)
    return graph


def link_evidence_rank_provider(obj: Obj, selected: set[str], linked_archives: set[str]) -> str:
    if obj.key in selected:
        return "selected by modeled link"
    if obj.member is not None:
        return "linked archive, unextracted member" if obj.file in linked_archives else "unlinked archive"
    return "loose compiled object (not linked)"


def link_evidence_recommendation(providers: list[Obj], selected: set[str], linked_archives: set[str]) -> str:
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


def link_evidence_output_table(path: Path, rows: list[dict]) -> None:
    if not rows:
        path.write_text("symbol,package,action\n")
        return
    with path.open("w", newline="") as stream:
        w = csv.DictWriter(stream, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def link_evidence_run(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    build = link_evidence_resolve_path(args.build, project)
    link = link_evidence_resolve_path(args.link, project) if args.link else build / "CMakeFiles/heartgold.dir/link.txt"
    lsf = link_evidence_resolve_path(args.lsf, project) if args.lsf else None
    ledger = link_evidence_resolve_path(args.ledger, project) if args.ledger else None
    diagnostic = link_evidence_resolve_path(args.diagnostic, project) if args.diagnostic else None
    out = link_evidence_resolve_path(args.out, project)
    if not build.is_dir():
        raise FileNotFoundError(f"Build directory missing: {build}")
    if not link.is_file() and not (build/'build.ninja').is_file():
        raise FileNotFoundError(f"Actual link command missing: {link}")
    nm = args.nm or shutil.which("llvm-nm") or shutil.which("nm")
    if not nm:
        raise RuntimeError("Neither llvm-nm nor nm found. Supply --nm PATH")
    inputs, missing_link = link_evidence_parse_link_command(link, build)
    files = sorted((p.resolve() for p in build.rglob("*") if p.is_file() and p.suffix in {".a", ".o"}), key=str)
    # Link command can refer to archives outside build; always include them.
    files = sorted(set(files).union(Path(x.file) for x in inputs), key=str)
    print(f"Indexing {len(files)} build objects/archives using {nm} ...", flush=True)
    objects, nm_errors = link_evidence_scan_binary_files(files, nm, args.arch)
    link_evidence_assign_owners(objects, link_evidence_load_owners(lsf))
    selected, trace = link_evidence_model_extraction(inputs, objects)
    predicted = link_evidence_undefined_of(selected, objects)
    providers = link_evidence_provider_index(objects)
    ledger_rows = link_evidence_load_ledger(ledger)
    actual = link_evidence_load_linker_diagnostic(diagnostic)
    if diagnostic is not None and not actual:
        print("WARNING: no unresolved symbols parsed from supplied diagnostic; verify format", file=sys.stderr)
    if actual:
        tracked, basis = actual, "actual linker diagnostic"
    elif ledger_rows:
        tracked, basis = set(ledger_rows), "historical ledger (NOT verified current failures)"
    else:
        tracked, basis = predicted, "modeled undefineds (NOT actual linker results)"
    linked_archives = {t.file for t in inputs if t.kind == "archive"}
    all_references: dict[str, list[str]] = collections.defaultdict(list)
    for key, obj in objects.items():
        for symbol in obj.undefs:
            if symbol in tracked:
                all_references[symbol].append(key)
    rows = []
    machine = []
    strong_selected: dict[str, list[str]] = collections.defaultdict(list)
    for key in selected:
        for symbol, kind in objects[key].defs.items():
            if link_evidence_is_strong(kind):
                strong_selected[symbol].append(key)
    selected_conflicts = {s: ks for s, ks in strong_selected.items() if len(ks) > 1}
    for symbol in sorted(tracked):
        keys = sorted(providers.get(symbol, []), key=lambda k: (
            0 if k in selected else 1,
            0 if objects[k].file in linked_archives else 1,
            objects[k].display(project)))
        candidates = [objects[k] for k in keys]
        suggested = link_evidence_recommendation(candidates, selected, linked_archives)
        record = {
            "symbol": symbol,
            "package": ledger_rows.get(symbol, {}).get("pkg", ""),
            "owner_candidates": "; ".join(sorted({p.owner for p in candidates})),
            "reference_owners": "; ".join(sorted({objects[k].owner for k in all_references[symbol] if k in selected})),
            "potential_strong_definition_conflict": sum(link_evidence_is_strong(p.defs[symbol]) for p in candidates) > 1,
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
             "kind": p.defs[symbol], "link_state": link_evidence_rank_provider(p, selected, linked_archives),
             "extra_undefineds": sorted(p.undefs - predicted)[:100]}
            for p in candidates],
            "all_references": [objects[k].display(project) for k in all_references[symbol]]})
    graph = link_evidence_graph_for_selected(selected, objects)
    scc = link_evidence_components(graph)
    out.mkdir(parents=True, exist_ok=True)
    link_evidence_output_table(out / "symbols.csv", rows)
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
    categories = collections.Counter(row["proposed_action"].split(" — ")[0] for row in rows)
    headings = [
        "# HeartGold native symbol closure (read-only)", "",
        f"- **Tracked basis:** {basis}",
        f"- **Tracked symbols:** {len(tracked)}",
        f"- **Indexed archive/loose objects:** {len(objects)} from {len(files)} files",
        f"- **Modeled selected object units:** {len(selected)}",
        f"- **Modeled unresolved symbols:** {len(predicted)} (not the real ld result)",
        f"- **Missing explicit link inputs:** {len(missing_link)}",
        f"- **nm errors:** {len(nm_errors)}",
        f"- **Potential multiple strong definitions in modeled selection:** {len(selected_conflicts)}", "",
        "## Proposed action counts", "",
        "| Type | Tracked symbols |", "|---|---:|",
        *(f"| {k} | {v} |" for k, v in sorted(categories.items(), key=lambda x: -x[1])),
        "", "## Observations", "",
        "This report inventories **emitted symbols**, not source-code definitions.",
        "A name match does not establish correct ABI, original image ownership,",
        "safe overlay lifetime, valid ARM64 relocations, or platform behavior.",
        "The archive extraction simulation approximates linker behavior and",
        "does **not** model system frameworks, dead stripping, dylibs, or cross-image activation.",
        "Only a fresh real `heartgold` link can mark a symbol resolved.", "",
        "## Strongly connected object groups in modeled selection", "",
        f"Found {len(scc)} groups containing multiple objects. Top groups:", "",
        *(f"- {len(g)} objects: " + ", ".join(objects[x].display(project) for x in g[:4]) for g in scc[:10]),
        "", "## Outputs", "",
        "- `symbols.csv`: one row per tracked identity, with real emitted-provider candidates.",
        "- `analysis.json`: full machine-readable providers, modeled closure and extraction trace.",
    ]
    (out / "summary.md").write_text("\n".join(headings) + "\n")
    print("\n".join([
        f"Tracked: {len(tracked)} ({basis})",
        f"Modeled selected objects: {len(selected)}; modeled unresolved: {len(predicted)}",
        f"Indexed: {len(objects)} object units; nm failures: {len(nm_errors)}",
        f"Output: {out / 'summary.md'}",
        f"        {out / 'symbols.csv'}",
        f"        {out / 'analysis.json'}",
        "Note: only a fresh actual linker diagnostic confirms resolution.",
    ]))
    return 0 if not nm_errors and not missing_link else 2


def link_evidence_main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--project", default=".", help="project root (default current directory)")
    p.add_argument("--build", default="build", help="CMake build directory")
    p.add_argument("--link", help="heartgold.dir/link.txt; defaults to build/CMakeFiles/heartgold.dir/link.txt")
    p.add_argument("--lsf", help="original main.lsf overlay-ownership manifest")
    p.add_argument("--ledger", help="historical 83-row CSV or Markdown ledger (not ground truth)")
    p.add_argument("--diagnostic", help="actual current ld diagnostic (supersedes ledger for tracked symbols)")
    p.add_argument("--out", default="build/link-closure", help="output directory")
    p.add_argument("--nm", help="llvm-nm or nm executable (auto-detect by default)")
    p.add_argument("--arch", default="arm64", help="Mach-O architecture selection (default arm64)")
    args = p.parse_args()
    try:
        return link_evidence_run(args)
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

def cli_native_link_evidence():
    raise SystemExit(link_evidence_main())


def cli_catalogue():
    print(json.dumps(read_catalogue(), separators=(',', ':')))


if __name__ == "__main__":
    import sys
    tasks = {'link_symbols': 'cli_link_symbols', 'native_link_evidence': 'cli_native_link_evidence', 'catalogue': 'cli_catalogue', 'native_image_graph': 'cli_native_image_graph', 'native_overlay_manifest': 'cli_native_overlay_manifest', 'native_graph_report': 'cli_native_graph_report'}
    if len(sys.argv)>2 and sys.argv[1]=="--task":
        task=sys.argv[2]
        del sys.argv[1:3]
    else:
        task='native_image_graph'
    globals()[tasks[task]]()
