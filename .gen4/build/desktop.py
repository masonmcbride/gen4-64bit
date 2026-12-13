"""Install clickable entries for the native games."""
import json
import os
from pathlib import Path, PureWindowsPath
import plistlib
import shlex
import struct

from dependencies import ROOT
from runtime import game_data, runtime_paths


TITLES = {'heartgold': 'HeartGold', 'platinum': 'Platinum'}


def project_path(path):
    return path.relative_to(ROOT) if path.is_relative_to(ROOT) else path


def install_desktop(game, output, cartridge, env, run, toolchain=None):
    title = TITLES[game]
    games = ROOT / 'games'
    game_data(game).mkdir(parents=True, exist_ok=True)
    defaults = runtime_paths(game, cartridge)
    if game == 'platinum':
        defaults = {name: defaults[name] for name in ('CARTRIDGE', 'SAVE', 'FIRMWARE')}
    variables = {f'{game.upper()}_{name}': project_path(path) for name, path in defaults.items()}
    if toolchain is None:
        install_macos(games, title, game, project_path(output / 'bin' / game), variables)
        return

    work = output / 'generated/desktop'
    work.mkdir(parents=True, exist_ok=True)
    icon = source_icon(game)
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
    return (ROOT / 'upstream' / upstream / f'{game}.us/icon.png').read_bytes()


def install_macos(games, title, game, executable, variables):
    bundle = games / (title + '.app')
    contents = bundle / 'Contents'
    resources = contents / 'Resources'
    resources.mkdir(parents=True, exist_ok=True)
    info = {'CFBundleExecutable': title, 'CFBundleIdentifier': f'org.gen4.{game}',
            'CFBundleName': title, 'CFBundlePackageType': 'APPL', 'CFBundleIconFile': 'Game.icns'}
    (contents / 'Info.plist').write_bytes(plistlib.dumps(info))
    icon = source_icon(game)
    (resources / 'Game.icns').write_bytes(b'icns' + struct.pack('>I', len(icon) + 16)
                                        + b'icp5' + struct.pack('>I', len(icon) + 8) + icon)
    launcher = contents / 'MacOS' / title
    launcher.parent.mkdir(exist_ok=True)
    lines = ['#!/bin/sh', 'set -eu', 'cd "$(dirname "$0")/../../../.."']
    for name, path in variables.items():
        lines.append(f'if [ -z "${{{name}:-}}" ]; then export {name}={shlex.quote(str(path))}; fi')
    if game == 'heartgold':
        lines.extend(('export HEARTGOLD_AUDIO_RENDERER="${HEARTGOLD_AUDIO_RENDERER:-enhanced}"',
                      'export HEARTGOLD_FAST_TRANSITIONS="${HEARTGOLD_FAST_TRANSITIONS:-1}"'))
    lines.append(f'exec {shlex.quote(str(executable))} "$@"')
    launcher.write_text('\n'.join(lines) + '\n')
    launcher.chmod(0o755)
    print(f'Installed {bundle.relative_to(ROOT)}', flush=True)
