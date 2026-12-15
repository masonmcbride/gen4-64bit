"""Read the inspected subset of original archive Make manifests, never run Make.

The plan feeds existing CMake resource commands and Nintendo's original packers.
Unknown expressions, changed recipes, and missing original inputs are errors.
"""
import argparse
import glob
import gzip
import subprocess
import sys
import tempfile
import hashlib
import json
from pathlib import Path
import re

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'common/compiler'))
from source_rules import path_parser, arm_section, cmake_quote, file_sha256, dispatch, write_if_changed

# Manifest selection, not resource indices. Full hashes guard recipe semantics.
# Direct graphics jobs pass the PNG conversion options through to nitrogfx
# when it writes the compressed file. No intermediate file enters the archive.
DIRECT_GRAPHICS = {
    'data/sbox_gra': 'sbox',
    'graphic/camera_viewfinder': 'camera',
    'fielddata/graphic/preview_graphic/preview_graphic': 'preview',
}
ARCHIVES = {
    'data/sbox_gra': ('files/data/sbox_gra.mk', 'SBOX_GRA_FILES',
        '3a8aca9e2ee3c6be49dcd7e8662793b0665a7303bea6aeb03cd5c6aeb4940330', '2047bf4a5308fd47737af75b92c99d435061fb65f293ac317df7b2492f2237e8'),
    'graphic/camera_viewfinder': ('files/graphic/camera_viewfinder.mk', 'CAMERA_VIEWFINDER_SRCS',
        'cc768146ecfbbacc1ef64cebf5021ed694b1b02b781aa90d69ae1188e91f04e3', '6615675768c0f2c8628ee8b96da7e5eca0be74b9153fa26d6369f257aefcd07e'),
    'fielddata/graphic/preview_graphic/preview_graphic': ('files/fielddata/graphic/preview_graphic/preview_graphic.mk', 'target:PREVIEW_GRAPHIC_NARC',
        '92e2237efeac5ca61688a72c906e5f7f16ad6855618632a64a381ee9e42b5759', 'e2ff0d0f30a84b690659d250d303b09a2ae192d0d921cc1e1ad087498e4748e8'),
    'demo/opening/gs_opening': ('files/demo/opening/gs_opening.mk', 'GSOPENING_FILES', 'e9a920f56a8781b840992c91ebccbaf62ed44749e1cb675c98e205b69cb0cbf8', 'cfa8aec20da44104fd2f36c8153bf1beb8bf70237d7b4678e2afbaf8773c13a7'),
    'demo/title/titledemo': ('files/demo/title/titledemo.mk', 'TITLEDEMO_DEPS', 'e45a7b15800d62c8c343fe6f6ab6fc951aecc2c8783dbbc852c697f31e09d40b', '14e61266fc1c49a1015f936673ac7b5bb8b4795b95077fbe285722f3d715a6e8'),
    'application/zukanlist/zkn_data/zukan_hw_data': ('files/application/zukanlist/zkn_data/zukan_hw_data.mk', 'target:ZUKAN_HW_DATA_NARC', '9c7f57841c44252de3f59e07b10ff8c05f9128b6a4ee54785271e2a58d6064dc', '41caec0725bd667b851c2cf6ee6d31cbbde7bfbea3e8b77f2944a24373471c45'),
    'application/annon/puzzle_gra': ('files/application/annon/puzzle_gra.mk', 'ALPH_PUZZLE_FILES', 'bb08490bf4c5d8a0db7702ae875779faa738ea472c0c31d440e0a622f0257ba8', '349d047bf727d2f538329ef02c2e1c3c9f0ad2e2eb49e6f141ee208f6cef8e3c'),
    'application/choose_starter/choose_starter_main_res': ('files/application/choose_starter/choose_starter.mk', 'target:CHOOSE_STARTER_MAIN_NARC', 'ebecf593025a69a099744c87c546f3cd4b2e4a427f48751c8ad8416f0c65d740', '162129ead6313ec877eb26b4a3c18b561172559e9d5428468c49f9cc2a0872a9'),
    'application/choose_starter/choose_starter_sub_res': ('files/application/choose_starter/choose_starter.mk', 'target:CHOOSE_STARTER_SUB_NARC', 'ebecf593025a69a099744c87c546f3cd4b2e4a427f48751c8ad8416f0c65d740', '281639e342bdb370ef7b938af5b7a7d8c4c22b02598bf7eda487a0b3a9c23d1e'),
    'application/guinness': ('files/application/guinness.mk', 'GUINNESS_FILES', '6be1b9ea0a4851d908d9a6642f900573ab7d0c6ee904de5dfcf3eb9ae0908003', '278fe0a74cdcb1489381c9cb2b2bc9d61b2aaf9d658cb871f6327d35841790cc'),
    'application/pokegear/pgear_gra': ('files/application/pokegear/pgear_gra.mk', 'PGEAR_GRA_FILES', 'c6aa8cdcd3a091bedabeee552fcd108a69bbcde99fc74e7b3bcbfce288166052', '8a7be56c9a609fb7a416200769bc9a2edbe0bdb35c994546ae36dd7cc79f8587'),
    'application/pokegear/configure/pgconf_gra': ('files/application/pokegear/configure/pgconf_gra.mk', 'PGCONF_GRA_FILES', 'c73f29b7ddd2fba36379a645cd8ae520d682fe435b184ca5f8857d39a8fda07f', 'ba1dd2218128a79282fbc9a0372e4c7a0b048abf9355186c731835ed6d6aebae'),
    'application/pokegear/map/pgmap_gra': ('files/application/pokegear/map/pgmap_gra.mk', 'PGMAP_GRA_FILES', '998d72576c3eba64fd2b60ba32212faaca6ad5a28929942f0b2234d79202b698', '414feaab712d883406ee192e6cb47ca7d2f99c133d5802f060a543dd9a97d20c'),
    'application/pokegear/phone/pgphone_gra': ('files/application/pokegear/phone/pgphone_gra.mk', 'PGPHONE_GRA_FILES', 'f3f9a47b3ecdcd8b4b72a6cc729fda53724119225e8f32dc6abcd78e00e2bc26', '3f5110f62c768cda420ae5f3ac9bb4ccecfdbb5248757a58767aa629d39587fc'),
    'application/pokegear/radio/pgradio_gra': ('files/application/pokegear/radio/pgradio_gra.mk', 'PGRADIO_GRA_FILES', '1e10323bbbdc530f20f9fb7329110a1e0800d2022558ebc1e4e34f0091628d9c', '69d7f2c06d3f7f278255f6b7ad7e1cb9540a1fd1dc03bc6b62a4f0814622b7f6'),
    'application/voltorb_flip': ('files/application/voltorb_flip.mk', 'VOLTORB_FLIP_FILES', '676daab3f050617997a5c105c64f68676428e01fbee58126a39abda4ab9417cc', '71f46d1de98042666c423a07bd3960d66d163b20cea09797989ddf2d97a42163'),
    'data/mmodel/mmodel': ('files/data/mmodel/mmodel.mk', 'target:MMODEL_NARC', 'e907f8a08a4796a2a2c0599e132d30db9ad444ab7ab2b3a2337fe67a3f09d606', '5b3cea8503731d90af1104dcd7949cb59360cefcc35694f7aad599d6447945eb'),
    'demo/intro/intro': ('files/demo/intro/intro.mk', 'INTRO_DEMO_FILES', '256d82a1c7da551abbef8b3f4c36fcc8bcb82d93688d597cc9e2bf3f3735d27a', 'a23513fa97bb4add3124e11fe2f6b0b15b9735a4ab877dce928da8ea2808745a'),
    'demo/legend': ('files/demo/legend.mk', 'LEGEND_DEMO_FILES', '92addb43a4ce7b01c3d024a544a7369cfb7924e0c3e0063231c18cc58b05b351', '90046f155b4fb76fcfb90d0a947ec351c3d0918fe427548cc0d53db5eb557348'),
    'graphic/zukan_gra': ('files/graphic/zukan_gra.mk', 'ZUKAN_GRA_FILES', '014197293442f2f141b1ee49dbf16dd095301b12c5cb035dd52f89562b3ab05a', '9150fc1f0e4fad7eb0f85b1cb98652658e8637ffae85dd5fd71fda63b7c831a1'),
    'poketool/pokefoot/pokefoot': ('files/poketool/pokefoot/pokefoot.mk', 'POKEFOOT_FILES', 'e73e9c8149d06c4de8e0101ce6f9551f860411fec97d71b920aaa13e521d4984', 'a2e3bb4fdaa5a860aa703136cd96d7a2309e097b8bdfa9103f979965e14f5324'),
}
RULES_SHA256 = 'bf4168ecf7ee62072347b82a1a74bdfa66e28ad0ddcfc1061ca060be8502e0f8'


