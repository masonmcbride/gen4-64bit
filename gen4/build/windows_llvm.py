"""Use an installed Clang 23 or the x64 subset of the pinned LLVM-MinGW release."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[2]
TOOLS = ('clang', 'clang++', 'llvm-ar', 'llvm-ranlib', 'llvm-rc', 'llvm-readelf', 'llvm-objcopy')
BIN = {tool + '.exe' for tool in TOOLS} | {
    'libLLVM-23.dll', 'libclang-cpp.dll', 'clang-23.exe', 'ld.lld.exe', 'llvm-windres.exe',
    'llvm-cvtres.exe', 'llvm-nm.exe', 'llvm-dlltool.exe', 'libc++.dll', 'libunwind.dll',
    'libwinpthread-1.dll', 'mingw32-common.cfg', 'x86_64-w64-windows-gnu.cfg', 'x86_64-pc-windows-gnu.cfg',
}


def needed(name):
    return ((name.startswith('bin/') and name[4:] in BIN)
            or name.startswith(('include/', 'x86_64-w64-mingw32/lib/', 'lib/clang/23/include/'))
            or name == 'lib/clang/23/lib/windows/libclang_rt.builtins-x86_64.a')


def valid(path, block):
    if not path.is_file() or path.stat().st_size != block['size']:
        return False
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest() == block['sha256']


def discard_installers(lock, cache):
    """Expanded tools serve incremental builds; discard only verified duplicates."""
    pins = [(Path(pin['url']).name, pin) for pin in [lock['windows_uv'], *lock['windows_wheels']]]
    pins += [(block['sha256'], block) for block in lock['windows_llvm']['ranges']]
    removed = 0
    for name, pin in pins:
        path = cache / name
        if valid(path, pin):
            try:
                path.unlink()
            except OSError:
                continue
            removed += pin['size']
    if removed:
        print(f'Released {removed / 1e6:.2f} MB of verified installer downloads; incremental build files retained.', flush=True)


def cached_range(cache, url, block):
    destination = cache / block['sha256']
    if valid(destination, block):
        return destination
    start, size = block['start'], block['size']
    curl = Path(os.environ['SystemRoot']) / 'System32/curl.exe'
    with tempfile.TemporaryDirectory(dir=cache) as work:
        part = Path(work) / 'part'
        subprocess.run([curl, '--disable', '-fsSL', '--proto', '=https', '--retry', '2',
                        '--max-filesize', str(size), '--range', f'{start}-{start + size - 1}',
                        '-o', part, url], check=True)
        if not valid(part, block):
            raise ValueError(f'LLVM range at {start} failed SHA-256 verification.')
        part.replace(destination)
    return destination


def install(pin, cache, tools):
    # The final range contains the ZIP directory. Leave gaps for other CPUs,
    # LLDB, etc. Only extract entries wholly contained in verified ranges.
    cache.mkdir(parents=True, exist_ok=True)
    tools.mkdir(parents=True, exist_ok=True)
    root = tools / Path(pin['url']).stem
    if (root / '.verified').is_file() and (root / '.verified').read_text() == pin['archive_sha256']:
        return root
    blocks = pin['ranges']
    print(f"Preparing LLVM {pin['version']} for x64 ({sum(b['size'] for b in blocks)/1e6:.2f} MB before cache)", flush=True)
    with tempfile.TemporaryDirectory(dir=tools) as work:
        archive = Path(work) / 'subset.zip'
        with ThreadPoolExecutor(max_workers=4) as workers, archive.open('wb') as output:
            files = workers.map(lambda b: cached_range(cache, pin['url'], b), blocks)
            for block, path in zip(blocks, files):
                output.seek(block['start'])
                with path.open('rb') as stream:
                    shutil.copyfileobj(stream, output)
        with zipfile.ZipFile(archive) as bundle:
            for item in bundle.infolist():
                name = item.filename.removeprefix(root.name + '/')
                if item.is_dir() or not needed(name):
                    continue
                if name == item.filename or not any(
                    b['start'] <= item.header_offset and
                    item.header_offset + 30 + len(item.filename) + item.compress_size <= b['start'] + b['size']
                    for b in blocks):
                    raise ValueError(f'Missing verified LLVM range for {item.filename}')
                bundle.extract(item, work)
        pending = Path(work) / root.name
        if not all((pending / 'bin' / name).is_file() for name in BIN):
            raise ValueError('Incomplete Windows LLVM selection')
        (pending / '.verified').write_text(pin['archive_sha256'])
        if root.exists():
            raise ValueError(f'Unexpected tool directory {root}. Local files preserved.')
        pending.rename(root)
    return root


def installed_roots():
    if override := os.environ.get('GEN4_LLVM_ROOT'):
        yield Path(override)
        return
    for directory in os.get_exec_path():
        folder = Path(directory.strip('"'))
        if folder.name.lower() == 'bin' and folder.is_absolute():
            yield folder.parent
    for variable in ('ProgramW6432', 'ProgramFiles'):
        if base := os.environ.get(variable):
            yield Path(base) / 'LLVM'
    if vs := os.environ.get('VSINSTALLDIR'):
        yield Path(vs) / 'VC/Tools/Llvm/x64'


def probe(root, cwd):
    if not all((root / 'bin' / (name + '.exe')).is_file() for name in TOOLS):
        return None
    compiler = root / 'bin/clang++.exe'
    version = subprocess.run([compiler, '--version'], capture_output=True, text=True).stdout
    if not re.search(r'clang version 23[.]', version):
        return None
    if 'x86_64-pc-windows-msvc' in version:
        mode, flags = 'msvc', ['-fms-runtime-lib=static']
    elif re.search(r'x86_64-\w+-windows-gnu', version) and (root / 'bin/llvm-windres.exe').is_file():
        mode, flags = 'gnu', ['-static']
    else:
        return None
    source = """#include <windows.h>
