"""Fetch pinned source checkouts and preserve the editable libntr worktree."""
import configparser
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
import platform
import re
import shutil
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


def clone(path, pin, *, middleware_only=False):
    """Publish only complete checkouts. A missing pin must leave the next setup retryable."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent, prefix='checkout-') as temporary:
        checkout = Path(temporary) / path.name
        branch = pin.get('branch')
        # Fetch the pinned tree directly. A shallow clone of HEAD only works
        # until the upstream branch advances past the requested revision.
        subprocess.run(['git', 'init', '--quiet', checkout], check=True)
        git(checkout, 'config', 'core.autocrlf', 'false')
        if os.name == 'nt':
            git(checkout, 'config', 'core.longpaths', 'true')
        git(checkout, 'remote', 'add', 'origin', pin['url'])
        filters = []
        if middleware_only:
            # Platinum uses shared SDK files and the settings overlay. Skip the
            # entire HeartGold cartridge and unrelated game source directories.
            git(checkout, 'sparse-checkout', 'set', '--cone', 'lib', 'include', 'asm',
                'src/wifi_setup', 'src/chat', 'src/lobby', 'tools/gen_fx_consts')
            git(checkout, 'config', 'gen4.platinumMiddleware', 'true')
            filters = ['--filter=blob:none']
        revision = pin['revision']
        refspec = f'{revision}:refs/remotes/origin/{branch}' if branch else revision
        print(f'Fetching {path.name} at {revision[:12]}', flush=True)
        result = subprocess.run(['git', '-C', checkout, 'fetch', '--depth=1', '--no-tags',
                                 '--no-recurse-submodules', *filters, 'origin', refspec], stderr=subprocess.PIPE, text=True)
        if result.returncode:
            raise ValueError(f"{path.name} commit {revision} is unavailable from {pin['url']}. "
                             f"{result.stderr.strip()}")
        ref = ['-B', branch] if branch else ['--detach']
        git(checkout, 'checkout', '--quiet', *ref, revision)
        if branch:
            git(checkout, 'branch', '--set-upstream-to', 'origin/' + branch, branch)
        git(checkout, 'config', 'gen4.pinnedRevision', revision)
        checkout.rename(path)


def validate(name, pin):
    path = ROOT / name
    if Path(git(path, 'rev-parse', '--show-toplevel')).resolve() != path.resolve():
        raise ValueError(f'{path} is not an independent Git checkout')
    if git(path, 'remote', 'get-url', 'origin') != pin['url']:
        raise ValueError(f'{path} has an unexpected origin. Local work preserved.')
    head = git(path, 'rev-parse', 'HEAD')
    revision = pin['revision']
    dirty = git(path, 'status', '--porcelain', '--untracked-files=all')
    if '/subprojects/' in name:
        dirty = '\n'.join(row for row in dirty.splitlines() if row != '?? .meson-subproject-wrap-hash.txt')
    branch = git(path, 'branch', '--show-current')
    previous = git(path, 'config', '--default', '', '--get', 'gen4.pinnedRevision')
    if head != revision and not dirty and head == previous and branch == pin.get('branch', ''):
        # Advance only checkouts still at the last pin we validated. Local
        # commits, edits, branch switches and changed origins are preserved.
        present = subprocess.run(['git', '-C', path, 'cat-file', '-e', revision + '^{commit}'],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if present.returncode:
            subprocess.run(['git', '-C', path, 'fetch', '--depth=1', '--no-tags',
                            '--no-recurse-submodules', 'origin', revision], check=True)
        ref = ['-B', branch] if branch else ['--detach']
        git(path, 'checkout', '--quiet', '--no-overwrite-ignore', *ref, revision)
        head = revision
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
    git(path, 'config', 'gen4.pinnedRevision', revision)


def setup(game=None, *, windows=None, stage='game', build_tools=None):
    """Select only the Git pins used by the requested game and stage."""
    if windows is None:
        windows = os.name == 'nt'
    lock = json.loads(LOCK_FILE.read_bytes())
    platinum = game not in ('heartgold', 'soulsilver')
    projects = dict(lock['repositories'])
    if not platinum:
        projects.pop('upstream/pokeplatinum', None)
    tools, nested = {}, {}
    if windows:
        if stage in ('game', 'host', 'sdk'):
            for name, pin in lock['toolchains']['windows'].items():
                if name in ('libpng', 'zlib', 'yyjson') and stage != 'game':
                    continue
                if name == 'yyjson' and not platinum:
                    continue
                tools['upstream/windows/' + name] = pin
        if stage == 'game' and platinum:
            nested = {'upstream/pokeplatinum/subprojects/' + name: pin
                      for name, pin in lock['platinum_subprojects'].items()}

    def checkout(item):
        name, pin = item
        path = ROOT / name
        shared = name == 'upstream/pokeheartgold'
        if not path.exists():
            clone(path, pin, middleware_only=windows and shared and game == 'platinum')
        validate(name, pin)
        if shared and game != 'platinum' and not (path / 'files').exists():
            if git(path, 'config', '--default', 'false', '--get', 'gen4.platinumMiddleware') == 'true':
                git(path, 'sparse-checkout', 'disable')
                git(path, 'config', '--unset', 'gen4.platinumMiddleware')
        if name == 'upstream/pokeplatinum':
            # Check out metang only after its parent is present and validated.
            for child in nested.items():
                checkout(child)

    if not windows:
        for item in projects.items():
            checkout(item)
        return

    # Start the shader and PNG compilers as soon as their Git pins are ready.
    # The cartridge checkouts can finish in parallel with that compilation.
    with ThreadPoolExecutor(max_workers=8) as workers:
        pending = [workers.submit(checkout, item) for item in projects.items()]
        list(workers.map(checkout, tools.items()))
        if build_tools:
            build_tools()
        for task in pending:
            task.result()


def platinum_tools(game):
    if os.name == 'nt':
        raise ValueError('Meson is disabled on Windows.')
    # Fetch pinned source libraries independently of the upstream game project.
    pin = json.loads(LOCK_FILE.read_text())['toolchains']['meson']
    subprojects = game / 'subprojects'
    meson = subprojects / ('meson-' + pin['version'])
    if not meson.exists():
        clone(meson, pin)
    if git(meson, 'rev-parse', 'HEAD') != pin['revision']:
        raise ValueError(f'Unexpected Meson revision in {meson}')
    command = [sys.executable, '-B', meson / 'meson.py']
    for path in sorted(subprojects.glob('*.wrap')):
        config = configparser.ConfigParser(interpolation=None)
        config.read(path)
        if 'wrap-git' in config and path.stem == 'metang':
            name = config['wrap-git'].get('directory', path.stem)
            if not (subprojects / name).is_dir():
                subprocess.run([*command, 'subprojects', 'download', path.stem], cwd=game, check=True)
    return command


def macos_tools(runner):
    """Use Apple's platform SDK with the same Homebrew LLVM for both games."""
    if platform.system() != 'Darwin' or platform.machine() != 'arm64':
        raise SystemExit('Native macOS ARM64 is required.')
    for command in ('git', 'xcrun', 'brew', 'ninja'):
        if not shutil.which(command):
            raise SystemExit(f'Missing {command}. See the Apple Silicon instructions in README.md.')
    if platform.python_version() != os.environ.get('GEN4_PYTHON_VERSION', platform.python_version()):
        raise SystemExit('Unexpected managed Python version. Run ./build.sh.')

    def query(*command):
        return subprocess.check_output(command, text=True).strip()

    def formula(name, check):
        path = Path(query('brew', '--prefix', name))
        if not (path / check).is_file():
            runner.run('Install ' + name, ['brew', 'install', name])
            path = Path(query('brew', '--prefix', name))
        if not (path / check).is_file():
            raise SystemExit(f'Missing {path / check}')
        return path

    def cmake_version():
        if not shutil.which('cmake'):
            return None
        version = query('cmake', '--version').splitlines()[0]
        match = re.search(r'(\d+)\.(\d+)', version)
        if match and tuple(map(int, match.groups())) >= (3, 30):
            return version

    apple = query('xcrun', 'clang', '--version').splitlines()[0]
    query('xcrun', 'clang++', '--version')
    sdk = Path(query('xcrun', '--sdk', 'macosx', '--show-sdk-path'))
    if 'Apple clang' not in apple or not sdk.is_dir():
        raise SystemExit('Apple Clang and the macOS SDK are required. Run xcode-select --install.')
    # CTest and the compiler must use the same physical path in their receipts.
    os.environ['SDKROOT'] = str(sdk.resolve())
    cmake = cmake_version()
    if not cmake:
        runner.run('Install CMake', ['brew', 'install', 'cmake'])
        cmake = cmake_version()
    if not cmake:
        raise SystemExit('CMake 3.30 or newer must be on PATH.')
    tools = formula('llvm', 'bin/llvm-config') / 'bin'
    if query(tools / 'llvm-config', '--version').split('.')[0] != '23':
        raise SystemExit('The production game requires LLVM 23.')
    formula('libpng', 'include/png.h')
    os.environ['PATH'] = str(tools) + os.pathsep + os.environ['PATH']
    compiler = query(tools / 'clang', '--version').splitlines()[0]
    summary = '\n'.join([apple, cmake, 'Ninja ' + query('ninja', '--version'), compiler, sys.executable])
    (runner.logs / 'bootstrap.log').write_text(summary + '\n')
    print(summary, flush=True)
    return str(tools / 'clang'), str(tools / 'clang++')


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


if __name__ == '__main__':
    setup(sys.argv[1] if len(sys.argv) > 1 else None)
