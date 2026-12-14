"""Read the inspected subset of original archive Make manifests, never run Make.

The plan feeds existing CMake resource commands and Nintendo's original packers.
Unknown expressions, changed recipes, and missing original inputs are errors.
"""
import argparse
import glob
import hashlib
import json
from pathlib import Path
import re

# Manifest selection, not resource indices. Full hashes guard recipe semantics.
ARCHIVES = {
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
    def __init__(self, root, text, *, resolve_root=Path.resolve):
        self.root = resolve_root(root)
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


def plan(root, relative, *, resolve_root=Path.resolve):
    manifest_path, selector, digest, members_digest = ARCHIVES[relative]
    text = checked(root / manifest_path, digest)
    rules = checked(root / 'graphics_files_rules.mk', RULES_SHA256)
    manifest = Manifest(root, text,resolve_root=resolve_root)
    members = manifest.members(selector)
    aliases = {}
    # Original versioned archives may publish a selected binary under a neutral
    # member name. Stage a copy instead of creating the original in-tree symlink.
    for original, directory, neutral in re.findall(r'ln -sf (\S+) \$\((\w+)\)/(\S+)', text):
        original = manifest.expand(original)
        if resolve_root(root / manifest.expand('$(' + directory + ')')) != root / 'files' / relative:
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
        return found[0] if found else (['-nopad'] if variable == 'LZ_FLAGS' else [])

    def resource(name):
        if name in steps:
            return
        original = source / aliases.get(name, name)
        if original.is_file():
            step = {'name': name, 'kind': 'copy', 'input': str(original), 'flags': []}
        elif name.endswith('.lz'):
            raw = name[:-3]
            resource(raw)
            step = {'name': name, 'kind': 'gfx', 'input': raw, 'flags': flags(name, 'LZ_FLAGS'), 'generated': True}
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--cmake', type=Path)
    args = parser.parse_args()
    roots={}
    def resolve_root(path):
        if path not in roots:
            resolved=path.resolve();roots[path]=resolved;roots[resolved]=resolved
        return roots[path]
    root=resolve_root(args.root)
    plans = [plan(root, relative,resolve_root=resolve_root) for relative in ARCHIVES]
    if args.cmake:
        # CMake parses each small step once, instead of reparsing every step's
        # entire archive for each array lookup. JSON remains the audit format.
        def quote(value):
            delimiter = '='
            while ']' + delimiter + ']' in value:
                delimiter += '='
            return '[' + delimiter + '[' + value + ']' + delimiter + ']'
        lines = ['# Generated original asset plan; no conversion happens here.',
                 'set(hg_archive_count '+str(len(plans))+')']
        for a, item in enumerate(plans):
            header = {k:v for k,v in item.items() if k not in ('steps','members')}
            lines.append('set(hg_manifest_header_'+str(a)+' '+quote(json.dumps(header))+')')
            lines.append('set(hg_manifest_step_count_'+str(a)+' '+str(len(item['steps']))+')')
            lines.append('set(hg_manifest_members_'+str(a)+' '+
                         ' '.join(quote(name) for name in item['members'])+')')
            for i, step in enumerate(item['steps']):
                lines.append('set(hg_manifest_step_'+str(a)+'_'+str(i)+' '+quote(json.dumps(step))+')')
        text = '\n'.join(lines)+'\n'
        args.cmake.parent.mkdir(parents=True, exist_ok=True)
        if not args.cmake.exists() or args.cmake.read_text() != text:
            args.cmake.write_text(text)
    print(json.dumps(plans))

def cli_asset_manifest():
    main()




def build_asset_batch_main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', required=True, type=Path)
    parser.add_argument('--depfile', required=True, type=Path)
    args = parser.parse_args()
    plan = json.loads(args.manifest.read_text())
    recipe = {'script': globals()['build_heartgold_script_main'], 'zone': globals()['build_zone_event_main']}[plan['kind']]
    # One Make job runs a bounded group sequentially, preserving -j parallelism
    # without creating another thread pool or an independent scheduler.
    args.depfile.unlink(missing_ok=True)
    deps = []
    for source in plan['sources']:
        stem = Path(source).stem
        command = ['--source', source]
        if plan['kind'] == 'script':
            command += ['--binary', str(Path(plan['output']) / (stem + '.bin')),
                        '--work-dir', plan['work']]
        else:
            command += ['--output-dir', plan['output']]
        recipe(command + plan['common'])
        deps.append(Path(plan['work']) / (stem + '.d'))
    # CMake accepts multiple output rules in one depfile. Keep each original
    # rule verbatim, including escaped paths and original assembler includes.
    args.depfile.write_text('\n'.join(dep.read_text() for dep in deps))

def cli_build_asset_batch():
    build_asset_batch_main()



import subprocess

build_heartgold_script_CPP_INCLUDE = re.compile(r'^\s*#\s*include\s+"([^"]+)"\s*$')
build_heartgold_script_ASM_INCLUDE = re.compile(r'^\s*\.include\s+"([^"]+)"\s*$')


def build_heartgold_script_run(cmd, **kwargs):
    result = subprocess.run(
        cmd, text=True, capture_output=True, **kwargs
    )
    if result.returncode:
        raise RuntimeError(
            f"Command failed: {' '.join(map(str, cmd))}\n"
            f"{result.stdout}\n{result.stderr}"
        )
    return result.stdout


def build_heartgold_script_remove_comment(line):
    quote = None
    escaped = False
    for pos, char in enumerate(line):
        if escaped:
            escaped = False
        elif char == "\\" and quote:
            escaped = True
        elif char in ("'", '"'):
            if quote == char:
                quote = None
            elif quote is None:
                quote = char
        elif char == ";" and quote is None:
            return line[:pos] + "\n"
    return line


def build_heartgold_script_normalize_initializers(assembly):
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


def build_heartgold_script_depfile_escape(path):
    """Quote a literal filename for Make/CMake depfiles."""
    return (str(path).replace("\\", "\\\\").replace("$", "$$")
            .replace("#", "\\#").replace(" ", "\\ ").replace("\t", "\\\t"))


def build_heartgold_script_main(argv=None):
    p = argparse.ArgumentParser()
    for name in (
        "source", "binary", "work-dir", "game", "libntr",
        "generated-files", "clang", "objcopy", "readelf"
    ):
        p.add_argument("--" + name, required=True)
    a = p.parse_args(argv)

    source = Path(a.source).resolve()
    game = Path(a.game).resolve()
    libntr = Path(a.libntr).resolve()
    binary = Path(a.binary).resolve()
    work = Path(a.work_dir).resolve()

    work.mkdir(parents=True, exist_ok=True)
    binary.parent.mkdir(parents=True, exist_ok=True)

    obj = work / f"{source.stem}.o"
    dep = work / f"{source.stem}.d"

    binary.unlink(missing_ok=True)
    obj.unlink(missing_ok=True)

    include_dirs = [
        game,
        game / "include",
        game / "files",
        game / "asm",
        game / "asm/include",
        game / "lib/include",
        game / "lib/NitroSDK/include",
        libntr / "include",
        Path(a.generated_files),
        Path(a.generated_files) / "msgdata",
    ]

    headers = []
    expanded_files = set()

    def resolve(name, parent):
        for directory in (parent, *include_dirs):
            candidate = directory / name
            if candidate.is_file():
                return candidate.resolve()
        raise ValueError(f"{source.name}: missing include {name}")

    def expand(path, stack=()):
        path = path.resolve()
        if path in stack:
            raise ValueError(f"Recursive assembly include: {path}")

        expanded_files.add(path)
        result = []

        for original in path.read_text().splitlines(keepends=True):
            line = build_heartgold_script_remove_comment(original)
            stripped = line.strip()

            if stripped == ".option alignment off":
                # MWAS-specific. Binary layout is checked after assembly.
                continue

            m = build_heartgold_script_ASM_INCLUDE.fullmatch(stripped)
            if m:
                result.append(expand(
                    resolve(m.group(1), path.parent),
                    (*stack, path),
                ))
                continue

            m = build_heartgold_script_CPP_INCLUDE.fullmatch(stripped)
            if m:
                dependency = resolve(m.group(1), path.parent)
                if dependency.suffix == ".inc":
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

    assembly = expand(source)

    cpp = [
        a.clang, "-E", "-P",
        "-x", "assembler-with-cpp",
        "-DPM_ASM", "-DSDK_ASM",
        "-MMD", "-MF", str(dep),
        "-MQ", str(binary),
    ]

    for directory in include_dirs:
        cpp.extend(["-I", str(directory)])

    for header in headers:
        cpp.extend(["-imacros", str(header)])

    preprocessed = build_heartgold_script_run(cpp + ["-"], input=assembly)

    preprocessed = build_heartgold_script_normalize_initializers(preprocessed)

    build_heartgold_script_run([
        a.clang, "--target=armv5te-none-eabi",
        "-x", "assembler", "-c",
        "-o", str(obj), "-"
    ], input=preprocessed)

    inspection = build_heartgold_script_run([a.readelf, "-r", "-SW", str(obj)])
    if "There are no relocations in this file." not in inspection:
        raise ValueError(
            f"{source.name}: unresolved relocations:\n{inspection}"
        )

    sections = {}
    for line in inspection.splitlines():
        m = re.search(
            r"\[\s*\d+\]\s+(\.\S+)\s+PROGBITS\s+"
            r"\S+\s+\S+\s+([0-9a-fA-F]+)\s+",
            line,
        )
        if m:
            sections[m.group(1)] = int(m.group(2), 16)

    if sections.get(".text", 0) != 0:
        raise ValueError(f"{source.name}: unexpected executable code")

    build_heartgold_script_run([a.objcopy, "-O", "binary", str(obj), str(binary)])

    size = binary.stat().st_size
    # Original field scripts use .rodata; original battle scripts use .data.
    data_sections = {name: length for name, length in sections.items() if length}
    if (len(data_sections) != 1 or not set(data_sections) <= {".rodata", ".data"}
            or not size or size != sum(data_sections.values())):
        binary.unlink(missing_ok=True)
        raise ValueError(
            f"{source.name}: binary size {size} differs from "
            f"original script data sections {data_sections}"
        )

    # Track original assembler includes in addition to the C header depfile.
    with dep.open("a") as f:
        for dependency in sorted(expanded_files):
            f.write(f"\n{build_heartgold_script_depfile_escape(binary)}: {build_heartgold_script_depfile_escape(dependency)}\n")

    print(f"{source.name}: {size} bytes, no relocations")

def cli_build_heartgold_script():
    build_heartgold_script_main()



import sys


build_zone_event_INCLUDE = re.compile(r'^\s*#\s*include\s+"([^"]+)"\s*$')


def build_zone_event_run(argv, **kwargs):
    result = subprocess.run(
        argv,
        text=True,
        capture_output=True,
        **kwargs,
    )
    if result.returncode:
        print(result.stdout, file=sys.stderr)
        print(result.stderr, file=sys.stderr)
        raise SystemExit(result.returncode)
    return result.stdout


def build_zone_event_main(argv=None):
    parser = argparse.ArgumentParser()
    for name in (
        "source", "template", "output_dir",
        "jsonproc", "clang", "objcopy", "readelf",
        "game", "libntr",
    ):
        parser.add_argument("--" + name.replace("_", "-"), required=True)

    args = parser.parse_args(argv)

    source = Path(args.source)
    template = Path(args.template)
    out = Path(args.output_dir)
    game = Path(args.game)
    libntr = Path(args.libntr)

    out.mkdir(parents=True, exist_ok=True)

    stem = source.stem
    asm = out / f"{stem}.s"
    obj = out / f"{stem}.o"
    binary = out / f"{stem}.bin"
    dep = out / f"{stem}.d"

    # Prevent a failed build from leaving a valid-looking binary.
    binary.unlink(missing_ok=True)

    # 1. Use HeartGold's original JSON processor and template.
    build_zone_event_run([
        args.jsonproc,
        str(source), str(template), str(asm),
    ])

    # 2. Preserve original headers as macro inputs.
    source_lines = []
    includes = []

    for line in asm.read_text().splitlines(keepends=True):
        match = build_zone_event_INCLUDE.fullmatch(line.strip())
        if match:
            includes.append(match.group(1))
        else:
            source_lines.append(line)

    if not includes:
        raise SystemExit(f"{stem}: no original header includes found")

    if any(
        line.lstrip().startswith("#include")
        for line in source_lines
    ):
        raise SystemExit(f"{stem}: unsupported include directive")

    paths = [
        libntr / "include",
        game / "lib/include",
        game / "lib/NitroSDK/include",
        game / "include",
        game / "asm/include",
        game / "files",
        game / "asm",
    ]

    cpp = [
        args.clang,
        "-E", "-P",
        "-x", "assembler-with-cpp",
        "-DPM_ASM",
        "-DSDK_ASM",
    ]

    for path in paths:
        cpp.extend(["-I", str(path)])

    for header in includes:
        cpp.extend(["-imacros", header])

    cpp.extend([
        "-MMD", "-MF", str(dep),
        "-MQ", str(binary),
    ])
    cpp.append("-")

    preprocessed = build_zone_event_run(
        cpp,
        input="".join(source_lines),
    )

    # 3. Assemble the original directives for ARMv5TE.
    build_zone_event_run([
        args.clang,
        "--target=armv5te-none-eabi",
        "-x", "assembler",
        "-c",
        "-o", str(obj),
        "-",
    ], input=preprocessed)

    # 4. Refuse to extract an object with unresolved relocations.
    relocations = build_zone_event_run([
        args.readelf, "-r", str(obj),
    ])

    if "There are no relocations in this file." not in relocations:
        raise SystemExit(
            f"{stem}: relocation-free ARM object not confirmed\n"
            + relocations
        )

    # 5. Extract the original game data, not machine code.
    build_zone_event_run([
        args.objcopy, "-O", "binary",
        str(obj), str(binary),
    ])

    # 6. Validate event record sizes against the original template.
    data = json.loads(source.read_text())

    expected = (
        16
        + 20 * len(data.get("bgs") or [])
        + 32 * len(data.get("objects") or [])
        + 12 * len(data.get("warps") or [])
        + 16 * len(data.get("coords") or [])
    )

    actual = binary.stat().st_size

    if actual != expected:
        binary.unlink(missing_ok=True)
        raise SystemExit(
            f"{stem}: wrong event size: "
            f"expected {expected}, got {actual}"
        )

def cli_build_zone_event():
    build_zone_event_main()





def build_heartgold_json_binary_run(args):
    subprocess.run(args, check=True)


def build_heartgold_json_binary_main():
    p = argparse.ArgumentParser()
    for name in (
        "jsonproc", "clang", "objcopy", "readelf",
        "source", "template", "output", "work-dir",
        "game", "sha1",
    ):
        p.add_argument("--" + name, required=True)
    a = p.parse_args()

    work = Path(a.work_dir)
    work.mkdir(parents=True, exist_ok=True)

    output = Path(a.output)
    output.parent.mkdir(parents=True, exist_ok=True)

    generated = work / (output.name + ".generated.s")
    normalized = work / (output.name + ".arm.s")
    obj = work / (output.name + ".o")
    extracted = work / (output.name + ".bin")

    output.unlink(missing_ok=True)

    build_heartgold_json_binary_run([a.jsonproc, a.source, a.template, str(generated)])

    source = generated.read_text()
    source, normalized_count = re.subn(
        r"(?m)^(\s*\.type\s+[^,\n]+,)\s*@object\b",
        r"\1%object",
        source,
    )
    print(f"Normalized {normalized_count} ARM symbol-type directives")
    normalized.write_text(source)

    game = Path(a.game)

    build_heartgold_json_binary_run([
        a.clang,
        "--target=armv5te-none-eabi",
        "-x", "assembler-with-cpp",
        "-c",
        "-I", str(game / "include"),
        "-I", str(game / "lib/include"),
        "-I", str(game / "lib/NitroSDK/include"),
        "-DPM_ASM",
        str(normalized),
        "-o", str(obj),
    ])

    result = subprocess.run(
        [a.readelf, "-r", str(obj)],
        check=True, capture_output=True, text=True,
    )

    if "There are no relocations in this file." not in result.stdout:
        raise RuntimeError(
            f"Unexpected relocations in {obj}:\\n{result.stdout}"
        )

    build_heartgold_json_binary_run([a.objcopy, "-O", "binary", str(obj), str(extracted)])

    data = extracted.read_bytes()
    digest = hashlib.sha1(data).hexdigest()

    if digest != a.sha1.lower():
        raise RuntimeError(
            f"{output.name}: SHA-1 mismatch: "
            f"actual={digest}, expected={a.sha1}"
        )

    output.write_bytes(data)
    print(f"Verified {output}: {len(data)} bytes, SHA-1 {digest}")

def cli_build_heartgold_json_binary():
    build_heartgold_json_binary_main()


import struct

validate_heartgold_encounters_RECORD_SIZE = 0xC4
validate_heartgold_encounters_SLOT_GROUPS = (
    ("surf", "surfSlots", 0x64, 5),
    ("rock_smash", "rockSmashSlots", 0x78, 2),
    ("old_rod", "oldRodSlots", 0x80, 5),
    ("good_rod", "goodRodSlots", 0x94, 5),
    ("super_rod", "superRodSlots", 0xA8, 5),
)


def validate_heartgold_encounters_require(condition, detail):
    if not condition:
        raise ValueError(detail)


def validate_heartgold_encounters_species_definitions(path):
    values = {}
    for line in path.read_text().splitlines():
        match = re.match(r"\s*#define\s+(SPECIES_[A-Za-z0-9_]+)\s+([^\s/]+)", line)
        if match:
            values[match.group(1)] = match.group(2)
    return values


def validate_heartgold_encounters_number(value, version, symbols=None, stack=()):
    if isinstance(value, dict):
        return validate_heartgold_encounters_number(value[version], version, symbols, stack)
    if isinstance(value, int):
        return value
    validate_heartgold_encounters_require(isinstance(value, str), f"Unsupported constant: {value!r}")
    value = value.strip().strip("()")
    try:
        return int(value.rstrip("uUlL"), 0)
    except ValueError:
        pass
    validate_heartgold_encounters_require(symbols is not None and value in symbols, f"Unknown species constant: {value}")
    validate_heartgold_encounters_require(value not in stack, f"Circular species constant: {value}")
    return validate_heartgold_encounters_number(symbols[value], version, symbols, stack + (value,))


def validate_heartgold_encounters_checked_pack(buf, fmt, pos, values, description):
    values = list(values)
    try:
        struct.pack_into(fmt, buf, pos, *values)
    except (struct.error, OverflowError) as exc:
        raise ValueError(f"{description} cannot fit in record: {values}") from exc


def validate_heartgold_encounters_expected_record(enc, version, symbols):
    buf = bytearray(validate_heartgold_encounters_RECORD_SIZE)
    sources = [enc["land"], enc["surf"], enc["rock_smash"],
               enc["fishing"]["old_rod"], enc["fishing"]["good_rod"],
               enc["fishing"]["super_rod"]]
    validate_heartgold_encounters_checked_pack(buf, "<6B", 0, (validate_heartgold_encounters_number(src["rate"], version) for src in sources), "rates")

    land = enc["land"]["mons"]
    validate_heartgold_encounters_require(len(land) <= 12, "Too many land slots")
    for idx, mon in enumerate(land):
        validate_heartgold_encounters_checked_pack(buf, "<B", 0x08 + idx, [validate_heartgold_encounters_number(mon["level"], version)], "land level")
        for offset, time in ((0x14, "morn"), (0x2C, "day"), (0x44, "nite")):
            species = validate_heartgold_encounters_number(mon["species"][time], version, symbols)
            validate_heartgold_encounters_checked_pack(buf, "<H", offset + 2 * idx, [species], f"land {time}")

    for key, start in (("hoenn", 0x5C), ("sinnoh", 0x60)):
        values = enc[key]
        validate_heartgold_encounters_require(len(values) <= 2, f"Too many {key} sound slots")
        for idx, val in enumerate(values):
            validate_heartgold_encounters_checked_pack(buf, "<H", start + 2 * idx,
                         [validate_heartgold_encounters_number(val, version, symbols)], f"{key} sound")

    for key, _, start, limit in validate_heartgold_encounters_SLOT_GROUPS:
        source = enc["fishing"][key] if key.endswith("rod") else enc[key]
        mons = source["mons"]
        validate_heartgold_encounters_require(len(mons) <= limit, f"Too many {key} encounter slots")
        for idx, mon in enumerate(mons):
            validate_heartgold_encounters_checked_pack(buf, "<BBH", start + 4 * idx,
                         (validate_heartgold_encounters_number(mon["level"]["min"], version),
                          validate_heartgold_encounters_number(mon["level"]["max"], version),
                          validate_heartgold_encounters_number(mon["species"], version, symbols)), key)

    for key, pos in (("landSwarm", 0xBC), ("surfSwarm", 0xBE),
                     ("nightFish", 0xC0), ("fishSwarm", 0xC2)):
        if key in enc:
            validate_heartgold_encounters_checked_pack(buf, "<H", pos,
                         [validate_heartgold_encounters_number(enc[key], version, symbols)], key)
    return bytes(buf)


def validate_heartgold_encounters_read_narc(path):
    data = path.read_bytes()
    validate_heartgold_encounters_require(len(data) >= 16, "Truncated NARC header")
    magic, bom, version, length, header_size, num_sections = struct.unpack_from("<4sHHIHH", data)
    validate_heartgold_encounters_require((magic, bom, version, length, header_size, num_sections)
            == (b"NARC", 0xFFFE, 0x0100, len(data), 16, 3),
            "Invalid NARC header, version, size, or section count")

    sections = []
    pos = header_size
    for expected in (b"BTAF", b"BTNF", b"GMIF"):
        validate_heartgold_encounters_require(pos + 8 <= len(data), f"Missing {expected!r} chunk")
        ident, size = struct.unpack_from("<4sI", data, pos)
        validate_heartgold_encounters_require(ident == expected and size >= 8 and pos + size <= len(data),
                f"Invalid {expected!r} chunk")
        sections.append((pos, size))
        pos += size
    validate_heartgold_encounters_require(pos == len(data), "Unexpected trailing bytes after NARC chunks")
    (fat_pos, fat_size), (_, fnt_size), (fimg_pos, fimg_size) = sections
    validate_heartgold_encounters_require(fat_size >= 12, "Truncated FAT")
    count, reserved = struct.unpack_from("<HH", data, fat_pos + 8)
    validate_heartgold_encounters_require(reserved == 0 and fat_size == 12 + 8 * count, "Invalid FAT member count")
    validate_heartgold_encounters_require(fnt_size == 16, "Unexpected NARC filename table structure")
    payload = data[fimg_pos + 8:fimg_pos + fimg_size]
    entries = []
    prev = 0
    for idx in range(count):
        start, end = struct.unpack_from("<II", data, fat_pos + 12 + 8 * idx)
        validate_heartgold_encounters_require(start == prev and end - start == validate_heartgold_encounters_RECORD_SIZE and end <= len(payload),
                f"FAT[{idx}] offset or record size incorrect: {start}:{end}")
        entries.append(payload[start:end])
        prev = (end + 3) & ~3
    validate_heartgold_encounters_require(prev == len(payload), "Unexpected payload size or padding")
    return entries


def validate_heartgold_encounters_verify_indices(path, stem, count, header_path, map_headers_path):
    text = path.read_text()
    pattern = rf"^\s*(?:#define\s+)?NARC_{stem}_{stem}_(\d{{8}})\s+(?:=\s*)?(\d+)\s*,?\s*$"
    indices = [(int(name), int(value)) for name, value in re.findall(pattern, text, re.MULTILINE)]
    validate_heartgold_encounters_require(indices == [(i, i) for i in range(count)],
            f"{stem}.naix does not enumerate members in source order")

    header = header_path.read_text()
    defs = re.findall(r"#define\s+(ENCDATA_[A-Za-z0-9_]+)\s+ENCDATA\(_(\d{8})\)", header)
    validate_heartgold_encounters_require([(name, int(idx)) for name, idx in defs] == [(name, i) for i, (name, _) in enumerate(defs)],
            "Encounter bank index definitions are out of order")
    validate_heartgold_encounters_require(len(defs) >= count,
            f"Encounter bank header has {len(defs)} entries, JSON has {count}")
    names = {name for name, _ in defs}
    referenced = set(re.findall(r"wildEncounterBank\s*=\s*(ENCDATA_[A-Za-z0-9_]+)",
                                map_headers_path.read_text()))
    # The original header declares UNUSED_142 beyond the 142 source records.
    # It must remain unused; do not fabricate a record to satisfy that declaration.
    for name, idx in defs[count:]:
        validate_heartgold_encounters_require(name.startswith("ENCDATA_UNUSED_") and name not in referenced,
                f"Out-of-range encounter bank is not unused: {name} = {idx}")
    validate_heartgold_encounters_require(referenced <= names | {"ENCDATA_NA"},
            f"Undefined wild encounter banks: {sorted(referenced - names - {'ENCDATA_NA'})}")
    return len(referenced)


def validate_heartgold_encounters_run(args):
    source = json.loads(args.json.read_text())["encounters"]
    symbols = validate_heartgold_encounters_species_definitions(args.species)
    entries = validate_heartgold_encounters_read_narc(args.narc)
    validate_heartgold_encounters_require(len(entries) == len(source),
            f"Archive has {len(entries)} members, JSON has {len(source)}")
    variant = "HEARTGOLD" if args.variant == "ENC_HEARTGOLD" else "SOULSILVER"
    stem = "g_enc_data" if variant == "HEARTGOLD" else "s_enc_data"
    refs = validate_heartgold_encounters_verify_indices(args.naix, stem, len(source), args.encounter_header, args.map_headers)
    for idx, (actual, enc) in enumerate(zip(entries, source)):
        expected = validate_heartgold_encounters_expected_record(enc, variant, symbols)
        if actual != expected:
            offset = next(i for i, (a, b) in enumerate(zip(actual, expected)) if a != b)
            raise ValueError(f"{variant} member {idx} ({enc['map']}): "
                             f"byte {offset:#04x}: actual {actual[offset]:#04x}, "
                             f"JSON expects {expected[offset]:#04x}")
    print(f"PASS {variant}: {len(entries)} original-order members × "
          f"{validate_heartgold_encounters_RECORD_SIZE} bytes; {refs} distinct mapped encounter bank references; "
          "all record bytes match JSON")

def cli_validate_heartgold_encounters():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("json", "species", "encounter-header", "map-headers", "narc", "naix"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--variant", choices=("ENC_HEARTGOLD", "ENC_SOULSILVER"), required=True)
    options = parser.parse_args()
    try:
        validate_heartgold_encounters_run(options)
    except (OSError, KeyError, ValueError, IndexError) as error:
        parser.exit(1, f"FAIL encounter validation: {error}\n")




def transform_main(kind):
    parser=argparse.ArgumentParser(description='Deterministic asset text and binary transforms')
    parser.add_argument('--input',type=Path,required=True)
    parser.add_argument('--output',type=Path)
    args=parser.parse_args()
    data=args.input.read_bytes()
    output=args.output or args.input
    if kind=='embed_metal':
        data=('/* Generated Metal library. */\n#pragma once\nstatic const unsigned char hg_metal_library[] = {'+
              ''.join('0x%02x,'%b for b in data)+'};\n').encode()
    elif kind=='escape_gmm':data=data.replace(b'&',b'&amp;')
    elif kind=='neutral_naix':data=data.replace(b'_gold',b'')
    else:raise ValueError('Unknown asset transform: '+kind)
    output.parent.mkdir(parents=True,exist_ok=True)
    output.write_bytes(data)


if __name__ == "__main__":
    import sys
    tasks = {'asset_manifest': 'cli_asset_manifest', 'build_asset_batch': 'cli_build_asset_batch', 'build_heartgold_script': 'cli_build_heartgold_script', 'build_zone_event': 'cli_build_zone_event', 'build_heartgold_json_binary': 'cli_build_heartgold_json_binary', 'validate_heartgold_encounters': 'cli_validate_heartgold_encounters'}
    if len(sys.argv)>2 and sys.argv[1]=="--task":
        task=sys.argv[2]
        del sys.argv[1:3]
    else:
        task='asset_manifest'
    if task in ("embed_metal","escape_gmm","neutral_naix"):transform_main(task)
    else:globals()[tasks[task]]()
