"""Select the existing port, target settings and isolated build outputs."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import gzip
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import time
from tempfile import mkdtemp
from dependencies import ROOT, LOCK_FILE, bootstrap, platinum_tools, setup
from desktop import TITLES, install_desktop

TARGET_FIELDS = ('GEN4_SYSTEM', 'GEN4_PROCESSOR', 'GEN4_TRIPLE', 'GEN4_BACKEND', 'GEN4_LIBRARIES')
WINDOWS_LIBRARIES = 'user32 kernel32 winmm ws2_32'
MACOS_FRAMEWORKS = 'Metal Foundation CoreFoundation AppKit QuartzCore AudioToolbox GameController'
TARGET_CONFIG = {
    'windows-x86_64': ('Windows', 'x86_64', 'x86_64-pc-windows-msvc', 'vulkan', WINDOWS_LIBRARIES),
    'windows-arm64': ('Windows', 'ARM64', 'aarch64-pc-windows-msvc', 'vulkan', WINDOWS_LIBRARIES),
    'macos-arm64': ('Darwin', 'arm64', 'arm64-apple-macosx14.0.0', 'metal', MACOS_FRAMEWORKS),
    'macos-x86_64': ('Darwin', 'x86_64', 'x86_64-apple-macosx14.0.0', 'metal', MACOS_FRAMEWORKS),
    'linux-x86_64': ('Linux', 'x86_64', 'x86_64-unknown-linux-gnu', 'vulkan', 'pthread dl'),
    'linux-arm64': ('Linux', 'aarch64', 'aarch64-unknown-linux-gnu', 'vulkan', 'pthread dl'),
}
TARGETS = tuple(TARGET_CONFIG)
GAMES = json.loads(LOCK_FILE.read_text())['games']
DESKTOP_GAMES = ('heartgold', 'platinum')
WINDOWS_INPUTS = ROOT / 'build/windows-inputs'

def default_target():
    arm64 = platform.machine().lower() in ('arm64', 'aarch64')
    if sys.platform == 'darwin':
        return 'macos-arm64' if arm64 else 'macos-x86_64'
    return 'windows-arm64' if arm64 else 'windows-x86_64'

def settings(target):
    return dict(zip(TARGET_FIELDS, TARGET_CONFIG[target]))

def maintained_files():
    entries = subprocess.check_output(
        ['git', 'ls-files', '-co', '--exclude-standard', '-z'], cwd=ROOT
    ).decode().split('\0')
    return sorted({ROOT / name for name in entries if name and os.path.lexists(ROOT / name)})


def embedded_lines(value):
    """Include source emitted by the build even when stored in a data catalogue."""
    if isinstance(value, str):
        return len(value.splitlines()) if '\n' in value else 0
    if isinstance(value, list):
        return sum(map(embedded_lines, value))
    if isinstance(value, dict):
        if 'new' in value and 'old' in value:
            return len(value['new'].splitlines())
        if 'edits' in value and 'output_sha256' in value:
            return sum(len(text.splitlines()) for _, _, text in value['edits'])
        if 'adapted' in value and 'original' in value:
            return len(value['adapted'].splitlines())
        # Original assembly samples and LLVM diagnostic dumps are reference data.
        return sum(embedded_lines(v) for k, v in value.items() if k not in ('original_functions', 'llvm'))
    return 0


def show_metrics():
    files = maintained_files()
    shared = production = tests = embedded = 0
    issues = []
    for path in files:
        name = path.relative_to(ROOT)
        if path.is_symlink() or not path.is_file():
            issues.append(f'External source or symlink: {name}')
            continue
        if name.suffix == '.md' or str(name) in ('.gitattributes', '.gitignore'):
            continue
        raw = path.read_bytes()
        if path.suffix == '.gz':
            raw = gzip.decompress(raw)
        if path.suffix in ('.patch', '.diff'):
            issues.append(f'Patch file: {name}')
        if path.name.removesuffix('.gz').endswith('.json'):
            lines = embedded_lines(json.loads(raw))
            embedded += lines
        else:
            # Count new source formats by default, including shaders and templates.
            lines = len(raw.splitlines())
            if b'\0' in raw:
                issues.append(f'Unclassified binary: {name}')
        if 'tests' in name.parts or str(name) == 'test.sh':
            tests += lines
        else:
            production += lines
            if str(name) in ('build.sh', 'run_cmd') or name.parts[:2] in (('gen4', 'build'), ('gen4', 'common')):
                shared += lines
    fraction = shared / production if production else 0
    print(f'Shared production code   {fraction:.2%}   ({shared:,} of {production:,} lines, minimum 66%)')
    print(f'Maintained files         {len(files):,}   (maximum 50)')
    print(f'Source lines             {production + tests:,}   (maximum 12,000)')
    print(f'Included in total        {tests:,} test lines, {embedded:,} embedded source lines')
    for issue in issues:
        print(issue)
    return int(bool(issues) or fraction < 0.66 or len(files) > 50 or production + tests > 12000)


def run(command, log, env=None, cwd=ROOT):
    log.parent.mkdir(parents=True, exist_ok=True)
    argv = list(map(str, command))
    if os.name == 'nt' and '-S' in argv and Path(argv[0]).name.lower() == 'cmake.exe':
        # CMake copies cache entries into quoted .cmake files. A Windows
        # user directory can otherwise introduce a literal backslash-U escape.
        argv = [arg.replace('\\', '/') if arg.startswith('-D') else arg for arg in argv]
    trace = (env or os.environ).get('GEN4_VERBOSE') == '1'
    quiet = ('--build' in argv or log.name == 'resources.log') and not trace
    if quiet:
        print(f'  Building {log.stem.removesuffix("-build")} …', flush=True)
    with log.open('w') as output:
        output.write(json.dumps(argv) + '\n')
        output.flush()
        process = subprocess.Popen(argv, cwd=cwd, env=env, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, text=True)
        for line in process.stdout:
            output.write(line)
            if trace or (not quiet and not line.startswith('HG_SYSTEM_BIND_VARIANT ')):
                print(line, end='', flush=True)
        rc = process.wait()
    if rc:
        if quiet:
            errors = [line for line in log.read_text().splitlines() if 'error:' in line or 'FAILED:' in line]
            print('\n'.join(errors[:8] or log.read_text().splitlines()[-8:]), file=sys.stderr)
        print(f'Failed command log  {log}', file=sys.stderr)
        raise subprocess.CalledProcessError(rc, command)


def check_build_layout(output, source):
    """Preserve stale CMake trees after a checkout move or a source-layout change."""
    obj = output / 'obj'
    tools = ROOT / 'gen4/build/cmake'
    projects = {obj: source, obj / 'game': source}
    projects.update((obj / stage, tools) for stage in ('assets', 'compiler', 'host', 'sdk', 'sources'))
    for directory, project in projects.items():
        cache = directory / 'CMakeCache.txt'
        if not cache.is_file():
            continue
        values = dict(re.findall(r'^CMAKE_(HOME_DIRECTORY|CACHEFILE_DIR):INTERNAL=(.*)$',
                                 cache.read_text(), re.M))
        old = Path(values.get('HOME_DIRECTORY', project))
        location = Path(values.get('CACHEFILE_DIR', directory))
        if old.resolve() == project.resolve() and location.resolve() == directory.resolve():
            continue
        backup = Path(mkdtemp(dir=output, prefix='previous-'))
        directory.rename(backup / directory.name)
        print(f'Build paths changed. Preserved the old {directory.name} tree in {backup}.')


def compiler_root():
    if root := os.environ.get('GEN4_LLVM_ROOT'):
        return Path(root).resolve()
    raise ValueError('Set GEN4_LLVM_ROOT to native LLVM 23.')


def executable(directory, name):
    return directory / (name + '.exe' if os.name == 'nt' else name)


def llvm_root(env):
    return Path(env.get('GEN4_LLVM_ROOT', ROOT / 'build/toolchains/LLVM-23.1.7-Linux-X64'))


def cmake():
    if os.name == 'nt':
        from cmake import CMAKE_BIN_DIR
        return str(Path(CMAKE_BIN_DIR) / 'cmake.exe')
    local = ROOT / 'build/toolchains/python/cmake/data/bin/cmake'
    return str(local) if local.exists() else 'cmake'


def windows_ninja():
    from importlib.metadata import distribution
    # PackagePath uses POSIX separators, but uv 0.9.5 writes Windows paths
    # in RECORD. Ask the installed distribution for native paths first.
    paths = (entry.locate() for entry in distribution('ninja').files or ())
    matches = [path for path in paths if path.name == 'ninja.exe' and path.is_file()]
    if len(matches) != 1:
        raise SystemExit(f'Expected one ninja.exe in the uv-managed Ninja package, found {len(matches)}.')
    return matches[0].resolve()


def windows_generator():
    # Pin every stage to the same tools, even if it has an older CMake cache.
    tools = compiler_root() / 'bin'
    mingw = os.environ.get('GEN4_MINGW')
    resource = 'llvm-windres.exe' if mingw else 'llvm-rc.exe'
    return ['-G', 'Ninja', f'-DCMAKE_MAKE_PROGRAM={Path(os.environ["GEN4_NINJA"]).as_posix()}',
            f'-DCMAKE_ASM_COMPILER={tools.as_posix()}/clang.exe',
            f'-DCMAKE_AR={tools.as_posix()}/llvm-ar.exe', f'-DCMAKE_RANLIB={tools.as_posix()}/llvm-ranlib.exe',
            f'-DCMAKE_RC_COMPILER={tools.as_posix()}/{resource}', f'-DPython3_EXECUTABLE={Path(sys.executable).as_posix()}',
            *([] if mingw else ['-DCMAKE_LINKER_TYPE=LLD', '-DCMAKE_MSVC_RUNTIME_LIBRARY=MultiThreaded'])]


def prepare_yyjson(source, output):
    """Apply Platinum's byte-span and parser fixes only to a build-tree copy."""
    patches = ROOT / 'upstream/pokeplatinum/subprojects/packagefiles/yyjson_patch'
    target = output / 'src'
    target.mkdir(parents=True, exist_ok=True)
    names = ('fix-trailing-comma-errpos', 'feat-value-spans', 'arm-f64_pow10_table-unused')
    inputs = [source / 'src/yyjson.c', source / 'src/yyjson.h',
              *(patches / (name + '.patch') for name in names)]
    key = hashlib.sha256(b''.join(path.read_bytes() for path in inputs)).hexdigest()
    outputs = [target / 'yyjson.c', target / 'yyjson.h', output / 'include/yyjson.h']
    receipt = output / '.yyjson-inputs'
    def record():
        return dict(inputs=key, outputs=[hashlib.sha256(path.read_bytes()).hexdigest() for path in outputs])
    try:
        if json.loads(receipt.read_text()) == record():
            return
    except (OSError, ValueError):
        pass
    for name in ('yyjson.c', 'yyjson.h'):
        shutil.copyfile(source / 'src' / name, target / name)
    directory = output.relative_to(ROOT).as_posix()
    for name in names:
        subprocess.run(['git', 'apply', '--no-index', '--directory=' + directory,
                        '--include=' + directory + '/src/*', patches / (name + '.patch')], cwd=ROOT, check=True)
    if 'beginning of value-span' not in (target / 'yyjson.h').read_text():
        raise ValueError('Failed to apply Platinum yyjson patches')
    shutil.copyfile(target / 'yyjson.h', output / 'include/yyjson.h')
    receipt.write_text(json.dumps(record()) + '\n')


