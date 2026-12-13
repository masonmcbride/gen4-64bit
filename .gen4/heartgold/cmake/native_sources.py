"""Guarded source patches, reusable SDK adaptations and batch publication.

Pinned game inputs use source-derived line edits with complete input/output
hashes. Unknown sources and changed dependencies fail before publication.
"""
import hashlib
from pathlib import Path
import re
import argparse
import sys
import json
import time
import importlib.util
from functools import lru_cache
sys.path.insert(0, str(Path(__file__).resolve().parent))
from native_image_graph import read_catalogue

_source_catalogue = read_catalogue()
ARM_INLINE_OPERATIONS = _source_catalogue["adaptation_metadata"]['ARM_INLINE_OPERATIONS']
BATTLE_CALLBACK_HEADERS = tuple(_source_catalogue["adaptation_metadata"]['BATTLE_CALLBACK_HEADERS'])
COMPILER_BOUNDED_OPERATIONS = _source_catalogue["adaptation_metadata"]['COMPILER_BOUNDED_OPERATIONS']
COMPILER_OPERATIONS = _source_catalogue["adaptation_metadata"]['COMPILER_OPERATIONS']
COORDINATED_HEADER_ROUTES = _source_catalogue['header_routes']
COORDINATED_LOCAL_INCLUDES = _source_catalogue['local_includes']
COORDINATED_RUNTIME_INPUTS = _source_catalogue['runtime_inputs']
COORDINATED_SOURCES = _source_catalogue['source_edits']
ELF_OPEN = _source_catalogue["adaptation_metadata"]['ELF_OPEN']
GUEST32_PRISTINE_COMPAT = tuple(_source_catalogue["adaptation_metadata"]['GUEST32_PRISTINE_COMPAT'])
HG_SPL_ARENA_OWNER = _source_catalogue["adaptation_metadata"]['HG_SPL_ARENA_OWNER']
HG_SPL_INIT_OWNER = _source_catalogue["adaptation_metadata"]['HG_SPL_INIT_OWNER']
LIBC_DECLARATIONS = _source_catalogue["adaptation_metadata"]['LIBC_DECLARATIONS']
MAIN_NATIVE_SOURCES = tuple(_source_catalogue["adaptation_metadata"]['MAIN_NATIVE_SOURCES'])
OVERLAY_NATIVE_SOURCES = tuple(_source_catalogue["adaptation_metadata"]['OVERLAY_NATIVE_SOURCES'])
PRINTF_DECLARATIONS = _source_catalogue["adaptation_metadata"]['PRINTF_DECLARATIONS']
PRISTINE_COMPAT = _source_catalogue['native_pristine_compat']
PRIVATE_FUNCTIONS = _source_catalogue["adaptation_metadata"]['PRIVATE_FUNCTIONS']
QSORT_DECLARATIONS = _source_catalogue["adaptation_metadata"]['QSORT_DECLARATIONS']
SINIT_CALLBACKS = _source_catalogue["adaptation_metadata"]['SINIT_CALLBACKS']
STORAGE = _source_catalogue["adaptation_metadata"]['STORAGE']
STORAGE_ALIASES = _source_catalogue["adaptation_metadata"]['STORAGE_ALIASES']


@lru_cache(maxsize=2048)
def _dependency_hash(path, identity):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def apply_patch_record(relative, text, record):
    """Validate a complete patch before applying ordered, nonoverlapping edits."""
    digest = lambda value: hashlib.sha256(value.encode()).hexdigest()
    if digest(text) != record['sha256']:
        raise ValueError('Native adaptation source drift: ' + relative)
    lines = text.splitlines(keepends=True)
    cursor, result = 0, []
    for start, count, replacement in record['edits']:
        if (type(start) is not int or type(count) is not int or start < cursor
                or count < 0 or start + count > len(lines) or not isinstance(replacement, str)):
            raise ValueError('Invalid native adaptation patch: ' + relative)
        result.extend(lines[cursor:start])
        result.append(replacement)
        cursor = start + count
    result.extend(lines[cursor:])
    output = ''.join(result)
    if digest(output) != record['output_sha256']:
        raise ValueError('Native adaptation output drift: ' + relative)
    return output


def adapt(relative, text, root):
    record = _source_catalogue['native_patches'].get(relative)
    if record is None:
        raise ValueError('No native adaptation is registered: ' + relative)
    for name, expected in record['inputs'].items():
        path = root / name
        state = path.stat()
        identity = (state.st_dev, state.st_ino, state.st_size, state.st_mtime_ns, state.st_ctime_ns)
        if _dependency_hash(path, identity) != expected:
            raise ValueError('Native adaptation dependency drift: ' + name)
    output = apply_patch_record(relative, text, record)
    if record.get('project_relative'):
        project = json.dumps(str(Path(__file__).resolve().parents[1]), ensure_ascii=False)[1:-1]
        output = output.replace('$PROJECT_ROOT', project)
    return output


def cli_patch():
    """Regenerate one reviewed recipe from original and edited source text."""
    import difflib
    import gzip
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--kind', choices=('native', 'sdk'), required=True)
    parser.add_argument('--name', required=True)
    parser.add_argument('--original', type=Path, required=True)
    parser.add_argument('--adapted', type=Path, required=True)
    parser.add_argument('--write', action='store_true')
    args = parser.parse_args()
    path = Path(__file__).parent / 'data/catalogue.json.gz'
    catalogue = json.loads(gzip.decompress(path.read_bytes()))
    section = catalogue[args.kind + '_patches']
    if args.name not in section:
        parser.error('Select an existing registered source or SDK mode')
    original, adapted = args.original.read_text(), args.adapted.read_text()
    if section[args.name].get('project_relative'):
        project = json.dumps(str(Path(__file__).resolve().parents[1]), ensure_ascii=False)[1:-1]
        adapted = adapted.replace(project, '$PROJECT_ROOT')
    before, after = original.splitlines(keepends=True), adapted.splitlines(keepends=True)
    edits = [[i, j-i, ''.join(after[a:b])] for op, i, j, a, b in
             difflib.SequenceMatcher(None, before, after, autojunk=False).get_opcodes()
             if op != 'equal']
    digest = lambda text: hashlib.sha256(text.encode()).hexdigest()
    record = dict(sha256=digest(original), output_sha256=digest(adapted), edits=edits,
                  inputs=section[args.name]['inputs'])
    if section[args.name].get('project_relative'):
        record['project_relative'] = True
    assert apply_patch_record(args.name, original, record) == adapted
    print(json.dumps(record, indent=2, ensure_ascii=False))
    if args.write:
        section[args.name] = record
        payload = json.dumps(catalogue, separators=(',', ':'), ensure_ascii=False).encode()
        pending = path.with_suffix('.pending')
        pending.write_bytes(gzip.compress(payload, mtime=0))
        pending.replace(path)