class Manifest:
    def __init__(self, root, text):
        self.root = root.resolve()
        self.text = text.replace('\\\n', ' ')
        self.variables = {'WORK_DIR': '.', 'shortname': 'gold'}
        for name, op, value in re.findall(r'^(\w+)\s*(:=|\+=)\s*([^\n]*)', self.text, re.M):
            self.variables[name] = (self.variables.get(name, '') + ' ' if op == '+=' else '') + value.strip()

    def expand(self, text, active=()):
        def expression(body):
            if ' ' in body:
                function, args = body.split(' ', 1)
                if function == 'wildcard':
                    pattern = self.expand(args, active)
                    return ' '.join(Path(p).relative_to(self.root).as_posix()
                                    for p in sorted(glob.glob(str(self.root / pattern))))
                if function == 'notdir':
                    return ' '.join(Path(p).name for p in self.expand(args, active).split())
                if function in ('addprefix', 'filter'):
                    first, values = self.expand(args, active).split(',', 1)
                    if function == 'addprefix':
                        return ' '.join(first + value for value in values.split())
                    pattern = re.escape(first).replace('%', '.*')
                    return ' '.join(value for value in values.split() if re.fullmatch(pattern, value))
                raise ValueError('Unsupported Make function: ' + body)
            name, colon, substitution = body.partition(':')
            if name in active or name not in self.variables:
                raise ValueError('Unknown/recursive Make variable: ' + name)
            value = self.expand(self.variables[name], (*active, name))
            if colon:
                old, new = substitution.split('=')
                pattern = re.escape(old).replace('%', '(.*)')
                def sub(word):
                    match = re.fullmatch(pattern, word)
                    return new.replace('%', match[1]) if match else word
                value = ' '.join(sub(word) for word in value.split())
            return value

        result = ''
        while '$(' in text:
            start = text.index('$(')
            level, end = 1, start + 2
            while level and end < len(text):
                if text.startswith('$(', end):
                    level += 1
                    end += 2
                elif text[end] == ')':
                    level -= 1
                    end += 1
                else:
                    end += 1
            if level:
                raise ValueError('Unclosed Make expression')
            result += text[:start] + expression(text[start + 2:end - 1])
            text = text[end:]
        if '$' in text:
            raise ValueError('Unsupported Make expansion: ' + text)
        return result + text

    def members(self, selector):
        if selector.startswith('target:'):
            variable = selector.removeprefix('target:')
            matches = re.findall(r'^\$\(' + re.escape(variable) + r'\): ([^\n]+)', self.text, re.M)
            if len(matches) != 1:
                raise ValueError('Ambiguous archive prerequisite list: ' + variable)
            value = self.expand(matches[0])
        else:
            value = self.expand('$(' + selector + ')')
        return [Path(p).name for p in value.split()]