def windows_inputs(args):
    """Build shared shader and image tools once for both games."""
    source = ROOT / 'upstream/windows'
    output = WINDOWS_INPUTS
    tools = compiler_root() / 'bin'
    game = args.stage == 'game'
    run([cmake(), '-S', ROOT / 'gen4/build/cmake/windows', '-B', output, *windows_generator(),
         f'-DCMAKE_C_COMPILER={tools / "clang.exe"}', f'-DCMAKE_CXX_COMPILER={tools / "clang++.exe"}',
         '-DCMAKE_BUILD_TYPE=Release', '-DCMAKE_CXX_FLAGS_RELEASE=-O0 -DNDEBUG',
         f'-DINPUTS={source}', f'-DGAME_ASSETS={int(game)}'],
        output / 'logs/configure.log')
    run([cmake(), '--build', output, '--target', 'inputs', '--parallel', args.jobs],
        output / 'logs/inputs-build.log')


def resource_signature(game, recipes, inputs):
    digest = hashlib.sha256()
    for path in [LOCK_FILE, *sorted((ROOT / 'gen4/build/cmake/windows/crt').glob('*.h')),
                 *(recipes / name for name in
                 ('data.json', 'resources.py', 'archives.py', 'tools.py', 'windows.h.in', 'batch.c')),
                 *(inputs / name for name in ('include/png.h', 'include/zlib.h', 'lib/libpng16.lib',
                                              'lib/zlib.lib', 'include/yyjson.h', 'src/yyjson.c'))]:
        digest.update(path.read_bytes())
    # DirEntry.stat reuses Windows directory metadata, without opening each file.
    def scan(path):
        with os.scandir(path) as entries:
            for item in sorted(entries, key=lambda e: e.name):
                if item.name in ('.git', '__pycache__'):
                    continue
                digest.update(os.fsencode(item.name))
                if item.is_dir(follow_symlinks=False):
                    scan(item.path)
                else:
                    info = item.stat()
                    digest.update(f'{info.st_mtime_ns}:{info.st_size}'.encode())
    digest.update((game.parent / 'libntr/include/nitro/types.h').read_bytes())
    for directory in ('res', 'generated', 'asm', 'include', 'tools', 'src/battle/trainer_ai', 'subprojects/metang'):
        scan(game / directory)
    return digest.hexdigest()


