"""Cross-compile engine probes and adapt native sources and overlay contracts to Win64."""
import argparse
from collections import defaultdict
import json
import struct
import sys
import tempfile
import hashlib
from pathlib import Path
import re
import subprocess


def ensure_fx(root, output, env, run):
    """Build the host tool once for the probe, SDK and game in this configuration."""
    tool = root / 'upstream/pokeheartgold/tools/gen_fx_consts'
    data = root / 'upstream/libntr/gen/nitro/fx'
    generator = output / 'bin/tools/gen_fx_consts'
    generated = output / 'generated'
    header = generated / 'include/nitro/fx/fx_const.h'
    sources = [tool / name for name in ('main.c', 'fx_data.c', 'fx_encode.c')]

    def stale(target, inputs):
        return not target.is_file() or any(path.stat().st_mtime_ns > target.stat().st_mtime_ns
                                            for path in inputs)

    if stale(generator, [*sources, *tool.glob('*.h')]):
        generator.parent.mkdir(parents=True, exist_ok=True)
        run(['cc', f'-DSOURCE_DIR="{data}"', *sources, '-lm', '-o', generator],
            output / 'logs/fx-generator.log', env)
    if stale(header, [generator, data / 'fx_const.csv']):
        header.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run([generator, header.relative_to(generated)], cwd=generated, check=True)
    return generator


def build_sources(root, output, game, config, target, toolchain, env, run):
    upstream=root/'upstream'/config['upstream']
    sdk=root/'upstream/libntr'
    generated=output/'generated'
    flags=['-std=c11','-O2','-UNDEBUG','-DSDK_PORT','-DSDK_64BIT','-DSDK_BUILD_WIN64','-DSDK_NATIVE_G3','-DSDK_VERSION_MAJOR=4',
           '-DSDK_X86' if target=='windows-x86_64' else '-DSDK_AARCH64',
           '-I'+str(sdk/'include'), '-I'+str(generated/'include'),
           # HeartGold has its own assert.h. Keep the CRT's <assert.h> available.
           '-iquote' if config['implementation'] == 'heartgold' else '-I', str(upstream/'include')]
    cc=toolchain/'bin'/('x86_64-w64-mingw32-clang' if target=='windows-x86_64' else 'aarch64-w64-mingw32-clang')
    obj=output/'obj/sources';obj.mkdir(parents=True,exist_ok=True)
    if config['implementation']=='heartgold':
        ensure_fx(root, output, env, run)
        flags+=['-idirafter',str(upstream/'lib/include'),*('-D'+s for s in config['defines'])]
        sources=[upstream/'src/string_util.c',root/'gen4/tests/strings.c']
        name='test_original_string'
    else:
        # The exact minimal header environment used by cmake/platinum.cmake.
        flags+=['-DGEN4_PLATINUM','-DSDK_DATA_ONLY','-DPM_KEEP_ASSERTS','-include','nitro/types.h','-include','global/assert.h']
        sources=[upstream/'src/charcode.c',upstream/'src/charcode_util.c',root/'gen4/tests/strings.c']
        name='test_original_charcode'
    objects=[]
    for source in sources:
        dest=obj/(source.stem+'.obj')
        run([cc,*flags,'-c',source,'-o',dest],output/'logs'/('source-'+source.stem+'.log'),env)
        objects.append(dest)
    run([cc,*objects,'-o',output/'bin'/(name+'.exe')],output/'logs/source-link.log',env)
    return name


