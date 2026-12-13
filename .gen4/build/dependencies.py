"""Reference-style pinned checkouts; existing work is validated, never reset."""
import hashlib
import json
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[2]
LOCK_FILE = ROOT / '.gen4/build/sources.lock.json'

def git(path, *args):
    return subprocess.check_output(['git', '--no-optional-locks', '-C', str(path), *args], text=True).strip()

def setup():
    lock = json.loads(LOCK_FILE.read_text())
    for name, pin in lock['repositories'].items():
        path = ROOT / name
        development = lock['development'].get(name)
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(['git', 'clone', '--no-checkout', '--no-tags', '--no-recurse-submodules', pin['url'], str(path)], check=True)
            try:
                git(path, 'cat-file', '-e', pin['revision'] + '^{commit}')
            except subprocess.CalledProcessError:
                subprocess.run(['git', '-C', str(path), 'fetch', '--no-tags', 'origin', pin['revision']], check=True)
            checkout = ['checkout', '-b', development['branch']] if development else ['checkout', '--detach']
            subprocess.run(['git', '-C', str(path), *checkout, pin['revision']], check=True)
        if Path(git(path, 'rev-parse', '--show-toplevel')).resolve() != path.resolve():
            raise ValueError(f'{path}: not an independent Git checkout')
        if git(path, 'remote', 'get-url', 'origin') != pin['url']:
            raise ValueError(f'{path}: unexpected origin; preserved')
        head = git(path, 'rev-parse', 'HEAD')
        if development:
            if git(path, 'branch', '--show-current') != development['branch']:
                raise ValueError(f'{path}: expected development branch {development["branch"]}; preserved')
            subprocess.run(['git', '-C', str(path), 'merge-base', '--is-ancestor', pin['revision'], head], check=True)
            if not (path / 'platform/windows/os.c').exists():
                patch = ROOT / development['patch']
                if hashlib.sha256(patch.read_bytes()).hexdigest() != development['sha256']:
                    raise ValueError(f'{patch}: checksum differs from {LOCK_FILE.name}')
                subprocess.run(['git', '-C', str(path), 'apply', '--check', str(patch)], check=True)
                subprocess.run(['git', '-C', str(path), 'apply', str(patch)], check=True)
            dirty = git(path, 'status', '--porcelain', '--untracked-files=all')
            print(f'{name}: base {pin["revision"]}, HEAD {head}, unpublished work: {bool(dirty)}', flush=True)
        elif head != pin['revision'] or git(path, 'status', '--porcelain', '--untracked-files=all'):
            raise ValueError(f'{path}: must match clean pin {pin["revision"]}; local work preserved')

if __name__ == '__main__':
    setup()
