"""Launch the selected native output using the reference runtime conventions."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from build import ROOT, TARGETS, GAMES, default_target, update_matrix
from runtime import game_data, runtime_paths

def windows_path(path):
    if sys.platform == 'win32': return str(path)
    return subprocess.check_output(['wslpath', '-w', str(path)], text=True).strip()

def execute_windows(executable, args=(), environment=None, log=None):
    def call(command, **kwargs):
        if log is None:return subprocess.call(command,**kwargs)
        result=subprocess.run(command,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,**kwargs)
        print(result.stdout,end='',flush=True)
        log.write_text(result.stdout)
        return result.returncode
    if sys.platform == 'win32':
        return call([str(executable), *args], env=environment)
    env = (os.environ if environment is None else environment).copy()
    runtime_keys = {key for key in env if key.startswith(('HEARTGOLD_', 'PLATINUM_'))}
    # Runtime paths already use Windows syntax. Preserve unrelated WSL exports
    # and pass the game's variables verbatim to the native process.
    exports = [entry for entry in env.get('WSLENV', '').split(':')
               if entry and entry.split('/', 1)[0] not in runtime_keys]
    exports.extend(key + '/w' for key in sorted(runtime_keys))
    env['WSLENV'] = ':'.join(exports)
    return call([str(executable), *args], env=env)

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--game', choices=GAMES, default='heartgold')
    parser.add_argument('--target', choices=TARGETS, default=default_target())
    parser.add_argument('--configuration', choices=('release','debug','relwithdebinfo'), default='release')
    parser.add_argument('--host-tests', action='store_true')
    parser.add_argument('--source-tests', action='store_true')
    parser.add_argument('--guest-tests', action='store_true')
    parser.add_argument('--sdk-tests', action='store_true')
    args, rest=parser.parse_known_args()
    output=ROOT/'build'/args.target/args.game/args.configuration
    config=json.loads((ROOT/'.gen4'/args.game/'game.json').read_text())
    if args.host_tests or args.source_tests or args.guest_tests or args.sdk_tests:
        if not args.target.startswith('windows-'): parser.error('Host tests currently target Win32.')
        if args.target=='windows-arm64':
            raise SystemExit('ARM64 native execution requires an ARM64 Windows host; cross compilation is not a runtime test.')
        tests=['test_host','test_windows_process','test_windows_backup','test_windows_overlay',
               'test_guest32_overlay','test_vulkan_raster','test_vulkan_g2','test_windows_desktop',
               'test_windows_soc_transport','test_windows_firmware','test_heartgold_cartridge','test_platinum_cartridge'] if args.host_tests else ['test_original_charcode' if args.game=='platinum' else 'test_original_string']
        if args.guest_tests:tests=['test_guest32']
        if args.sdk_tests:tests=['test_sdk_crc','test_qsort']
        for test in tests:
            executable=output/'bin'/(test+'.exe')
            if not executable.is_file(): raise SystemExit(f'Missing {executable}; build --stage host first.')
            file_tests = {'test_windows_backup', 'test_windows_firmware',
                          'test_heartgold_cartridge', 'test_platinum_cartridge'}
            arguments=[windows_path(output/'generated')] if test in file_tests else []
            if test=='test_windows_overlay':arguments=[windows_path(output/'bin/overlay_windows.dll'),windows_path(output/'bin/overlay_windows_bad.dll')]
            rc=execute_windows(executable,arguments,log=output/'logs'/(test+'-run.log'))
            if rc:return rc
        key='host_tests' if args.host_tests else 'sdk_tests' if args.sdk_tests else 'guest32_test' if args.guest_tests else 'original_source_test'
        update_matrix(args.game,args.target,**{key:'passed-on-windows'})
        return 0
    source=ROOT/'.gen4'/config['implementation']
    if rest==['--help-env']:
        print((source/'docs/ENVIRONMENT.md').read_text());return 0
    executable=output/'bin'/(args.game+('.exe' if args.target.startswith('windows-') else ''))
    if not executable.exists():
        raise SystemExit(f'{args.game} is not built for {args.target}. Run ./build.sh --game {args.game} --target {args.target}.')
    if rest == ['--check-startup'] and args.target == 'windows-x86_64':
        log = output / 'logs/native-startup.log'
        rc = execute_windows(executable, rest, log=log)
        update_matrix(args.game, args.target,
                      runtime='startup-check-passed-on-windows' if rc == 0 else 'startup-check-failed',
                      startup_log=str(log.relative_to(ROOT)))
        return rc
    ds_build = Path(os.environ.get('PLATINUM_DS_BUILD', ROOT / 'build/reference-ds/platinum-build'))
    cartridge = (ds_build / 'pokeplatinum.us.nds' if args.game == 'platinum' else
                 output / 'generated/cartridge' / f'{args.game}-source-cartridge.nds')
    defaults = runtime_paths(args.game, cartridge)
    env=os.environ.copy();env['GEN4_EXECUTABLE']=str(executable)
    prefix=config['runtime_prefix']
    for name in ('CARTRIDGE', 'SAVE', 'FIRMWARE'):
        value = Path(env.setdefault(prefix + '_' + name, str(defaults[name])))
        if name != 'CARTRIDGE' and not value.exists():
            if value.parent == game_data(args.game):
                value.parent.mkdir(parents=True, exist_ok=True)
            continue
        if not value.is_file() or not value.stat().st_size:
            raise SystemExit(f'Missing or empty runtime input: {value}')
    if args.game != 'platinum':
        env.setdefault('HEARTGOLD_LOCAL_AUTH_CONFIG', str(defaults['LOCAL_AUTH_CONFIG']))
        env.setdefault('HEARTGOLD_RADIO_STATION', str(defaults['RADIO_STATION']))
    if not args.target.startswith('windows-'):
        env.setdefault('GEN4_RUNTIME_DIR', str(defaults['RADIO_STATION'].parent.parent))
        return subprocess.call(['sh',str(source/'run_cmd'),*rest],env=env)
    env.setdefault('HEARTGOLD_AUDIO_RENDERER','enhanced');env.setdefault('HEARTGOLD_FAST_TRANSITIONS','1')
    if rest[:1]==['--gift'] and args.game!='platinum':
        stations={'arceus':'beacons','raikou-shinsegae':'beacons-raikou-shinsegae','raikou-cgv':'beacons-raikou-cgv'}
        if len(rest)<2 or rest[1] not in stations:parser.error('Unknown gift station.')
        env['HEARTGOLD_RADIO_STATION']=str(defaults['RADIO_STATION'].parent/stations[rest[1]]);rest=rest[2:]
    if rest:parser.error('Windows debug/plaza launch is not ported yet; no alternate runtime is substituted.')
    for key,value in list(env.items()):
        if key.startswith(('HEARTGOLD_','PLATINUM_')) and Path(value).is_absolute():env[key]=windows_path(Path(value))
    return execute_windows(executable,environment=env)

if __name__=='__main__':
    raise SystemExit(main())
