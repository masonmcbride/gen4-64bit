#!/usr/bin/env -S uv run --managed-python --script
"""Measure run_cmd to actual Metal presentation, optionally after a clean build.

Uses only build/game. Runtime writes go to temporary save/firmware copies;
the cartridge is read from local-runtime. Never attaches to existing games.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import shutil
import signal
import subprocess
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / 'build/game'
MARK = re.compile(rb'HG_STARTUP stage=(\w+) ns=(\d+)(?: presented_ns=(\d+))?')


def monotonic_ns():
    # Match the C instrumentation exactly. Metal's presentation time instead
    # uses Mach absolute time, as does Python's perf_counter on macOS.
    return time.clock_gettime_ns(time.CLOCK_MONOTONIC)


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def clean(report, label):
    if not BUILD.exists():
        return {'removed_existing_tree': False}
    if BUILD.is_symlink() or BUILD.resolve() != ROOT / 'build/game':
        raise ValueError('Refusing to clean a noncanonical build directory')
    preserved = []
    for path in BUILD.rglob('*'):
        if path.is_file() and (path.suffix in ('.sav', '.nds') or path.name == 'firmware.bin'):
            destination = ROOT / 'local-runtime/preserved-before-clean' / path.relative_to(BUILD)
            destination.parent.mkdir(parents=True, exist_ok=True)
            if destination.exists() and digest(destination) != digest(path):
                destination = destination.with_name(destination.name + '.' + digest(path)[:12])
            shutil.copy2(path, destination)
            preserved.append(str(destination.relative_to(ROOT)))
    retained = report / (label + '-previous-build-records')
    retained.mkdir()
    for name in ('logs', 'Testing'):
        if (BUILD / name).exists():
            shutil.move(str(BUILD / name), retained / name)
    # Keep reports/counters/traces, never historical executables or build trees.
    for path in BUILD.rglob('*'):
        if not path.is_file() or 'bootstrap' in path.relative_to(BUILD).parts:
            continue
        if (path.name == '.ninja_log' or
                path.suffix in ('.json', '.log', '.csv', '.tsv') and
                any(word in path.name.lower() for word in ('profile', 'evidence', 'report', 'counter', 'timing', 'trace'))):
            destination = retained / 'metrics' / path.relative_to(BUILD)
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, destination)
    shutil.rmtree(BUILD)
    return dict(removed_existing_tree=True, preserved_runtime_inputs=preserved,
                retained_records=str(retained.relative_to(ROOT)) if retained.is_relative_to(ROOT) else str(retained))


def trial(report, label, index, runtime, build_finished_ns, dyld=False):
    with tempfile.TemporaryDirectory(prefix='heartgold-launch-') as directory:
        work = Path(directory)
        for key in ('save', 'firmware'):
            shutil.copy2(runtime[key], work / runtime[key].name)
        input_hashes = {key: digest(work / runtime[key].name) for key in ('save', 'firmware')}
        env = dict(os.environ, HEARTGOLD_STARTUP_TRACE='1',
                   HEARTGOLD_SAVE=str(work / runtime['save'].name),
                   HEARTGOLD_FIRMWARE=str(work / runtime['firmware'].name),
                   HEARTGOLD_CARTRIDGE=str(runtime['cartridge']))
        env.pop('HEARTGOLD_CAPTURE_DIR', None)
        if dyld:
            env['DYLD_PRINT_STATISTICS'] = '1'
            env['DYLD_PRINT_STATISTICS_DETAILS'] = '1'
        start_ns = monotonic_ns()
        start_mach_ns = time.perf_counter_ns()
        process = subprocess.Popen([str(ROOT / 'run_cmd')], cwd=ROOT, env=env,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   start_new_session=True)
        marks, rows, pending = {}, [], b''
        presented_ns = None
        expired = False
        selector = selectors.DefaultSelector()
        selector.register(process.stdout, selectors.EVENT_READ)
        try:
            deadline = time.perf_counter() + 30
            while presented_ns is None:
                if time.perf_counter() >= deadline:
                    expired = True
                    break
                events = selector.select(0.1)
                if not events and process.poll() is not None:
                    break
                for key, _ in events:
                    chunk = os.read(key.fd, 65536)
                    if not chunk:
                        selector.unregister(key.fileobj)
                        break
                    rows.append(chunk)
                    pending += chunk
                    while b'\n' in pending:
                        line, pending = pending.split(b'\n', 1)
                        match = MARK.search(line)
                        if match:
                            name = match[1].decode()
                            marks.setdefault(name, int(match[2]))
                            if match[3]:
                                presented_ns = int(match[3])
                if not selector.get_map():
                    break
        finally:
            selector.close()
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGTERM)
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait()
            rows.append(process.stdout.read())
            process.stdout.close()
        (report / f'{label}-launch-{index}.log').write_bytes(b''.join(rows))
        result = dict(trial=index, timed_out=expired, process_status=process.returncode,
                      runtime_sha256=input_hashes,
                      command=['./run_cmd'], start_ns=start_ns, start_mach_ns=start_mach_ns,
                      stages_ms={key: (value-start_ns)/1e6 for key, value in marks.items()},
                      first_present_ms=(presented_ns-start_mach_ns)/1e6 if presented_ns else None,
                      build_exit_to_launch_ms=(start_ns-build_finished_ns)/1e6 if build_finished_ns else None)
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--label', default='measurement')
    parser.add_argument('--clean-build', action='store_true')
    parser.add_argument('--trials', type=int, default=5)
    parser.add_argument('--dyld-statistics', action='store_true', help='Diagnostic run; do not mix with primary measurements')
    parser.add_argument('--runtime-snapshot', type=Path, help='Create/reuse fixed save and firmware copies outside build/game for a controlled comparison')
    args = parser.parse_args()
    output = args.output.resolve()
    if output.is_relative_to(BUILD) or not re.fullmatch(r'[a-z0-9_-]+', args.label) or args.trials < 1:
        parser.error('Use an output outside build/game, a simple label, and at least one trial')
    report = output.parent
    report.mkdir(parents=True, exist_ok=True)
    runtime = {key: Path(os.environ.get('HEARTGOLD_' + key.upper(), ROOT / 'local-runtime' / name)).resolve()
               for key, name in (('save', 'source-cartridge.nds.sav'), ('cartridge', 'source-cartridge.nds'), ('firmware', 'firmware.bin'))}
    for path in runtime.values():
        if not path.is_file() or path.is_relative_to(BUILD):
            raise ValueError('Runtime inputs must exist outside the disposable build tree: ' + str(path))
    if args.runtime_snapshot:
        snapshot = args.runtime_snapshot.resolve()
        if snapshot.is_relative_to(BUILD):
            parser.error('Runtime snapshots must live outside build/game')
        snapshot.mkdir(parents=True, exist_ok=True)
        for key in ('save', 'firmware'):
            path = snapshot / runtime[key].name
            if not path.exists():
                shutil.copy2(runtime[key], path)
            runtime[key] = path
    data = dict(method='Full canonical build then run_cmd; first launch distinguished from repeated launches; actual Metal presentedTime; no debugger; no OS cache purge',
                label=args.label, clean_build=args.clean_build, dyld_statistics=args.dyld_statistics,
                runtime={key: dict(path=str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else str(path), sha256=digest(path)) for key,path in runtime.items()},
                environment={key: value for key,value in os.environ.items() if key.startswith(('HEARTGOLD_RENDER_', 'HEARTGOLD_GRAPHICS_', 'HEARTGOLD_LIGHTING', 'HEARTGOLD_RAY_', 'HEARTGOLD_SHADOW_', 'HEARTGOLD_RADIO_', 'HEARTGOLD_AUDIO_', 'HEARTGOLD_FAST_'))}, trials=[])
    finished_ns = None
    if args.clean_build:
        data['cleanup'] = clean(report, args.label)
        output.write_text(json.dumps(data, indent=2) + '\n')
        start = time.perf_counter()
        build_env = dict(os.environ)
        # A cartridge environment variable enables an interactive build-time
        # runtime diagnostic; that would consume the first launch being timed.
        build_env.pop('HEARTGOLD_CARTRIDGE', None)
        with (report / (args.label + '-build.log')).open('wb') as log:
            status = subprocess.run([str(ROOT / 'build.sh')], cwd=ROOT, env=build_env, stdout=log, stderr=subprocess.STDOUT).returncode
        finished_ns = monotonic_ns()
        data.update(build_seconds=time.perf_counter()-start, build_status=status)
        if status:
            output.write_text(json.dumps(data, indent=2) + '\n')
            raise SystemExit(f'Canonical build failed ({status}); retained {args.label}-build.log')
    for index in range(1, args.trials+1):
        result = trial(report, args.label, index, runtime, finished_ns if index == 1 else None, args.dyld_statistics)
        data['trials'].append(result)
        output.write_text(json.dumps(data, indent=2) + '\n')
        print(json.dumps(result), flush=True)
        if result['first_present_ms'] is None:
            raise SystemExit('No displayed frame; inspect retained launch log')
    if args.clean_build:
        destination = report / (args.label + '-build-records')
        destination.mkdir(exist_ok=True)
        for name in ('timings.json', 'testing.log', 'native-build.log', 'symbol-closure.log', 'source-audit.log'):
            shutil.copy2(BUILD / 'logs' / name, destination / name)


if __name__ == '__main__':
    main()
