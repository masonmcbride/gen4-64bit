"""Install clickable entries for the native games."""
import argparse
import json
import subprocess
import sys
import os
from pathlib import Path, PureWindowsPath
import plistlib
import shlex
import struct
from tempfile import TemporaryDirectory

from dependencies import ROOT
RUNTIME_FILES = {
    'CARTRIDGE': 'source-cartridge.nds',
    'RADIO_STATION': 'distributions/beacons',
    'LOCAL_AUTH_CONFIG': 'casesignal-plaza-auth.json',
}


def runtime_directories(game):
    directories = [ROOT / 'profile' / game, ROOT / 'games/.data' / game,
                   ROOT / 'data' / game, ROOT / 'local-runtime' / game,
                   ROOT / 'gen4' / game / 'local-runtime', ROOT / '.gen4' / game / 'local-runtime']
    if game == 'platinum':
        directories.append(ROOT / 'platinum-silicon/local-runtime')
    return directories


def runtime_paths(game, cartridge):
    directory = os.environ.get('GEN4_RUNTIME_DIR')
    if directory:
        directories = [Path(directory).resolve()]
    else:
        directories = runtime_directories(game)
    paths = {}
    for variable, filename in RUNTIME_FILES.items():
        default = directories[0] / filename
        if variable == 'CARTRIDGE' and cartridge is not None and cartridge.is_file():
            if not directory:
                paths[variable] = cartridge
                continue
            default = cartridge
        paths[variable] = next((directory / filename for directory in directories
                               if (directory / filename).exists()), default)
    return paths


TITLES = {'heartgold': 'HeartGold', 'platinum': 'Platinum'}


def project_path(path):
    return path.relative_to(ROOT) if path.is_relative_to(ROOT) else path


def install_desktop(game, output, cartridge, env, run, toolchain=None):
    title = TITLES[game]
    games = ROOT / 'games'
    games.mkdir(exist_ok=True)
    if toolchain is None:
        install_macos(games, title, game, output, cartridge, env, run)
        return

    defaults = runtime_paths(game, cartridge)
    if game == 'platinum':
        defaults = {}
    defaults['CARTRIDGE'] = cartridge
    variables = {f'{game.upper()}_{name}': project_path(path) for name, path in defaults.items()}
    work = output / 'generated/desktop'
    work.mkdir(parents=True, exist_ok=True)
    icon = source_icon(game).read_bytes()
    # An ICO directory with one 32x32 PNG image from the original banner art.
    (work / 'game.ico').write_bytes(struct.pack('<HHHBBBBHHII', 0, 1, 1, 32, 32, 0, 0,
                                                1, 32, len(icon), 22) + icon)
    (work / 'game.rc').write_text('1 ICON ' + json.dumps(str(work / 'game.ico')) + '\n')

    def wide(value):
        return 'L' + json.dumps(str(value), ensure_ascii=False)

    definitions = {
        'game_title': wide(title),
        'game_executable': wide(PureWindowsPath(project_path(output / 'bin' / (game + '.exe')))),
    }
    settings = [f'static const wchar_t {name}[] = {value};' for name, value in definitions.items()]
    settings.append('static const wchar_t *const game_environment[][2] = {')
    settings.extend(f'    {{ {wide(name)}, {wide(PureWindowsPath(path))} }},' for name, path in variables.items())
    if game == 'heartgold':
        settings.extend(('    { L"HEARTGOLD_AUDIO_RENDERER", L"enhanced" },',
                         '    { L"HEARTGOLD_FAST_TRANSITIONS", L"1" },'))
    settings.append('};')
    (work / 'launcher_config.h').write_text('\n'.join(settings) + '\n')

    tools = toolchain / 'bin'
    triple = env['GEN4_TRIPLE']
    run([tools / (triple + '-windres'), work / 'game.rc', work / 'game-icon.o'],
        output / 'logs/desktop-icon.log', env)
    pending = work / (title + '.exe')
    run([tools / (triple + '-clang'), '-O2', '-Wall', '-Wextra', '-Werror', '-municode', '-mwindows',
         '-I' + str(work), Path(__file__).with_name('desktop_launcher.c'), work / 'game-icon.o',
         '-luser32', '-o', pending], output / 'logs/desktop-launcher.log', env)
    installed = games / pending.name
    os.replace(pending, installed)
    print(f'Installed {installed.relative_to(ROOT)}', flush=True)