def checked(path, digest):
    text = path.read_text()
    if hashlib.sha256(text.encode()).hexdigest() != digest:
        raise ValueError('Original asset recipe changed: ' + str(path))
    return text


def plan(root, relative):
    manifest_path, selector, digest, members_digest = ARCHIVES[relative]
    text = checked(root / manifest_path, digest)
    rules = checked(root / 'graphics_files_rules.mk', RULES_SHA256)
    manifest = Manifest(root, text)
    members = manifest.members(selector)
    aliases = {}
    # Original versioned archives may publish a selected binary under a neutral
    # member name. Stage a copy instead of creating the original in-tree symlink.
    for original, directory, neutral in re.findall(r'ln -sf (\S+) \$\((\w+)\)/(\S+)', text):
        original = manifest.expand(original)
        if (root / manifest.expand('$(' + directory + ')')).resolve() != root / 'files' / relative:
            raise ValueError('Versioned member uses an unexpected source directory')
        if original not in members:
            raise ValueError('Versioned member absent from prerequisites: ' + original)
        aliases[neutral] = original
        members[members.index(original)] = neutral
    if not members or len(set(members)) != len(members):
        raise ValueError('Empty/duplicate archive members: ' + relative)
    if hashlib.sha256("\n".join(members).encode()).hexdigest() != members_digest:
        raise ValueError("Original archive member inventory changed: " + relative)
    source = root / 'files' / relative
    if relative in DIRECT_GRAPHICS:
        order = (source / '.narcorder').read_text().splitlines()
        if sorted(order) != sorted(members) or not (source / '.narcignore').is_file():
            raise ValueError('Incomplete original graphics archive metadata: ' + relative)
    steps = {}
    flag_groups = {}

    def flags(name, variable):
        if variable not in flag_groups:
            indexed = {}
            for group, options in re.findall(r'^\$\(([^)]+)\): ' + variable + r' = ([^\n]*)', rules, re.M):
                if group not in manifest.variables:
                    continue
                names = {Path(p).name for p in manifest.expand('$(' + group + ')').split()}
                for member in names:
                    indexed.setdefault(member, []).append(options.split())
            flag_groups[variable] = indexed
        found = flag_groups[variable].get(name, [])
        if len(found) > 1:
            raise ValueError('Ambiguous conversion flags: ' + name)
        if not found and relative == 'demo/title/titledemo' and name.endswith('.NCGR'):
            raise ValueError('Missing title bit depth: ' + name)
        return found[0] if found else (['-nopad'] if variable == 'LZ_FLAGS' else [])

    def resource(name):
        if name in steps:
            return
        original = source / aliases.get(name, name)
        if original.is_file():
            step = {'name': name, 'kind': 'copy', 'input': str(original), 'flags': []}
        elif name.endswith('.lz'):
            raw = name[:-3]
            if relative in DIRECT_GRAPHICS and raw.endswith('.NCGR'):
                image = source / (raw.removesuffix('.NCGR') + '.png')
                if not image.is_file():
                    raise ValueError('Missing original graphics source: ' + str(image))
                step = {'name': name, 'kind': 'gfx', 'input': str(image), 'flags': flags(raw, 'GFX_FLAGS')}
            elif relative in DIRECT_GRAPHICS or relative == 'demo/opening/gs_opening':
                # Compress directly from an original resource with padded LZ.
                if not (source / raw).is_file():
                    raise ValueError('Missing opening resource: ' + raw)
                step = {'name': name, 'kind': 'gfx', 'input': str(source / raw), 'flags': []}
            else:
                resource(raw)
                step = {'name': name, 'kind': 'gfx', 'input': raw,
                        'flags': flags(name, 'LZ_FLAGS'), 'generated': True}
        elif name.endswith(('.NCGR', '.NCLR')):
            candidates = [source / (name.rsplit('.', 1)[0] + ext) for ext in ('.png', '.pal')]
            candidates = [p for p in candidates if p.is_file() and (p.suffix != '.pal' or name.endswith('.NCLR'))]
            if len(candidates) != 1:
                raise ValueError('Missing/ambiguous original graphics input: ' + str(original))
            step = {'name': name, 'kind': 'gfx', 'input': str(candidates[0]), 'flags': flags(name, 'GFX_FLAGS')}
        elif name.endswith('.bin') and original.with_suffix('.json').is_file():
            template = source.with_suffix('.json.txt')
            if not template.is_file():
                raise ValueError('Missing original JSON template: ' + str(template))
            step = {'name': name, 'kind': 'json-asm', 'input': str(original.with_suffix('.json')), 'template': str(template), 'flags': []}
        else:
            raise ValueError('Missing original archive input: ' + str(original))
        steps[name] = step

    for name in members:
        resource(name)
    result = {'relative': relative, 'manifest': manifest_path, 'members': members, 'steps': list(steps.values())}
    if aliases:
        result['archive_relative'] = relative + '_gold'
    return result


