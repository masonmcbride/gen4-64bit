"""HeartGold source adaptations and native batch publication.

Pinned game inputs use source-derived line edits with complete input/output
hashes. Unknown sources and changed dependencies fail before publication.
"""
import hashlib
from pathlib import Path
import re
import argparse
import sys
import json
from functools import lru_cache, partial
sys.path.insert(0, str(Path(__file__).resolve().parent))
from native_image_graph import read_catalogue

_source_catalogue = read_catalogue()
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "common/compiler"))
from compilation import source_batch
from source_rules import (SDK_RECIPES, WINDOWS_WIFI, allocator_signatures, apply_patch_record,
                          coordinated_runtime_source, digest, file_identity, file_sha256,
                          host_declarations, lower_rc4, middleware_source, prepare_sdk,
                          sdk_data, windows_wifi, write_if_changed)

_shared = read_catalogue(SDK_RECIPES)['middleware']
_local = _source_catalogue['native_patches']
_registered = _local.keys() | _shared.keys()

_metadata = _source_catalogue["adaptation_metadata"]
PRISTINE_COMPAT = _source_catalogue["native_pristine_compat"]
ELF_OPEN = _metadata["ELF_OPEN"]
GUEST32_PRISTINE_COMPAT = _metadata["GUEST32_PRISTINE_COMPAT"]
MAIN_NATIVE_SOURCES = _metadata["MAIN_NATIVE_SOURCES"]
OVERLAY_NATIVE_SOURCES = _metadata["OVERLAY_NATIVE_SOURCES"]
PRIVATE_FUNCTIONS = _metadata["PRIVATE_FUNCTIONS"]


@lru_cache(maxsize=2048)
def _dependency_hash(path, identity):
    return file_sha256(path)


# Converted headers must resolve against the generated include tree. A few
# same-directory dependencies still require the original quoted path.
SYSTEM_HEADERS = frozenset(_source_catalogue['system_headers'])


def channel_names(text):
    """Specialize the lobby's vector for pointers without widening its u32 counters."""
    reserve = text[text.index('static inline int Distance('):text.index('PPWLobbyPlayerSetNode *PPWLobbyPlayerSet_FindInsertPos(')]
    methods = reserve + text[text.index('LobbyU32Vector *LobbyU32Vector_Destroy2('):]
    methods = methods.replace('LobbyU32Vector', 'LobbyChannelNameVector').replace('Distance(', 'ChannelNameDistance(')
    methods = methods.replace('const u32 *', 'const char *const *')
    methods = re.sub(r'u32 \*(first|x|value|dst)\b', r'const char **\1', methods)
    methods = methods.replace('sizeof(u32)', 'sizeof(const char *)')
    methods = replace(methods, 'capacity > 0x3FFFFFFF', 'capacity > 0xffffffffu / sizeof(*vector->data)')
    # Empty vectors can have null storage. Skip pointer arithmetic and memory calls.
    methods = replace(methods, 'return last - first;', 'return first == last ? 0 : last - first;')
    methods = methods.replace('first + vector->size', 'vector->size ? first + vector->size : first')
    methods = re.sub(r'    (memcpy\(buffer\.data .+)\n    (memset\(first, .+)',
                     r'    if (moved) {\n        \1\n        \2\n    }', methods)
    return text + '\n\n/* Original vector algorithms instantiated for channel-name pointers. */\n' + methods.rstrip()


def native_declarations(relative, text):
    if not relative.endswith(('.c', '.cpp', '.h')):
        return text
    if relative.startswith('src/lobby/') or ('lobby' in relative and relative.endswith('.h')):
        # Lobby tree nodes store their color in bit zero of the parent link.
        text = re.sub(r'\bu32 (?=parent;|tagged;|\*(?:link|parentField);)', 'uintptr_t ', text)
        text = re.sub(r'((?:->(?:parent|tagged)|\*(?:link|parentField)) = )\(u32\)',
                      r'\1(uintptr_t)', text)
        text = re.sub(r'\bu32 (?=t = n->tagged;|\*tag\)|colorword;|\*\)&n->tagged)', 'uintptr_t ', text)
    return host_declarations(text, libc=relative != 'include/lobby_tree.h',
                             stdint=not relative.startswith('src/application/pokewalker/'))