def source_icon(game):
    upstream = 'pokeheartgold' if game == 'heartgold' else 'pokeplatinum'
    return ROOT / 'upstream' / upstream / f'{game}.us/icon.png'


def macos_launcher(game, executable, cartridge):
    directories = ' '.join(shlex.quote(str(project_path(path))) for path in runtime_directories(game))
    lines = ['#!/bin/sh', 'set -eu', 'cd -P "$(dirname "$0")/../../../.."',
             'export GEN4_PROJECT_DIR="$PWD"', '',
             'set_runtime_path() {',
             f'    set -- "$1" "$2" "$3" {directories}',
             '    if [ -n "${GEN4_RUNTIME_DIR:-}" ]; then set -- "$1" "$2" "$3" "$GEN4_RUNTIME_DIR"; fi',
             '    name=$1 filename=$2 fallback=$3',
             '    shift 3',
             '    default=${fallback:-$1/$filename}',
             '    if [ -z "${GEN4_RUNTIME_DIR:-}" ] && [ -n "$fallback" ] && [ -f "$fallback" ]; then',
             '        export "$name=$fallback"',
             '        return',
             '    fi',
             '    for directory do',
             '        if [ -e "$directory/$filename" ]; then',
             '            export "$name=$directory/$filename"',
             '            return',
             '        fi',
             '    done',
             '    if [ "$name" != HEARTGOLD_RADIO_STATION ]; then export "$name=$default"; fi',
             '}', '']
    files = ('CARTRIDGE',) if game == 'platinum' else RUNTIME_FILES
    for variable in files:
        name = f'{game.upper()}_{variable}'
        fallback = str(project_path(cartridge)) if variable == 'CARTRIDGE' else ''
        expansion = '+x' if variable == 'RADIO_STATION' else ':-'
        lines.append(f'if [ -z "${{{name}{expansion}}}" ]; then '
                     f'set_runtime_path {name} {RUNTIME_FILES[variable]} {shlex.quote(fallback)}; fi')
    if game == 'heartgold':
        lines.extend(('export HEARTGOLD_AUDIO_RENDERER="${HEARTGOLD_AUDIO_RENDERER:-enhanced}"',
                      'export HEARTGOLD_FAST_TRANSITIONS="${HEARTGOLD_FAST_TRANSITIONS:-1}"'))
    lines.append(f'exec {shlex.quote(str(project_path(executable)))} "$@"')
    return '\n'.join(lines) + '\n'


def install_macos(games, title, game, output, cartridge, env, run):
    executable = output / 'bin' / game
    if not executable.is_file() or not os.access(executable, os.X_OK):
        raise ValueError(f'Missing executable: {executable}')
    if not cartridge.is_file() or not cartridge.stat().st_size:
        raise ValueError(f'Missing or empty cartridge: {cartridge}')

    bundle = games / (title + '.app')
    with TemporaryDirectory(dir=games) as temporary:
        contents = Path(temporary) / bundle.name / 'Contents'
        (contents / 'Resources').mkdir(parents=True)
        icon = contents / 'Resources/Game.icns'
        run(['/usr/bin/sips', '-z', '512', '512', '-s', 'format', 'icns', source_icon(game), '--out', icon],
            output / 'logs/desktop-icon.log', env)
        info = {'CFBundleExecutable': title, 'CFBundleIdentifier': f'orggen4.{game}',
                'CFBundleName': title, 'CFBundleDisplayName': title, 'CFBundlePackageType': 'APPL',
                'CFBundleIconFile': 'Game.icns', 'CFBundleVersion': '1', 'LSArchitecturePriority': ['arm64']}
        (contents / 'Info.plist').write_bytes(plistlib.dumps(info))
        launcher = contents / 'MacOS' / title
        launcher.parent.mkdir()
        launcher.write_text(macos_launcher(game, executable, cartridge))
        launcher.chmod(0o755)

        if bundle.exists():
            for path in (icon, contents / 'Info.plist', launcher):
                destination = bundle / path.relative_to(contents.parent)
                destination.parent.mkdir(parents=True, exist_ok=True)
                os.replace(path, destination)
        else:
            contents.parent.rename(bundle)
    print(f'Installed {bundle.relative_to(ROOT)}', flush=True)