def cmake_recipes(plans, files):
    """Emit only calls to the existing packer and conversion functions."""
    def call(function, *args):
        return function + '(' + ' '.join(map(cmake_quote, args)) + ')\n'

    for item in plans:
        relative = item['relative']
        stage = files / relative
        for step in item['steps']:
            source = stage / step['input'] if step.get('generated') else step['input']
            output = stage / step['name']
            if step['kind'] == 'copy':
                yield call('hg_asset_host_job', 'graphics', 'copy', source, output)
            elif step['kind'] == 'gfx':
                yield call('hg_asset_gfx', source, output, *step['flags'])
            elif step['kind'] == 'json-asm':
                yield call('hg_native_asset_record', source, output)
            else:
                raise ValueError('Unsupported resource: ' + step['kind'])
        yield call('hg_manifest_archive', relative, item.get('archive_relative', relative),
                   item['manifest'], DIRECT_GRAPHICS.get(relative, ''), *item['members'])


def main():
    args = path_parser(__doc__, 'root', optional=('cmake',)).parse_args()
    root = args.root.resolve()
    plans = [plan(root, relative) for relative in ARCHIVES]
    if args.cmake:
        recipes = cmake_recipes(plans, args.cmake.parent / 'files')
        write_if_changed(args.cmake, ''.join(recipes))
    print(json.dumps(plans))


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
    parser = path_parser(__doc__, 'plan', optional=('tool', 'report'))
    parser.add_argument('--prepare',action='store_true')
    a=parser.parse_args();spec=json.loads(a.plan.read_text())
    if spec['mode']!='data':spec['jobs']=plan_order(spec['jobs'])
    prepared=a.plan.with_suffix('.ordered.json')
    text=json.dumps(spec,separators=(',',':'))+'\n'
    write_if_changed(prepared, text)
    if not a.prepare:
        subprocess.run([str(a.tool),str(prepared),str(a.report)],check=True)
        result=json.loads(a.report.read_text())
        print(f"Native assets: {result['jobs']} declared outputs, {result['seconds']:.3f}s")