def platinum_assets(output, env, jobs):
    """Run the complete pinned data recipes and verify every cartridge input."""
    game = ROOT / 'upstream/pokeplatinum'
    recipes = ROOT / 'gen4/platinum/assets'
    source = output / 'generated/platinum-source'
    assets = output / 'generated/platinum'
    source.mkdir(parents=True, exist_ok=True)
    for name in ('generated', 'include', 'asm', 'res', 'tools', 'src', 'subprojects', 'libntr'):
        target = (game.parent if name == 'libntr' else game) / name
        link = source / name
        if not link.exists():
            if os.name == 'nt':
                subprocess.run(['cmd.exe', '/d', '/c', 'mklink', '/J', link, target], check=True)
            else:
                link.symlink_to(target, target_is_directory=True)
        if not link.samefile(target):
            raise ValueError(f'Unexpected Platinum source directory: {link}')
    if os.name == 'nt':
        assets.mkdir(exist_ok=True)
        stamp = assets / '.resources'
        signature = resource_signature(game, recipes, WINDOWS_INPUTS)
        if not stamp.exists() or stamp.read_text() != signature or not (assets / 'trainer_ai.bin').exists():
            stamp.unlink(missing_ok=True)
            run([sys.executable, '-B', recipes / 'resources.py', WINDOWS_INPUTS, jobs],
                output / 'logs/resources.log', env, cwd=assets)
    else:
        meson_resources(game, output, assets, source, recipes, env, jobs)
    sys.path[:0] = [str(recipes), str(ROOT / 'gen4/common/compiler')]
    from cartridge import package
    package(game, assets, output / 'generated/cartridge')
    if os.name == 'nt' and not stamp.exists():
        stamp.write_text(signature)
    return assets