#include <vector>
static_assert(sizeof(void*) == 8);
int main() { return std::vector<int>{int(GetCurrentProcessId())}.empty(); }
"""
    command = [compiler, '-std=c++17', '-fuse-ld=lld', *flags, '-x', 'c++', '-', '-o', 'probe.exe']
    check = subprocess.run(command, input=source, text=True, cwd=cwd, capture_output=True)
    if not check.returncode:
        return mode
    if (root / '.verified').exists():
        raise ValueError(f'Cannot link using the downloaded LLVM tools: {check.stderr}')
    return None


def prepare(lock, *, development=False, tools=None):
    tools = tools or ROOT / 'build/tools'
    tools.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=tools) as directory:
        for candidate in dict.fromkeys(installed_roots()):
            root = candidate.resolve()
            if development and not (root / 'lib/cmake/llvm/LLVMConfig.cmake').is_file():
                continue
            if mode := probe(root, directory):
                break
        else:
            if development:
                raise ValueError('Guest32 compiler tests need an installed LLVM 23 development tree.')
            if os.environ.get('GEN4_LLVM_ROOT'):
                raise ValueError('GEN4_LLVM_ROOT cannot compile and link Windows x64 C++17.')
            cache = Path(os.environ.get('GEN4_DOWNLOADS', ROOT / 'build/downloads'))
            root = install(lock['windows_llvm'], cache, tools)
            mode = probe(root, directory)
            if not mode:
                raise ValueError('The Windows LLVM installation failed its C++17 check.')
    os.environ.pop('GEN4_MINGW', None)
    if mode == 'gnu':
        os.environ['GEN4_MINGW'] = '1'
    os.environ['GEN4_LLVM_ROOT'] = str(root)
    os.environ['PATH'] = str(root / 'bin') + os.pathsep + os.environ['PATH']
    print(f'Using LLVM at {root}', flush=True)