WINDOWS_RUNTIME_DIRS = {'GEN4_PROJECT_DIR', 'GEN4_RUNTIME_DIR'}

def runtime_host():
    return 'wine' if os.environ.get('GEN4_WINDOWS_WINE') else 'windows'


def windows_path(path):
    if sys.platform == 'win32':
        return str(path)
    if os.environ.get('GEN4_WINDOWS_WINE'):
        # Verify the prefix's mapping before converting absolute paths for Wine.
        prefix = Path(os.environ['WINEPREFIX'])
        drive = prefix / 'dosdevices/z:'
        if not drive.is_symlink() or drive.resolve() != Path('/'):
            raise ValueError(f'Expected Wine drive Z: to point to / in {prefix}')
        return str(PureWindowsPath('Z:/', *path.resolve().parts[1:]))
    return subprocess.check_output(['wslpath', '-w', str(path)], text=True).strip()

def execute_windows(executable, args=(), environment=None, log=None, *, quiet=False, timeout=None):
    def call(command, **kwargs):
        if log is None:
            return subprocess.call(command, timeout=timeout, **kwargs)
        result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, timeout=timeout, **kwargs)
        if not quiet:
            print(result.stdout, end='', flush=True)
        log.write_text(result.stdout)
        return result.returncode
    if sys.platform == 'win32':
        return call([str(executable), *args], env=environment)
    env = (os.environ if environment is None else environment).copy()
    if wine := env.get('GEN4_WINDOWS_WINE'):
        return call([wine, str(executable), *args], env=env)
    runtime_keys = {key for key in env if key in WINDOWS_RUNTIME_DIRS
                    or key.startswith(('HEARTGOLD_', 'PLATINUM_'))}
    # Runtime paths already use Windows syntax. Preserve unrelated WSL exports
    # and pass the game's variables verbatim to the native process.
    exports = [entry for entry in env.get('WSLENV', '').split(':')
               if entry and entry.split('/', 1)[0] not in runtime_keys]
    exports.extend(key + '/w' for key in sorted(runtime_keys))
    env['WSLENV'] = ':'.join(exports)
    return call([str(executable), *args], env=env)