def meson_resources(game, output, assets, source, recipes, env, jobs):
    meson = platinum_tools(game)
    for name in ('meson.build', 'compile-data.sh', 'script.sh'):
        target = source / name
        if not target.is_file() or target.read_bytes() != (recipes / name).read_bytes():
            shutil.copy(recipes / name, target)
    llvm = llvm_root(env)
    # Keep the upstream Meson toolchain for existing macOS builds.
    host = dict(env, CC='gcc', CXX='g++')
    if sys.platform == 'darwin':
        llvm = Path(subprocess.check_output(['brew', '--prefix', 'llvm'], text=True).strip())
        host['CC'], host['CXX'] = 'gcc-14', 'g++-14'
        png = subprocess.check_output(['brew', '--prefix', 'libpng'], text=True).strip()
        host['PKG_CONFIG_PATH'] = str(Path(png) / 'lib/pkgconfig')
    host['PATH'] = os.pathsep.join((str(llvm / 'bin'), str(Path(sys.executable).parent), env['PATH']))
    source_path, assets_path = (p.relative_to(ROOT).as_posix() for p in (source, assets))
    if not (assets / 'build.ninja').is_file():
        run([*meson, 'setup', assets_path, source_path, '--force-fallback-for=yyjson'],
            output / 'logs/resources-configure.log', host)
    run(['ninja', '-C', assets_path, '-j', jobs, '--quiet', 'resources'], output / 'logs/resources.log', host)


def build_native_assets(args, source, output, env, llvm):
    """Generate host headers once for every requested Windows component."""
    recipes = source if args.stage == 'game' and source.name == 'heartgold' else ''
    directory = output / 'obj/assets'
    host = llvm / 'bin'
    libraries = []
    if recipes:
        root = WINDOWS_INPUTS
        libraries = [f'-DPNG_PNG_INCLUDE_DIR={root / "include"}', f'-DZLIB_INCLUDE_DIR={root / "include"}',
                     *(f'-D{name}_LIBRARY{variant}={root / "lib" / filename}'
                       for name, filename in (('PNG', 'libpng16.lib'), ('ZLIB', 'zlib.lib'))
                       for variant in ('', '_RELEASE', '_DEBUG'))]
    run([cmake(), '-S', ROOT / 'gen4/build/cmake', '-DGEN4_STAGE=assets', '-B', directory, *windows_generator(),
         f'-DGEN4_ROOT={ROOT}', f'-DGEN4_GAME_SOURCE={recipes}', f'-DGEN4_OUTPUT_ROOT={output}',
         '-DCMAKE_BUILD_TYPE=Release', f'-DCMAKE_PROGRAM_PATH={host}', f'-DCMAKE_C_COMPILER={executable(host, "clang")}',
         f'-DCMAKE_CXX_COMPILER={executable(host, "clang++")}', *libraries],
        output / 'logs/asset-configure.log', env)
    run([cmake(), '--build', directory, '--target', 'fx_constants', '--parallel', args.jobs],
        output / 'logs/fx-generator.log', env)

def update_matrix(game, target, **changes):
    path = ROOT / 'build/matrix.json'
    data = json.loads(path.read_text()) if path.exists() else {'schema': 1, 'games': {}}
    data['games'].setdefault(game, {}).setdefault(target, {}).update(changes)
    temp = path.with_suffix('.tmp'); temp.write_text(json.dumps(data, indent=2) + '\n'); temp.replace(path)

def build_windows_game(args, game, output, env):
    log = output / 'logs/game-build.log'
    report = output / 'logs/unresolved-providers.json'
    try:
        run([cmake(), '--build', output / 'obj/game', '--target', game,
             '--parallel', str(args.jobs), '--', '-k', '0'], log, env)
    except subprocess.CalledProcessError:
        symbols = sorted(set(re.findall(r'(?:ld\.lld|lld-link): error: undefined symbol: (.+)', log.read_text())))
        report.write_text(json.dumps({'game': game, 'target': args.target,
                                      'unresolved_symbols': symbols}, indent=2) + '\n')
        update_matrix(game, args.target, game_build='link-failed' if symbols else 'compile-failed',
                      unresolved_provider_count=len(symbols),
                      blocker=(f'{len(symbols)} unresolved providers. See {report.relative_to(ROOT)}.'
                               if symbols else f'Compilation failed. See {log.relative_to(ROOT)}.'),
                      evidence=[str(p.relative_to(ROOT)) for p in (log, report)])
        raise
    report.unlink(missing_ok=True)
    update_matrix(game, args.target, status='game-built', game_build='passed',
                  unresolved_provider_count=0, blocker=None, failed_stage=None,
                  evidence=[str(log.relative_to(ROOT))])