def sdk_main():
    parser = argparse.ArgumentParser(description='Apply one pinned SDK source patch')
    kinds = [name for name in _source_catalogue['sdk_patches'] if not name.startswith('palette-') and name != 'g2-reference']
    parser.add_argument('--kind', choices=kinds, required=True)
    parser.add_argument('--input', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--reference-output', type=Path)
    args = parser.parse_args()
    if args.input.resolve() == args.output.resolve():
        parser.error('Generated output must not overwrite source')
    if args.reference_output and args.kind != 'g2-frame':
        parser.error('Reference output requires g2-frame')
    source = args.input.read_text()
    write_if_changed(args.output, apply_patch_record(args.kind, source, _source_catalogue['sdk_patches'][args.kind]))
    if args.reference_output:
        write_if_changed(args.reference_output, apply_patch_record('g2-reference', source, _source_catalogue['sdk_patches']['g2-reference']))


def sdk_palette_main():
    kind, source, output, expected = sys.argv[1:]
    source, output = Path(source), Path(output)
    if source.resolve() == output.resolve():
        raise ValueError('Generated output must not overwrite source')
    text = source.read_text()
    if hashlib.sha256(text.encode()).hexdigest() != expected:
        raise ValueError('Original SDK palette source drift: ' + kind)
    record = _source_catalogue['sdk_patches']['palette-' + kind]
    write_if_changed(output, apply_patch_record(kind, text, record))

def cli_sdk():
    if len(sys.argv)>1 and sys.argv[1]=='palette':
        sys.argv.pop(1)
        sdk_palette_main()
    else:
        sdk_main()

def source_batch_digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def source_batch_publish_dependencies(depfile, stamp, inputs):
    """Publish the complete dynamic read set for Ninja and the output barrier."""
    if depfile is None and stamp is None:
        return
    if depfile is None or stamp is None:
        raise ValueError('stamp and depfile must be supplied together')
    stamp, depfile = Path(stamp), Path(depfile)
    stamp.parent.mkdir(parents=True, exist_ok=True)
    depfile.parent.mkdir(parents=True, exist_ok=True)
    def escape(path):
        # Ninja depfile syntax is Make-style: escape path metacharacters.
        return str(path).replace('\\', '\\\\').replace(' ', '\\ ').replace('#', '\\#').replace('$', '$$').replace(':', '\\:')
    contents = escape(stamp) + ': ' + ' '.join(escape(p) for p in sorted(map(str, inputs))) + '\n'
    # Write to a temporary file so a failure never publishes incomplete edges.
    temp = depfile.with_name(depfile.name + '.tmp')
    temp.write_text(contents)
    temp.replace(depfile)
    stamp.touch()

def source_batch_run(manifest, depfile=None, stamp=None):
    started = time.monotonic()
    manifest = Path(manifest).resolve()
    spec = json.loads(manifest.read_text())
    root, binary = Path(spec['root']).resolve(), Path(spec['binary']).resolve()
    receipt = binary / 'native-source-batch/receipt.json'
    jobs = spec['jobs']
    resolved={}
    def resolve(path):
        key=str(path)
        if key not in resolved:resolved[key]=Path(path).resolve()
        return resolved[key]
    sources=[resolve(j['input']) for j in jobs]
    outputs = [resolve(j['output']) for j in jobs]
    if len(set(outputs)) != len(outputs):
        raise ValueError('Native source outputs must have exactly one owner')
    for source, output in zip(sources, outputs):
        source.relative_to(root)
        if output.is_relative_to(root) or not output.is_relative_to(binary):
            raise ValueError('Native source output must belong to the binary directory')
    declared = {manifest, *(resolve(p) for p in spec['recipes'])}
    for job,source in zip(jobs,sources):
        declared.add(source)
        declared.update(resolve(p) for p in job.get('dependencies', []))
    previous = json.loads(receipt.read_text()) if receipt.exists() else None
    if (previous and set(previous['outputs']) == {str(p) for p in outputs}
            and declared <= {Path(p) for p in previous['inputs']}
            and all(Path(p).is_file() and source_batch_digest(p) == h
                    for p, h in previous['inputs'].items())
            and all(Path(p).is_file() and source_batch_digest(p) == h
                    for p, h in previous['outputs'].items())):
        source_batch_publish_dependencies(depfile, stamp, previous['inputs'])
        print(f'Native source preparation: {len(jobs)} outputs verified, 0 transformations '
              f'({time.monotonic()-started:.3f}s)')
        return

    # Record auxiliary original headers and recipe data actually read by the
    # guarded transformations. These are dependencies, never discovered jobs.
    reads = set(declared)
    active = True
    project = Path(__file__).resolve().parents[1]
    def observe(event, args):
        if active and event == 'open' and isinstance(args[0], (str, bytes)):
            path = Path(args[0].decode() if isinstance(args[0], bytes) else args[0]).resolve()
            if (path.suffix != '.pyc' and (path.is_relative_to(project) or path.is_relative_to(root))
                    and not path.is_relative_to(binary) and path.is_file()):
                reads.add(path)
    sys.addaudithook(observe)
    render_started=time.perf_counter()
    rendered = [globals()['render_resolved'](root, source, j['kind']) for j,source in zip(jobs,sources)]
    render_seconds=time.perf_counter()-render_started
    active = False
    # Validate the whole batch before publishing anything. Unchanged bytes keep
    # their timestamps, so a recipe edit does not recompile unrelated objects.
    hash_started=time.perf_counter()
    inputs = {str(p): source_batch_digest(p) for p in sorted(reads)}
    hash_seconds=time.perf_counter()-hash_started
    publish_started=time.perf_counter()
    for output, text in zip(outputs, rendered):
        globals()['write_if_changed'](output, text)
    record = {'inputs': inputs, 'outputs': {str(p): source_batch_digest(p) for p in outputs}}
    receipt.parent.mkdir(parents=True, exist_ok=True)
    temporary = receipt.with_suffix('.tmp')
    temporary.write_text(json.dumps(record, sort_keys=True) + '\n')
    temporary.replace(receipt)
    source_batch_publish_dependencies(depfile, stamp, inputs)
    (receipt.parent/'profile.json').write_text(json.dumps(dict(render_seconds=render_seconds,
        input_hash_seconds=hash_seconds,publication_seconds=time.perf_counter()-publish_started,
        total_seconds=time.monotonic()-started,jobs=len(jobs),unique_canonical_paths=len(resolved)))+'\n')
    print(f'Native source preparation: {len(jobs)} guarded transformations '
          f'({time.monotonic()-started:.3f}s)')

def cli_native_source_batch():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', required=True, type=Path)
    parser.add_argument('--depfile', type=Path)
    parser.add_argument('--stamp', type=Path)
    args = parser.parse_args()
    source_batch_run(args.manifest, args.depfile, args.stamp)

COORDINATED_ROUTED_HEADERS = frozenset(_source_catalogue['routed_headers'])

def coordinated_adapt(relative, text):
    record = COORDINATED_SOURCES[relative]
    if hashlib.sha256(text.encode()).hexdigest() != record['sha256']:
        raise ValueError('Coordinated source drift: ' + relative)
    lines = text.splitlines(keepends=True)
    boundary = len(lines)
    for line, delete, insert in reversed(record['edits']):
        if not (0 <= line <= line + delete <= boundary):
            raise ValueError('Coordinated fragment changed: ' + relative)
        lines[line:line + delete] = [insert]
        boundary = line
    result = ''.join(lines)
    if hashlib.sha256(result.encode()).hexdigest() != record['output_sha256']:
        raise ValueError('Coordinated fragment changed: ' + relative)
    return result

def coordinated_header_edits(relative, text):
    if relative not in COORDINATED_HEADER_ROUTES:
        return []
    local = COORDINATED_LOCAL_INCLUDES.get(relative, ())
    names = dict.fromkeys(re.findall(r'#include "([^\"]+)"', text))
    edits = [(f'#include "{name}"', f'#include <{name}>')
             for name in names if name in COORDINATED_ROUTED_HEADERS and name not in local]
    if relative == 'src/scrcmd_c.c':
        # Signed DS displacements must remain backward jumps on native pointers.
        edits += [
            ('ctx->script_ptr + offset_in_script', 'ctx->script_ptr + (s32)offset_in_script'),
            ('ctx->script_ptr + offset)', 'ctx->script_ptr + (s32)offset)'),
        ]
    return edits

def coordinated_runtime_source(relative, original):
    """One deterministic native output for each original MSL input."""
    import re
    if hashlib.sha256(original.encode()).hexdigest() != COORDINATED_RUNTIME_INPUTS[relative]:
        raise ValueError("MSL parsing/sorting source changed: " + relative)
    prefix = '#include "ntr_native_internal.h"\n#include <errno.h>\n'
    if relative.endswith("MSL_Common_ctype.s"):
        arrays = ""
        for name, directive, ctype in (("__msl_digit", ".short", "u16"), ("__upper_mapC", ".byte", "u8"), ("__lower_mapC", ".byte", "u8")):
            block = original.split(name + ":", 1)[1].split(".size " + name, 1)[0]
            values = []
            for line in block.splitlines():
                if directive in line:
                    values.extend(int(value.strip(), 0) for value in line.split(directive)[1].split(","))
            if len(values) != 128:
                raise ValueError("MSL ctype table length changed")
            arrays += "const " + ctype + " " + name + "[128] = {" + ",".join(str(n) for n in values) + "};\n"
        code = prefix + arrays
    elif relative.endswith("msl_strtoul_core.c"):
        core = original[original.index("u32 __strtoul(int base"):]
        # Define the original invalid-base path's otherwise uninitialized c.
        code = prefix + core.replace("    int c;", "    int c = -1;")
    elif relative.endswith("msl_scanf_string_read.c"):
        code = prefix + original[original.index("#define CURSOR"):]
    elif relative.endswith("msl_strtoul.c"):
        code = prefix + original[original.index("u32 strtoul(const char *str"):]
        code = code.replace("u32 strtoul(", "u32 NTR_StrToU32(")
    elif relative.endswith("msl_qsort.c"):
        code = prefix + original[original.index("void qsort("):].replace("qsort(", "NTR_QSort(")
    else:
        raise ValueError("Unknown MSL input: " + relative)
    for old, new in (("__strtoul", "NTR_ParseCore"), ("__StringRead", "NTR_StringRead"),
                     ("__msl_digit", "NTR_Digit")):
        code = code.replace(old, new)
    if relative.endswith("MSL_Common_ctype.s"):
        # One source-derived table, two ABI names at the same address.
        # The resident native runtime uses NTR_Digit, while original
        # HTTP overlay members still import __msl_digit.
        code += ('\n#ifdef _WIN32\n__asm__(".globl __msl_digit\\n.set __msl_digit, NTR_Digit");\n'
                 '#else\n__asm__(".globl ___msl_digit\\n.set ___msl_digit, _NTR_Digit");\n#endif\n')
    return code

def replace(text, old, new, count=1):
    found = text.count(old)
    if found != count:
        raise ValueError(f"Expected {count} occurrence(s), found {found}: {old!r}")
    return text.replace(old, new)

def drop(text, declaration):
    return replace(text, declaration, "\n" * declaration.count("\n"))

def span(text, first, last):
    if text.count(first) != 1:
        raise ValueError("Changed declaration start: " + first)
    start = text.index(first)
    end = text.index(last, start) + len(last)
    return text[start:end]

def party_actions(text):
    table = span(text, "static const u32 _02101CB8[] = {", "\n};")
    entries = re.findall(r"\[(PARTY_MON_CONTEXT_MENU_[A-Z0-9_]+)\] = \(u32\)(PartyMonContextMenuAction_\w+),", table)
    if len(entries) != 30 or len({name for name, _ in entries}) != 30:
        raise ValueError("Party action table changed")
    for name, callback in entries:
        # Replace exact table entries only: Take is a prefix of TakeMail.
        table = replace(table, f"[{name}] = (u32){callback},", f"[{name}] = {name},")
    return entries, table

def private_declarations(relative, text):
    """Remove allowlisted redundant exports; retain each original static body."""
    if relative in PRIVATE_FUNCTIONS:
        header, declarations = PRIVATE_FUNCTIONS[relative]
        include = '#include "' + header.removeprefix("include/") + '"'
        if text.count(include) != 1:
            raise ValueError("Private function include changed: " + relative)
        forwards = []
        for prototype, state in declarations:
            definition = "static " + prototype[:-1] + " {"
            forward = "static " + prototype
            if (state not in ("existing", "needed", "none")
                    or text.count(definition) != 1
                    or text.count(forward) != int(state == "existing")):
                raise ValueError("Private function ownership changed: " + prototype)
            if state != "existing":
                name = re.search(r"\b(\w+)\(", prototype)[1]
                used_before = re.search(r"\b" + re.escape(name) + r"\b", text).start() < text.index(definition)
                if used_before != (state == "needed"):
                    raise ValueError("Private function forward requirement changed: " + prototype)
            if state == "needed":
                forwards.append(forward)
        if forwards:
            text = replace(text, include, include + "\n\n" + "\n".join(forwards))
        return text
    for header, declarations in PRIVATE_FUNCTIONS.values():
        if relative == header:
            for prototype, _ in declarations:
                text = drop(text, prototype)
    return text

def native_libc(relative, text):
    for declaration in LIBC_DECLARATIONS[relative]:
        text = drop(text, declaration)
    if relative == "src/lobby/ppw_lobby.cpp":
        text = replace(text, "using std::va_list;", "using ::va_list;")
    headers = '#include <stdio.h>\n#include <string.h>\n'
    if relative == "src/lobby/ppw_lobby.cpp":
        headers += '#include <cstring>\n'
    if relative == "src/lobby/lobby_channel_map_insert_node.cpp":
        # HG_NATIVE_CHANNEL_NODE_ABI_V3
        for old, new in (
            ("    u32 w[3];", "    u32 w[4];"),
            ("    u32 w[6];", "    uintptr_t w[6];"),
        ):
            if text.count(old) != 1:
                raise ValueError("Channel-node layout source drift: " + old)
            text = text.replace(old, new, 1)

        anchor = 'extern "C" void LobbyTree_InsertRebalance(Node *n, Node *root);'
        if text.count(anchor) != 1:
            raise ValueError("Channel-node assertion anchor changed")
        checks = """
static_assert(sizeof(String) == 16, "native string");
static_assert(sizeof(Set) == 24, "native user set");
static_assert(offsetof(Set, root) == 8, "set root");
static_assert(offsetof(Set, first) == 16, "set first");
static_assert(sizeof(Blob) == 48, "native callbacks");
static_assert(offsetof(Value, a) == 16, "enumerated flag");
static_assert(offsetof(Value, set) == 24, "user set");
static_assert(offsetof(Value, b) == 48, "user limit");
static_assert(offsetof(Value, c) == 56, "callbacks");
static_assert(sizeof(Value) == 104, "channel entry");
static_assert(offsetof(Node, value) == 24, "node value");
static_assert(sizeof(Node) == 128, "channel node");
static_assert(offsetof(Tree, root) == 8, "map root");
static_assert(offsetof(Tree, xC) == 24, "map first");
"""
        text = '#include <stddef.h>\n#include <stdint.h>\n' + text
        text = text.replace(anchor, checks + '\n' + anchor, 1)

    return headers + text

def apply_pristine_compat(relative, text):
    """Apply verified native transformations to pristine upstream input."""
    import hashlib
    import json
    from pathlib import Path

    record = PRISTINE_COMPAT.get(relative)

    if record is None:
        return text

    if hashlib.sha256(text.encode()).hexdigest() != record["pristine_sha256"]:
        raise ValueError("Pristine source drift: " + relative)

    for edit in record["edits"]:
        old = edit["old"]
        if text.count(old) != 1:
            raise ValueError("Native edit context drift: " + relative)
        text = text.replace(old, edit["new"], 1)

    if hashlib.sha256(text.encode()).hexdigest() != record["adapted_sha256"]:
        raise ValueError("Native adaptation output drift: " + relative)

    return text

def native_socket_state(text):
    """The zero word at guest +0 is the null-terminated host alias list.

    No original operation accesses unk0 as an integer. lastError at guest +4
    is a separate scalar and must not become the upper half of that pointer.
    Both original declarations and the measured storage ABI use this view.
    """
    match = re.search(r'typedef struct Ov00SocketState \{.*?\} Ov00SocketState;', text, re.S)
    if not match or 'ov00_0221B1AC.unk0' in text:
        raise ValueError('Original socket-state view changed')
    original = match[0]
    if hashlib.sha256(original.encode()).hexdigest() != '237b7e4969e5759324418b002cfaa6ec782071ff861e60044f3b55bbaaf8f9fa':
        raise ValueError('Original socket-state declaration changed')
    return original, replace(original, '    int unk0;', '    char *aliases[1];')

def native_storage(text, source, coff=False):
    expected = {'nnsys_g3d_snd_bss.s': '9bbefd083d3f43888cea3a587035ae172a3244c5d68a9008717760fe4d69d86a', 'nnsys_snd_arc_strm_bss.s': '0dd6ff53f387e0ef77d942879f24ddbcf75e42ac4ad04d5e6bb5b0c809b58539'}
    expected['nnsys_g2d_bss.s'] = 'e7965b6eb25e8b0ac43c0e31a1f5f3b863cbb04a02696ebefc333f5c6c3388be'
    if hashlib.sha256(text.encode()).hexdigest() != expected[source.name]:
        raise ValueError("Original BSS ownership changed: " + source.name)
    manifest = (source.parent.parent.parent / "main.lsf").read_text()
    group = None
    membership = []
    for line in manifest.splitlines():
        match = re.match(r"^(Static|Overlay|Autoload)\s+(\w+)", line)
        if match:
            group = match.groups()
        if re.fullmatch(r"\s*Object lib/asm/" + re.escape(source.stem) + r"\.o\s*", line):
            membership.append(group)
    if membership != [("Static", "main")]:
        raise ValueError("Storage object absent from original static main image")
    owners = STORAGE[source.name].split()
    labels = dict(re.findall(r"^(\w+):\n\s*\.space (0x[0-9A-Fa-f]+)", text, re.M))
    headers = source.parent.parent / "include/nnsys"
    declarations = "\n".join((headers / name).read_text() for name in
        ("snd_internal.h", "snd_arc_internal.h", "snd_arc_strm_internal.h",
         "g2d_internal.h", "g2d_renderer_internal.h", "g3d_render_internal.h", "g3d_util_internal.h",
         "g3d_anm_mat_internal.h"))
    result = ('#include <stddef.h>\n#include <nnsys/snd_arc_strm_internal.h>\n'
              '#include <nnsys/g2d_renderer_internal.h>\n#include <nnsys/g3d_anm_mat_internal.h>\n')
    for name in owners:
        if name not in labels:
            raise ValueError("Missing original storage label: " + name)
        matches = re.findall(r"^extern ([^;\n]*\b" + re.escape(name)
                             + r"(?:\[[^\]]*\])?);", declarations, re.M)
        if name == 'gRendererWork': matches = ['G2dRendererWork gRendererWork']
        if len(matches) != 1:
            raise ValueError("Ambiguous original storage declaration: " + name)
        result += matches[0] + ";\n"
    aliases = [(name, spec) for name, spec in STORAGE_ALIASES.items() if spec[0] in owners]
    # Clang substitutes the compiler's offsetof constant into assembly. No ARM32
    # or hand-maintained numerical offsets enter Mach-O .set expressions.
    result += '__attribute__((used)) static void hg_storage_aliases(void) {\n'
    for name, (owner, ctype, member) in aliases:
        if name not in labels:
            raise ValueError("Missing original member label: " + name)
        offset = (f'offsetof({ctype}, {member})' if not member.startswith('[') else
                  f'(sizeof(OamManagerBuffer) * {member[1]} + offsetof(OamManagerBuffer, {member[4:]}))')
        if name=='gRendererWorkB00': offset += ' - offsetof(G2dRendererWorkB00, cellAnimIndex)'
        prefix = '' if coff else '_'
        result += (f'    __asm__ volatile(".globl {prefix}{name}\\n.set {prefix}{name}, {prefix}{owner} + %c0"'
                   f' : : "i"({offset}));\n')
    result += '}\n'
    for view in ("U16", "U32", "U8"):
        result += (f'_Static_assert(sizeof(SndPlayerInfo{view}View) == sizeof(SndPlayerInfo), '
                   '"Native player alias stride");\n')
    return result

def nnsys_remaining_data(text, coff=False):
    """Original main-owned scalar bytes and typed native dispatch/state records."""
    if hashlib.sha256(text.encode()).hexdigest() != '3976c18c03c1220c664dfc2a8ee353cbf9966252ef82efe76e9a7cc28c9983f7':
        raise ValueError('Original NitroSystem initializer data changed')
    blocks = {}
    current = None
    for line in text.splitlines():
        label = re.fullmatch(r'(\w+):', line)
        if label:
            current = label[1]; blocks[current] = []
        elif current and re.match(r'\s*\.(byte|word) ', line):
            blocks[current].append(line.strip())
    def words(name):
        return [v.strip() for line in blocks[name] for v in line.removeprefix('.word ').split(',')
                if line.startswith('.word ')]
    result = ('#include <stddef.h>\n#include <nnsys/fnd_internal.h>\n'
              '#include <nnsys/g2d_renderer_internal.h>\n#include <nnsys/g3d_internal.h>\n'
              '#include <nnsys/g3d_anm_internal.h>\n')
    def table(name, declaration, entries=None):
        nonlocal result
        values = words(name) if entries is None else entries
        result += declaration + ' = {' + ','.join('NULL' if v in ('0','0x00000000') else v for v in values) + '};\n'
    # All of these records contain only fixed-width numeric values. Preserve
    # their entire original bytes and member-label adjacency, including unused
    # tails and the billboard command blocks spanning labelled submatrices.
    numeric = '''gLnkTexVramSlotTable gG2dSoftSpriteCameraUp gG2dSoftSpriteCameraTarget
gObjHeights gObjWidths gCellTransferDstTypes gObjColorModeTexFmts gTexSizeInChars
gObjTexSizeS gObjTexSizeT gRndCoreIdentityMtx gCharShiftTable gObjShapeSizeAttrs
gMatColorMasks gPivotMtxIndices gJntAnmPivotMtxIndices gFrmTexVramRegions
gFrmTexVramRegion1 gFrmTexVramRegion2 _02110998 _021109B0
gRendererContext gRendererTranslationMtx gOamSoftEmuAutoZOffsetStep gAnmObjInitFuncCount
gTexGenTexImageCmds gPrjMapTexImageParam gEnvMapTexImageParam gPrjMapTexMtx
gBillboardCmd gBillboardCmdParams gBillboardMtx gBillboardTrans gBillboardScale
gBillboardYCmd gBillboardYCmdParams gBillboardYMtx gBillboardYTrans gBillboardYScale'''.split()
    public = set(re.findall(r'\.public\s+(\w+)', text))
    readonly = '.section .rdata,"dr"' if coff else '.section __DATA,__const'
    writable = '.data' if coff else '.section __DATA,__data'
    prefix = '' if coff else '_'
    assembly = [readonly, '.p2align 2']
    member_labels = set('''gFrmTexVramRegion1 gFrmTexVramRegion2 _02110998 _021109B0
gRendererTranslationMtx gPrjMapTexImageParam gEnvMapTexImageParam
gBillboardCmdParams gBillboardMtx gBillboardTrans gBillboardScale
gBillboardYCmdParams gBillboardYMtx gBillboardYTrans gBillboardYScale'''.split())
    for name in numeric:
        if any(not line.startswith('.byte ') for line in blocks[name]):
            raise ValueError('Numeric record gained a pointer: '+name)
        if name in {'gFrmTexVramRegions','gRendererContext','gTexGenTexImageCmds','gBillboardCmd','gBillboardYCmd'}:
            assembly += [writable, '.p2align 2']
        if name in public: assembly.append('.globl '+prefix+name)
        if name in member_labels and not coff: assembly.append('.alt_entry '+prefix+name)
        assembly += [prefix+name+':',*blocks[name]]
    import json
    result += '__asm__('+json.dumps('\n'.join(assembly)+'\n')+');\n'
    result += 'u16 gFrmTexVramSlotCount;\nFrmPlttVramManager gFrmPlttVramManager;\n'
    # Original four callbacks are two consecutive allocator records.
    allocators = words('gFndExpHeapAllocatorFunc')
    if len(allocators)!=4: raise ValueError('Allocator records changed')
    result += ('const NNSFndAllocatorFunc gFndExpHeapAllocatorFunc[2] = {{'+
               ','.join(allocators[:2])+'},{'+','.join(allocators[2:])+'}};\n')
    table('gVramTransferFuncTable', 'void (*const gVramTransferFuncTable[NNS_GFD_DST_MAX])(void *,u32,u32)')
    table('gOamLoadFuncs', 'OamLoadFunc gOamLoadFuncs[5]')
    for name,ctype in [('gAnmCalcFuncNsBva','G3dFuncAnmVis'),('gAnmCalcFuncNsBca','G3dFuncAnmJnt'),
                       ('gAnmCalcFuncNsBtp','G3dFuncAnmMat'),('gAnmCalcFuncNsBma','G3dFuncAnmMat'),
                       ('gAnmBlendVisDefault','NNSG3dFuncAnmBlendVis'),
                       ('gAnmBlendJntDefault','NNSG3dFuncAnmBlendJnt'),
                       ('gAnmBlendMatDefault','NNSG3dFuncAnmBlendMat')]:
        result += ctype+' '+name+' = '+words(name)[0]+';\n'
    for name,decl in [('gSendJointSRTFuncs','G3dFuncSendJointSRT gSendJointSRTFuncs[3]'),
                       ('gGetJointScaleFuncs','G3dFuncGetJointScale gGetJointScaleFuncs[3]'),
                       ('gSbcFuncs','void (*gSbcFuncs[32])(G3dRS *,u32)'),
                       ('gSbcMatFuncs','void (*gSbcMatFuncs[4])(G3dRS *,u32,const G3dResMatData *,u32)'),
                       ('gSbcShpFuncs','void (*gSbcShpFuncs[4])(G3dRS *,u32,const G3dResShpData *,u32)')]:
        if name in {'gSbcMatFuncs','gSbcShpFuncs'}:
            if blocks[name][1] != '.byte '+', '.join(['0x00']*12):
                raise ValueError('SBC NULL callbacks changed')
            table(name,decl,words(name)+['0']*3)
        else: table(name,decl)
    entries = []
    # The first category label and first-function label alias one table. Recover
    # all category bytes and authentic callbacks; ten original slots, five used.
    category = blocks['gAnmObjInitFuncs'][0]
    lines = blocks['gAnmObjInitFuncsFirstFunc']
    for i in range(5):
        raw = [int(v.strip(),0) for v in category.removeprefix('.byte ').split(',')]
        target = lines[i*2].removeprefix('.word ')
        entries.append('{%d,%d,%d,%s}' % (raw[0],raw[1],raw[2]|raw[3]<<8,target))
        if i<4: category = lines[i*2+1]
    result += 'G3dAnmObjInitEntry gAnmObjInitFuncs[10] = {'+','.join(entries)+'};\n'
    # SearchNormal aliases the final five elements of one seven-pointer array.
    # The original setter intentionally indexes through Search4x4[2..6].
    result += ('extern FrmTexVramRegion gFrmTexVramRegions[5];\n'
               'extern FrmTexVramRegion gFrmTexVramRegion1,gFrmTexVramRegion2;\n'
               'FrmTexVramRegion *gFrmTexVramSearch4x4[7] = {\n')
    indices = {'gFrmTexVramRegions':0,'gFrmTexVramRegion1':1,'gFrmTexVramRegion2':2,'_02110998':3,'_021109B0':4}
    result += ','.join('&gFrmTexVramRegions[%d]' % indices[n] for n in
                       words('gFrmTexVramSearch4x4')+words('gFrmTexVramSearchNormal'))+'};\n'
    result += '''__attribute__((used)) static void hg_nnsys_data_aliases(void) {
    __asm__ volatile(".globl _gAnmObjInitFuncsFirstFunc\\n.set _gAnmObjInitFuncsFirstFunc,_gAnmObjInitFuncs+%c0" : : "i"(offsetof(G3dAnmObjInitEntry,func)));
    __asm__ volatile(".globl _gFrmTexVramSearchNormal\\n.set _gFrmTexVramSearchNormal,_gFrmTexVramSearch4x4+%c0" : : "i"(2*sizeof(void *)));
}
_Static_assert(sizeof(G3dAnmObjInitEntry)==16,"native animation init stride");
_Static_assert(sizeof(FrmTexVramRegion)==24,"fixed VRAM numeric record");
_Static_assert(sizeof(G2dRendererContext)==32,"numeric renderer context and matrix");
'''
    if coff:
        result = re.sub(r'(?<=[ ,])_(?=g(?:AnmObjInitFuncs|FrmTexVramSearch))', '', result)
    return result

def asset_types(kind, text, source):
    if kind in ('native-card-spi-storage', 'coff-card-spi-storage'):
        if hashlib.sha256(text.encode()).hexdigest() != '5677a289072e2d843d96b1707a892efb0b78c0ea079585db9a996fd2193df9c7':
            raise ValueError('Original CARD SPI storage changed')
        result = '''#include <nitro.h>
#include <nitro/card/card_spi_wait_internal.h>
CardSpiWait gCardSpiWait;
u8 gCardSpiCommand[0xBC];
u8 gCardSpiWriteCommand[0xC8];
u16 gCardSpiLockId = 0xFFFD;
_Static_assert(__builtin_offsetof(CardSpiWait,transfer.active) == 8, "native transfer alias");
_Static_assert(__builtin_offsetof(CardSpiWait,transfer.input) == 8 + __builtin_offsetof(CardSpiTransfer,input), "shared input");
_Static_assert(__builtin_offsetof(CardSpiWait,transfer.output) == 8 + __builtin_offsetof(CardSpiTransfer,output), "shared output");
_Static_assert(sizeof(CardSpiWait) == 8 + sizeof(CardSpiTransfer), "shared transfer extent");
__attribute__((used)) static void hg_card_spi_transfer_alias(void) {
    __asm__ volatile(".globl _gCardSpiTransfer\\n.set _gCardSpiTransfer,_gCardSpiWait+%c0" : : "i"(__builtin_offsetof(CardSpiWait,transfer.active)));
}
'''
        return result.replace('_gCardSpi', 'gCardSpi') if kind.startswith('coff') else result

    if kind == "guest-mi-memory":
        from native_data_ir import mi_translate
        return mi_translate(text, source)
    if kind == "native-mi-clear32":
        if (source.name != "mi_memory.c" or hashlib.sha256(text.encode()).hexdigest()
                != "7bfc34240ca43ec5c45773a7dad14547b0bb38fe7638c055a0f735e0aa0eb592"):
            raise ValueError("Original MI clear algorithm changed")
        # Direct translation of MIi_CpuClear32's ascending full-word stores.
        # This isolated boundary object does not override the SDK archive.
        return '''#include <stdint.h>
void MIi_CpuClear32(uint32_t data, void *destp, uint32_t size) {
    uint32_t *dest = destp;
    for (uint32_t offset = 0; offset < size; offset += 4)
        *dest++ = data;
}
'''
    if kind == "native-mi-clear-fast":
        if (source.name != "mi_memory.c" or hashlib.sha256(text.encode()).hexdigest()
                != "7bfc34240ca43ec5c45773a7dad14547b0bb38fe7638c055a0f735e0aa0eb592"):
            raise ValueError("Original MI clear algorithm changed")
        # MIi_CpuClearFast: eight ascending word stores per 32-byte block,
        # then individual word stores while the cursor is below the end.
        # Valid SDK inputs are word aligned and a multiple of four bytes.
        # Keep the original final full-word write for a partial trailing word.
        return '''#include <stdint.h>
void MIi_CpuClearFast(uint32_t data, void *destp, uint32_t size) {
    uint32_t *dest = destp;
    uint32_t blocks = size >> 5;
    while (blocks--) {
        dest[0] = data; dest[1] = data; dest[2] = data; dest[3] = data;
        dest[4] = data; dest[5] = data; dest[6] = data; dest[7] = data;
        dest += 8;
    }
    for (uint32_t tail = 0; tail < (size & 31); tail += 4)
        *dest++ = data;
}
'''
    if kind in ("native-storage", "coff-storage"):
        return native_storage(text, source, coff=kind == "coff-storage")
    if kind in ("g3-probe-tables", "g3-coff-tables"):
        # Native callback storage, not a widening of any serialized DS format.
        if source.name != "nnsys_data.s":
            raise ValueError("Unexpected G3 table source")
        checks = {
            "gSendTexSRTFuncs": "e5cc7f1c10901b32348b14127d509b202d65c7dc799480fa4a8280f86e95c726",
            "gTexMtxCalcFuncsMaya": "2406a076c144afc0a12a542f4f4e616d9f79e41e97903b9ab65a4f63f98188b1",
            "gTexMtxCalcFuncs3dsMax": "99d53c421528208c37ef65047a3e027b089f34d2f186fe256963a731f6da9803",
            "gTexMtxCalcFuncsXsi": "ad2a7a3edc79bed31c808428e684825cc3c83e43b11d01c66b2a49a7893f1ad6",
        }
        result = '#include <nnsys/g3d_anm_mat_internal.h>\n#include <nnsys/gfd_internal.h>\n'
        # Original main-owned runtime callback storage. Preserve Nintendo's
        # initial failure providers until an original VRAM manager installs its
        # own callbacks; these are native pointers, not serialized DS words.
        for name, ctype, provider in (
            ("NNS_GfdDefaultFuncAllocTexVram", "NNSGfdFuncAllocTexVram", "AllocTexVram_"),
            ("NNS_GfdDefaultFuncFreeTexVram", "NNSGfdFuncFreeTexVram", "FreeTexVram_"),
            ("NNS_GfdDefaultFuncAllocPlttVram", "NNSGfdFuncAllocPlttVram", "AllocPlttVram_"),
            ("NNS_GfdDefaultFuncFreePlttVram", "NNSGfdFuncFreePlttVram", "FreePlttVram_"),
        ):
            original = name + ':\n\t.word ' + provider + '\n'
            if text.count(original) != 1:
                raise ValueError("Original GFD callback initializer changed: " + name)
            result += f'{ctype} {name} = {provider};\n'
        # The original table declares const input, but XSI fills unused fields.
        # Its caller supplies mutable stack storage. Keep that behavior through
        # a type-correct native thunk rather than an incompatible indirect call.
        result += ('static void send_xsi(const G3dMatAnmResult *p) {\n'
                   '    NNSi_G3dSendTexSRTXsi((G3dMatAnmResult *)p);\n}\n')
        for name, digest in checks.items():
            matches = re.findall(r"^" + name + r":\n((?:\s*\.word [A-Za-z0-9_]+\n)+)", text, re.M)
            if len(matches) != 1 or hashlib.sha256(matches[0].encode()).hexdigest() != digest:
                raise ValueError("Original G3 dispatch table changed: " + name)
            entries = re.findall(r"\.word (\w+)", matches[0])
            ctype = "G3dFuncSendTexSRT" if name == "gSendTexSRTFuncs" else "G3dFuncTexMtxCalc"
            result += f'{ctype} {name}[{len(entries)}] = {{\n'
            result += ''.join('    ' + ('send_xsi' if e == 'NNSi_G3dSendTexSRTXsi' else e) + ',\n' for e in entries)
            result += '};\n'
        return (result + '\n#ifdef HG_NATIVE_NNSYS_DATA\n'
                + nnsys_remaining_data(text, coff=kind == "g3-coff-tables") + '\n#endif\n')
    if kind == "zukan-enc-template":
        if (hashlib.sha256(text.encode()).hexdigest() != 'be5676e32c49f5c6a8a6e0bec069dc27fd0c2bcea00d8841bd69211ce35c139f'
                or hashlib.sha256(source.with_name("zukan_enc.mk").read_bytes()).hexdigest() != '9afc2fbd6ef49abbc21133674cf71a451565c1273bb4f9762e7efd86b5e34988'):
            raise ValueError("Original encounter asset recipe changed")
        return replace(text, ", @object", ", %object", count=3)
    if kind == "zukan-template":
        # In ARM assembler syntax @ begins a comment, so ELF object types use %.
        return replace(text, ", @object", ", %object", count=12)
    if kind == "ppark-types":
        declaration = span(text, "enum PalParkEncounterType {", "#define PPMONDAT_OFFSET_LAND_SECTOR")
        declaration = declaration[:declaration.rindex("#define PPMONDAT_OFFSET_LAND_SECTOR")]
        return ("typedef unsigned char u8;\n" + declaration
                + '_Static_assert(sizeof(struct PalParkMonsData) == 6, "DS Pal Park data");\n')
    if kind == "resdat-types":
        header = (source.parent / "sprite_resource_header.h").read_text()
        declarations = [
            span(text, "typedef enum GF_GraphicsResourceType {", "} GfGfxResType;"),
            span(text, "typedef struct GF_2DGfxResHeaderNarc {", "} GF_2DGfxResHeaderNarc;"),
            span(text, "typedef struct GF_2DGfxResHeaderNarcList {", "} GF_2DGfxResHeaderNarcList;"),
            span(header, "struct ResdatNarcEntry {", "};"),
        ]
        return ("typedef unsigned int u32;\ntypedef int BOOL;\n#define TRUE 1\n#define FALSE 0\n"
                + "\n".join(declarations)
                + '\n_Static_assert(sizeof(GfGfxResType) == 4 && sizeof(GF_2DGfxResHeaderNarc) == 24, "DS resource records");\n'
                + '_Static_assert(__builtin_offsetof(GF_2DGfxResHeaderNarcList, internal) == 4, "DS resource list");\n'
                + '_Static_assert(sizeof(struct ResdatNarcEntry) == 32, "DS resource entry");\n')
    if kind == "o2narc-reader":
        if hashlib.sha256(text.encode()).hexdigest() != "a98edd26a38234f4bf1000756568ebe1e4c0823786cff7b44bf5cbe85f7ba3a8":
            raise ValueError("Original ELF reader changed")
        start = text.index("void Elf::open(")
        end = text.index("Elf::~Elf()", start)
        return "#include <memory>\n#include <cstdint>\n" + text[:start] + ELF_OPEN + "\n" + text[end:]
    raise ValueError("Unknown asset adaptation kind: " + kind)

def write_if_changed(path, data):
    if path.exists() and path.read_text() == data:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data)

