"""Find native x64 LLVM or get the required parts of the official Windows build."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import json
import lzma
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tarfile
import tempfile
import zipfile
import zlib


TOOLS = ('clang', 'clang++', 'lld-link', 'llvm-ar', 'llvm-ranlib', 'llvm-rc', 'llvm-readelf', 'llvm-objcopy')
# LLVM ships byte-identical copies of these drivers. The executable name
# selects the frontend, linker or archive operation.
DRIVERS = {'clang-cl': ('clang', 'clang++'), 'ld64.lld': ('lld-link',),
           'llvm-ranlib': ('llvm-ranlib', 'llvm-ar')}
API = Path(__file__).resolve().parents[1] / 'common/runtime/windows/api'
# Keep C++ and startup code static. Windows supplies the Universal CRT.
# The WASAPI identifiers are defined in our own header.
LINK = '-Wl,/nodefaultlib:libucrt.lib,/defaultlib:ucrt.lib,/nodefaultlib:uuid.lib'


def complete(root):
    return all((root / 'bin' / (name + '.exe')).is_file() for name in TOOLS)


def cache_ready(root):
    return (complete(root) and (root / 'lib/clang/23/include/stddef.h').is_file()
            and (root / 'lib/clang/23/lib/windows/clang_rt.builtins-x86_64.lib').is_file())


def download(curl, url, block):
    start, size = block['start'], block['size']
    return subprocess.check_output([curl, '--disable', '-fsSL', '--proto', '=https', '--retry', '2',
                                    '--max-filesize', str(size), '--range', f'{start}-{start + size - 1}', url])


def verify(data, block):
    if len(data) != block['size'] or hashlib.sha256(data).hexdigest() != block['sha256']:
        raise ValueError(f"Download failed SHA-256 verification at byte {block['start']}.")


def extract_block(compressed, block, root):
    verify(compressed, block)
    # Each range begins at an independent LZMA2 payload in the pinned XZ.
    # Decode only through the last required tar record in this block.
    decoder = lzma.LZMADecompressor(format=lzma.FORMAT_RAW,
                                    filters=[{'id': lzma.FILTER_LZMA2, 'dict_size': 1 << 26}])
    end = block['tar_end']
    data = decoder.decompress(compressed, max_length=end)
    if len(data) != end:
        raise ValueError('Incomplete LLVM archive block.')
    with tarfile.open(fileobj=io.BytesIO(data[block['tar_start']:]), mode='r:') as archive:
        for member in archive:
            if not member.isfile():
                continue
            name = member.name.partition('/')[2]
            if name.startswith('bin/'):
                tool = Path(name).stem
                outputs = [root / 'bin' / (alias + '.exe') for alias in DRIVERS.get(tool, (tool,))]
            elif (name.startswith('lib/clang/23/include/') or
                  name == 'lib/clang/23/lib/windows/clang_rt.builtins-x86_64.lib'):
                outputs = [root / name]
            else:
                continue
            output = outputs[0]
            output.parent.mkdir(exist_ok=True, parents=True)
            with archive.extractfile(member) as src, output.open('xb') as dst:
                shutil.copyfileobj(src, dst)
            for alias in outputs[1:]:
                try:
                    alias.hardlink_to(output)
                except OSError:
                    shutil.copyfile(output, alias)


def publish(pending, root, ready):
    if not ready(pending):
        raise ValueError(f'Incomplete toolchain at {pending}.')
    if root.exists() and not ready(root):
        previous = Path(tempfile.mkdtemp(prefix='incomplete-', dir=root.parent))
        root.rename(previous / root.name)
    try:
        pending.rename(root)
    except OSError:
        if not ready(root):
            raise


def install(pin, cache, curl):
    cache.mkdir(parents=True, exist_ok=True)
    root = cache / pin['version']
    if cache_ready(root):
        return root
    total = sum(part['size'] for part in pin['ranges'])
    print(f"Fetching LLVM {pin['version']} for Windows x64 ({total / 1e6:.1f} MB)", flush=True)
    with tempfile.TemporaryDirectory(dir=cache) as work:
        pending = Path(work) / 'llvm'

        def fetch(block):
            extract_block(download(curl, pin['url'], block), block, pending)

        with ThreadPoolExecutor(max_workers=4) as workers:
            list(workers.map(fetch, pin['ranges']))
        publish(pending, root, cache_ready)
    return root


def unpack_runtime(data, block, root):
    verify(data, block)
    name = block['name']
    if name.endswith('.lib'):
        # Ranges for individual libraries contain just the DEFLATE stream.
        (root / 'lib' / name).write_bytes(zlib.decompress(data, -15))
    elif name == 'vc.vsix':
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for member in archive.infolist():
                relative = member.filename.partition('/include/')[2]
                if relative and not member.is_dir():
                    path = root / 'vc' / relative
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(archive.read(member))
    elif name == 'ucrt':
        # These 64 adjacent entries have sizes in their ZIP local headers.
        # This avoids downloading the rest of the Windows SDK or its index.
        pos = 0
        while pos < len(data):
            sig, flags, method, size, length, extra = struct.unpack_from('<4s2xHH8xI4xHH', data, pos)
            if (sig, flags, method) != (b'PK\x03\x04', 0, 8):
                raise ValueError('Unexpected UCRT archive layout.')
            pos += 30
            path = root / 'ucrt' / data[pos:pos + length].decode().split('/ucrt/')[1]
            pos += length + extra
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(zlib.decompress(data[pos:pos + size], -15))
            pos += size
    else:
        raise ValueError(f'Unknown runtime input {name}')


def imports():
    result = {}
    for header in sorted(API.glob('*.h')):
        for dll, name in re.findall(r'^GEN4_IMPORT\((\w+), [^,]+, (\w+),', header.read_text(), re.M):
            if dll != 'kernel32':  # MSVC startup also uses kernel32.lib
                result.setdefault(dll, []).append(name)
    return result


def install_runtime(packages, cache, curl, linker):
    dlls = imports()
    key = hashlib.sha256(json.dumps([packages, dlls], sort_keys=True).encode()).hexdigest()[:16]
    root = cache / key
    parts = [(p['url'], block) for p in packages for block in p['ranges']]
    files = ['vc/vector', 'vc/vcruntime.h', 'ucrt/stdio.h', 'ucrt/sys/stat.h']
    files.extend('lib/' + b['name'] for _, b in parts if b['name'].endswith('.lib'))
    files.extend('lib/' + dll + '.lib' for dll in dlls)

    def ready(path):
        return all((path / name).is_file() for name in files)

    if ready(root):
        return root
    total = sum(b['size'] for _, b in parts)
    print(f'Fetching Microsoft C/C++ headers and x64 libraries ({total / 1e6:.2f} MB)', flush=True)
    cache.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=cache) as work:
        pending = Path(work) / 'runtime'
        lib = pending / 'lib'
        lib.mkdir(parents=True)

        def fetch(item):
            url, block = item
            unpack_runtime(download(curl, url, block), block, pending)

        with ThreadPoolExecutor(max_workers=6) as workers:
            list(workers.map(fetch, parts))
        for dll, symbols in dlls.items():
            definition = Path(work) / (dll + '.def')
            definition.write_text(f'LIBRARY {dll}.dll\nEXPORTS\n' + '\n'.join(symbols) + '\n')
            subprocess.run([linker, '/lib', '/machine:x64', f'/def:{definition}',
                            f'/out:{lib / dll}.lib'], check=True)
        publish(pending, root, ready)
    return root


def cmake_flags():
    if not os.environ.get('GEN4_WINDOWS_LINK'):
        return ['-DCMAKE_MSVC_RUNTIME_LIBRARY=MultiThreaded']
    # Apply the same library list to CMake's nested compiler tests.
    return ['-DCMAKE_MSVC_RUNTIME_LIBRARY=MultiThreaded',
            '-DCMAKE_TRY_COMPILE_PLATFORM_VARIABLES=CMAKE_C_STANDARD_LIBRARIES;CMAKE_CXX_STANDARD_LIBRARIES',
            '-DCMAKE_C_STANDARD_LIBRARIES=-lkernel32 -loldnames',
            '-DCMAKE_CXX_STANDARD_LIBRARIES=-lkernel32 -loldnames',
            *[f'-DCMAKE_{kind}_LINKER_FLAGS={LINK}' for kind in ('EXE', 'SHARED', 'MODULE')]]


def installed_roots():
    if override := os.environ.get('GEN4_LLVM_ROOT'):
        yield Path(override)
        return
    for directory in os.get_exec_path():
        folder = Path(directory.strip('"'))
        if folder.name.lower() == 'bin' and folder.is_absolute():
            yield folder.parent
    for variable in ('ProgramW6432', 'ProgramFiles', 'LOCALAPPDATA'):
        if base := os.environ.get(variable):
            yield Path(base) / 'LLVM'
            yield Path(base) / 'Programs/LLVM'
    if vs := os.environ.get('VSINSTALLDIR'):
        yield Path(vs) / 'VC/Tools/Llvm/x64'


def prepare(lock, *, development=False):
    cache = Path(os.environ['LOCALAPPDATA']) / 'gen4'
    curl = Path(os.environ['SystemRoot']) / 'System32/curl.exe'
    os.environ.pop('GEN4_WINDOWS_LINK', None)
    root = None
    for candidate in dict.fromkeys(installed_roots()):
        if not cache_ready(candidate):
            continue
        version = subprocess.run([candidate / 'bin/clang.exe', '--version'], capture_output=True, text=True)
        if (version.returncode == 0 and re.search(r'clang version 23[.]', version.stdout)
                and 'Target: x86_64-pc-windows-msvc' in version.stdout):
            root = candidate.resolve()
            break
    if root is None:
        if os.environ.get('GEN4_LLVM_ROOT'):
            raise ValueError('GEN4_LLVM_ROOT does not point to native Windows x64 LLVM 23. '
                             'Clear it to use automatic setup.')
        if development:
            raise ValueError('Guest32 compiler development requires a full LLVM 23 development tree. '
                             'Use build.cmd without --tests for a normal game build.')
        root = install(lock['windows_llvm'], cache / 'llvm', curl)
    os.environ['GEN4_LLVM_ROOT'] = str(root)
    os.environ['PATH'] = str(root / 'bin') + os.pathsep + os.environ['PATH']
    print(f'Using LLVM at {root}', flush=True)
    # Check the Windows target, C++ standard library, SDK and linker together
    # before starting game downloads. No probe executable needs to run.
    probe = """#include <windows.h>
#include <vector>
static_assert(__clang_major__ == 23 && sizeof(void*) == 8);
int main() { return std::vector<int>{int(GetCurrentProcessId())}.empty(); }
"""
    with tempfile.TemporaryDirectory() as directory:
        command = [root / 'bin/clang++.exe', '-std=c++17', '-fuse-ld=lld', '-fms-runtime-lib=static',
                   '-x', 'c++', '-', '-o', 'probe.exe']
        if not subprocess.run(command, input=probe, text=True, cwd=directory, capture_output=True).returncode:
            return
        if development:
            raise ValueError('Compiler development also requires the full Windows SDK and MSVC x64 libraries.')
        kit = install_runtime(lock['windows_runtime'], cache / 'runtime', curl, root / 'bin/lld-link.exe')
        os.environ['INCLUDE'] = os.pathsep.join(map(str, (API, kit / 'vc', kit / 'ucrt')))
        os.environ['LIB'] = str(kit / 'lib')
        os.environ['GEN4_WINDOWS_LINK'] = LINK
        subprocess.run([*command, LINK], input=probe, text=True, cwd=directory, check=True)