def plan_catalogue_generate(game, ntr, build, clang, out, *, expected=None, depfile=None):
    """Derive script constants with the DS ABI and verify every original input."""
    from compilation import dependency_paths, publish_dependencies
    includes = script_includes(game, ntr, build / 'generated/files')
    profiles, routes, fingerprints, header_scopes = {}, {}, {}, {}
    inputs = set()
    def identity(p):
        p=p.resolve()
        for tag,base in [('game',game),('ntr',ntr),('generated',build/'generated/files')]:
            if p.is_relative_to(base):return tag+':'+p.relative_to(base).as_posix()
        raise ValueError('Undeclared constant input: '+str(p))
    def track(p):
        key=identity(p)
        if key.startswith('generated:'):raise ValueError('Generated contents cannot enter source constant catalogue')
        inputs.add(p.resolve())
        fingerprints[key] = file_sha256(p)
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
            target=include_path(name, p, includes)
            if target.suffix=='.inc':result+=asm_headers(target.relative_to(game).as_posix(),seen)
            else:result.append(target)
        return result
    selections = {
        'field': ['fielddata/script/scr_seq'],
        'battle': ['battledata/script/' + archive for archive in ('move_script', 'subscript', 'effect_script')],
    }
    for profile,archives in selections.items():
        headers=asm_headers('asm/macros/script.inc' if profile=='field' else 'asm/macros/btlcmd.inc')
        for archive in archives:
            for source in sorted((game/'files'/archive).glob('*.s')):
                bindings=[]
                for name in re.findall(r'^\s*#include\s+"([^"]+)"',source.read_text(),re.M):
                    target=include_path(name, source, includes);bindings.append(dict(name=name,path=identity(target)))
                    if target.is_relative_to(game/'files'):
                        local_header(target)
                    elif not target.is_relative_to(build):headers.append(target)
                if profile=='battle':bindings.append(dict(name='msg/msg_0197.h',path='generated:msgdata/msg/msg_0197.h'))
                routes[source.relative_to(game).as_posix()]=dict(profile=profile,headers=bindings)
        headers=list(dict.fromkeys(p for p in headers if not p.is_relative_to(build)))
        with tempfile.TemporaryDirectory(dir=build,prefix='asset constants ') as tmp:
            dep=Path(tmp)/'headers.d'
            cmd=[str(clang),'--target=armv5te-none-eabi','-E','-dM','-x','assembler-with-cpp','-DPM_ASM','-DSDK_ASM',
                 '-Werror=macro-redefined','-MD','-MF',str(dep),'-MT','constants']
            if profile=='battle':cmd+=['-D__ASM_PM_']
            for directory in includes:cmd+=['-I',str(directory)]
            text=''.join('#include '+json.dumps(str(p))+'\n' for p in headers)
            r=subprocess.run([*cmd,'-'],input=text,capture_output=True,text=True,check=True)
            for name in dependency_paths(dep.read_text()):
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
            target=include_path(data['header'], source, includes);headers.append(dict(name=data['header'],path=identity(target)))
            local_header(target)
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
    payload = (json.dumps(value, indent=2, sort_keys=True) + '\n').encode()
    digest = hashlib.sha256(payload).hexdigest()
    if expected and digest != expected:
        raise ValueError(f'Asset constants or include routes changed: expected {expected}, got {digest}')
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.suffix == '.gz':
        out.write_bytes(gzip.compress(payload, mtime=0))
    else:
        write_if_changed(out, payload.decode())
    if depfile:
        inputs.update(game / relative for relative in routes)
        publish_dependencies(depfile, out, inputs)
    print('Constant profiles:',{k:len(v) for k,v in profiles.items()},'routes:',len(routes),'source contracts:',len(fingerprints))

def plan_cli_catalogue():
    p = path_parser(__doc__, 'game', 'ntr', 'build', 'clang', 'output', optional=('depfile',))
    p.add_argument('--sha256')
    a = p.parse_args()
    plan_catalogue_generate(a.game.resolve(), a.ntr.resolve(), a.build.resolve(), a.clang.resolve(),
                            a.output.resolve(), expected=a.sha256, depfile=a.depfile)


