"""Select the existing port, target settings and isolated build outputs."""
import argparse
import filecmp
import gzip
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory, mkdtemp
from dependencies import ROOT, LOCK_FILE, bootstrap, setup
from desktop import install_desktop

TARGET_FIELDS = ('GEN4_SYSTEM', 'GEN4_PROCESSOR', 'GEN4_TRIPLE', 'GEN4_BACKEND', 'GEN4_LIBRARIES')
WINDOWS_LIBRARIES = 'user32 kernel32 winmm ws2_32'
MACOS_FRAMEWORKS = 'Metal Foundation CoreFoundation AppKit QuartzCore AudioToolbox GameController'
TARGET_CONFIG = {
    'windows-x86_64': ('Windows', 'x86_64', 'x86_64-w64-mingw32', 'vulkan', WINDOWS_LIBRARIES),
    'windows-arm64': ('Windows', 'ARM64', 'aarch64-w64-mingw32', 'vulkan', WINDOWS_LIBRARIES),
    'macos-arm64': ('Darwin', 'arm64', 'arm64-apple-macosx14.0.0', 'metal', MACOS_FRAMEWORKS),
    'macos-x86_64': ('Darwin', 'x86_64', 'x86_64-apple-macosx14.0.0', 'metal', MACOS_FRAMEWORKS),
    'linux-x86_64': ('Linux', 'x86_64', 'x86_64-unknown-linux-gnu', 'vulkan', 'pthread dl'),
    'linux-arm64': ('Linux', 'aarch64', 'aarch64-unknown-linux-gnu', 'vulkan', 'pthread dl'),
}
TARGETS = tuple(TARGET_CONFIG)
GAMES = json.loads(LOCK_FILE.read_text())['games']
DESKTOP_GAMES = ('heartgold', 'platinum')

def default_target():
    arm64 = platform.machine().lower() in ('arm64', 'aarch64')
    if sys.platform == 'darwin':
        return 'macos-arm64' if arm64 else 'macos-x86_64'
    # Windows is the first requested milestone, including when cross building in WSL.
    return 'windows-arm64' if arm64 else 'windows-x86_64'

def settings(target):
    return dict(zip(TARGET_FIELDS, TARGET_CONFIG[target]))

def maintained_files():
    if not (ROOT / '.git').exists():
        # Source archives have no Git index or ignored checkout directories.
        return sorted([p for p in ROOT.iterdir() if p.is_file()] + [
            p for p in (ROOT / 'gen4').rglob('*') if p.is_file() and '__pycache__' not in p.parts])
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


