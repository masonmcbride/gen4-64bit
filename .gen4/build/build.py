"""Select the existing port, target settings and isolated build outputs."""
import argparse
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
from dependencies import ROOT, setup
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
GAMES = ('heartgold', 'platinum', 'soulsilver')
DESKTOP_GAMES = ('heartgold', 'platinum')

def default_target():
    arm64 = platform.machine().lower() in ('arm64', 'aarch64')
    if sys.platform == 'darwin':
        return 'macos-arm64' if arm64 else 'macos-x86_64'
    # Windows is the first requested milestone, including when cross building in WSL.
    return 'windows-arm64' if arm64 else 'windows-x86_64'

def settings(target):
    return dict(zip(TARGET_FIELDS, TARGET_CONFIG[target]))

def run(command, log, env=None):
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open('w') as output:
        output.write(json.dumps(list(map(str, command))) + '\n'); output.flush()
        process = subprocess.Popen(list(map(str, command)), cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        for line in process.stdout:
            print(line, end='', flush=True); output.write(line)
        rc = process.wait()
    if rc:
        raise subprocess.CalledProcessError(rc, command)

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
        return Path(configured).resolve()
    source = ROOT / 'upstream/pokeplatinum'
    directory = ROOT / 'build/reference-ds/platinum-build'
    ds_env = env.copy()
    ds_tools = ROOT / 'build/reference-ds/toolchain/usr/bin'
    ds_env['PATH'] = os.pathsep.join((str(ds_tools), str(Path(sys.executable).parent), env['PATH']))
    run(['make', '-C', source, f'BUILD={directory}', f'PYTHON={sys.executable}', 'rom'],
        output / 'logs/ds-build.log', ds_env)
    metadata = json.loads((directory / 'meson-info/meson-info.json').read_text())
    meson = source / 'subprojects' / f"meson-{metadata['meson_version']['full']}" / 'meson.py'
    run([sys.executable, meson, 'test', '-C', directory, '--no-rebuild', '--timeout-multiplier', '4'],
        output / 'logs/ds-checksums.log', ds_env)
    return directory

def build_heartgold_assets(game, output, jobs, env, llvm):
    directory = output / 'obj/assets'
    run([cmake(), '-S', ROOT / '.gen4/build/cmake/heartgold-assets', '-B', directory, '-G', 'Ninja',
         f'-DGEN4_ROOT={ROOT}', f'-DGEN4_OUTPUT_ROOT={output}', '-DCMAKE_BUILD_TYPE=Release',
         f'-DCMAKE_PROGRAM_PATH={llvm}', f'-DCMAKE_C_COMPILER={llvm / "clang"}',
         f'-DCMAKE_CXX_COMPILER={llvm / "clang++"}', f'-DPython3_EXECUTABLE={sys.executable}'],
        output / 'logs/asset-configure.log', env)
    run([cmake(), '--build', directory, '--target', 'heartgold_compile_assets', '--parallel', jobs],
        output / 'logs/asset-build.log', env)
    if game == 'heartgold':
        run([cmake(), '--build', directory, '--target', 'heartgold_cartridge', '--parallel', jobs],
            output / 'logs/runtime-cartridge-build.log', env)

def update_matrix(game, target, **changes):
    path = ROOT / '.gen4/build/matrix.json'
    data = json.loads(path.read_text()); data['games'][game][target].update(changes)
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
    config = json.loads((ROOT / '.gen4' / game / 'game.json').read_text())
    source = ROOT / '.gen4' / config['implementation']
    output = ROOT / 'build' / args.target / game / args.configuration
    if args.clean and output.exists():
        if output.resolve()!=output:
            raise ValueError('Refusing cleanup through a symbolic build path; all files preserved.')
        shutil.rmtree(output)  # Only the selected disposable output tree.
    for name in ['generated', 'obj', 'bin', 'logs']:
        (output / name).mkdir(parents=True, exist_ok=True)
    target_settings = settings(args.target)
    env = os.environ.copy(); env.update(target_settings)
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    env['GEN4_BINARY_DIR'] = str(output / 'obj')
    env['GEN4_OUTPUT_ROOT'] = str(output)
    env['GEN4_CONFIGURATION'] = args.configuration
    build_type={'release':'Release','debug':'Debug','relwithdebinfo':'RelWithDebInfo'}[args.configuration]
    env['GEN4_CMAKE_BUILD_TYPE']=build_type
    env['GEN4_GAME'] = game
    if args.help_env:
        print((source/'docs/ENVIRONMENT.md').read_text())
        return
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
        run([cmake(), '-S', ROOT / '.gen4/build/cmake/compiler', '-B', output / 'obj/compiler', '-G', 'Ninja',
             '-DCMAKE_BUILD_TYPE=Release', '-DLLVM_DIR=' + str(llvm / 'lib/cmake/llvm'),
             '-DCMAKE_C_COMPILER=' + str(llvm / 'bin/clang'), '-DCMAKE_CXX_COMPILER=' + str(llvm / 'bin/clang++'),
             '-DCMAKE_RUNTIME_OUTPUT_DIRECTORY='+str(output/'bin/tools'), python,
             '-DGEN4_ROOT=' + str(ROOT), '-DGEN4_GAME_SOURCE=' + str(source), *extra], output / 'logs/compiler-configure.log', env)
        run([cmake(), '--build', output / 'obj/compiler', '--parallel', str(args.jobs)], output / 'logs/compiler-build.log', env)
        update_matrix(game, args.target, compiler_build='host-tool-built')
        return
    if args.target.startswith('windows-'):
        toolchain = compiler_root()
        env['PATH'] = str(toolchain / 'bin') + os.pathsep + str(ROOT / 'build/toolchains/shader-tools/usr/bin') + os.pathsep + env['PATH']
        if stage in ('host', 'game'):
            host_obj = output / 'obj/host'
            triple = env['GEN4_TRIPLE']
            run([cmake(), '-S', ROOT / '.gen4/build/cmake/windows-host', '-B', host_obj, '-G', 'Ninja',
                 '-DCMAKE_SYSTEM_NAME=Windows', '-DCMAKE_SYSTEM_PROCESSOR=' + env['GEN4_PROCESSOR'],
                 '-DCMAKE_C_COMPILER=' + str(toolchain / 'bin' / (triple + '-clang')),
                 '-DCMAKE_CXX_COMPILER=' + str(toolchain / 'bin' / (triple + '-clang++')),
                 '-DCMAKE_BUILD_TYPE=' + {'release':'Release','debug':'Debug','relwithdebinfo':'RelWithDebInfo'}[args.configuration],
                 '-DCMAKE_RUNTIME_OUTPUT_DIRECTORY=' + str(output / 'bin'),
                 '-DGEN4_ROOT=' + str(ROOT), '-DGEN4_GAME_SOURCE=' + str(source),
                 '-DGEN4_GENERATED=' + str(output / 'generated'), python,
                 '-DGEN4_VULKAN_INCLUDE=' + os.environ.get('GEN4_VULKAN_INCLUDE', str(ROOT / 'build/toolchains/shader-tools/usr/include'))], output / 'logs/host-configure.log', env)
            run([cmake(), '--build', host_obj, '--parallel', str(args.jobs)], output / 'logs/host-build.log', env)
            update_matrix(game, args.target, host_build='passed',
                          host_build_log=str((output / 'logs/host-build.log').relative_to(ROOT)))
            if not args.no_tests:
                run([sys.executable, '-B', ROOT / '.gen4/build/run.py', '--game', game, '--target', args.target, '--configuration', args.configuration, '--host-tests'], output / 'logs/host-tests.log', env)
                update_matrix(game, args.target, host_tests='passed-on-windows')
        if stage in ('sources', 'guest32', 'game'):
            from source_checks import build as build_sources
            name=build_sources(ROOT,output,game,config,args.target,toolchain,env,run)
            update_matrix(game,args.target,original_source_build='component-linked',source_artifact=name+'.exe')
            if not args.no_tests:
                run([sys.executable,'-B',ROOT/'.gen4/build/run.py','--game',game,'--target',args.target,
                     '--configuration',args.configuration,'--source-tests'],output/'logs/source-tests.log',env)
                update_matrix(game,args.target,original_source_test='passed-on-windows')
        if stage == 'guest32':
            from guest_checks import build as build_guest
            build_guest(ROOT,output,game,config,args.target,toolchain,env,run)
            update_matrix(game,args.target,guest32_build='component-linked')
            if not args.no_tests:
                run([sys.executable,'-B',ROOT/'.gen4/build/run.py','--game',game,'--target',args.target,
                     '--configuration',args.configuration,'--guest-tests'],output/'logs/guest-tests.log',env)
                update_matrix(game,args.target,guest32_test='passed-on-windows')
        if stage == 'sdk':
            generator=output/'bin/tools/gen_fx_consts'
            generator.parent.mkdir(exist_ok=True)
            source_fx=ROOT/'.gen4/common/tools/gen_fx_consts'
            run(['cc','-DSOURCE_DIR="'+str(ROOT/'upstream/libntr/gen/nitro/fx')+'"',
                 *(source_fx/name for name in ['main.c','fx_data.c','fx_encode.c']),'-lm','-o',generator],output/'logs/sdk-fx-generator.log',env)
            run([cmake(),'-S',ROOT/'.gen4/build/cmake/windows-sdk','-B',output/'obj/sdk','-G','Ninja',
                 '-DCMAKE_SYSTEM_NAME=Windows','-DCMAKE_SYSTEM_PROCESSOR='+env['GEN4_PROCESSOR'],
                 '-DCMAKE_C_COMPILER='+str(toolchain/'bin'/(env['GEN4_TRIPLE']+'-clang')),
                 '-DCMAKE_CXX_COMPILER='+str(toolchain/'bin'/(env['GEN4_TRIPLE']+'-clang++')),
                 '-DGEN4_ROOT='+str(ROOT),'-DGEN4_GENERATED='+str(output/'generated'),
                 '-DGEN4_BIN='+str(output/'bin'),
                 '-DGEN4_FX_GENERATOR='+str(generator),
                 '-DGEN4_VULKAN_INCLUDE='+str(ROOT/'build/toolchains/shader-tools/usr/include'),
                 '-DCMAKE_BUILD_TYPE='+build_type, python],output/'logs/sdk-configure.log',env)
            run([cmake(),'--build',output/'obj/sdk','--parallel',str(args.jobs)],output/'logs/sdk-build.log',env)
            update_matrix(game,args.target,sdk_build='static-libraries-built')
            if not args.no_tests:
                run([sys.executable,'-B',ROOT/'.gen4/build/run.py','--game',game,'--target',args.target,
                     '--configuration',args.configuration,'--sdk-tests'],output/'logs/sdk-tests.log',env)
                update_matrix(game,args.target,sdk_tests='passed-on-windows')
        if stage == 'game':
            update_matrix(game, args.target, game_build='configuring')
            if game in ('heartgold', 'soulsilver'):
                llvm = Path(env.get('GEN4_LLVM_ROOT', ROOT / 'build/toolchains/LLVM-23.1.7-Linux-X64')) / 'bin'
                build_heartgold_assets(game, output, args.jobs, env, llvm)
            generator=output/'bin/tools/gen_fx_consts'
            generator.parent.mkdir(exist_ok=True)
            source_fx=ROOT/'.gen4/common/tools/gen_fx_consts'
            run(['cc','-DSOURCE_DIR="'+str(ROOT/'upstream/libntr/gen/nitro/fx')+'"',
                 *(source_fx/name for name in ['main.c','fx_data.c','fx_encode.c']),'-lm','-o',generator],output/'logs/game-fx-generator.log',env)
            # Enter the actual copied game project. Any platform/compiler/source
            # failure is a game-build failure, even when the host tests passed.
            ds_build = platinum_ds_build(output, env) if game == 'platinum' else None
            run([cmake(), '-S', source, '-B', output / 'obj/game', '-G', 'Ninja',
                 '-DCMAKE_SYSTEM_NAME=Windows', '-DCMAKE_SYSTEM_PROCESSOR=' + env['GEN4_PROCESSOR'],
                 '-DGEN4_ROOT='+str(ROOT),'-DGEN4_GAME='+game,
                 '-DGEN4_GENERATED='+str(output/'generated'),'-DGEN4_BIN='+str(output/'bin'),
                 '-DGEN4_FX_GENERATOR='+str(generator),
                 '-DGEN4_VULKAN_INCLUDE='+str(ROOT/'build/toolchains/shader-tools/usr/include'),
                 '-DCMAKE_BUILD_TYPE='+build_type,
                 '-DCMAKE_C_COMPILER=' + str(toolchain / 'bin' / (env['GEN4_TRIPLE'] + '-clang')),
                 '-DCMAKE_CXX_COMPILER=' + str(toolchain / 'bin' / (env['GEN4_TRIPLE'] + '-clang++')),
                 python, *([f'-DPLATINUM_DS_BUILD={ds_build}'] if ds_build else [])], output / 'logs/game-configure.log', env)
            build_windows_game(args, game, output, env)
            if game in DESKTOP_GAMES and args.target == default_target():
                cartridge = (ds_build / 'pokeplatinum.us.nds' if ds_build else
                             output / 'generated/cartridge/heartgold-source-cartridge.nds')
                install_desktop(game, output, cartridge, env, run, toolchain)
    elif args.target.startswith('macos-'):
        if sys.platform != 'darwin':
            raise ValueError('The preserved macOS pipeline requires an Apple host, SDK and Metal tools; not tested on this WSL host.')
        if game=='soulsilver':
            raise ValueError('SoulSilver variant compilation is tested; complete Mac assets/launcher selection is not integrated yet.')
        command = ['bash', str(source / 'build.sh')]
        if game == 'platinum':
            env['PLATINUM_DS_BUILD'] = str(platinum_ds_build(output, env))
            command.append('--compile-game')
        if args.verbose:command.append('--verbose')
        run(command, output / 'logs/game-build.log', env)
        if stage == 'game':
            if game == 'heartgold':
                llvm = Path(subprocess.check_output(['brew', '--prefix', 'llvm'], text=True).strip()) / 'bin'
                build_heartgold_assets(game, output, args.jobs, env, llvm)
            cartridge = (Path(env['PLATINUM_DS_BUILD']) / 'pokeplatinum.us.nds' if game == 'platinum' else
                         output / 'generated/cartridge/heartgold-source-cartridge.nds')
            install_desktop(game, output, cartridge, env, run)
    else:
        raise ValueError('Linux platform work is scheduled last; no working Linux game backend is claimed.')

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--game', choices=(*GAMES, 'all'), help='Build HeartGold and Platinum by default')
    parser.add_argument('--target', choices=TARGETS, default=default_target())
    parser.add_argument('--configuration', choices=('release','debug','relwithdebinfo'), default='release')
    parser.add_argument('--stage', choices=('host','sources','compiler','guest32','sdk','game'), default='game')
    parser.add_argument('--jobs', type=int, default=min(os.cpu_count() or 2, 16))
    parser.add_argument('--setup-only', action='store_true')
    parser.add_argument('--bootstrap', action='store_true', help='Provision the pinned WSL host tools under build/toolchains')
    parser.add_argument('--clean', action='store_true')
    parser.add_argument('--no-tests', action='store_true')
    parser.add_argument('--compile-game', action='store_true', help='Compatibility flag: game is the default build stage')
    parser.add_argument('--verbose', action='store_true')
    parser.add_argument('--help-env', action='store_true')
    args = parser.parse_args()
    if args.jobs < 1: parser.error('--jobs must be positive')
    if args.bootstrap:
        subprocess.run([sys.executable,'-B',ROOT/'.gen4/build/bootstrap.py'],check=True)
    if not args.help_env:setup()
    if args.setup_only: return 0
    failed = False
    games = GAMES if args.game == 'all' else (args.game,) if args.game else DESKTOP_GAMES
    for game in games:
        try:
            build(args, game)
        except (ValueError, OSError, subprocess.CalledProcessError) as error:
            print(f'{game}/{args.target}: {error}', file=sys.stderr)
            changes = dict(status='blocked', failed_stage=args.stage)
            state = json.loads((ROOT / '.gen4/build/matrix.json').read_text())['games'][game][args.target]
            if args.stage == 'game' and args.target.startswith('windows-'):
                if state['game_build'] == 'configuring':
                    changes.update(game_build='configure-failed', blocker=str(error))
            else:
                changes['blocker'] = str(error)
            update_matrix(game, args.target, **changes)
            failed = True
    return int(failed)

if __name__ == '__main__':
    raise SystemExit(main())