def build_guest(root, output, game, config, target, toolchain, env, run):
    llvm=Path(env.get('GEN4_LLVM_ROOT',root/'build/toolchains/LLVM-23.1.7-Linux-X64'))
    lowerer=output/'bin/tools/guest32-lower'
    if not lowerer.exists(): raise ValueError('Build --stage compiler for this game/target first.')
    generated=output/'generated/guest32';generated.mkdir(parents=True,exist_ok=True)
    upstream=root/'upstream'/config['upstream'];sdk=root/'upstream/libntr'
    cc=toolchain/'bin'/('x86_64-w64-mingw32-clang' if target=='windows-x86_64' else 'aarch64-w64-mingw32-clang')
    probe=generated/'target.c';probe.write_text('int gen4_target;\n')
    run([cc,'-S','-emit-llvm',probe,'-o',generated/'target.ll'],output/'logs/guest-target-layout.log',env)
    text=(generated/'target.ll').read_text()
    triple=re.search(r'target triple = "([^"]+)"',text)[1]
    layout=re.search(r'target datalayout = "([^"]+)"',text)[1]
    front=[llvm/'bin/clang','--target=armv5te-none-eabi','-ffreestanding','-fno-builtin','-O0','-fsigned-char',
           '-fno-short-enums','-Xclang','-disable-O0-optnone','-Xclang','-disable-llvm-passes',
           '-I'+str(generated.parent/'include'),'-S','-emit-llvm']
    if game=='platinum':
        original=upstream/'src/charcode_util.c';data=original.read_bytes()
        # The same complete-input guard and unused string.h removal as the reference.
        if hashlib.sha256(data).hexdigest()!='aa54f023379504eef807b760bbcef9f1ac12feb25ebcf11334ce89f67f8f54d7':
            raise ValueError('Review the original charcode freestanding adaptation for changed source.')
        source=generated/'charcode_util.c';source.write_bytes(data.replace(b'#include <string.h>\n',b''))
        front+=['-DSDK_DATA_ONLY','-DSDK_32BIT','-I'+str(sdk/'include'),'-I'+str(upstream/'include'),'-include','nitro/types.h']
        entries=['CharCode_Copy','CharCode_Length','CharCode_Compare']
        native=['charcode','charcode_util'];defines=['-DGEN4_PLATINUM']
    else:
        source=upstream/'src/string_util.c'
        # Original guest SDK headers retain the DS layouts; native SDK headers
        # are used independently by --stage sources. Keep legacy diagnostics.
        front+=['-DSDK_ARM9','-DSDK_VERSION_MAJOR=4','-Wno-error=implicit-int',
                '-I'+str(upstream/'include'),'-I'+str(upstream/'lib/include'),'-I'+str(upstream/'lib/NitroSDK/include')]
        entries=['CopyU16StringArray','StringLength','StringNotEqual'];native=['string_util'];defines=[]
    run([*front,source,'-o',generated/'guest.arm.ll'],output/'logs/guest-frontend.log',env)
    command=[lowerer,generated/'guest.arm.ll',generated/'native.ll','--target-triple',triple,'--target-data-layout',layout,'--prefix','g32_']
    for entry in entries:command+=['--entry',entry]
    run(command,output/'logs/guest-lower.log',env)
    obj=output/'obj/sources/guest32.obj'
    run([cc,'-O2','-c',generated/'native.ll','-o',obj],output/'logs/guest-object.log',env)
    run([cc,'-std=c11','-O2','-UNDEBUG','-DGEN4_GUEST',*defines,root/'gen4/tests/strings.c',obj,
         *(output/'obj/sources'/(name+'.obj') for name in native),'-o',output/'bin/test_guest32.exe'],output/'logs/guest-link.log',env)


WIFI_FORMAT = (
    'src/wifi_setup/wifi_setup_screens.c',
    'src/wifi_setup/wifi_setup_settings.c',
    'src/wifi_setup/wifi_setup_error_screen.c',
)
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
POKEWALKER_ALIASES = 'src/application/pokewalker/pokewalker_ir_requests.c'
DWC_STATUS = 'lib/NitroDWC/asm/dwc_lib_data.s'
LOBBY_ALIASES = tuple(f'src/lobby/lobby_chat_{name}.cpp' for name in (
    'on_enum_channels', 'on_enum_users', 'channel_callbacks', 'channel_queries',
    'get_channel_mode_async', 'enter_channel'))
SINIT = ('src/battle/battle_main.c', 'src/application/ball_capsule_editor.c')
SOURCES = (*WIFI_FORMAT, *CASE_COMPARE, *LOWER, *PLACEMENT_NEW, *LOBBY_ALIASES,
           AUTH, AVAILABILITY, DEQUE, DEQUE_HEADER, NOTHROW_NEW, POKEWALKER_ALIASES,
           DWC_STATUS, *SINIT)


def rewrite(text, pattern, updated, count=None):
    result, changed = re.subn(pattern, updated, text, flags=re.M)
    if not changed or (count is not None and changed != count):
        raise ValueError(f'Win64 adaptation found {changed} instances of {pattern!r}')
    return result