def run(command, log, env=None):
    log.parent.mkdir(parents=True, exist_ok=True)
    argv = list(map(str, command))
    trace = (env or os.environ).get('GEN4_VERBOSE') == '1'
    quiet = '--build' in argv and not trace
    if quiet:
        print(f'  Building {log.stem.removesuffix("-build")} …', flush=True)
    with log.open('w') as output:
        output.write(json.dumps(argv) + '\n')
        output.flush()
        process = subprocess.Popen(argv, cwd=ROOT, env=env, stdout=subprocess.PIPE,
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
    projects.update((obj / stage, tools) for stage in ('assets', 'compiler', 'host', 'sdk'))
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
    explicit = os.environ.get('GEN4_WINDOWS_TOOLCHAIN')
    if explicit:
        return Path(explicit).resolve()
    for path in sorted((ROOT / 'build/toolchains').glob('llvm-mingw-*-ucrt-ubuntu-*-x86_64'), reverse=True):
        if (path / 'bin/x86_64-w64-mingw32-clang').exists():
            return path
    raise ValueError('Set GEN4_WINDOWS_TOOLCHAIN to an LLVM-MinGW distribution (LLVM 23).')

def cmake():
    local = ROOT / 'build/toolchains/python/cmake/data/bin/cmake'
    return str(local) if local.exists() else 'cmake'

def platinum_ds_build(output, env):
    if configured := env.get('PLATINUM_DS_BUILD'):
        directory = Path(configured).resolve()
        for name in ('compile_commands.json', 'main.nef', 'pokeplatinum.us.nds'):
            if not (directory / name).is_file():
                raise ValueError(f'PLATINUM_DS_BUILD must be a complete US Revision 1 DS build. Missing {directory / name}')
        return directory
    source = ROOT / 'upstream/pokeplatinum'
    directory = ROOT / 'build/reference-ds/platinum-build'
    ds_env = env.copy()
    ds_tools = ROOT / 'build/reference-ds/toolchain/usr/bin'
    ds_env['PATH'] = os.pathsep.join((str(ds_tools), str(Path(sys.executable).parent), env['PATH']))
    if sys.platform == 'darwin':
        ds_env.setdefault('WINEPREFIX', str(directory.parent / 'wine'))
        wine = ds_env.get('WINE') or 'wine'
        if not shutil.which(wine, path=ds_env['PATH']):
            raise ValueError('Platinum needs Wine to build its DS cartridge. Add wine to PATH, set WINE to its path, or set PLATINUM_DS_BUILD to a matching build.')
        png = Path(subprocess.check_output(['brew', '--prefix', 'libpng'], text=True).strip())
        ds_env['PKG_CONFIG_PATH_FOR_BUILD'] = os.pathsep.join(filter(None, (
            str(png / 'lib/pkgconfig'), ds_env.get('PKG_CONFIG_PATH_FOR_BUILD'))))
    run(['make', '-C', source, f'BUILD={directory}', f'PYTHON={sys.executable}', 'rom'],
        output / 'logs/ds-build.log', ds_env)
    metadata = json.loads((directory / 'meson-info/meson-info.json').read_text())
    meson = source / 'subprojects' / f"meson-{metadata['meson_version']['full']}" / 'meson.py'
    run([sys.executable, meson, 'test', '-C', directory, '--no-rebuild', '--timeout-multiplier', '4'],
        output / 'logs/ds-checksums.log', ds_env)
    return directory


def install_platinum_cartridge(output, cartridge):
    directory = output / 'generated/cartridge'
    directory.mkdir(parents=True, exist_ok=True)
    installed = directory / cartridge.name
    if installed.is_file() and not installed.is_symlink() and filecmp.cmp(cartridge, installed, shallow=False):
        return installed
    with TemporaryDirectory(dir=directory) as temporary:
        staged = Path(temporary) / cartridge.name
        shutil.copyfile(cartridge, staged)
        os.replace(staged, installed)
    return installed

def build_heartgold_assets(game, output, jobs, env, llvm):
    directory = output / 'obj/assets'
    host = Path('/usr/bin') if sys.platform == 'darwin' else llvm
    run([cmake(), '-S', ROOT / 'gen4/build/cmake', '-DGEN4_STAGE=heartgold-assets', '-B', directory, '-G', 'Ninja',
         f'-DGEN4_ROOT={ROOT}', f'-DGEN4_OUTPUT_ROOT={output}', '-DCMAKE_BUILD_TYPE=Release',
         f'-DCMAKE_PROGRAM_PATH={llvm}', f'-DCMAKE_C_COMPILER={host / "clang"}',
         f'-DCMAKE_CXX_COMPILER={host / "clang++"}', f'-DPython3_EXECUTABLE={sys.executable}'],
        output / 'logs/asset-configure.log', env)
    run([cmake(), '--build', directory, '--target', 'heartgold_compile_assets', '--parallel', jobs],
        output / 'logs/asset-build.log', env)
    if game == 'heartgold':
        run([cmake(), '--build', directory, '--target', 'heartgold_cartridge', '--parallel', jobs],
            output / 'logs/runtime-cartridge-build.log', env)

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
        symbols = sorted(set(re.findall(r'ld\.lld: error: undefined symbol: (.+)', log.read_text())))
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

def build(args, game):
    config = GAMES[game]
    source = ROOT / 'gen4' / config['implementation']
    output = ROOT / 'build' / args.target / game / args.configuration
    if args.clean and output.exists():
        if output.resolve()!=output:
            raise ValueError('Refusing cleanup through a symbolic build path; all files preserved.')
        shutil.rmtree(output)  # Only the selected disposable output tree.
    check_build_layout(output, source)
    for name in ['generated', 'obj', 'bin', 'logs']:
        (output / name).mkdir(parents=True, exist_ok=True)
    target_settings = settings(args.target)
    env = dict(os.environ, **target_settings)
    env['GEN4_VERBOSE'] = '1' if args.verbose else '0'
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    env['GEN4_BINARY_DIR'] = str(output / 'obj')
    env['GEN4_OUTPUT_ROOT'] = str(output)
    env['GEN4_BUILD_PYTHON'] = sys.executable
    env['CMAKE_BUILD_PARALLEL_LEVEL'] = str(args.jobs)
    env['GEN4_CONFIGURATION'] = args.configuration
    build_type={'release':'Release','debug':'Debug','relwithdebinfo':'RelWithDebInfo'}[args.configuration]
    env['GEN4_CMAKE_BUILD_TYPE']=build_type
    env['GEN4_GAME'] = game
    (output / 'logs/selection.json').write_text(json.dumps({'game': game, 'target': args.target, 'configuration': args.configuration, 'settings': target_settings}, indent=2) + '\n')
    stage = args.stage
    python = '-DPython3_EXECUTABLE=' + sys.executable
    if stage == 'compiler':
        llvm = Path(os.environ.get('GEN4_LLVM_ROOT', ROOT / 'build/toolchains/LLVM-23.1.7-Linux-X64'))
        host_deps = ROOT / 'build/toolchains/host-deps/usr'
        extra = []
        if (host_deps / 'include/zstd.h').exists():
            extra = ['-Dzstd_INCLUDE_DIR=' + str(host_deps / 'include'),
                     '-Dzstd_LIBRARY=' + str(host_deps / 'lib/x86_64-linux-gnu/libzstd.a')]
        run([cmake(), '-S', ROOT / 'gen4/build/cmake', '-DGEN4_STAGE=compiler', '-B', output / 'obj/compiler', '-G', 'Ninja',
             '-DCMAKE_BUILD_TYPE=Release', '-DLLVM_DIR=' + str(llvm / 'lib/cmake/llvm'),
             '-DCMAKE_C_COMPILER=' + str(llvm / 'bin/clang'), '-DCMAKE_CXX_COMPILER=' + str(llvm / 'bin/clang++'),
             '-DCMAKE_RUNTIME_OUTPUT_DIRECTORY='+str(output/'bin/tools'), python,
             '-DGEN4_ROOT=' + str(ROOT), '-DGEN4_GAME_SOURCE=' + str(source), *extra], output / 'logs/compiler-configure.log', env)
        run([cmake(), '--build', output / 'obj/compiler', '--parallel', str(args.jobs)], output / 'logs/compiler-build.log', env)
        update_matrix(game, args.target, compiler_build='host-tool-built')
        return
    if args.target.startswith('windows-'):
        toolchain = compiler_root()
        vulkan_include = env.get('GEN4_VULKAN_INCLUDE', str(ROOT / 'build/toolchains/shader-tools/usr/include'))
        env['PATH'] = str(toolchain / 'bin') + os.pathsep + str(ROOT / 'build/toolchains/shader-tools/usr/bin') + os.pathsep + env['PATH']

        def check(suite):
            run([sys.executable, '-B', ROOT / 'gen4/build/desktop.py', '--game', game,
                 '--target', args.target, '--configuration', args.configuration, '--' + suite],
                output / 'logs' / (suite + '.log'), env)

        if stage in ('sdk', 'game'):
            from windows import ensure_fx
            generator = ensure_fx(ROOT, output, env, run)
        if stage in ('host', 'game'):
            host_obj = output / 'obj/host'
            triple = env['GEN4_TRIPLE']
            run([cmake(), '-S', ROOT / 'gen4/build/cmake', '-DGEN4_STAGE=windows-host', '-B', host_obj, '-G', 'Ninja',
                 '-DCMAKE_SYSTEM_NAME=Windows', '-DCMAKE_SYSTEM_PROCESSOR=' + env['GEN4_PROCESSOR'],
                 '-DCMAKE_C_COMPILER=' + str(toolchain / 'bin' / (triple + '-clang')),
                 '-DCMAKE_CXX_COMPILER=' + str(toolchain / 'bin' / (triple + '-clang++')),
                 '-DCMAKE_BUILD_TYPE=' + {'release':'Release','debug':'Debug','relwithdebinfo':'RelWithDebInfo'}[args.configuration],
                 '-DCMAKE_RUNTIME_OUTPUT_DIRECTORY=' + str(output / 'bin'),
                 '-DGEN4_ROOT=' + str(ROOT), '-DGEN4_GAME_SOURCE=' + str(source),
                 '-DGEN4_GENERATED=' + str(output / 'generated'), python,
                 '-DGEN4_VULKAN_INCLUDE=' + vulkan_include], output / 'logs/host-configure.log', env)
            run([cmake(), '--build', host_obj, '--parallel', str(args.jobs)], output / 'logs/host-build.log', env)
            update_matrix(game, args.target, host_build='passed',
                          host_build_log=str((output / 'logs/host-build.log').relative_to(ROOT)))
            if not args.no_tests:
                check('host-tests')
        # A full --tests build has already run the source probe in the guest32 stage.
        if stage in ('sources', 'guest32') or (stage == 'game' and args.no_tests is not False):
            from windows import build_sources
            name=build_sources(ROOT,output,game,config,args.target,toolchain,env,run)
            update_matrix(game,args.target,original_source_build='component-linked',source_artifact=name+'.exe')
            if not args.no_tests:
                check('source-tests')
        if stage == 'guest32':
            from windows import build_guest
            build_guest(ROOT,output,game,config,args.target,toolchain,env,run)
            update_matrix(game,args.target,guest32_build='component-linked')
            if not args.no_tests:
                check('guest-tests')
        if stage == 'sdk':
            run([cmake(),'-S',ROOT/'gen4/build/cmake', '-DGEN4_STAGE=windows-sdk','-B',output/'obj/sdk','-G','Ninja',
                 '-DCMAKE_SYSTEM_NAME=Windows','-DCMAKE_SYSTEM_PROCESSOR='+env['GEN4_PROCESSOR'],
                 '-DCMAKE_C_COMPILER='+str(toolchain/'bin'/(env['GEN4_TRIPLE']+'-clang')),
                 '-DCMAKE_CXX_COMPILER='+str(toolchain/'bin'/(env['GEN4_TRIPLE']+'-clang++')),
                 '-DGEN4_ROOT='+str(ROOT),'-DGEN4_GENERATED='+str(output/'generated'),
                 '-DGEN4_BIN='+str(output/'bin'),
                 '-DGEN4_FX_GENERATOR='+str(generator),
                 '-DGEN4_VULKAN_INCLUDE=' + vulkan_include,
                 '-DCMAKE_BUILD_TYPE='+build_type, python],output/'logs/sdk-configure.log',env)
            run([cmake(),'--build',output/'obj/sdk','--parallel',str(args.jobs)],output/'logs/sdk-build.log',env)
            update_matrix(game,args.target,sdk_build='static-libraries-built')
            if not args.no_tests:
                check('sdk-tests')
        if stage == 'game':
            update_matrix(game, args.target, game_build='configuring')
            if game in ('heartgold', 'soulsilver'):
                llvm = Path(env.get('GEN4_LLVM_ROOT', ROOT / 'build/toolchains/LLVM-23.1.7-Linux-X64')) / 'bin'
                build_heartgold_assets(game, output, args.jobs, env, llvm)
            # Enter the selected game project. Any platform/compiler/source
            # failure is a game-build failure, even when the host tests passed.
            ds_build = platinum_ds_build(output, env) if game == 'platinum' else None
            run([cmake(), '-S', source, '-B', output / 'obj/game', '-G', 'Ninja',
                 '-DCMAKE_SYSTEM_NAME=Windows', '-DCMAKE_SYSTEM_PROCESSOR=' + env['GEN4_PROCESSOR'],
                 '-DGEN4_ROOT='+str(ROOT),'-DGEN4_GAME='+game,
                 '-DGEN4_GENERATED='+str(output/'generated'),'-DGEN4_BIN='+str(output/'bin'),
                 '-DGEN4_FX_GENERATOR='+str(generator),
                 '-DGEN4_VULKAN_INCLUDE=' + vulkan_include,
                 '-DCMAKE_BUILD_TYPE='+build_type,
                 '-DCMAKE_C_COMPILER=' + str(toolchain / 'bin' / (env['GEN4_TRIPLE'] + '-clang')),
                 '-DCMAKE_CXX_COMPILER=' + str(toolchain / 'bin' / (env['GEN4_TRIPLE'] + '-clang++')),
                 python, *([f'-DPLATINUM_DS_BUILD={ds_build}'] if ds_build else [])], output / 'logs/game-configure.log', env)
            build_windows_game(args, game, output, env)
            cartridge = (install_platinum_cartridge(output, ds_build / 'pokeplatinum.us.nds') if ds_build else
                         output / 'generated/cartridge/heartgold-source-cartridge.nds')
            if args.target == 'windows-x86_64' and args.no_tests is False:
                probes = ['test_g3_raster_rules']
                if game == 'platinum':
                    probes.append('test_platinum_native_soc')
                run([cmake(), '--build', output / 'obj/game', '--target', *probes, '--parallel', args.jobs],
                    output / 'logs/game-tests-build.log', env)
                check('game-tests')
                check('check-startup')
            if game in DESKTOP_GAMES and args.target == default_target():
                install_desktop(game, output, cartridge, env, run, toolchain)
    elif args.target.startswith('macos-'):
        if game == 'soulsilver':
            raise ValueError('SoulSilver variant compilation is tested; complete Mac assets/launcher selection is not integrated yet.')
        command = ['bash', str(ROOT / 'gen4/build/macos.sh')]
        if game == 'platinum':
            env['PLATINUM_DS_BUILD'] = str(platinum_ds_build(output, env))
        if args.no_tests is not False:
            command.append('--no-tests')
        if args.verbose:
            command.append('--verbose')
        run(command, output / 'logs/game-build.log', env)
        if stage == 'game':
            run([output / 'bin' / game, '--check-startup'], output / 'logs/native-startup.log', env)
            cartridge = Path(env['PLATINUM_DS_BUILD']) / 'pokeplatinum.us.nds' if game == 'platinum' else (
                output / 'obj/cartridge/heartgold-source-cartridge.nds')
            if game == 'platinum':
                cartridge = install_platinum_cartridge(output, cartridge)
            install_desktop(game, output, cartridge, env, run)
    else:
        raise ValueError('Linux platform work is scheduled last; no working Linux game backend is claimed.')

def macos_stage():
    """Both games enter here after the same Apple SDK and LLVM bootstrap."""
    parser = argparse.ArgumentParser()
    parser.add_argument('--compiler', required=True)
    parser.add_argument('--cxx', required=True)
    parser.add_argument('--verbose', type=int)
    parser.add_argument('--no-tests', action='store_true')
    options = parser.parse_args(sys.argv[2:])
    game = os.environ['GEN4_GAME']
    obj = Path(os.environ['GEN4_BINARY_DIR'])
    port = ROOT / 'gen4' / game
    from trace_build import Runner, configuration_command
    runner = Runner(obj, options.verbose)
    bootstrap = float(os.environ.get('HEARTGOLD_BOOTSTRAP_SECONDS', '0'))
    runner.timings['Bootstrap'] = bootstrap
    if game == 'heartgold':
        configure = configuration_command(port, obj, options.compiler, options.cxx,
                                          sys.executable, bool(runner.trace))
        if runner.trace and '-S' in configure:
            configure += ['--profiling-format=google-trace',
                          '--profiling-output=' + str(runner.trace / 'configure.json')]
        targets = ['heartgold_startup_ready', 'heartgold_cartridge']
        audit = [sys.executable, '-B', str(port / 'compiler/native_sources.py'),
                 '--audit', '--root', str(ROOT / 'upstream/pokeheartgold'),
                 '--output', str(obj / 'source-audit.json')]
    else:
        llvm_config = Path(options.compiler).with_name('llvm-config')
        llvm_dir = subprocess.check_output([llvm_config, '--cmakedir'], text=True).strip()
        configure = ['cmake', '-S', str(port), '-B', str(obj), '-G', 'Ninja',
                     '-DCMAKE_C_COMPILER=' + options.compiler, '-DCMAKE_CXX_COMPILER=' + options.cxx,
                     '-DLLVM_DIR=' + llvm_dir, '-DPython3_EXECUTABLE=' + sys.executable,
                     '-DCMAKE_BUILD_TYPE=' + os.environ['GEN4_CMAKE_BUILD_TYPE'],
                     '-DPLATINUM_DS_BUILD=' + os.environ['PLATINUM_DS_BUILD']]
        for key in ('PLATINUM_SOURCE',):
            if key in os.environ:
                configure.append(f'-D{key}={os.environ[key]}')
        targets = ['platinum', 'platinum_link_check']
        audit = ['cmake', '--build', str(obj), '--target', 'source_audit']

    runner.run('Dependencies and configure', configure)
    runner.run('Source audit', audit)
    if not options.no_tests:
        targets.append('gen4_checks')
    native_env = dict(os.environ)
    if runner.trace:
        native_env['HEARTGOLD_COMMAND_TRACE'] = str(runner.trace / 'rules')
    runner.run('Native build', ['cmake', '--build', str(obj), '--target', *targets], env=native_env)
    if runner.trace:
        from trace_build import inventory_snapshot
        inventory_snapshot(obj, runner.trace)
    report = obj / 'native-overlays/dynamic-closure.json'
    if game == 'heartgold':
        runner.run('Symbol closure', [sys.executable, '-B', str(ROOT / 'gen4/common/overlays/native_overlay_link.py'),
                                     '--task', 'native_dynamic_closure', str(obj / game), '--report', str(report)])
    closure = json.loads(report.read_text())
    expected = {'heartgold': 121, 'platinum': 123}[game]
    if closure['application_images'] != expected or closure['missing']:
        raise SystemExit(f'Expected {expected} images with no unresolved imports. See {report}')
    print(f"{expected} images, {closure['strong_application_imports']} imports, 0 missing.")
    runner.run('ARM64 executable', ['lipo', str(obj / game), '-verify_arch', 'arm64'])
    if not options.no_tests:
        runner.run('Testing', [sys.executable, '-B', str(ROOT / 'gen4/tests/run.py'),
                              '--game', game, '--build-dir', str(obj)])
    if game == 'heartgold' and os.environ.get('HEARTGOLD_CARTRIDGE'):
        runner.run('Runtime diagnostic', [str(obj / game), os.environ['HEARTGOLD_CARTRIDGE']], timeout=20)
    if runner.trace:
        from trace_build import inventory_generate
        inventory_generate(runner.trace, bootstrap)
        print(f"Diagnostic report  {runner.trace / 'summary.txt'}")


def main():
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
    parser.add_argument('--bootstrap', action='store_true', help='Provision the pinned WSL host tools under build/toolchains')
    parser.add_argument('--clean', action='store_true')
    tests = parser.add_mutually_exclusive_group()
    tests.add_argument('--tests', dest='no_tests', action='store_false',
                       help='Run the full test suites after building (opt-in on macOS)')
    tests.add_argument('--no-tests', action='store_true', help='Skip the full test suites')
    parser.set_defaults(no_tests=None)
    parser.add_argument('--compile-game', action='store_true', help='Compatibility flag: game is the default build stage')
    parser.add_argument('--verbose', action='store_true')
    parser.add_argument('--help-env', action='store_true')
    args = parser.parse_args()
    if args.metrics:
        return show_metrics()
    if args.jobs < 1: parser.error('--jobs must be positive')
    if args.bootstrap:
        bootstrap()
    if args.target.startswith('macos-') and not (args.help_env or args.setup_only):
        if args.target != 'macos-arm64' or sys.platform != 'darwin' or default_target() != args.target:
            parser.error('The macOS games require an Apple Silicon Mac and a native arm64 terminal.')
    if args.help_env:
        print((ROOT / 'README.md').read_text().split('## Environment settings')[-1].strip())
        return 0
    try:
        setup()
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        print(f'Source setup failed: {error}', file=sys.stderr)
        return 1
    if args.setup_only: return 0
    failed = False
    games = GAMES if args.game == 'all' else (args.game,) if args.game else DESKTOP_GAMES
    for game in games:
        try:
            print(f'Building {game} for {args.target} ({args.configuration})', flush=True)
            stages = (args.stage,)
            if args.target.startswith('windows-') and args.stage == 'game' and args.no_tests is False:
                stages = ('compiler', 'guest32', 'sdk', 'game')
            for index, stage in enumerate(stages):
                build(argparse.Namespace(**(vars(args) | {'stage': stage, 'clean': args.clean and index == 0})), game)
        except (ValueError, OSError, subprocess.CalledProcessError) as error:
            print(f'{game}/{args.target}: {error}', file=sys.stderr)
            failed = True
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
    return int(failed)

if __name__ == '__main__':
    raise SystemExit(main())
