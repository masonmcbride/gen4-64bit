"""Fetch pinned source checkouts and preserve the editable libntr worktree."""
import hashlib
import json
import platform
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LOCK_FILE = ROOT / 'gen4/build/sources.lock.json'


def git(path, *args):
    return subprocess.check_output(['git', '--no-optional-locks', '-C', str(path), *args], text=True).strip()


def clone(path, pin):
    """Publish only complete checkouts. A missing pin must leave the next setup retryable."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent, prefix='checkout-') as temporary:
        checkout = Path(temporary) / path.name
        branch = pin.get('branch')
        refs = ['--single-branch', '--branch', branch] if branch else []
        subprocess.run(['git', 'clone', '--quiet', '--no-checkout', '--no-tags', '--no-recurse-submodules',
                        *refs, pin['url'], checkout], check=True)
        revision = pin['revision']
        available = subprocess.run(['git', '-C', checkout, 'cat-file', '-e', revision + '^{commit}'],
                                   stderr=subprocess.PIPE)
        if available.returncode:
            raise ValueError(f"{path.name} commit {revision} is unavailable from {pin['url']}. "
                             f"Place a checkout containing that revision in {path}.") from None
        # A new clone may have advanced past the revision this build uses.
        ref = ['-B', branch] if branch else ['--detach']
        git(checkout, 'checkout', '--quiet', *ref, revision)
        checkout.rename(path)


def setup():
    for name, pin in json.loads(LOCK_FILE.read_text())['repositories'].items():
        path = ROOT / name
        if not path.exists():
            clone(path, pin)
        if Path(git(path, 'rev-parse', '--show-toplevel')).resolve() != path.resolve():
            raise ValueError(f'{path} is not an independent Git checkout')
        if git(path, 'remote', 'get-url', 'origin') != pin['url']:
            raise ValueError(f'{path} has an unexpected origin. Local work preserved.')
        head = git(path, 'rev-parse', 'HEAD')
        revision = pin['revision']
        dirty = git(path, 'status', '--porcelain', '--untracked-files=all')
        if branch := pin.get('branch'):
            if git(path, 'branch', '--show-current') != branch:
                raise ValueError(f'{path} must be on {branch}. Local work preserved.')
            if head != revision:
                result = subprocess.run(['git', '-C', path, 'merge-base', '--is-ancestor', revision, head])
                if result.returncode:
                    raise ValueError(f'{path} must contain {revision} on {branch}. Local work preserved.')
            if dirty or head != revision:
                print(f'{name} using local changes on {branch} at {head[:12]}', flush=True)
        elif head != revision or dirty:
            raise ValueError(f'{path} must match clean pin {revision}, local work preserved')


def bootstrap():
    if platform.system()!='Linux' or platform.machine()!='x86_64':
        raise SystemExit('This bootstrap describes the verified WSL/Linux x86-64 build host. On macOS use the preserved Homebrew bootstrap; other hosts need explicit toolchain paths.')
    lock=json.loads(LOCK_FILE.read_text())['toolchains']
    out=ROOT/'build/toolchains';out.mkdir(parents=True,exist_ok=True)
    for item in lock['archives']:
        archive=out/item['file']
        if not archive.exists():
            temp=archive.with_suffix('.download')
            with urllib.request.urlopen(item['url']) as response,temp.open('wb') as output:
                while chunk:=response.read(1024*1024):output.write(chunk)
            temp.replace(archive)
        digest=hashlib.sha256()
        with archive.open('rb') as data:
            while chunk:=data.read(1024*1024):digest.update(chunk)
        if digest.hexdigest()!=item['sha256']:raise SystemExit(f'Toolchain checksum mismatch: {archive}')
        with tarfile.open(archive) as bundle:
            top=bundle.next().name.split('/')[0]
            if not (out/top/'bin/clang').exists():
                # Verified release archives retain their executable symlinks.
                for entry in bundle.getmembers():
                    if Path(entry.name).is_absolute() or '..' in Path(entry.name).parts:raise SystemExit('Unsafe archive member')
                bundle.extractall(out, filter='data')
    subprocess.run(['uv', 'pip', 'install', '--python', sys.executable, '--target',
                    str(out/'python'), 'cmake=='+lock['cmake_version']], check=True)
    packages=lock['ubuntu_build_packages']
    subprocess.run(['apt','download',*packages],cwd=out,check=True)
    for archive in out.glob('*.deb'):
        destination='host-deps' if archive.name.startswith('libzstd-dev_') else 'shader-tools'
        subprocess.run(['dpkg-deb','-x',str(archive),str(out/destination)],check=True)

    ds_tools = ROOT / 'build/reference-ds/toolchain'
    ds_tools.mkdir(parents=True, exist_ok=True)
    subprocess.run(['apt', 'download', *lock['ubuntu_ds_packages']], cwd=ds_tools, check=True)
    for package in ds_tools.glob('*.deb'):
        subprocess.run(['dpkg-deb', '-x', package, ds_tools], check=True)


if __name__ == '__main__':
    setup()
