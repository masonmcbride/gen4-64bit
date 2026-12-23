"""Fetch pinned source checkouts and preserve the editable libntr worktree."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
import platform
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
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
    # Keep existing Windows checkouts in place. Both hosts use the same
    # pinned C libraries, but only the Vulkan backend needs shader tools.
    pins = lock.get('toolchains', {})
    if stage == 'game':
        prefix = 'upstream/windows/' if windows else 'upstream/assets/'
        for name, pin in pins.get('assets', {}).items():
            if name != 'yyjson' or platinum:
                tools[prefix + name] = pin
        if platinum:
            nested = {'upstream/pokeplatinum/subprojects/' + name: pin
                      for name, pin in lock.get('platinum_subprojects', {}).items()}
    if windows and stage in ('game', 'host', 'sdk'):
        tools.update(('upstream/windows/' + name, pin) for name, pin in pins['windows'].items())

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

    # Start the shader and PNG compilers as soon as their Git pins are ready.
    # The cartridge checkouts can finish in parallel with that compilation.
    with ThreadPoolExecutor(max_workers=8) as workers:
        pending = [workers.submit(checkout, item) for item in projects.items()]
        list(workers.map(checkout, tools.items()))
        if build_tools:
            build_tools()
        for task in pending:
            task.result()


def macos_archive(pin, directory):
    path = directory / pin['url'].rsplit('/', 1)[1]

    def valid(file):
        if not file.is_file() or file.stat().st_size != pin['size']:
            return False
        with file.open('rb') as stream:
            return hashlib.file_digest(stream, 'sha256').hexdigest() == pin['sha256']

    if not valid(path):
        with tempfile.TemporaryDirectory(dir=directory) as temp:
            part = Path(temp) / path.name
            subprocess.run(['/usr/bin/curl', '--disable', '-fsSL', '--proto', '=https', '--retry', '2',
                            '--max-filesize', str(pin['size']), pin['url'], '-o', part], check=True)
            if not valid(part):
                raise ValueError(f'Download verification failed for {path.name}')
            part.replace(path)
    return path


def install_macos_tools(pins, target, downloads):
    """Keep a single stable Ninja, CMake and Clang prefix across builds."""
    key = hashlib.sha256(json.dumps(pins, sort_keys=True).encode()).hexdigest()
    receipt = target / '.gen4-tools'
    required = {'bin/ninja', 'bin/cmake', 'bin/ctest', 'bin/clang++'}
    for package in pins['llvm']:
        for name in package['files']:
            required.update((name, name.removesuffix('-23')))
    if receipt.is_file() and receipt.read_text() == key and all((target / name).exists() for name in required):
        return
    if target.exists() and not receipt.is_file():
        raise ValueError(f'Unrecognized tool directory {target}. Local files preserved.')
    print('Preparing CMake, Ninja and LLVM 23 for Apple silicon …', flush=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    downloads.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as temp:
        stage = Path(temp) / 'tools'
        stage.mkdir()
        packages = [pins['cmake'], pins['ninja'], *pins['llvm']]
        with ThreadPoolExecutor(max_workers=6) as pool:
            archives = list(pool.map(lambda pin: macos_archive(pin, downloads), packages))
        subprocess.run(['/usr/bin/unzip', '-q', archives[0], 'cmake/data/bin/cmake', 'cmake/data/bin/ctest',
                        'cmake/data/share/*'], cwd=temp, check=True)
        for name in ('bin', 'share'):
            (Path(temp) / 'cmake/data' / name).rename(stage / name)
        tools = stage / 'bin'
        subprocess.run(['/usr/bin/unzip', '-qj', archives[1], '*.data/scripts/ninja'], cwd=tools, check=True)
        # Each conda-forge archive contains a zstd tarball. CMake can unpack
        # just the required headers, tools and dylibs without a Conda install.
        payload = Path(temp) / 'package.tar.zst'
        for pin, archive in zip(pins['llvm'], archives[2:], strict=True):
            with zipfile.ZipFile(archive) as package:
                member, = (name for name in package.namelist() if name.startswith('pkg-') and name.endswith('.tar.zst'))
                payload.write_bytes(package.read(member))
            subprocess.run([tools / 'cmake', '-E', 'tar', 'xf', payload, '--', *pin['files']], cwd=stage, check=True)
        for file in tools.glob('*-23'):
            (tools / file.name.removesuffix('-23')).symlink_to(file.name)
        (tools / 'clang++').symlink_to('clang')
        for cmd in ('cmake', 'ninja', 'clang++', 'llvm-config'):
            subprocess.run([tools / cmd, '--version'], stdout=subprocess.DEVNULL, check=True)
        (stage / receipt.name).write_text(key)
        if target.exists():
            target.rename(Path(temp) / 'previous')
        stage.rename(target)
        for file in archives:
            file.unlink(missing_ok=True)


def macos_tools(logs):
    if platform.system() != 'Darwin' or platform.machine() != 'arm64':
        raise SystemExit('Native macOS ARM64 is required.')
    pins = json.loads(LOCK_FILE.read_bytes())['toolchains']
    if platform.python_version() != pins['python_version']:
        raise SystemExit('Unexpected managed Python version. Run ./build.sh.')

    def query(*command):
        return subprocess.check_output(command, text=True).strip()

    try:
        sdk = Path(query('/usr/bin/xcrun', '--sdk', 'macosx', '--show-sdk-path'))
    except subprocess.CalledProcessError:
        raise SystemExit('Accept the macOS Command Line Tools prompt for Apple Git and run ./build.sh again.')
    os.environ['SDKROOT'] = str(sdk.resolve(strict=True))
    prefix = ROOT / 'build/tools/macos'
    install_macos_tools(pins['macos'], prefix, ROOT / 'build/downloads')
    tools = prefix / 'bin'
    os.environ['GEN4_LLVM_ROOT'] = str(prefix)
    os.environ['PATH'] = str(tools) + os.pathsep + os.environ['PATH']
    summary = '\n'.join([str(sdk), query('cmake', '--version').splitlines()[0], 'Ninja ' + query('ninja', '--version'),
                         query('clang', '--version').splitlines()[0], sys.executable])
    (logs / 'bootstrap.log').write_text(summary + '\n')
    print(summary, flush=True)
    return str(tools / 'clang'), str(tools / 'clang++')


def bootstrap():
    if platform.system()!='Linux' or platform.machine()!='x86_64':
        raise SystemExit('This bootstrap describes the verified WSL/Linux x86-64 build host. On macOS use ./build.sh.')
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
