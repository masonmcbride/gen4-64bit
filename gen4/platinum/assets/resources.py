"""Run the source data recipes in batches. No shell or intermediate DS game build."""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from functools import partial
import gzip
import json
import os
from pathlib import Path, PurePath
import re
import runpy
import shlex
import shutil
import struct
import subprocess
import sys
import time

from archives import assemble as assemble_archive, split
from tools import BATCH, build_tools

# Keep commands relative to the work directory, including in Windows paths
# with spaces. There is no separate source tree for the converters.
UPSTREAM = Path(os.path.relpath(Path(__file__).resolve().parents[3] / 'upstream'))
SOURCE = UPSTREAM / 'pokeplatinum'


def llvm(name):
    return Path(os.environ['GEN4_LLVM_ROOT']) / 'bin' / (name + '.exe' if os.name == 'nt' else name)


def program(name):
    if name == 'llvm-objcopy':
        return llvm(name)
    if os.name != 'nt':
        return name
    path = Path(name)
    if path.parts[:1] != ('tools',) or '..' in path.parts or path.suffix not in ('', '.exe'):
        raise ValueError(f'Unexpected resource program {name}')
    return str(path.with_suffix('.exe'))


def chunks(rows, size):
    for offset in range(0, len(rows), size):
        yield rows[offset:offset+size]


def script_groups(jobs):
    groups = defaultdict(list)
    for args in jobs:
        src = Path(next(a for a in args if a.endswith('.s')))
        out = Path(args[args.index('-O') + 1])
        body = src.read_text()
        first, _, rest = body.partition('\n')
        # Trainer script constants share some names with the map headers.
        if not first.startswith('#include "macros/') or '_scripts.h' in rest:
            yield '', [(body, out)]
        else:
            groups[first].append((rest, out))
    for first, batch in groups.items():
        for group in chunks(batch, 75):
            yield first, group


def sections(obj):
    """Read ELF32 little-endian section contents, as llvm-objcopy -O binary does per script."""
    if obj[:6] != b'\x7fELF\x01\x01':
        raise ValueError('Expected 32-bit little-endian script object')
    off, = struct.unpack_from('<I', obj, 32)
    size, count, names = struct.unpack_from('<HHH', obj, 46)
    strings, = struct.unpack_from('<I', obj, off+names*size+16)
    for i in range(count):
        name, kind, flags, _, start, length = struct.unpack_from('<6I', obj, off+i*size)
        if kind == 2:
            # As in the single-script recipe, reject undefined symbols.
            for symbol in range(start+16, start+length, 16):
                if not struct.unpack_from('<H', obj, symbol+14)[0]:
                    link, = struct.unpack_from('<I', obj, off+i*size+24)
                    table, = struct.unpack_from('<I', obj, off+link*size+16)
                    pos = table + struct.unpack_from('<I', obj, symbol)[0]
                    raise ValueError('Undefined script symbol ' + obj[pos:obj.index(b'\0',pos)].decode())
        if kind == 1 and flags & 2:
            key = obj[strings+name:obj.index(b'\0', strings+name)].decode()
            yield key, obj[start:start+length]


def assemble(first, batch):
    # Every script starts at offset zero in its own ELF section. Give local
    # labels separate names and reset the mutable script-entry macro state.
    lines = [first]
    for idx, (body, _) in enumerate(batch):
        if first:
            if 'scrcmd.inc' in first:
                lines.extend(['.set F_ACCEPT_SCRIPT_ENTRIES, TRUE', '.set F_INIT_SCRIPT_FRAME_TABLE_OPENED, FALSE',
                              '.set F_INIT_SCRIPT_FRAME_TABLE_CLOSED, FALSE'])
            lines.append(f'.section .unit{idx},"a"')
            body = re.sub(r'(?m)^\s*\.data\b', '', body)
            labels = set(re.findall(r'(?m)^\s*([a-zA-Z_]\w*):', body))
            body = re.sub(r'\b\w+\b', lambda m: f'unit{idx}_'+m[0] if m[0] in labels else m[0], body)
        lines += [body, '.balign 4, 0']
        lines.extend('#undef '+name for name in re.findall(r'(?m)^#\s*define\s+(\w+)', body))
    flags = [llvm('clang'), '--target=armv5te-none-eabi', '-ffreestanding', '-x', 'assembler-with-cpp']
    code = ('\n'.join(lines) + '\n').encode()
    code = subprocess.check_output([*flags, '-I', SOURCE / 'include', '-I', SOURCE / 'asm',
                                    '-I.', '-Wno-macro-redefined', '-E', '-'], input=code)
    code = subprocess.check_output([program('tools/enumproc/enumproc')], input=code)
    obj = subprocess.check_output([*flags, '-c', '-o', '-', '-'], input=code)
    try:
        parts = dict(sections(obj))
    except ValueError as e:
        print(batch[0][1], e, file=sys.stderr)
        raise
    for i, (_, out) in enumerate(batch):
        out.write_bytes(parts[f'.unit{i}'] if first else b''.join(parts.values()))


def batch_tool(rows):
    data = ''.join('\t'.join(row[1:])+'\n' for row in rows).encode()
    subprocess.run([program(rows[0][0]), '--batch'], input=data, check=True)