def native_operands(relative, text):
    """Adapt repeated operations in the source, leaving individual call sites in their owner."""
    text = allocator_signatures(text)
    # The DS passes a 32-bit register address. The SDK's screen-specific
    # helpers keep the full host pointer when targeting native hardware.
    text = text.replace('G2x_SetBlendAlpha_((u32)&reg_G2_BLDCNT, ', 'G2_SetBlendAlpha(')
    text = text.replace('G2x_SetBlendAlpha_((u32)&reg_G2S_DB_BLDCNT, ', 'G2S_SetBlendAlpha(')
    if '/application/pokewalker/pokewalker_ir' in relative:
        # Only receive destinations are native addresses. Wire lengths remain u32.
        text = re.sub(r'\bu32 (address(?:Start)?)\b', r'uintptr_t \1', text)
        if relative.endswith('.c'):
            text = text.replace('gPokewalkerIrTransfer', 'gPokewalkerIrSync')
            text = text.replace('gPokewalkerIrProgress.', 'gPokewalkerIrSync.')
            text = text.replace('gPokewalkerIrBuffers.', 'gPokewalkerIrWork.')
            text = re.sub(r'\(u32\)(?=\(?gPokewalkerIrWork\.|gPokewalkerIrSync.data|buffer & 3)',
                          '(uintptr_t)', text)
        return text
    if relative == 'src/wifi_plaza/wifi_plaza_instrument.c':
        text = text.replace('_fadd(0x3F000000, _fflt(', '(0.5f + (f32)(')
        return re.sub(r'_ffix\(([xy])\)', r'((s32)\1)', text)
    if relative in ('src/lobby/lobby_chat_initialize.cpp', 'src/lobby/lobby_chat_manager_init.cpp',
                    'src/lobby/lobby_chat_split_string.cpp'):
        # These units use the same native LobbyString implementation for temporaries.
        return re.sub(r'\b(\w+)\.destroy\(\);', r'LobbyString_Destroy(&\1);', text)
    if relative == 'src/lobby/ppw_lobby_player_set.c':
        return channel_names(text)
    if relative == 'src/lobby/ppw_lobby_players_all_have_profiles.cpp':
        # These reconstructed types have incompatible definitions in other C++ members.
        symbols = r'\b(Value|Node|It|Pmf|Holder|Pred|Tree|Map|FindIfNot)\b'
        return re.sub(symbols, r'HG_PPWProfile_\1', text)
    return text


WALKER_HEADER = 'include/application/pokewalker/pokewalker_ir_internal.h'
WALKER_REQUESTS = 'src/application/pokewalker/pokewalker_ir_requests.c'


def walker_layout(root, relative, text):
    """Build the split work views from the complete fields in both original units."""
    requests = (root / WALKER_REQUESTS).read_text()
    header = (root / WALKER_HEADER).read_text()

    def structure(source, name):
        return span(source, f'typedef struct PokewalkerIr{name} {{', f'}} PokewalkerIr{name};')

    buffers = structure(requests, 'WorkBuffers')
    progress = structure(requests, 'WorkProgress')
    transfer = structure(header, 'Transfer')
    fields = transfer[transfer.index('    u8 command;'):transfer.index('} PokewalkerIrTransfer;')]
    sync = structure(requests, 'WorkSync')
    sync = sync[:sync.index('    u8 command;')] + fields + progress[progress.index('    u16 unk_3E;'):]
    sync = sync.replace('} PokewalkerIrWorkProgress;', '} PokewalkerIrWorkSync;')
    if relative == WALKER_HEADER:
        insert = 'extern PokewalkerIrWork gPokewalkerIrWork;'
        return replace(text, insert, '\n'.join((buffers, sync, progress, insert)))

    # Each original global is an alias of a field in one of two native allocations.
    # Ask Clang to compute the displacement and check every overlapping field.
    result = []
    for owner, view, start, source in (
        ('Work', 'WorkBuffers', 'messages', buffers),
        ('WorkSync', 'Transfer', 'queue', transfer),
        ('WorkSync', 'WorkProgress', 'totalChunks', progress),
    ):
        origin = f'__builtin_offsetof(PokewalkerIr{owner},{start})'
        if view == 'Transfer':
            origin += '+sizeof(void*)'
        for member in re.findall(r'^\s+\w+ \*?(\w+)(?:\[\w+\])?;', source, re.M):
            if member == 'unk_00':
                continue
            offset = f'__builtin_offsetof(PokewalkerIr{owner},{member})'
            local = f'__builtin_offsetof(PokewalkerIr{view},{member})'
            result.append(f'_Static_assert({offset} == {origin}+{local}, "Pokewalker shared storage ABI");')
    return text + '\n' + '\n'.join(result) + '\n'