def rc4_guest32(text, native=False):
    """Finite instruction elaboration of the original unrolled RC4 routine.

    Registers, flags, shifted indexing and store/load order stay explicit. This
    is not a replacement RC4 algorithm or a general guest instruction engine.
    """
    if hashlib.sha256(text.encode()).hexdigest()!='21c109973cd24847da150c828b013c28e261bbc9ecf6c8e660c89f35f6a115f2':
        raise ValueError('Original RC4 ARM source changed')
    match=re.search(r'asm void CRYPTO_RC4FastEncrypt\([^\n]*\) \{\n(.*?)\n\}',text,re.S)
    if not match:raise ValueError('Original RC4 function missing')
    registers = ('u8 *r0=context,*r3=out; const u8 *r1=in; u32 r2=length,r4=0,r5=0,r6=0,r7=0,r8=0,r9=0,lr=0;'
                 if native else 'u32 r0=(u32)context,r1=(u32)in,r2=length,r3=(u32)out,r4=0,r5=0,r6=0,r7=0,r8=0,r9=0,lr=0;')
    body=['void CRYPTO_RC4FastEncrypt(void *context,const void *in,u32 length,void *out) {',
          registers,
          'u32 x,y,z; int negative=0,zero=0,overflow=0;']
    def value(v):
        v=v.strip()
        if re.fullmatch(r'r[0-9]|lr',v):return v
        if re.fullmatch(r'#(?:0x[0-9a-f]+|[0-9]+)',v):return v[1:]+'u'
        if re.fullmatch(r'#-\d+',v):return '(-'+v[2:]+'u)'
        raise ValueError('Unsupported RC4 operand: '+v)
    def shifted(parts):
        if len(parts)==1:return value(parts[0])
        if len(parts)!=2:raise ValueError('RC4 shifted operand')
        m=re.fullmatch(r'(lsr|lsl) #(\d+)',parts[1])
        if not m or not 0<int(m[2])<32:raise ValueError('RC4 shift')
        return '('+value(parts[0])+(' >> ' if m[1]=='lsr' else ' << ')+m[2]+')'
    for raw in match[1].splitlines():
        line=raw.strip()
        if line.startswith('@') and line.endswith(':'):body.append(line[1:]);continue
        op,_,args=line.partition(' ')
        if (op,args)==('stmdb','sp!, {r4, r5, r6, r7, r8, r9, lr}'):
            statement='/* Native ABI preserves the original callee-save/return contract. */'
        elif (op,args)==('ldmia','sp!, {r4, r5, r6, r7, r8, r9, pc}'):statement='return;'
        elif op in ('bmi','bpl','ble','bgt'):
            if not re.fullmatch(r'@L[0-9A-F]+',args):raise ValueError('RC4 branch target')
            condition={'bmi':'negative','bpl':'!negative','ble':'zero || (negative!=overflow)','bgt':'!zero && (negative==overflow)'}[op]
            statement='if('+condition+')goto '+args[1:]+';'
        elif op in ('ldr','ldrb','str','strb'):
            m=re.fullmatch(r'(r\d+), \[(r\d+)(?:, (.*?))?\](?:, #(\d+))?',args)
            if not m:raise ValueError('RC4 memory instruction: '+line)
            reg,base,offset,post=m.groups();address=base+('+'+shifted(offset.split(', ')) if offset else '')
            if native and offset and re.fullmatch(r'#-\d+',offset):
                address=base+offset[1:]
            pointer='((u8 *)('+address+'))' if op.endswith('b') else '((u32 *)('+address+'))'
            statement=reg+'=*'+pointer+';' if op.startswith('ldr') else '*'+pointer+'='+reg+';'
            if native and not op.endswith('b'):
                # The native caller declares its stack context as u8[0x408].
                # memcpy preserves word access without a stronger C alignment
                # or effective-type requirement than the original byte storage.
                statement=('memcpy(&'+reg+','+address+',4);' if op=='ldr'
                           else 'memcpy('+address+',&'+reg+',4);')
            if post:statement+=base+'+='+post+'u;'
        else:
            parts=args.split(', ')
            if op=='mov':statement=value(parts[0])+'='+shifted(parts[1:])+';'
            elif op in ('add','adds','sub','subs','eor','and'):
                dest=value(parts[0]);lhs=value(parts[1]);rhs=shifted(parts[2:]);symbol={'add':'+','adds':'+','sub':'-','subs':'-','eor':'^','and':'&'}[op]
                if op.endswith('s'):
                    statement='x='+lhs+';y='+rhs+';z=x'+symbol+'y;'+dest+'=z;zero=(z==0);negative=((int)z<0);'
                    statement+='overflow=((~(x^y)&(x^z))>>31)!=0;' if op=='adds' else 'overflow=(((x^y)&(x^z))>>31)!=0;'
                else:statement=dest+'='+lhs+symbol+rhs+';'
            else:raise ValueError('Unsupported original RC4 instruction: '+line)
        body.append(statement+' /* '+line+' */')
    body.append('}')
    return ('#include <string.h>\n' if native else '')+text[:match.start()]+'\n'.join(body)+text[match.end():]