def build(args, game, stage, initial):
    config = GAMES[game]
    source = ROOT / 'gen4' / config['implementation']
    output = ROOT / 'build' / args.target / game / args.configuration
    if initial and args.clean and output.exists():
        if output.resolve()!=output:
            raise ValueError('Refusing cleanup through a symbolic build path; all files preserved.')
        shutil.rmtree(output)  # Only the selected disposable output tree.
    check_build_layout(output, source)
    for name in ['generated', 'obj', 'bin', 'logs']:
        (output / name).mkdir(parents=True, exist_ok=True)
    target_settings = settings(args.target)
    if os.name == 'nt' and os.environ.get('GEN4_MINGW'):
        target_settings['GEN4_TRIPLE'] = 'x86_64-w64-windows-gnu'
    env = dict(os.environ, **target_settings)
    if os.name == 'nt':
        env['CMAKE_NINJA_FORCE_RESPONSE_FILE'] = '1'
    env['GEN4_VERBOSE'] = '1' if args.verbose else '0'
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    env['GEN4_BINARY_DIR'] = str(output / 'obj')
    env['GEN4_OUTPUT_ROOT'] = str(output)
    env['CMAKE_BUILD_PARALLEL_LEVEL'] = str(args.jobs)
    env['GEN4_CONFIGURATION'] = args.configuration
    build_type={'release':'Release','debug':'Debug','relwithdebinfo':'RelWithDebInfo'}[args.configuration]
    env['GEN4_CMAKE_BUILD_TYPE']=build_type
    env['GEN4_GAME'] = game
    (output / 'logs/selection.json').write_text(json.dumps({'game': game, 'target': args.target, 'configuration': args.configuration, 'settings': target_settings}, indent=2) + '\n')
    llvm = llvm_root(env)
    needs_headers = (args.stage in ('sdk', 'game') or (args.stage == 'host' and not args.no_tests)
                     or (args.stage in ('sources', 'guest32') and source.name == 'heartgold'))
    batch = args.target.startswith('windows-') and game == 'platinum' and stage == 'game'
    if batch:
        # Only the game configuration consumes Platinum data. The SDK and host
        # libraries can compile while the resource compilers are running.
        worker = ThreadPoolExecutor(max_workers=1)
        resources = worker.submit(platinum_assets, output, env.copy(), args.jobs)
        worker.shutdown(wait=False)
    if initial and args.target.startswith('windows-') and needs_headers:
        build_native_assets(args, source, output, env, llvm)
    if game == 'platinum' and stage == 'game' and not batch:
        env['PLATINUM_ASSETS'] = str(platinum_assets(output, env, args.jobs))
    if stage == 'compiler':
        host_deps = ROOT / 'build/toolchains/host-deps/usr'
        extra = []
        if os.name != 'nt' and (host_deps / 'include/zstd.h').exists():
            extra = ['-Dzstd_INCLUDE_DIR=' + str(host_deps / 'include'),
                     '-Dzstd_LIBRARY=' + str(host_deps / 'lib/x86_64-linux-gnu/libzstd.a')]
        generator = windows_generator() if os.name == 'nt' else ['-G', 'Ninja', f'-DPython3_EXECUTABLE={sys.executable}']
        run([cmake(), '-S', ROOT / 'gen4/build/cmake', '-DGEN4_STAGE=compiler', '-B', output / 'obj/compiler', *generator,
             '-DCMAKE_BUILD_TYPE=Release', '-DLLVM_DIR=' + str(llvm / 'lib/cmake/llvm'),
             '-DCMAKE_C_COMPILER=' + str(executable(llvm / 'bin', 'clang')), '-DCMAKE_CXX_COMPILER=' + str(executable(llvm / 'bin', 'clang++')),
             '-DCMAKE_RUNTIME_OUTPUT_DIRECTORY='+str(output/'bin/tools'),
             '-DGEN4_ROOT=' + str(ROOT), '-DGEN4_GAME_SOURCE=' + str(source), *extra], output / 'logs/compiler-configure.log', env)
        run([cmake(), '--build', output / 'obj/compiler', '--parallel', str(args.jobs)], output / 'logs/compiler-build.log', env)
        update_matrix(game, args.target, compiler_build='host-tool-built')
        return
    if args.target.startswith('windows-'):
        toolchain = compiler_root()
        vulkan_include = str(ROOT / 'upstream/windows/Vulkan-Headers/include')
        compiler = toolchain / 'bin'

        def configure(stage_name, *extra):
            # Give host tests, SDK libraries and the final game the same title and ABI.
            project = source if stage_name == 'game' else ROOT / 'gen4/build/cmake'
            options = [cmake(), '-S', project, '-B', output / 'obj' / stage_name, *windows_generator(),
                       f'-DCMAKE_C_COMPILER={executable(compiler, "clang")}',
                       f'-DCMAKE_CXX_COMPILER={executable(compiler, "clang++")}',
                       '-DCMAKE_BUILD_TYPE=' + build_type, '-DGEN4_ROOT=' + str(ROOT), '-DGEN4_GAME=' + game,
                       '-DGEN4_GENERATED=' + str(output / 'generated'), *extra]
            if stage_name == 'host' and os.name == 'nt':
                shaders = WINDOWS_INPUTS / 'bin'
                validator = shutil.which('spirv-val.exe') if not args.no_tests else None
                options += [f'-DGLSLANG_VALIDATOR={shaders / "glslang.exe"}', f'-DSPIRV_VAL={validator or ""}']
            if stage_name == 'game':
                if game == 'platinum':
                    options.append('-DPLATINUM_ASSETS=' + env['PLATINUM_ASSETS'])
                mode = game.upper() + '_AUDIO_RENDERER'
                options.append(f"-D{mode}={env.get(mode, 'original')}")
            if stage_name != 'sources':
                options.append('-DGEN4_VULKAN_INCLUDE=' + vulkan_include)
            elif config['implementation'] == 'heartgold':
                options.append('-DGEN4_GAME_DEFINES=' + ';'.join(config['defines']))
            if stage_name != 'game':
                options.append('-DGEN4_STAGE=windows-' + stage_name)
            if stage_name != 'host':
                options.append('-DGEN4_BIN=' + str(output / 'bin'))
            run(options, output / f'logs/{stage_name}-configure.log', env)

        def check(suite):
            run([sys.executable, '-B', ROOT / 'gen4/build/desktop.py', '--game', game,
                 '--target', args.target, '--configuration', args.configuration, '--' + suite],
                output / 'logs' / (suite + '.log'), env)

        def build_components(name, *targets, log=None):
            if not targets:
                targets = ['all'] if args.no_tests else ['all', 'gen4_checks']
            run([cmake(), '--build', output / 'obj' / name, '--target', *targets, '--parallel', str(args.jobs)],
                output / 'logs' / (log or f'{name}-build.log'), env)

        if stage in ('host', 'sdk', 'game'):
            configure('host', '-DCMAKE_RUNTIME_OUTPUT_DIRECTORY=' + str(output / 'bin'),
                      '-DGEN4_GAME_SOURCE=' + str(source))
            build_components('host', *(['all'] if stage == 'sdk' else []))
            update_matrix(game, args.target, host_build='passed',
                          host_build_log=str((output / 'logs/host-build.log').relative_to(ROOT)))
            if stage != 'sdk' and not args.no_tests:
                check('host-tests')
        # An explicit --no-tests build skips the standalone source probe. The full
        # test path already runs it in the guest32 stage.
        if stage in ('sources', 'guest32') or (stage == 'game' and args.no_tests is None):
            guest = stage == 'guest32'
            name = 'test_original_charcode' if game == 'platinum' else 'test_original_string'
            configure('sources', '-DGEN4_GUEST_LLVM=' + (str(llvm / 'bin') if guest else ''))
            build_components('sources', name, *(['test_guest32'] if guest else []))
            update_matrix(game, args.target, original_source_build='component-linked', source_artifact=name+'.exe')
            if not args.no_tests:
                check('source-tests')
        if stage == 'guest32':
            update_matrix(game,args.target,guest32_build='component-linked')
            if not args.no_tests:
                check('guest-tests')
        if stage in ('sdk', 'game'):
            configure('sdk')
            test_sdk = (stage == 'sdk' and not args.no_tests) or args.no_tests is False
            build_components('sdk', 'all', *(['gen4_checks'] if test_sdk else []))
            update_matrix(game,args.target,sdk_build='static-libraries-built')
            if test_sdk:
                check('sdk-tests')
        if stage == 'game':
            update_matrix(game, args.target, game_build='configuring')
            if source.name == 'heartgold':
                build_components('assets', 'heartgold_compile_assets', log='asset-build.log')
                if game == 'heartgold':
                    build_components('assets', 'heartgold_cartridge', log='runtime-cartridge-build.log')
            # Enter the selected game project. Any platform/compiler/source
            # failure is a game-build failure, even when the host tests passed.
            if batch:
                env['PLATINUM_ASSETS'] = str(resources.result())
            configure('game')
            build_windows_game(args, game, output, env)
            cartridge = output / 'generated/cartridge' / f'{game}-source-cartridge.nds'
            if args.target == 'windows-x86_64' and args.no_tests is False:
                run([cmake(), '--build', output / 'obj/game', '--target', 'gen4_checks', '--parallel', args.jobs],
                    output / 'logs/game-tests-build.log', env)
                check('game-tests')
                check('check-startup')
            if game in DESKTOP_GAMES:
                install_desktop(game, output, cartridge, env, run, toolchain)
    elif args.target.startswith('macos-'):
        if game == 'soulsilver':
            raise ValueError('SoulSilver variant compilation is tested; complete Mac assets/launcher selection is not integrated yet.')
        command = [sys.executable, '-B', __file__, '--macos-stage']
        env.setdefault('HEARTGOLD_AUDIO_RENDERER', 'enhanced')
        if args.no_tests is not False:
            command.append('--no-tests')
        if args.verbose:
            command.append('--verbose')
        run(command, output / 'logs/game-build.log', env)
        if stage == 'game':
            run([output / 'bin' / game, '--check-startup'], output / 'logs/native-startup.log', env)
            cartridge = output / ('generated/cartridge/platinum-source-cartridge.nds' if game == 'platinum'
                                  else 'obj/cartridge/heartgold-source-cartridge.nds')
            install_desktop(game, output, cartridge, env, run)
    else:
        raise ValueError('Linux platform work is scheduled last; no working Linux game backend is claimed.')