def python_jobs(rows):
    """Run successive upstream Python recipes with a shared interpreter in a worker process."""
    sys.path.insert(0, os.getcwd())
    for args, *env in rows:
        for key in (env[0] if env else []):
            prefix = 'TRAINER_CLASS_' if key == 'TRAINER_CLASSES' else 'SPECIES_'
            values = (SOURCE / 'generated' / (key.lower() + '.txt')).read_text().splitlines()
            os.environ[key] = ';'.join(value.replace(prefix, '').lower() for value in values)
        for flag in ('--narc', '--nitrogfx'):
            if flag in args:
                index = args.index(flag) + 1
                args[index] = program(args[index])
        script = Path(args[0])
        sys.argv = args
        sys.path.insert(0, str(script.parent))
        if script.name in ('make_pl_poke_icon.py', 'make_pl_pokegra.py', 'make_pl_otherpoke.py'):
            # The source recipes select gender, form, palette and archive ordering.
            # Collect their gfx calls up to the final archive operation.
            conversions = []
            def convert(command):
                # nitroarc finds the archive basename by its last '/'. Windows
                # backslashes make it write the index over the archive itself.
                command = [item.as_posix() if isinstance(item, PurePath) else str(item) for item in command]
                if command[0] == 'touch':
                    Path(command[1]).touch()
                elif Path(command[0]).stem == 'nitrogfx':
                    conversions.append(command)
                else:
                    for group in chunks(conversions, 160):
                        batch_tool(group)
                    conversions.clear()
                    subprocess.run(command, check=True)
            text = script.read_text().replace('subprocess.run(', 'convert(')
            exec(compile(text, str(script), 'exec'), {'__name__': '__main__', '__file__': str(script), 'convert': convert})
        elif script.name == 'lighting.py':
            # The recipe emits literal CRLF records. Disable Windows text
            # translation for this script so they don't become CR-CR-LF.
            runpy.run_path(str(script), init_globals={'open': partial(open, newline='')}, run_name='__main__')
        else:
            try:
                context = runpy.run_path(str(script), run_name='__main__')
                if script.name == 'metang.py':
                    context['fout'].close()
                    context['fin'].close()
            except SystemExit as exc:
                if exc.code:
                    raise
        sys.path.pop(0)


def run_python(rows):
    subprocess.run([sys.executable, '-B', __file__, '--python'], input=json.dumps(rows).encode(), check=True)


def run(args):
    # Ninja normally consumes -M depfiles before an archive scans its inputs.
    if '-M' in args and args[0].startswith('tools/dataproc/'):
        args[args.index('-M')+1] = os.devnull
    if args[0] == 'cp':
        destination = Path(args[2])
        if destination.is_dir():
            destination /= Path(args[1]).name
        source = Path(args[1])
        if 'prebuilt' in source.parts and source.suffix in ('.narc', '.sdat'):
            data = source.read_bytes()
            rebuilt = assemble_archive(list(split(data)), data[:4])
            if data != rebuilt:
                raise ValueError(f'Unsupported archive layout in {source}')
            destination.write_bytes(rebuilt)
        else:
            shutil.copyfile(args[1], destination)
    elif args[0] == 'mkdir':
        Path('res/text/bank').mkdir(parents=True, exist_ok=True)
        Path(args[1]).touch()
    elif args[0] == 'clang':
        subprocess.run([llvm('clang'), '--target=armv5te-none-eabi', '-ffreestanding', *args[1:]], check=True)
    else:
        subprocess.run([program(args[0]), *args[1:]], check=True)


def layer(pool, rows):
    grouped = defaultdict(list)
    pending = []
    for job in rows:
        args = job[0]
        name = Path(args[0]).name
        if name == 'subninja.py':
            # mapgen derives the actual map/script lists from the original headers and JSON.
            manifest = args[args.index('--manifest')+1]
            commands = subprocess.check_output([os.environ.get('GEN4_NINJA', 'ninja'), '-f', manifest, '-t', 'commands'], text=True)
            groups = [[], [], [], []]
            for command in commands.splitlines():
                argv = shlex.split(command)
                if argv[0] == 'env':
                    argv = argv[2:]
                key = Path(argv[0]).name
                stage = {'labelscan.py': 0, 'mapproc': 1, 'encounterproc': 1, 'assemble': 2,
                         'nitroarc': 3, 'make_pokedex_enc_platinum.py': 3}[key]
                groups[stage].append([argv])
            for group in groups:
                layer(pool, group)
            Path(args[args.index('--stamp')+1]).touch()
        elif name in BATCH or name == 'assemble':
            grouped[name].append(args)
        elif name.endswith('.py'):
            grouped['python'].append(job)
        else:
            pending.append(pool.submit(run, args))
    for batch in chunks(grouped.pop('python', []), 50):
        pending.append(pool.submit(run_python, batch))
    for group in grouped.values():
        if group[0][0] == 'assemble':
            for first, batch in script_groups(group):
                pending.append(pool.submit(assemble, first, batch))
        else:
            for batch in chunks(group, 100):
                pending.append(pool.submit(batch_tool, batch))
    for future in pending:
        future.result()


def main(inputs, jobs):
    start = time.monotonic()
    recipes = gzip.decompress(Path(__file__).with_name('data.json.gz').read_bytes())
    plan = json.loads(recipes.replace(b'@upstream/', UPSTREAM.as_posix().encode() + b'/'))
    for directory in plan['directories']:
        Path(directory).mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        for index, rows in enumerate(plan['layers']):
            layer(pool, rows)
            if index == 0:
                # The data tools include the generated enums from metang.
                build_tools(SOURCE, inputs, jobs)
            print(f'Generated resource group {index + 1} ({time.monotonic()-start:.2f}s)', flush=True)


if __name__ == '__main__':
    if sys.argv[1] == '--python':
        python_jobs(json.load(sys.stdin))
    else:
        main(Path(sys.argv[1]), int(sys.argv[2]))