def guest32_frontend(relative, text, root):
    """Source-validated frontend spelling/declaration corrections, still ARM32.

    No LP64 structure or algorithm adaptations are admitted to the guest input.
    Clang VFS keeps the original paths and ownership while these deterministic
    build-directory files repair mismatched declarations and finite ARM forms.
    """
    if relative in GUEST32_PRISTINE_COMPAT:
        return apply_pristine_compat(relative, text)
    if relative in PRIVATE_FUNCTIONS or any(relative==v[0] for v in PRIVATE_FUNCTIONS.values()):
        return private_declarations(relative,text)
    if relative in ('lib/NitroSDK/src/os/os_alarm_before_handler.c',
                    'lib/NitroSDK/src/os/os_alarm_after_handler.c'):
        # The original build compiles these identical sources, then partitions
        # the ELF payloads. Reproduce that ownership before Clang emits IR.
        # Function bodies remain byte-for-byte original in their sole owner.
        import ast
        directory = root/'tools/alarm-partition'
        profile = json.loads((directory/'profile.json').read_text())
        role = 'prefix' if relative.endswith('before_handler.c') else 'suffix'
        proof = profile['roles'][role]
        if proof['source'] != relative or hashlib.sha256(text.encode()).hexdigest() != proof['sha256']:
            raise ValueError('Original alarm partition source changed')
        partition = (directory/'partition.py').read_text()
        if hashlib.sha256(partition.encode()).hexdigest() != profile['modules']['partition.py']:
            raise ValueError('Original alarm partition implementation changed')
        tree = ast.parse(partition)
        names = next(ast.literal_eval(node.value) for node in tree.body
                     if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id=='EXPECTED' for t in node.targets))
        if len(names)!=9 or names[-1]!='OSi_ArrangeTimer':
            raise ValueError('Original alarm partition boundary changed')
        for name in names:
            match = re.search(r'(?m)^\w[^\n;{}]*\b'+re.escape(name)+r'\([^\n;{}]*\) \{', text)
            if not match: raise ValueError('Original alarm function changed: '+name)
            if (name == names[-1]) == (role == 'suffix'): continue
            begin = text.index('{', match.start()); end = begin+1; depth = 1
            while depth:
                depth += (text[end]=='{')-(text[end]=='}');end += 1
            body=text[begin:end]
            text=text[:begin]+';'+('\n'*body.count('\n'))+text[end:]
        if role=='suffix':
            text=replace(text,'u16 OSi_UseAlarm = FALSE;', 'extern u16 OSi_UseAlarm;')
            text=replace(text,'struct OSiAlarmQueue OSi_AlarmQueue;', 'extern struct OSiAlarmQueue OSi_AlarmQueue;')
        return text
    if relative == 'src/comm_state.c':
        # ARM32 uses the original SDK headers, which do not supply libntr's
        # MATHRandContext32 typedef. Retain its original local declaration and
        # pointer arithmetic; only the reconstructed const-array assignment
        # requires a frontend spelling correction.
        return replace(text,
            "    void (*const linkedStates[3])(void);\n    ARRAY_ASSIGN(linkedStates, gCommLinkedStates);",
            "    void (*const *linkedStates)(void) = gCommLinkedStates;")
    if relative == 'lib/include/nitro/os/thread.h':
        original = (root/'lib/NitroSDK/src/os/os_thread.c').read_text()
        if original.count('static void OSi_InsertLinkToQueue(OSThreadQueue *queue, OSThread *thread) {') != 1:
            raise ValueError('Original OS private queue helper changed')
        return drop(text, 'void OSi_InsertLinkToQueue(OSThreadQueue *queue, OSThread *thread);')
    if relative == 'lib/include/nitro/os/context.h':
        text=replace(text,'BOOL OS_SaveContext(register OSContext *context);',
                     '__attribute__((returns_twice)) BOOL OS_SaveContext(register OSContext *context);')
        return replace(text,'void OS_LoadContext(register OSContext *context);',
                       '__attribute__((noreturn)) void OS_LoadContext(register OSContext *context);')
    for source,name,lock in (('lib/NitroSDK/src/mic.c','MicWaitBusy','gMicLock'),
                             ('lib/NitroSDK/src/rtc/rtc_api.c','RtcWaitBusy','gRtcLock')):
        if relative==source:
            before=('asm void '+name+'(void) {\n    ldr r12, ='+lock+'\n@wait:\n'
                    '    ldr r0, [r12]\n    cmp r0, #1\n    beq @wait\n    bx lr\n}')
            after=('void '+name+'(void) {\n    /* Original ldr/cmp/beq loop; each read remains volatile. */\n'
                   '    while (*(volatile u32 *)&'+lock+' == 1) {}\n}')
            return replace(text,before,after)
    if relative == 'lib/src/nitrocrypto_rc4_fast.c':
        return rc4_guest32(text)
    if relative == "lib/libVCT/src/vct_audio_send.c":
        text = apply_pristine_compat(relative, text)
    spec = json.loads((Path(__file__).resolve().parents[1]/'compiler/guest32/catalogue.json').read_text())['sdk_asm_adaptations']
    for record in spec['adaptations']:
        if record['source'] != 'upstream/pokeheartgold/'+relative:
            continue
        if hashlib.sha256(text.encode()).hexdigest() != record['sha256']:
            raise ValueError('Original finite ARM adaptation source changed: '+relative)
        for replacement in record['replacements']:
            text = replace(text, replacement['original'], replacement['adapted'])
        if hashlib.sha256(text.encode()).hexdigest() != record['adapted_sha256']:
            raise ValueError('Finite ARM adaptation output changed: '+relative)
        return text
    raise ValueError('Unapproved guest32 frontend adaptation: '+relative)