def main():
    from build import GAMES, TARGETS, default_target, update_matrix
    parser=argparse.ArgumentParser(description=__doc__, epilog='You can also put the game first, as in ./run_cmd platinum.')
    parser.add_argument('--game', choices=GAMES, default='heartgold')
    parser.add_argument('--target', choices=TARGETS, default=default_target())
    parser.add_argument('--configuration', choices=('release','debug','relwithdebinfo'), default='release')
    tests = parser.add_mutually_exclusive_group()
    for flag, suite in (('host', 'host_tests'), ('source', 'original_source_test'),
                        ('guest', 'guest32_test'), ('sdk', 'sdk_tests'), ('game', 'game_tests')):
        tests.add_argument('--' + flag + '-tests', action='store_const', dest='suite', const=suite)
    arguments = sys.argv[1:]
    if arguments and arguments[0].lower() in GAMES:
        arguments = ['--game', arguments[0].lower(), *arguments[1:]]
    args, rest=parser.parse_known_args(arguments)
    output=ROOT/'build'/args.target/args.game/args.configuration
    config = GAMES[args.game]
    if args.suite:
        if args.target != 'windows-x86_64':
            parser.error('The Win32 test suites require a windows-x86_64 build.')
        sys.path.insert(0, str(ROOT / 'gen4/tests'))
        from run import windows_checks
        result = windows_checks(args.game, args.suite, output)
        status = ('failed-on-' if result else 'passed-on-') + runtime_host()
        update_matrix(args.game, args.target, **{args.suite: status})
        return result
    if rest==['--help-env']:
        print((ROOT / 'README.md').read_text().split('## Environment settings')[-1].strip())
        return 0
    executable=output/'bin'/(args.game+('.exe' if args.target.startswith('windows-') else ''))
    if not executable.exists():
        raise SystemExit(f'{args.game} is not built for {args.target}. Run ./build.sh --game {args.game} --target {args.target}.')
    if rest == ['--check-startup'] and args.target == 'windows-x86_64':
        log = output / 'logs/native-startup.log'
        rc = execute_windows(executable, rest, log=log)
        update_matrix(args.game, args.target,
                      runtime='startup-check-failed' if rc else 'startup-check-passed-on-' + runtime_host(),
                      startup_log=str(log.relative_to(ROOT)))
        return rc
    generated = output / 'generated/cartridge'
    if args.game == 'platinum':
        cartridge = generated / 'pokeplatinum.us.nds'
        if not cartridge.is_file():
            ds_build = Path(os.environ.get('PLATINUM_DS_BUILD', ROOT / 'build/reference-ds/platinum-build'))
            cartridge = ds_build.resolve() / cartridge.name
    else:
        cartridge = generated / f'{args.game}-source-cartridge.nds'
        if args.target == 'macos-arm64':
            native_cartridge = output / 'obj/cartridge' / cartridge.name
            if native_cartridge.is_file():
                cartridge = native_cartridge
    defaults = runtime_paths(args.game, cartridge)
    env = dict(os.environ, GEN4_EXECUTABLE=str(executable), GEN4_PROJECT_DIR=str(ROOT))
    if directory := env.get('GEN4_RUNTIME_DIR'):
        env['GEN4_RUNTIME_DIR'] = str(Path(directory).resolve())
    prefix=config['runtime_prefix']
    for name in ('CARTRIDGE', 'SAVE', 'FIRMWARE'):
        key = prefix + '_' + name
        configured = env.get(key)
        if not configured and name != 'CARTRIDGE':
            continue
        value = Path(configured or defaults['CARTRIDGE'])
        if args.target == 'macos-arm64':
            value = value.absolute()
        env[key] = str(value)
        if name != 'CARTRIDGE' and not value.exists():
            continue
        if not value.is_file() or not value.stat().st_size:
            raise SystemExit(f'Missing or empty runtime input: {value}')
    if args.game != 'platinum':
        env.setdefault('HEARTGOLD_LOCAL_AUTH_CONFIG', str(defaults['LOCAL_AUTH_CONFIG']))
        if args.target.startswith('windows-') or defaults['RADIO_STATION'].is_dir():
            env.setdefault('HEARTGOLD_RADIO_STATION', str(defaults['RADIO_STATION']))
    if rest[:1]==['--gift'] and args.game!='platinum':
        stations={'arceus':'beacons','raikou-shinsegae':'beacons-raikou-shinsegae','raikou-cgv':'beacons-raikou-cgv'}
        if len(rest)<2 or rest[1] not in stations:parser.error('Unknown gift station.')
        env['HEARTGOLD_RADIO_STATION']=str(defaults['RADIO_STATION'].parent/stations[rest[1]]);rest=rest[2:]
    if args.game != 'platinum':
        env.setdefault('HEARTGOLD_AUDIO_RENDERER', 'enhanced')
        env.setdefault('HEARTGOLD_FAST_TRANSITIONS', '1')
    if args.target == 'macos-arm64':
        if rest[:1] == ['--plaza'] and args.game == 'heartgold':
            return subprocess.call(['uv', 'run', '--script', 'wireless/run_local_plaza.py', *rest[1:]],
                                   cwd=ROOT / 'gen4/heartgold', env=env)
        if rest in (['--debug'], ['-d']):
            return subprocess.call(['lldb', '-o', 'run', str(executable)], cwd=ROOT, env=env)
        if rest and rest not in (['--check-startup'], ['--check-profile']):
            parser.error('Expected --debug, --check-startup or a HeartGold gift or plaza option.')
        return subprocess.call([str(executable), *rest], cwd=ROOT, env=env)
    if rest and rest != ['--check-profile']:
        parser.error('Expected --check-startup or --check-profile for Windows.')
    for key,value in list(env.items()):
        if (key in WINDOWS_RUNTIME_DIRS or key.startswith(('HEARTGOLD_', 'PLATINUM_'))) and Path(value).is_absolute():
            env[key] = windows_path(Path(value))
    return execute_windows(executable, rest, environment=env)

if __name__=='__main__':
    raise SystemExit(main())