def build_asset_batch_main():
    args = path_parser(__doc__, 'manifest', 'depfile').parse_args()
    plan = json.loads(args.manifest.read_text())
    recipe = {'script': build_heartgold_script_main, 'zone': build_zone_event_main}[plan['kind']]
    # One Make job runs a bounded group sequentially, preserving -j parallelism
    # without creating another thread pool or an independent scheduler.
    args.depfile.unlink(missing_ok=True)
    deps = []
    binaries = plan.get('binaries') or [str(Path(plan['output']) / (Path(p).stem + '.bin'))
                                        for p in plan['sources']]
    for source, binary in zip(plan['sources'], binaries, strict=True):
        stem = Path(source).stem
        command = ['--source', source]
        if plan['kind'] == 'script':
            command += ['--binary', binary, '--work-dir', plan['work']]
        else:
            command += ['--output-dir', plan['output']]
        recipe(command + plan['common'])
        deps.append(Path(plan['work']) / (stem + '.d'))
    # CMake accepts multiple output rules in one depfile. Keep each original
    # rule verbatim, including escaped paths and original assembler includes.
    args.depfile.write_text('\n'.join(dep.read_text() for dep in deps))


CPP_INCLUDE = re.compile(r'^\s*#\s*include\s+"([^"]+)"\s*$')
ASM_INCLUDE = re.compile(r'^\s*\.include\s+"([^"]+)"\s*$')


def run_tool(cmd, **kwargs):
    result = subprocess.run(cmd, text=True, capture_output=True, **kwargs)
    if result.returncode:
        command = ' '.join(map(str, cmd))
        raise RuntimeError(f'Command failed: {command}\n{result.stdout}\n{result.stderr}')
    return result.stdout


def normalize_initializers(assembly):
    """Remove only MWAS's redundant zero after expanding C constants."""
    pattern = re.compile(
        r"(?m)^([ \t]*InitScriptEntry_On(?:Resume|Transition)[ \t]+)([^\r\n]*)$"
    )

    def normalize(match):
        arguments = match.group(2).split(",")
        if len(arguments) == 1:
            return match.group(0)
        if len(arguments) != 2 or not arguments[0].strip() or arguments[1].strip() != "0":
            raise ValueError("Unsupported initialization macro arguments: " + match.group(0))
        return match.group(1) + arguments[0].rstrip()

    assembly = pattern.sub(normalize, assembly)
    # MWAS permits `.equ name value`; LLVM requires the separating comma.
    return re.sub(r'(?m)^(\s*\.equ\s+\w+)\s+([^,\r\n]+)$', r'\1, \2', assembly)


def include_path(name, source, includes):
    for directory in (source.parent, *includes):
        path = directory / name
        if path.is_file():
            return path.resolve()
    raise ValueError(f"{source.name}: missing include {name}")


def script_includes(game, sdk, generated):
    return [game, game / 'include', game / 'files', game / 'asm', game / 'asm/include',
            game / 'lib/include', game / 'lib/NitroSDK/include', sdk / 'include',
            generated, generated / 'msgdata']


def script_input(source, include_dirs):
    from assembly import remove_comment
    headers = []
    expanded_files = set()

    def expand(path, stack=()):
        path = path.resolve()
        if path in stack:
            raise ValueError(f"Recursive assembly include: {path}")

        expanded_files.add(path)
        result = []

        for original in path.read_text().splitlines(keepends=True):
            line = remove_comment(original)
            stripped = line.strip()

            if stripped == ".option alignment off":
                # MWAS-specific. Binary layout is checked after assembly.
                continue

            asm = ASM_INCLUDE.fullmatch(stripped)
            match = asm or CPP_INCLUDE.fullmatch(stripped)
            if match:
                dependency = include_path(match[1], path, include_dirs)
                if asm or dependency.suffix == ".inc":
                    # Preserve assembly macros and preprocessor definitions.
                    result.append(expand(dependency, (*stack, path)))
                elif dependency.suffix in (".h", ".naix"):
                    if dependency not in headers:
                        headers.append(dependency)
                else:
                    raise ValueError(f"Unknown include type: {dependency}")
                continue

            if stripped.startswith(("#include", ".include")):
                raise ValueError(
                    f"Unsupported include syntax in {path}: {stripped}"
                )

            result.append(line)

        return "".join(result)

    return expand(source), headers, expanded_files


def zone_input(source, args, work):
    assembly = work / f'{source.stem}.s'
    run_tool([args.jsonproc, source, args.template, assembly])
    lines, headers = [], []
    for line in assembly.read_text().splitlines(keepends=True):
        match = CPP_INCLUDE.fullmatch(line.strip())
        if match:
            headers.append(match[1])
        elif line.lstrip().startswith('#include'):
            raise ValueError(f'{source.name}: unsupported include directive')
        else:
            lines.append(line)
    if not headers:
        raise ValueError(f'{source.name}: no original header includes found')
    return ''.join(lines), headers, {source, args.template}