def macos_stage():
    """Both games enter here after the same Apple SDK and LLVM bootstrap."""
    parser = argparse.ArgumentParser()
    parser.add_argument('--compiler')
    parser.add_argument('--cxx')
    parser.add_argument('--verbose', type=int, nargs='?', const=1, default=0)
    parser.add_argument('--no-tests', action='store_true')
    options = parser.parse_args(sys.argv[2:])
    game = os.environ['GEN4_GAME']
    obj = Path(os.environ['GEN4_BINARY_DIR'])
    port = ROOT / 'gen4' / game
    from trace_build import Runner, configuration_command
    runner = Runner(obj, options.verbose)
    from dependencies import macos_tools
    started = time.monotonic()
    if bool(options.compiler) != bool(options.cxx):
        parser.error('Pass both --compiler and --cxx to use an explicit toolchain')
    compiler, cxx = (options.compiler, options.cxx) if options.compiler else macos_tools(runner)
    bootstrap = runner.timings['Bootstrap'] = time.monotonic() - started
    configure = configuration_command(port, obj, compiler, cxx, sys.executable, bool(runner.trace))
    if runner.trace and '-S' in configure:
        configure += ['--profiling-format=google-trace',
                      '--profiling-output=' + str(runner.trace / 'configure.json')]
    runner.run('Dependencies and configure', configure)
    build = ['cmake', '--build', str(obj), '--target']
    runner.run('Source audit', [*build, 'gen4_source_audit'])
    targets = ['gen4_desktop']
    if not options.no_tests:
        targets.append('gen4_checks')
    runner.run('Native build', [*build, *targets])
    if runner.trace:
        from trace_build import inventory_snapshot
        inventory_snapshot(obj, runner.trace)
    installed = Path(os.environ['GEN4_OUTPUT_ROOT']) / 'bin' / game
    if not installed.is_file() or not installed.samefile(obj / game):
        raise SystemExit(f'Launcher binary differs from the CMake build output for {game}')
    report = obj / 'native-overlays/dynamic-closure.json'
    runner.run('Symbol closure', [sys.executable, '-B', str(ROOT / 'gen4/common/overlays/native_overlay_link.py'),
                                  '--task', 'native_dynamic_closure', str(obj / game), '--report', str(report)])
    closure = json.loads(report.read_text())
    # Check every original overlay by identity. All resident services must
    # resolve inside the executable, with no extra application libraries.
    bindings = json.loads(report.with_name('bindings.json').read_text())
    expected = {game, *(f'lib{game}_image_{ident}.dylib' for ident in bindings)}
    loaded = {Path(path).name for path in closure['dependencies']}
    count = {'heartgold': 117, 'platinum': 122}[game]
    if (len(bindings) != count or loaded != expected or closure['missing']
            or closure['application_images'] != len(expected)):
        raise SystemExit(f'Expected {game} and {count} bound overlays with no unresolved imports. See {report}')
    print(f"{game} and {count} overlays, {closure['strong_application_imports']} imports, 0 missing.")
    runner.run('ARM64 executable', ['lipo', str(obj / game), '-verify_arch', 'arm64'])
    if not options.no_tests:
        runner.run('Testing', [sys.executable, '-B', str(ROOT / 'gen4/tests/run.py'),
                              '--game', game, '--build-dir', str(obj)])
    if game == 'heartgold' and os.environ.get('HEARTGOLD_CARTRIDGE'):
        runner.run('Runtime diagnostic', [str(obj / game), os.environ['HEARTGOLD_CARTRIDGE']], timeout=20)
    runner.finish(bootstrap)


