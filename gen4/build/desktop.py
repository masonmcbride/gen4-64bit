"""Install and launch the native games."""
import argparse
import filecmp
import hashlib
import json
import subprocess
import sys
import os
from pathlib import Path, PureWindowsPath
import plistlib
import shutil
import struct
from tempfile import TemporaryDirectory

from dependencies import ROOT


def runtime_directories(game):
    directories = [ROOT / 'profile' / game, ROOT / 'games/.data' / game,
                   ROOT / 'data' / game, ROOT / 'local-runtime' / game,
                   ROOT / 'gen4' / game / 'local-runtime', ROOT / '.gen4' / game / 'local-runtime']
    if game == 'platinum':
        directories.append(ROOT / 'platinum-silicon/local-runtime')
    return directories


def runtime_file(game, name, packaged=None):
    custom = os.environ.get('GEN4_RUNTIME_DIR')
    if not custom and packaged and packaged.is_file():
        return packaged
    roots = [Path(custom).resolve()] if custom else runtime_directories(game)
    default = packaged if packaged and packaged.is_file() else roots[0] / name
    return next((root / name for root in roots if (root / name).exists()), default)


TITLES = {'heartgold': 'HeartGold', 'platinum': 'Platinum'}


def windows_resources(game, banner, work):
    """Give the launcher and the process that owns the window the same resources."""
    work.mkdir(parents=True, exist_ok=True)
    title = 'SoulSilver' if game == 'soulsilver' else TITLES[game]
    icon = banner.read_bytes()
    runtime = PureWindowsPath('runtime', game, 'bin', game + '.exe')
    (work / 'launcher_config.h').write_text(
        f'static const wchar_t game_title[] = L{json.dumps(title)};\n'
        f'static const wchar_t game_executable[] = L{json.dumps(str(runtime))};\n')
    # One 32x32 PNG image from the original cartridge banner.
    (work / 'game.ico').write_bytes(struct.pack('<HHHBBBBHHII', 0, 1, 1, 32, 32, 0, 0,
                                                1, 32, len(icon), 22) + icon)
    (work / 'game.rc').write_text('1 ICON "game.ico"\nSTRINGTABLE\nBEGIN\n'
                                 f'    1 "{title}"\nEND\n')


def install_windows_runtime(games, game, output, cartridge, env, run):
    # A linked overlay lives in the executable. Older verified manifests
    # can still name individual DLLs when installing an existing build.
    images = set()
    overlays = set()
    manifest = output / 'generated/overlay-link/archives.tsv'
    for line in manifest.read_text().splitlines():
        owner, name, *_ = line.split('\t')
        if owner != 'main':
            if not owner.isdecimal() or int(owner) in overlays:
                raise ValueError(f'Unexpected overlay in {manifest}: {owner}')
            overlays.add(int(owner))
            if name == 'linked':
                continue
        expected = f'{game}.exe' if owner == 'main' else f'{game}-ov{int(owner)}.dll'
        if name != expected or name in images:
            raise ValueError(f'Unexpected game image in {manifest}: {name}')
        images.add(name)
    executable = f'{game}.exe'
    if executable not in images or not overlays:
        raise ValueError(f'Incomplete game image list in {manifest}')
    if not cartridge.is_file() or not cartridge.stat().st_size:
        raise ValueError(f'Missing or empty cartridge: {cartridge}')

    runtime = games / 'runtime'
    runtime.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=runtime) as directory:
        stage = Path(directory)
        (stage / 'bin').mkdir()
        (stage / 'generated/cartridge').mkdir(parents=True)
        for name in images:
            shutil.copyfile(output / 'bin' / name, stage / 'bin' / name)
        shutil.copyfile(cartridge, stage / 'generated/cartridge' / f'{game}-source-cartridge.nds')
        if os.name == 'nt':
            # Check startup without allowing DLLs from the build tools on PATH.
            windows = Path(env['SYSTEMROOT'])
            clean = dict(env, PATH=os.pathsep.join(map(str, (windows / 'System32', windows))))
            run([stage / 'bin' / executable, '--check-startup'], output / 'logs/desktop-startup.log', clean)
        destination = runtime / game
        if destination.exists():
            # Publish only after every input is present. Preserve unrelated files and saves.
            for file in sorted(stage.rglob('*')):
                if file.is_file():
                    target = destination / file.relative_to(stage)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    if not target.is_file() or not filecmp.cmp(file, target, shallow=False):
                        os.replace(file, target)
        else:
            stage.rename(destination)
    return [destination / 'bin' / name for name in sorted(images)] + [
        destination / 'generated/cartridge' / f'{game}-source-cartridge.nds']