def asset_arguments(*options, argv=None):
    parser = argparse.ArgumentParser()
    for key in ('source', 'game', *options):
        parser.add_argument('--' + key, type=str if key in ('jsonproc', 'sha1') else Path, required=True)
    for key in ('clang', 'objcopy', 'readelf'):
        parser.add_argument('--' + key, required=True)
    return parser.parse_args(argv)


def extract_data(args, obj, binary, *, script=False):
    inspection = run_tool([args.readelf, '-r', '-SW', obj])
    allowed = ('.data', '.rodata') if script else None
    _, _, payload = arm_section(obj, inspection, allowed, 'PROGBITS')
    run_tool([args.objcopy, '-O', 'binary', obj, binary])
    if binary.read_bytes() != payload:
        raise ValueError(f'{args.source.name}: extracted binary differs from its ARM data section')
    return len(payload)


def assemble_member(args, work, binary, *, script):
    source, game, sdk = (p.resolve() for p in (args.source, args.game, args.libntr))
    work.mkdir(parents=True, exist_ok=True)
    binary.parent.mkdir(parents=True, exist_ok=True)
    obj = work / f'{source.stem}.o'
    dep = work / f'{source.stem}.d'
    for path in (binary, obj, dep):
        path.unlink(missing_ok=True)
    if script:
        includes = script_includes(game, sdk, args.generated_files)
        text, headers, expanded = script_input(source, includes)
    else:
        includes = [sdk / 'include', game / 'lib/include', game / 'lib/NitroSDK/include',
                    game / 'include', game / 'asm/include', game / 'files', game / 'asm']
        text, headers, expanded = zone_input(source, args, work)
    command = [args.clang, '-E', '-P', '-x', 'assembler-with-cpp', '-DPM_ASM', '-DSDK_ASM',
               '-MMD', '-MF', dep, '-MQ', binary]
    for flag, values in (('-I', includes), ('-imacros', headers)):
        for item in values:
            command.extend((flag, item))
    try:
        data = run_tool([*command, '-'], input=text)
        if script:
            data = normalize_initializers(data)
        run_tool([args.clang, '--target=armv5te-none-eabi', '-x', 'assembler', '-c', '-o', obj, '-'], input=data)
        size = extract_data(args, obj, binary, script=script)
        if not script:
            event = json.loads(source.read_text())
            widths = {'bgs': 20, 'objects': 32, 'warps': 12, 'coords': 16}
            expected = 16 + sum(width * len(event.get(name) or []) for name, width in widths.items())
            if size != expected:
                raise ValueError(f'{source.name}: expected {expected} event bytes, got {size}')
        from compilation import dependency_rule
        with dep.open('a') as stream:
            for path in sorted(expanded):
                stream.write('\n' + dependency_rule(binary, [path]))
    except Exception:
        binary.unlink(missing_ok=True)
        dep.unlink(missing_ok=True)
        raise
    print(f'{source.name}: {size} bytes, no relocations')


def build_heartgold_script_main(argv=None):
    args = asset_arguments('binary', 'work-dir', 'libntr', 'generated-files', argv=argv)
    assemble_member(args, args.work_dir.resolve(), args.binary.resolve(), script=True)


def build_zone_event_main(argv=None):
    args = asset_arguments('template', 'output-dir', 'libntr', 'jsonproc', argv=argv)
    assemble_member(args, args.output_dir, args.output_dir / f'{args.source.stem}.bin', script=False)


def build_heartgold_json_binary_main():
    args = asset_arguments('template', 'output', 'work-dir', 'jsonproc', 'sha1')
    args.work_dir.mkdir(parents=True, exist_ok=True)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.unlink(missing_ok=True)
    base = args.work_dir / args.output.name
    generated, normalized, obj, extracted = (base.with_name(base.name + ext)
                                             for ext in ('.generated.s', '.arm.s', '.o', '.bin'))
    run_tool([args.jsonproc, args.source, args.template, generated])
    # ARM Clang treats @ as the start of a comment.
    text, count = re.subn(r'(?m)^(\s*\.type\s+[^,\n]+,)\s*@object\b', r'\1%object', generated.read_text())
    print(f'Normalized {count} ARM symbol-type directives')
    normalized.write_text(text)
    run_tool([args.clang, '--target=armv5te-none-eabi', '-x', 'assembler-with-cpp', '-c',
              '-I', args.game / 'include', '-I', args.game / 'lib/include', '-I', args.game / 'lib/NitroSDK/include',
              '-DPM_ASM', normalized, '-o', obj])
    size = extract_data(args, obj, extracted)
    data = extracted.read_bytes()
    digest = hashlib.sha1(data).hexdigest()
    if digest != args.sha1.lower():
        raise ValueError(f'{args.output.name}: SHA-1 mismatch: actual={digest}, expected={args.sha1}')
    args.output.write_bytes(data)
    print(f'Verified {args.output}: {size} bytes, SHA-1 {digest}')


