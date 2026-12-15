#!/usr/bin/env -S uv run --script
# /// script
# requires-python = "==3.12.12"
# dependencies = []
# ///
"""Own missing local Plaza services for one game/debugger session."""
import json
import errno
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

if sys.implementation.name != 'cpython' or sys.version_info[:3] != (3, 12, 12):
    raise SystemExit('Use uv run wireless/run_local_plaza.py; CPython 3.12.12 is required.')

ROOT = Path(__file__).resolve().parents[3]
PROFILE = Path(os.environ.get('GEN4_RUNTIME_DIR') or ROOT / 'profile/heartgold').resolve()


def listening(port):
    try:
        with socket.create_connection(('127.0.0.1', port), timeout=.3):
            return True
    except OSError:
        return False


def healthy(url):
    try:
        with urllib.request.urlopen(url, timeout=1) as response:
            return response.status == 200
    except (OSError, urllib.error.URLError):
        return False


def qr2_bound(port=27900):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.bind(('127.0.0.1', port))
            return False
        except OSError as error:
            return error.errno == errno.EADDRINUSE


def ensure_service(name, command, ready, owned):
    if ready():
        print(f'Local Plaza: reusing {name}', flush=True)
        return
    log = ROOT / 'build/plaza/logs' / f'plaza-{name}.log'
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open('w') as output:
        process = subprocess.Popen(command, cwd=ROOT, stdout=output,
                                   stderr=subprocess.STDOUT, start_new_session=True)
    owned.append(process)
    deadline = time.monotonic() + 20
    while process.poll() is None and time.monotonic() < deadline:
        if ready():
            print(f'Local Plaza: started {name}', flush=True)
            return
        time.sleep(.1)
    raise RuntimeError(f'{name} did not become ready; see {log}')


def stop_owned(processes):
    for process in reversed(processes):
        if process.poll() is None:
            process.terminate()
    for process in reversed(processes):
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def auth_origin(environment):
    path = environment.get('HEARTGOLD_LOCAL_AUTH_CONFIG',
                           str(PROFILE / 'casesignal-plaza-auth.json'))
    try:
        config = json.loads(Path(path).read_text())
        urls = [urllib.parse.urlsplit(config[key]) for key in ('beginUrl', 'statusBaseUrl')]
        for url in urls:
            if (url.scheme not in ('http', 'https') or
                    url.hostname not in ('localhost', '127.0.0.1') or
                    url.username or url.password):
                raise ValueError('Expected loopback auth URLs')
        if (urls[0].scheme, urls[0].netloc) != (urls[1].scheme, urls[1].netloc):
            raise ValueError('Auth URLs must use the same local service')
        return f'{urls[0].scheme}://{urls[0].netloc}'
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise RuntimeError(f'Invalid local auth configuration at {path}; run gen4/heartgold/wireless/setup_local_plaza_auth.py') from error


def terminate_session(signum, frame):
    raise SystemExit(128 + signum)