def install_desktop(game, output, cartridge, env, run):
    title = TITLES[game]
    games = ROOT / 'games'
    games.mkdir(exist_ok=True)
    if os.name != 'nt':
        bundle = install_macos(games, title, game, output, cartridge)
        print(f'Installed {bundle.relative_to(ROOT)}', flush=True)
        return

    launcher = output / 'generated/desktop/desktop_launcher.exe'
    installed = games / (title + '.exe')
    install_windows_runtime(games, game, output, cartridge, env, run)
    if not installed.is_file() or not filecmp.cmp(launcher, installed, shallow=False):
        with TemporaryDirectory(dir=games) as directory:
            pending = Path(directory) / installed.name
            shutil.copyfile(launcher, pending)
            os.replace(pending, installed)
    print(f'Installed {installed.relative_to(ROOT)}', flush=True)


def install_macos(games, title, game, output, cartridge):
    executable = output / 'bin' / game
    if not executable.is_file() or not os.access(executable, os.X_OK):
        raise ValueError(f'Missing executable: {executable}')
    if not cartridge.is_file() or not cartridge.stat().st_size:
        raise ValueError(f'Missing or empty cartridge: {cartridge}')

    bundle = games / (title + '.app')
    # Signing modifies the staged executable. Compare the original digest
    # and verify the installed signature before reusing the signed bundle.
    info = plistlib.dumps(dict(CFBundleExecutable=title, CFBundleIdentifier=f'orggen4.{game}',
                               Gen4ExecutableSHA256=hashlib.sha256(executable.read_bytes()).hexdigest(),
                               CFBundleName=title, CFBundleDisplayName=title, CFBundlePackageType='APPL',
                               CFBundleIconFile='Game.icns', CFBundleVersion='3', LSArchitecturePriority=['arm64']))
    icon_source = output / 'obj/desktop/Game.icns'
    contents = bundle / 'Contents'
    if ((contents / 'Info.plist').is_file() and (contents / 'Info.plist').read_bytes() == info
            and (contents / 'Resources/Game.icns').is_file()
            and filecmp.cmp(icon_source, contents / 'Resources/Game.icns', shallow=False)
            and (contents / 'MacOS/native-overlays').resolve() == (output / 'obj/native-overlays').resolve()
            and (contents / 'Resources' / cartridge.name).resolve() == cartridge.resolve()
            and subprocess.run(['/usr/bin/codesign', '--verify', bundle]).returncode == 0):
        return bundle
    with TemporaryDirectory(dir=games) as temporary:
        contents = Path(temporary) / bundle.name / 'Contents'
        (contents / 'Resources').mkdir(parents=True)
        icon = contents / 'Resources/Game.icns'
        shutil.copyfile(icon_source, icon)
        (contents / 'Info.plist').write_bytes(info)
        launcher = contents / 'MacOS' / title
        launcher.parent.mkdir()
        # Launch Services identifies the app from the running Mach-O's path.
        # A shell script that execs bin/<game> loses the bundle's Dock identity.
        # A hard link lets dyld choose the other path for @executable_path.
        shutil.copy2(executable, launcher)
        overlays = launcher.parent / 'native-overlays'
        resource = icon.parent / cartridge.name
        overlays.symlink_to(os.path.relpath(output / 'obj/native-overlays', bundle / 'Contents/MacOS'))
        resource.symlink_to(os.path.relpath(cartridge, bundle / 'Contents/Resources'))
        subprocess.run(['/usr/bin/codesign', '--force', '--sign', '-', '--timestamp=none', contents.parent],
                       check=True)

        if bundle.exists():
            for path in (icon, contents / 'Info.plist', overlays, resource,
                         contents / '_CodeSignature/CodeResources', launcher):
                destination = bundle / path.relative_to(contents.parent)
                destination.parent.mkdir(parents=True, exist_ok=True)
                os.replace(path, destination)
            # Finder watches the bundle directory for changes to cached icons.
            os.utime(bundle, None)
        else:
            contents.parent.rename(bundle)
    return bundle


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

def setup_tinygrad():
    root = ROOT / 'build/tinygrad'
    python = root / 'venv/bin/python'
    env = dict(os.environ, UV_CACHE_DIR=str(ROOT / 'build/uv'), UV_PYTHON_INSTALL_DIR=str(root / 'python'))
    if not os.access(python, os.X_OK):
        subprocess.run(['uv', 'venv', '--managed-python', '--python', '3.12.12', root / 'venv'],
                       check=True, env=env)
    return subprocess.call(['uv', 'pip', 'install', '--python', python, 'tinygrad==0.11.0'], env=env)