def pc_box_state_returns(text):
    """Return the transition selected by each PCBoxStateFunc handler."""
    # The reconstructed void wrappers relied on the last call's result
    # surviving in the return register. Native inlining can discard it.
    def forward(match):
        body = match[0]
        # TrayClosed and HandleBagGiveCommand also have early exits.
        body = re.sub(r'(?m)^( +)(PCBox_\w+\(work[^;\n]*\);)\n\1return;$', r'\1return \2', body)
        return re.sub(r'\n    (PCBox_\w+\(work[^;\n]*\);)\n}$', r'\n    return \1\n}', body)

    text = re.sub(r'^(?:static )?void PCBox_(?:State_\w+|HandleBagGiveCommand)\(PCBoxWork \*work\) \{.*?^}',
                  forward, text, flags=re.M | re.S)
    text = replace(text, 'void PCBox_State_', 'enum PCBoxState PCBox_State_', count=42)
    return text.replace('static void PCBox_HandleBagGiveCommand', 'static enum PCBoxState PCBox_HandleBagGiveCommand')


def prepare_native(relative, text, *, root):
    """Reuse the declaration fixes required by both native and ARM32 compilation."""
    if relative in PRISTINE_COMPAT:
        text = apply_pristine_compat(relative, text)
    else:
        text = private_declarations(relative, text)
    if relative == 'src/party_menu_list_items.c':
        # Keep the original table as the only source of menu-to-callback mappings.
        # The menu stores an index, never a pointer truncated to a 32-bit word.
        table = span(text, 'static const u32 _02101CB8[]', '\n};')
        callbacks = table.replace('const u32', 'const PartyMonContextMenuActionFunc')
        callbacks = callbacks.replace('(u32)PartyMonContextMenuAction_', 'PartyMonContextMenuAction_')
        text = replace(text, table, callbacks.replace('LIST_CANCEL', 'NULL'))
    headers = SYSTEM_HEADERS.difference(_source_catalogue['local_includes'].get(relative, ()))
    text = re.sub(r'^#include "([^"]+)"', lambda m: f'#include <{m[1]}>' if m[1] in headers else m[0],
                  text, flags=re.MULTILINE)
    if relative in (WALKER_HEADER, WALKER_REQUESTS):
        text = walker_layout(root, relative, text)
    if relative in ('include/application/pc_box/pc_box_internal.h', 'src/application/pc_box/pc_box_states.c'):
        text = pc_box_state_returns(text)
    return native_declarations(relative, native_operands(relative, text))


def adapt(relative, text, root):
    if relative not in _local and relative in _shared:
        return middleware_source(relative, text)
    record = _local.get(relative)
    if record is None:
        raise ValueError('No native adaptation is registered: ' + relative)
    for name, expected in record['inputs'].items():
        path = root / name
        if _dependency_hash(path, file_identity(path)) != expected:
            raise ValueError('Native adaptation dependency drift: ' + name)
    output = apply_patch_record(relative, text, record, partial(prepare_native, root=root))
    if record.get('project_relative'):
        project = json.dumps(str(Path(__file__).resolve().parents[1]), ensure_ascii=False)[1:-1]
        output = output.replace('$PROJECT_ROOT', project)
    return output


def cli_patch():
    """Regenerate one reviewed recipe from original and edited source text."""
    import difflib
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--name', required=True)
    parser.add_argument('--original', type=Path, required=True)
    parser.add_argument('--adapted', type=Path, required=True)
    parser.add_argument('--write', action='store_true')
    args = parser.parse_args()
    shared = args.name in _shared and args.name not in _local
    path = SDK_RECIPES if shared else Path(__file__).parent / 'data/catalogue.json'
    section = _shared if shared else _local
    root = args.original.resolve().parents[len(Path(args.name).parts) - 1]
    prepare = None if shared else partial(prepare_native, root=root)
    if args.name not in section:
        parser.error('Select an existing registered source')
    original, adapted = args.original.read_text(), args.adapted.read_text()
    if section[args.name].get('project_relative'):
        project = json.dumps(str(Path(__file__).resolve().parents[1]), ensure_ascii=False)[1:-1]
        adapted = adapted.replace(project, '$PROJECT_ROOT')
    base = section[args.name].get('base')
    source = middleware_source(base, original) if base else original
    compiled = prepare(args.name, source) if prepare else source
    before = prepare_sdk(args.name, compiled, section[args.name]).splitlines(keepends=True)
    after = adapted.splitlines(keepends=True)
    edits = [[i, j-i, ''.join(after[a:b])] for op, i, j, a, b in
             difflib.SequenceMatcher(None, before, after, autojunk=False).get_opcodes()
             if op != 'equal']
    record = dict(section[args.name], sha256=digest(source), output_sha256=digest(adapted), edits=edits)
    if apply_patch_record(args.name, original, record, prepare) != adapted:
        raise ValueError('Recipe did not reproduce the reviewed output: ' + args.name)
    print(json.dumps(record, indent=2, ensure_ascii=False))
    if args.write:
        section[args.name] = record
        catalogue = read_catalogue(path)
        write_if_changed(path, json.dumps(catalogue, indent=2, ensure_ascii=False) + '\n')