def main(arguments=None):
    arguments = sys.argv[1:] if arguments is None else arguments
    if arguments not in ([], ['--debug'], ['-d']):
        raise RuntimeError('Usage: ./run_cmd heartgold --plaza [--debug]')
    environment = os.environ.copy()
    environment.setdefault('HEARTGOLD_WFC_BACKEND', 'local')
    if environment['HEARTGOLD_WFC_BACKEND'] != 'local':
        raise RuntimeError('--plaza requires HEARTGOLD_WFC_BACKEND=local')
    origin = auth_origin(environment)
    owned = []
    game = None
    previous_interrupt = None
    previous_termination = signal.signal(signal.SIGTERM, terminate_session)
    try:
        project = Path(environment.get('CASESIGNAL_ROOT', str(Path.home() / 'w/cs/fun/casesignal')))
        binary = project / 'CaseSignal.Api/bin/Debug/net10.0/CaseSignal.Api.dll'
        if not binary.is_file():
            raise RuntimeError('Build CaseSignal with dotnet build first')
        evidence = environment.get('HEARTGOLD_CASESIGNAL') == '1'
        if evidence:
            if not (project / 'demo/data/evidence.sqlite3').is_file():
                raise RuntimeError('Ingest the CaseSignal fixtures with dotnet run --project CaseSignal.Api -- ingest first')
            ensure_service('model', ['ollama', 'serve'],
                           lambda: healthy('http://127.0.0.1:11434/api/tags'), owned)
            with urllib.request.urlopen('http://127.0.0.1:11434/api/tags', timeout=2) as response:
                models = json.load(response)['models']
            model = environment.get('CASESIGNAL_MODEL', 'qwen3:4b')
            if model not in {entry['name'] for entry in models}:
                raise RuntimeError(f'Install the local answer model first: ollama pull {model}')
            if healthy(origin + '/health') and not healthy('http://127.0.0.1:5081/health'):
                raise RuntimeError('Restart CaseSignal in serve mode to enable the Plaza demo listener')
        if not healthy(origin + '/health'):
            if origin != 'http://127.0.0.1:5076':
                raise RuntimeError(f'Start the configured CaseSignal API at {origin}')
            if not healthy('http://localhost:8080/realms/hr-company/.well-known/openid-configuration'):
                raise RuntimeError('Local Keycloak is unavailable; start the existing casesignal-keycloak container')
            command = ['dotnet', str(binary)] + (['serve'] if evidence else [])
            command += ['--contentRoot', str(project / 'CaseSignal.Api'),
                        '--browser-auth-config', str(PROFILE / 'casesignal-browser-server.json'),
                        '--environment', 'Development', '--urls',
                        origin + (';http://127.0.0.1:5081' if evidence else '')]
            ensure_service('casesignal', command,
                           lambda: healthy(origin + '/health') and
                           (not evidence or healthy('http://127.0.0.1:5081/health')), owned)
        else:
            print('Local Plaza: reusing CaseSignal', flush=True)
        ports = (9000, 29900, 6667)
        active = [listening(port) for port in ports] + [qr2_bound()]
        if any(active) and not all(active):
            raise RuntimeError('Local WFC stack is only partially running; stop or repair it before launching')
        if all(active) and not healthy('http://127.0.0.1:9000/conntest'):
            raise RuntimeError('An existing local WFC listener failed its connection test')
        ensure_service('wfc', [sys.executable, '-B', str(ROOT / 'gen4/common/wireless/local_wfc.py'),
                               '--game', 'heartgold', '--enroll-existing'],
                       lambda: all(listening(port) for port in ports) and qr2_bound() and healthy('http://127.0.0.1:9000/conntest'), owned)
        command = [environment['GEN4_EXECUTABLE']] if 'GEN4_EXECUTABLE' in environment else [str(ROOT / 'run_cmd'), 'heartgold']
        if arguments:
            command = ['lldb', '-o', 'run', *command] if 'GEN4_EXECUTABLE' in environment else [*command, '--debug']
        game = subprocess.Popen(command, cwd=ROOT, env=environment)
        # The foreground game/LLDB owns interactive Ctrl+C. Services have their
        # own sessions and are terminated below, never piped through a logger.
        previous_interrupt = signal.signal(signal.SIGINT, signal.SIG_IGN)
        while True:
            try:
                result = game.wait(timeout=.25)
                return result if result >= 0 else 128 - result
            except subprocess.TimeoutExpired:
                if any(process.poll() is not None for process in owned):
                    raise RuntimeError('A managed Plaza service exited; see build/plaza/logs/plaza-*.log')
    finally:
        if previous_interrupt is not None:
            signal.signal(signal.SIGINT, previous_interrupt)
        stop_owned(owned + ([game] if game is not None else []))
        signal.signal(signal.SIGTERM, previous_termination)


if __name__ == '__main__':
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
    except (RuntimeError, OSError) as error:
        print(f'Local Plaza: {error}', file=sys.stderr)
        sys.exit(1)