def adapt_windows(relative, text):
    if relative in WIFI_FORMAT:
        return rewrite(text, r'^extern int swprintf\([^\n]+\);$', '#include <wchar.h>', 1)
    if relative == AUTH:
        return rewrite(text, r'^extern u32 wcslen\(const u16 \*s\);$', '#include <wchar.h>', 1)
    if relative in CASE_COMPARE:
        if relative.endswith('msl_string_extras.c'):
            text = rewrite(text, r'\bstricmp\b', 'HG_MslStrICmp')
        return rewrite(text, r'\bstrnicmp\b', 'HG_MslStrNICmp')
    if relative in LOWER:
        text = re.sub(r'extern void _strlwr\(', 'extern char *_strlwr(', text)
        return rewrite(text, r'\b_strlwr\b', 'HG_MslStrLower')
    if relative in PLACEMENT_NEW:
        return rewrite(text, r'operator new\(unsigned long,', 'operator new(__SIZE_TYPE__,', 1)
    if relative in LOBBY_ALIASES:
        return rewrite(text, r'(?<=")_Lobby(?=(?:Chat_Get\w+|RequestMap_Find)")', 'Lobby')
    if relative == POKEWALKER_ALIASES:
        return rewrite(text, r'(?<=[ ,])_gPokewalkerIr', 'gPokewalkerIr', 21)
    if relative == DWC_STATUS:
        text = rewrite(text, r'^\.section __DATA,__data$', '.section .ntrdata,"dw"')
        return rewrite(text, r'(^\.globl |^)_([a-zA-Z_][\w]*(?=:$|$))', r'\1\2')
    if relative in SINIT:
        text = rewrite(text, r'\(\*NitroStaticInit_\[\]\)', '(*const NitroStaticInit_[])', 1)
        return rewrite(text, r'__DATA,__ntr_sinit', '.ntrinit', 1)
    if relative == NOTHROW_NEW:
        return rewrite(text, r'\b_ZnamRKSt9nothrow_t\b', '_ZnayRKSt9nothrow_t', 2)
    if relative == AVAILABILITY:
        text = rewrite(text, r'\\n\.alt_entry _ov00_\w+', '', 5)
        return rewrite(text, r'(?<=[ .,_])_(?=ov00_|HG_NativeAvailableCheckState)', '')
    if relative == DEQUE_HEADER:
        return rewrite(text, r'^(    LobbyEventDequeIterator\(const LobbyEventDequeIterator &other\).*)$',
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


def adapt_source():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--list', action='store_true')
    p.add_argument('--relative')
    p.add_argument('--input', type=Path)
    p.add_argument('--output', type=Path)
    args = p.parse_args()
    if args.list:
        print(';'.join(SOURCES))
        return
    if not all((args.relative, args.input, args.output)):
        p.error('Specify --relative, --input, and --output')
    result = adapt_windows(args.relative, args.input.read_text())
    args.output.parent.mkdir(parents=True, exist_ok=True)
    if not args.output.exists() or args.output.read_text() != result:
        args.output.write_text(result)


def inventory(nm, rows, include_weak=False):
    owners = {str(Path(path)): owner for owner, path in rows}
    definitions = defaultdict(dict)
    undefined = defaultdict(set)
    if not owners:
        return definitions, undefined
    output = subprocess.check_output([nm, '-g', '-P', '-A', *owners], text=True)
    for line in output.splitlines():
        origin, sep, record = line.partition(': ')
        fields = record.split()
        if not sep or len(fields) < 2:
            continue
        path = origin.split('[', 1)[0] if '.a[' in origin else origin
        owner = owners[path]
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


def write(path, data):
    if not path.exists() or path.read_text() != data:
        path.write_text(data)


def contract(args):
    args.output = args.output.resolve()
    modules = {}
    rows = []
    for line in args.manifest.read_text().splitlines():
        owner, filename, *archives = line.split('\t')
        modules[owner] = filename
        rows.extend((owner, path) for path in archives if path)
    definitions, undefined = inventory(args.nm, rows)
    standard, _ = inventory(args.nm, [('main', path) for path in args.cxx_runtime], include_weak=True)
    providers = {}
    for owner in modules:
        for name in definitions[owner]:
            if name == '__clang_call_terminate' or cpp_runtime_symbol(name):
                continue
            prior = providers.setdefault(name, owner)
            if prior != owner:
                raise ValueError(f'Competing COFF providers for {name}: {prior}, {owner}')
    imports = defaultdict(lambda: defaultdict(set))
    exports = defaultdict(dict)
    for owner in modules:
        for name in sorted(undefined[owner] - definitions[owner].keys()):
            provider = providers.get(name)
            if provider is not None:
                imports[owner][provider].add(name)
                exports[provider][name] = definitions[provider][name]
            elif owner != 'main' and cpp_runtime_symbol(name) and name in standard['main']:
                # Keep exception TLS and C++ allocator state in the launcher.
                imports[owner]['main'].add(name)
                exports['main'][name] = standard['main'][name]
        if owner != 'main':
            exports[owner][f'HG_NativeOverlay{owner}_ID'] = False
            exports[owner]['HG_OverlayCRTBegin'] = False
            exports[owner]['HG_OverlayCRTEnd'] = False
            exports[owner]['HG_OverlayLinkABI'] = False

    args.output.mkdir(parents=True, exist_ok=True)
    for owner, filename in modules.items():
        definition = args.output / f'{owner}.def'
        functions = [f'    {name}' if code else f'    {name} DATA'
                     for name, code in sorted(exports[owner].items())]
        write(definition, '\n'.join(['EXPORTS', *functions, '']))
        output = args.output / f'{owner}.lib'
        with tempfile.TemporaryDirectory(dir=args.output) as temp:
            staged = Path(temp) / output.name
            subprocess.run([args.dlltool, '-m', args.machine, '-D', filename,
                            '-d', definition, '-l', staged], check=True)
            if not output.exists() or output.read_bytes() != staged.read_bytes():
                staged.replace(output)
        links = sorted(imports[owner])
        if owner == 'main':
            # The reference registers every original logical image, including
            # archives that are reached only through the cartridge overlay ID.
            links.extend(key for key in modules if key != 'main' and key not in links)
        paths = [definition, *(args.output / f'{key}.lib' for key in links)]
        write(args.output / f'{owner}.rsp', ''.join(json.dumps(str(path)) + '\n' for path in paths))

    write(args.output / 'providers.json', json.dumps({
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


def audit(args):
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


def link_overlays():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--manifest', type=Path)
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
        audit(args)
    else:
        contract(args)


if __name__ == '__main__':
    if '--list' in sys.argv or '--relative' in sys.argv:
        adapt_source()
    else:
        link_overlays()