def cli_native_source_batch():
    source_batch(lambda root, source, job: render_resolved(root, source, job['kind']))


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

def asset_types(kind, text, source):
    if kind == "zukan-enc-template":
        if (hashlib.sha256(text.encode()).hexdigest() != 'be5676e32c49f5c6a8a6e0bec069dc27fd0c2bcea00d8841bd69211ce35c139f'
                or file_sha256(source.with_name("zukan_enc.mk")) != '9afc2fbd6ef49abbc21133674cf71a451565c1273bb4f9762e7efd86b5e34988'):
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
    return sdk_data(kind, text, source)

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
        return lower_rc4(text)
    if relative == "lib/libVCT/src/vct_audio_send.c":
        text = apply_pristine_compat(relative, text)
    spec = read_catalogue(Path(__file__).parent / 'guest32/catalogue.json')['sdk_asm_adaptations']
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
    records, failures = {}, {}
    for relative in sorted(_registered):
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

CASE_COMPARE = (
    'lib/NitroDWC/src/sb_server.c', 'lib/NitroDWC/src/sb_serverlist.c',
    'src/chat/chat_channel.c', 'src/chat/chat_handlers.c', 'src/chat/chat_main.c',
    'lib/include/dwc/chat_internal.h',
    'lib/MSL_C/src/msl_string_extras.c',
)
LOWER = (
    'lib/NitroDWC/src/gp_operation.c', 'lib/NitroDWC/src/gp_connect.c',
    'lib/NitroDWC/src/gp_search.c', 'lib/NitroDWC/src/gs_platform.c',
)
PLACEMENT_NEW = (
    'src/lobby/lobby_event_deque_capacity.cpp', 'src/lobby/lobby_channel_map_insert_node.cpp',
    'src/lobby/lobby_user_id_set_copy_nodes.cpp',
)
AUTH = 'lib/NitroDWC/src/auth_request.c'
AVAILABILITY = 'lib/NitroDWC/src/available_check_poll.c'
DEQUE = 'src/lobby/lobby_event_deque_assign.cpp'
DEQUE_HEADER = 'include/lobby_event_deque.h'
NOTHROW_NEW = 'src/lobby/lobby_event_vector_assign_range.c'
SORT_DELETE = 'src/lobby/lobby_sort_stable_sort.c'
DEQUE_CAPACITY = 'src/lobby/lobby_event_deque_add_back_capacity.cpp'
POKEWALKER_ALIASES = 'src/application/pokewalker/pokewalker_ir_requests.c'
SINIT = ('src/battle/battle_main.c', 'src/application/ball_capsule_editor.c')
LCDC = ('src/field/field_motion_blur.c', 'src/application/legendary_cinematic.c')
TOUCHPAD = 'src/touchpad.c'
PROFILES = 'src/lobby/ppw_lobby_players_all_have_profiles.cpp'
WINDOWS_SOURCES = (*WINDOWS_WIFI, *CASE_COMPARE, *LOWER, *PLACEMENT_NEW,
           *LCDC, TOUCHPAD, PROFILES, SORT_DELETE, DEQUE_CAPACITY,
           AUTH, AVAILABILITY, DEQUE, DEQUE_HEADER, NOTHROW_NEW, POKEWALKER_ALIASES, *SINIT)


def rewrite_windows(text, pattern, updated, count=None):
    result, changed = re.subn(pattern, updated, text, flags=re.M)
    if not changed or (count is not None and changed != count):
        raise ValueError(f'Win64 adaptation found {changed} instances of {pattern!r}')
    return result