# These are game text opcodes or naming-screen buttons, never character slots.
RESERVED = {0, 0x25bc, 0x25bd, 0xe000, 0xf0fd, 0xf100, 0xfffe, 0xffff,
            *range(0xd001, 0xd005), *range(0xe001, 0xe009), *range(0xd800, 0xdc00)}


def unicode_tables(charmap):
    decode = [0] * 65536
    for line in Path(charmap).read_text().splitlines():
        if '=' not in line: continue
        key, value = line.split('=', 1)
        try: key = int(key, 16)
        except ValueError: continue
        if key < 0xd000 and len(value) == 1:
            decode[key] = ord(value)
    # Generation IV's Korean table starts with an empty entry; the pinned
    # charmap's first row and compatibility-jamo row have reconstruction errors.
    # Reference: PKHeX StringConverter4Util.TableKOR (standard game encoding).
    decode[0x400] = 0
    for i, char in enumerate('가각간갇갈갉갊감갑값갓갔강갖갗', 0x401): decode[i] = ord(char)
    for i, char in enumerate('ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎㅏㅐㅑㅒㅓㅔㅕㅖㅗㅛㅜㅠㅡㅣ', 0xd31): decode[i] = ord(char)
    encode = [0] * 65536
    for code, cp in enumerate(decode):
        if cp and code not in RESERVED and not encode[cp]: encode[cp] = code
    available = iter(code for code in range(0xd66, 65534) if code not in RESERVED)
    for cp in range(0x20, 0xfffe):
        if encode[cp] or 0x7f <= cp < 0xa0 or 0xd800 <= cp <= 0xdfff or 0xfdd0 <= cp <= 0xfdef:
            continue
        code = next(available)
        decode[code], encode[cp] = cp, code
    return decode, encode


def unicode_header(charmap):
    decode, encode = unicode_tables(charmap)
    chunks = ['/* Generated deterministic native codec, no runtime registry. */\n']
    for name, kind, values in (('HG_GameUnicode', 'uint32_t', decode), ('HG_UnicodeGame', 'uint16_t', encode)):
        chunks.append(f'static const {kind} {name}[65536] = {{\n')
        chunks.extend(','.join(str(v) for v in values[i:i+32]) + ',\n' for i in range(0,65536,32))
        chunks.append('};\n')
    return ''.join(chunks)


def transform_main(kind):
    parser=argparse.ArgumentParser(description='Deterministic asset text and binary transforms')
    parser.add_argument('--input',type=Path,required=True)
    parser.add_argument('--output', type=Path, required=kind == 'unicode_map')
    args = parser.parse_args()
    output = args.output or args.input
    if kind == 'unicode_map':
        return write_if_changed(output, unicode_header(args.input))
    data = args.input.read_bytes()
    if kind=='embed_metal':
        data=('/* Generated Metal library. */\n#pragma once\nstatic const unsigned char hg_metal_library[] = {'+
              ''.join('0x%02x,'%b for b in data)+'};\n').encode()
    elif kind=='escape_gmm':data=data.replace(b'&',b'&amp;')
    elif kind=='neutral_naix':data=data.replace(b'_gold',b'')
    else:raise ValueError('Unknown asset transform: '+kind)
    write_if_changed(output, data)


if __name__ == "__main__":
    from source_cartridge import cli_validate_heartgold_encounters
    dispatch('asset_manifest',
             asset_manifest=main,
             plan=plan_main,
             catalogue=plan_cli_catalogue,
             build_asset_batch=build_asset_batch_main,
             build_heartgold_script=build_heartgold_script_main,
             build_zone_event=build_zone_event_main,
             build_heartgold_json_binary=build_heartgold_json_binary_main,
             validate_heartgold_encounters=cli_validate_heartgold_encounters,
             unicode_map=lambda: transform_main("unicode_map"),
             embed_metal=lambda: transform_main("embed_metal"),
             escape_gmm=lambda: transform_main("escape_gmm"),
             neutral_naix=lambda: transform_main("neutral_naix"))