def audit(root):
    paths = (set(OVERLAY_NATIVE_SOURCES) | set(MAIN_NATIVE_SOURCES) | set(COORDINATED_SOURCES)
             | set(COORDINATED_HEADER_ROUTES) | set(PRISTINE_COMPAT) | set(BATTLE_CALLBACK_HEADERS))
    records, failures = {}, {}
    for relative in sorted(paths):
        try:
            original = (root / relative).read_text()
            result = adapt(relative, original, root)
            if result != adapt(relative, original, root):
                raise ValueError('Non-deterministic adaptation')
            records[relative] = dict(input_sha256=hashlib.sha256(original.encode()).hexdigest(),
                                     output_sha256=hashlib.sha256(result.encode()).hexdigest())
        except (ValueError, OSError) as error:
            failures[relative] = str(error)
    return dict(records=records, failures=failures)

def render(root, source, kind):
    """Render one declared original without publishing or touching its output."""
    return render_resolved(root.resolve(),source.resolve(),kind)

def render_resolved(root,source,kind):
    """Batch entry: paths were already canonicalized and ownership-checked."""
    relative = source.relative_to(root).as_posix()
    original = source.read_text()
    if kind == "native":
        result = adapt(relative, original, root)
    elif kind == 'windows-native':
        from windows_compat import adapt_windows
        source_text = adapt(relative, original, root) if relative in _source_catalogue['native_patches'] else original
        result = adapt_windows(relative, source_text)
    elif kind == 'guest32-frontend':
        result = guest32_frontend(relative, original, root)
    elif kind == "coordinated-msl":
        result = coordinated_runtime_source(relative, original)
    else:
        result = asset_types(kind, original, source)
    return f'#line 1 {json.dumps(str(source), ensure_ascii=False)}\n' + result

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--audit", action="store_true")
    parser.add_argument("--list-overlay-sources", action="store_true")
    parser.add_argument("--list-main-sources", action="store_true")
    parser.add_argument("--root", type=Path)
    parser.add_argument("--input", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--kind", default="native")
    args = parser.parse_args()
    if args.list_main_sources:
        print(";".join(MAIN_NATIVE_SOURCES))
        return
    if args.list_overlay_sources:
        print(";".join(OVERLAY_NATIVE_SOURCES))
        return
    if args.audit:
        if args.root is None or args.output is None:
            parser.error("--root and --output are required for audit")
        if args.output.resolve().is_relative_to(args.root.resolve()):
            parser.error("Audit output must not overwrite original upstream files")
        report = audit(args.root.resolve())
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2) + '\n')
        print(f"Native source audit: {len(report['records'])} passed, {len(report['failures'])} failed")
        for relative, error in report['failures'].items():
            print(relative + ': ' + error)
        raise SystemExit(bool(report['failures']))
    if args.root is None or args.input is None or args.output is None:
        parser.error("--root, --input and --output are required for generation")
    root, source = args.root.resolve(), args.input.resolve()
    source.relative_to(root)  # Every adaptation must come from the original tree.
    if args.output.resolve().is_relative_to(root):
        raise ValueError("Native outputs must not overwrite original upstream files")
    write_if_changed(args.output, render(root, source, args.kind))

def cli_native_sources():
    main()

if __name__ == "__main__":
    import sys
    tasks = {'patch': 'cli_patch', 'sdk': 'cli_sdk', 'native_source_batch': 'cli_native_source_batch', 'native_sources': 'cli_native_sources'}
    if len(sys.argv)>2 and sys.argv[1]=="--task":
        task=sys.argv[2]
        del sys.argv[1:3]
    else:
        task='native_sources'
    globals()[tasks[task]]()