def adapt_windows(relative, text):
    if relative in LCDC:
        return rewrite_windows(text, r'^u32 GX_GetBankForLCDC\(void\);$', '', 1)
    if relative == TOUCHPAD:
        return rewrite_windows(text, r'^(?:void TP_WaitBusy|u32 TP_CheckBusy)\(u32\);$', '', 2)
    if relative == PROFILES:
        # ov45_02255200 stores a function pointer and a zero this-adjustment.
        return '#pragma pointers_to_members(full_generality, multiple_inheritance)\n' + text
    if relative in WINDOWS_WIFI:
        return windows_wifi(relative, text)
    if relative == AUTH:
        return rewrite_windows(text, r'^extern u32 wcslen\(const u16 \*s\);$', '#include <wchar.h>', 1)
    if relative in CASE_COMPARE:
        if relative.endswith('msl_string_extras.c'):
            text = rewrite_windows(text, r'\bstricmp\b', 'HG_MslStrICmp')
        return rewrite_windows(text, r'\bstrnicmp\b', 'HG_MslStrNICmp')
    if relative in LOWER:
        text = re.sub(r'extern void _strlwr\(', 'extern char *_strlwr(', text)
        return rewrite_windows(text, r'\b_strlwr\b', 'HG_MslStrLower')
    if relative in PLACEMENT_NEW:
        return rewrite_windows(text, r'operator new\(unsigned long,', 'operator new(__SIZE_TYPE__,', 1)
    if relative == POKEWALKER_ALIASES:
        return rewrite_windows(text, r'(?<=[ ,])_gPokewalkerIr', 'gPokewalkerIr', 21)
    if relative in SINIT:
        text = rewrite_windows(text, r'\(\*NitroStaticInit_\[\]\)', '(*const NitroStaticInit_[])', 1)
        return rewrite_windows(text, r'__DATA,__ntr_sinit', '.ntrinit', 1)
    if relative == NOTHROW_NEW:
        text = rewrite_windows(text, r'^extern char _ZSt7nothrow\[\];$', '', 1)
        text = rewrite_windows(text, r'_ZnamRKSt9nothrow_t\(u32, void \*\)', 'HG_LobbyAllocate(__SIZE_TYPE__)', 1)
        return rewrite_windows(text, r'_ZnamRKSt9nothrow_t\((.+), _ZSt7nothrow\)', r'HG_LobbyAllocate(\1)', 1)
    if relative == SORT_DELETE:
        return rewrite_windows(text, r'\b_ZdaPv\b', 'HG_LobbyDelete', 2)
    if relative == DEQUE_CAPACITY:
        return rewrite_windows(text, r'^extern ((?:char|u32) gLobby(?:Str_DequeLengthError|DequeMaxSize)\w*)',
                               r'extern "C" \1', 3)
    if relative == AVAILABILITY:
        text = rewrite_windows(text, r'\\n\.alt_entry _ov00_\w+', '', 5)
        return rewrite_windows(text, r'(?<=[ .,_])_(?=ov00_|HG_NativeAvailableCheckState)', '')
    if relative == DEQUE_HEADER:
        return rewrite_windows(text, r'^(    LobbyEventDequeIterator\(const LobbyEventDequeIterator &other\).*)$',
                       r'    LobbyEventDequeIterator() = default;\n\1', 1)
    if relative == DEQUE:
        start = text.index('// ARM64 ABI bridge only;')
        stop = text.index('#include <nitro/code32.h>', start)
        return text[:start] + '''// Bridge the original C out-parameter ABI with the compiler's Win64 return ABI.
extern "C" void HG_LobbyIteratorAtOut(LobbyEventDequeIterator *, LobbyEventDeque *, u32)
    __asm__("LobbyEventDeque_IteratorAt");

static LobbyEventDequeIterator HG_LobbyIteratorAtNative(LobbyEventDeque *deque, u32 index) {
    LobbyEventDequeIterator result;
    HG_LobbyIteratorAtOut(&result, deque, index);
    return result;
}

''' + text[stop:]
    raise ValueError(f'Unknown Win64 adaptation: {relative}')


def render_resolved(root,source,kind):
    """Batch entry: paths were already canonicalized and ownership-checked."""
    relative = source.relative_to(root).as_posix()
    original = source.read_text()
    if kind == "native":
        result = adapt(relative, original, root)
    elif kind == 'windows-native':
        source_text = adapt(relative, original, root) if relative in _registered else original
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


if __name__ == "__main__":
    from source_rules import dispatch
    dispatch('native_sources',
             patch=cli_patch,
             native_source_batch=cli_native_source_batch,
             native_sources=main)