def main():
    if os.name == 'nt':
        lock = json.loads(LOCK_FILE.read_text())['toolchains']
        root = os.environ.get('UV_PYTHON_INSTALL_DIR')
        if (not root or not Path(sys.base_prefix).resolve().is_relative_to(Path(root).resolve())
                or platform.python_version() != lock['python_version']):
            raise SystemExit('Start the build through build.cmd for the pinned uv-managed Python.')
        # Only the packages installed by uv for this script can provide the generators.
        ninja = windows_ninja()
        os.environ['GEN4_NINJA'] = str(ninja)
        os.environ['PATH'] = os.pathsep.join((str(Path(cmake()).parent), str(ninja.parent), os.environ['PATH']))
    if sys.argv[1:2] == ['--macos-stage']:
        return macos_stage()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--game', choices=(*GAMES, 'all'), help='Build HeartGold and Platinum by default')
    parser.add_argument('--target', choices=TARGETS, default=default_target())
    parser.add_argument('--configuration', choices=('release','debug','relwithdebinfo'), default='release')
    parser.add_argument('--stage', choices=('host','sources','compiler','guest32','sdk','game'), default='game')
    parser.add_argument('--jobs', type=int, default=min(os.cpu_count() or 2, 16))
    parser.add_argument('--metrics', action='store_true',
                        help='Show the source inventory and check the three size targets')
    parser.add_argument('--setup-only', action='store_true')
    if os.name == 'nt':
        parser.add_argument('--check-tools', action='store_true', help='Check the Windows tools without fetching game sources')
        layout = parser.add_mutually_exclusive_group()
        layout.add_argument('--keep-build', action='store_true', help='Keep incremental build trees (the default)')
        layout.add_argument('--compact', action='store_true', help='Discard build trees after installing; updates require full rebuilds')
    parser.add_argument('--bootstrap', action='store_true',
                        help='Provision the pinned Linux host tools under build/toolchains (Linux only)')
    parser.add_argument('--clean', action='store_true')
    tests = parser.add_mutually_exclusive_group()
    tests.add_argument('--tests', dest='no_tests', action='store_false',
                       help='Run the full test suites after building (opt-in on Windows and macOS)')
    tests.add_argument('--no-tests', action='store_true', help='Skip the full test suites')
    parser.set_defaults(no_tests=None)
    parser.add_argument('--compile-game', action='store_true', help='Compatibility flag: game is the default build stage')
    parser.add_argument('--verbose', action='store_true')
    parser.add_argument('--help-env', action='store_true')
    args = parser.parse_args()
    if args.metrics:
        return show_metrics()
    if args.jobs < 1: parser.error('--jobs must be positive')
    if os.name == 'nt':
        if args.bootstrap:
            parser.error('Windows setup runs automatically. Use build.cmd with the game name.')
        if args.target != 'windows-x86_64':
            parser.error('The PowerShell build targets Windows x86-64.')
        if args.no_tests is None:
            args.no_tests = True
    if args.target.startswith('windows-') and os.name != 'nt' and not (args.setup_only or args.help_env):
        parser.error('Use build.cmd on native x64 Windows.')
    if args.bootstrap:
        bootstrap()
    if args.target.startswith('macos-') and not (args.help_env or args.setup_only):
        if args.target != 'macos-arm64' or sys.platform != 'darwin' or default_target() != args.target:
            parser.error('The macOS games require an Apple Silicon Mac and a native arm64 terminal.')
    if args.help_env:
        print((ROOT / 'README.md').read_text().split('## Environment settings')[-1].strip())
        return 0
    if os.name == 'nt' and args.compact and not (
            args.stage == 'game' and args.no_tests and args.game in (None, *DESKTOP_GAMES)
            and args.configuration == 'release' and not (ROOT / 'upstream').exists()
            and not args.setup_only and not args.check_tools):
        parser.error('--compact needs a release game build without --tests or existing upstream checkouts. Omit it to keep incremental builds.')
    if (os.name == 'nt' and args.compact and not args.setup_only and not args.check_tools
            and args.stage == 'game' and args.no_tests and args.game in (None, *DESKTOP_GAMES)
            and args.configuration == 'release' and not (ROOT / 'upstream').exists()):
        from windows_player import build_games
        try:
            return build_games(ROOT, [args.game] if args.game else DESKTOP_GAMES, args)
        except PermissionError as error:
            print(f'Close both games and check write access to this checkout. {error}', file=sys.stderr)
            return 1
        except OSError as error:
            print(f'Windows build failed: {error}', file=sys.stderr)
            return 1
    if os.name == 'nt' and (args.check_tools or not args.setup_only):
        import windows_llvm
        try:
            # The tool check can unpack into the same disposable workspace as uv.
            work = os.environ.get('GEN4_BUILD_WORK')
            windows_llvm.prepare(lock, tools=Path(work) if args.check_tools and work else None,
                                 development=args.stage in ('compiler', 'guest32')
                                 or (args.stage == 'game' and not args.no_tests))
            if args.check_tools:
                print('uv-managed Python', platform.python_version(), sys.executable)
                for tool in (cmake(), ninja, compiler_root() / 'bin/clang.exe'):
                    subprocess.run([tool, '--version'], check=True)
                return 0
        except (ValueError, OSError, subprocess.CalledProcessError) as error:
            print(f'Windows tool setup failed: {error}', file=sys.stderr)
            return 1
    try:
        build_tools = os.name == 'nt' and not args.setup_only and args.stage in ('game', 'sdk', 'host')
        setup(args.game, windows=args.target.startswith('windows-'), stage=args.stage,
              build_tools=(lambda: windows_inputs(args)) if build_tools else None)
        if build_tools and args.stage == 'game' and args.game not in ('heartgold', 'soulsilver'):
            prepare_yyjson(ROOT / 'upstream/windows/yyjson', WINDOWS_INPUTS)
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        print(f'Source setup failed: {error}', file=sys.stderr)
        return 1
    if args.setup_only: return 0
    failed = []
    games = GAMES if args.game == 'all' else (args.game,) if args.game else DESKTOP_GAMES
    for game in games:
        try:
            print(f'Building {game} for {args.target} ({args.configuration})', flush=True)
            stages = (args.stage,)
            if args.target.startswith('windows-') and args.stage == 'game' and args.no_tests is False:
                stages = ('compiler', 'guest32', 'game')
            for index, stage in enumerate(stages):
                build(args, game, stage, initial=index == 0)
        except (ValueError, OSError, subprocess.CalledProcessError) as error:
            print(f'{game}/{args.target}: {error}', file=sys.stderr)
            failed.append(game)
            if args.target.startswith('macos-'):
                continue
            changes = dict(status='blocked', failed_stage=stage)
            matrix = ROOT / 'build/matrix.json'
            data = json.loads(matrix.read_text()) if matrix.exists() else {}
            state = data.get('games', {}).get(game, {}).get(args.target, {})
            if stage == 'game' and args.target.startswith('windows-'):
                if state.get('game_build') == 'configuring':
                    changes.update(game_build='configure-failed', blocker=str(error))
            else:
                changes['blocker'] = str(error)
            update_matrix(game, args.target, **changes)
    if failed and len(games) > 1:
        print('Build failed for ' + ', '.join(TITLES.get(game, game) for game in failed), file=sys.stderr)
    if os.name == 'nt' and not failed:
        windows_llvm.discard_installers(lock, Path(os.environ.get('GEN4_DOWNLOADS', ROOT / 'build/downloads')))
    return int(bool(failed))

if __name__ == '__main__':
    raise SystemExit(main())