def main():
    if sys.argv[1:2] == ['--windows-resources']:
        return windows_resources(sys.argv[2], Path(sys.argv[3]), Path(sys.argv[4]))
    from build import GAMES, TARGETS, default_target, update_matrix
    parser=argparse.ArgumentParser(description=__doc__, epilog='You can also put the game first, as in ./run_cmd platinum.')
    parser.add_argument('--game', choices=GAMES, default='heartgold')
    parser.add_argument('--target', choices=TARGETS, default=default_target())
    parser.add_argument('--configuration', choices=('release','debug','relwithdebinfo'), default='release')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--setup-tinygrad', action='store_true', help='Install the optional Metal backend in build/tinygrad')
    mode.add_argument('--tinygrad', action='store_true', help='Use Tinygrad on macOS at render scale 16 by default')
    for flag, suite in (('host', 'host_tests'), ('source', 'original_source_test'),
                        ('guest', 'guest32_test'), ('sdk', 'sdk_tests'), ('game', 'game_tests')):
        mode.add_argument('--' + flag + '-tests', action='store_const', dest='suite', const=suite)
    arguments = sys.argv[1:]
    if arguments and arguments[0].lower() in GAMES:
        arguments = ['--game', arguments[0].lower(), *arguments[1:]]
    args, rest=parser.parse_known_args(arguments)
    output=ROOT/'build'/args.target/args.game/args.configuration
    config = GAMES[args.game]
    if (args.tinygrad or args.setup_tinygrad) and args.target != 'macos-arm64':
        parser.error('Tinygrad requires the macOS Metal renderer.')
    if args.setup_tinygrad:
        if rest:
            parser.error('Run --setup-tinygrad separately from the game.')
        return setup_tinygrad()
    if args.suite:
        if args.target != 'windows-x86_64':
            parser.error('The Win32 test suites require a windows-x86_64 build.')
        sys.path.insert(0, str(ROOT / 'gen4/tests'))
        from run import windows_checks
        result = windows_checks(args.game, args.suite, output)
        status = ('failed-on-' if result else 'passed-on-') + runtime_host()
        update_matrix(args.game, args.target, **{args.suite: status})
        return result
    if rest[:1] == ['--wfc-server']:
        if args.game not in ('heartgold', 'platinum') or any(
                option not in ('--self-test', '--enroll-existing') for option in rest[1:]):
            parser.error('Use heartgold or platinum with --wfc-server [--self-test] [--enroll-existing].')
        server = ROOT / 'gen4/common/wireless/local_wfc.py'
        os.execv(sys.executable, [sys.executable, '-B', server, '--game', args.game, *rest[1:]])
    if rest==['--help-env']:
        print((ROOT / 'docs/reference.md').read_text().split('## Environment settings')[-1].strip())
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
    cartridge = generated / f'{args.game}-source-cartridge.nds'
    if args.target == 'macos-arm64' and args.game != 'platinum':
        native_cartridge = output / 'obj/cartridge' / cartridge.name
        if native_cartridge.is_file():
            cartridge = native_cartridge
    if args.target == 'macos-arm64' and args.game in TITLES:
        title = TITLES[args.game]
        games = ROOT / 'games'
        contents = games / (title + '.app') / 'Contents'
        bundled = contents / 'MacOS' / title
        plist = contents / 'Info.plist'
        info = plistlib.loads(plist.read_bytes()) if plist.is_file() else {}
        # An incremental CMake link can replace the executable without installing.
        if (not bundled.is_file() or info.get('Gen4ExecutableSHA256') != hashlib.sha256(executable.read_bytes()).hexdigest()
                or (contents / 'MacOS/native-overlays').resolve() != (output / 'obj/native-overlays').resolve()):
            games.mkdir(exist_ok=True)
            install_macos(games, title, args.game, output, cartridge)
        executable = bundled
    env = dict(os.environ, GEN4_EXECUTABLE=str(executable), GEN4_PROJECT_DIR=str(ROOT))
    if args.tinygrad:
        env['HEARTGOLD_GRAPHICS_BACKEND'] = 'tinygrad'
        env['HEARTGOLD_RENDER_SCALE'] = env.get('HEARTGOLD_RENDER_SCALE') or '16'
    if directory := env.get('GEN4_RUNTIME_DIR'):
        env['GEN4_RUNTIME_DIR'] = str(Path(directory).resolve())
    prefix=config['runtime_prefix']
    for name in ('CARTRIDGE', 'SAVE', 'FIRMWARE'):
        key = prefix + '_' + name
        configured = env.get(key)
        if not configured and name != 'CARTRIDGE':
            continue
        value = Path(configured or runtime_file(args.game, 'source-cartridge.nds', cartridge))
        if args.target == 'macos-arm64':
            value = value.absolute()
        env[key] = str(value)
        if name != 'CARTRIDGE' and not value.exists():
            continue
        if not value.is_file() or not value.stat().st_size:
            raise SystemExit(f'Missing or empty runtime input: {value}')
    if rest[:1]==['--gift'] and args.game!='platinum':
        stations={'arceus':'beacons','raikou-shinsegae':'beacons-raikou-shinsegae','raikou-cgv':'beacons-raikou-cgv'}
        if len(rest)<2 or rest[1] not in stations:parser.error('Unknown gift station.')
        directory = runtime_file(args.game, 'distributions/beacons').parent
        env['HEARTGOLD_RADIO_STATION'] = str(directory / stations[rest[1]])
        rest = rest[2:]
    if args.target == 'macos-arm64':
        if rest[:1] == ['--plaza'] and args.game == 'heartgold':
            env.setdefault('HEARTGOLD_LOCAL_AUTH_CONFIG', str(runtime_file(args.game, 'casesignal-plaza-auth.json')))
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
