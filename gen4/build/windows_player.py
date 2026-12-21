"""Build from the checked-out sources. Only the disposable build owns its upstream trees."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from desktop import TITLES

LIMIT = 500_000_000


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def inputs(root, game):
    # Include uncommitted source edits. A README or test-only pull needs no new game.
    value = hashlib.sha256()
    sources = ['build.cmd', 'build.ps1', 'gen4/build', 'gen4/common', 'gen4/' + game]
    if game == 'platinum':
        sources.append('gen4/heartgold/compiler')
    if (root / 'gen4/tests/checks.cmake').is_file():
        sources.append('gen4/tests/checks.cmake')
    for name in sources:
        base = root / name
        for path in sorted(base.rglob('*'), key=Path.as_posix) if base.is_dir() else [base]:
            relative = path.relative_to(root)
            if {'__pycache__', 'local-runtime', '.venv'}.intersection(relative.parts):
                continue
            if path.is_file() and path.suffix != '.pyc':
                value.update(relative.as_posix().encode() + b'\0')
                value.update(bytes.fromhex(digest(path)))
    value.update(os.environ.get(game.upper() + '_AUDIO_RENDERER', 'original').encode())
    return value.hexdigest()


def files(game):
    runtime = Path('games/runtime') / game
    return (Path('games') / (TITLES[game] + '.exe'), runtime / 'bin' / (game + '.exe'),
            runtime / 'generated/cartridge' / (game + '-source-cartridge.nds'))


def current(root, game, key):
    try:
        record = json.loads((root / f'build/{game}.json').read_bytes())
        return (record['inputs'] == key and
                record['outputs'] == [digest(root / name) for name in files(game)])
    except (KeyError, OSError, ValueError, TypeError):
        return False


def publish(root, stage, game, key):
    # All three files have passed the staged startup check. Preserve saves,
    # user files and the previous version if Windows has a running game locked.
    paths = files(game)
    record = dict(inputs=key, outputs=[digest(stage / name) for name in paths])
    moved = []
    try:
        for name in reversed(paths):
            destination = root / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            old = stage / 'previous' / name
            if destination.exists():
                old.parent.mkdir(parents=True, exist_ok=True)
                os.replace(destination, old)
            moved.append((destination, old))
            os.replace(stage / name, destination)
        receipt = stage / 'receipt.json'
        receipt.write_text(json.dumps(record) + '\n')
        os.replace(receipt, root / f'build/{game}.json')
    except OSError:
        for destination, old in reversed(moved):
            if old.exists():
                os.replace(old, destination)
            else:
                destination.unlink(missing_ok=True)
        raise
    print('Installed', paths[0], flush=True)


def size(directory, *, exclude=None, suffix=None):
    # Never follow junctions (the Platinum recipes link back to the source).
    total = 0
    for entry in os.scandir(directory):
        if exclude is not None and Path(entry.path) == exclude:
            continue
        if entry.is_symlink() or (os.name == 'nt' and entry.is_junction()):
            continue
        if entry.is_dir():
            total += size(entry.path, exclude=exclude, suffix=suffix)
        elif suffix is None or entry.name.endswith(suffix):
            total += entry.stat().st_size
    return total


def footprint(root, peak, packs):
    # The uv process and its isolated wheel environment leave with build.ps1.
    work = os.environ.get('GEN4_BUILD_WORK')
    retained = size(root, exclude=Path(work) if work else None)
    if retained > LIMIT:
        # Only evict verified, reproducible compiler chunks. Never touch the
        # user's checkout, installed games, profiles or any other build tree.
        tools = json.loads((root / 'gen4/build/sources.lock.json').read_bytes())['toolchains']
        for block in sorted(tools['windows_llvm']['ranges'], key=lambda b: b['size'], reverse=True):
            part = root / 'build/downloads' / block['sha256']
            if part.is_file() and digest(part) == block['sha256']:
                retained -= part.stat().st_size
                part.unlink()
                if retained <= LIMIT:
                    break
    print(f'Checkout after cleanup: {retained / 1e6:.2f} MB (target {LIMIT / 1e6:.0f} MB)')
    if peak:
        print(f'Checkout before cleanup: {peak / 1e6:.2f} MB, including {packs / 1e6:.2f} MB of Git packs.')
    if retained > LIMIT:
        print('Checkout exceeds the size target. Existing files and saves have been preserved.')


def build_games(root, games, args):
    build = root / 'build'
    build.mkdir(exist_ok=True)
    pending = {}
    for game in games:
        key = inputs(root, game)
        if not args.clean and current(root, game, key):
            print(f'{TITLES[game]} is up to date.', flush=True)
        else:
            pending[game] = key
    if not pending:
        footprint(root, 0, 0)
        return 0

    with TemporaryDirectory(dir=build, prefix='w') as folder:
        stage = Path(folder)
        shutil.copytree(root / 'gen4', stage / 'gen4',
                        ignore=shutil.ignore_patterns('__pycache__', '*.pyc', 'local-runtime', '.venv'))
        command = [sys.executable, '-B', stage / 'gen4/build/build.py', '--keep-build', '--jobs', str(args.jobs)]
        if len(pending) == 1:
            command.extend(['--game', next(iter(pending))])
        if args.verbose:
            command.append('--verbose')
        env = dict(os.environ, GEN4_DOWNLOADS=str(build / 'downloads'), GIT_CEILING_DIRECTORIES=str(build))
        result = subprocess.run(command, cwd=stage, env=env)
        if result.returncode:
            # Preserve diagnostics even though the disposable source tree goes away.
            logs = build / 'logs' / stage.name
            for log in (stage / 'build').rglob('*.log'):
                target = logs / log.relative_to(stage / 'build')
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(log, target)
            if logs.exists():
                print(f'Build logs: {logs}', file=sys.stderr)
            return result.returncode
        peak = size(root)
        packs = size(stage / 'upstream', suffix='.pack')
        for game, key in pending.items():
            publish(root, stage, game, key)
    footprint(root, peak, packs)
    return 0
