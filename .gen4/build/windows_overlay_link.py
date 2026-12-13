#!/usr/bin/env -S uv run --managed-python --script
"""Build PE import contracts from the strong, compiled providers in each original image."""
import argparse
from collections import defaultdict
import json
from pathlib import Path
import re
import struct
import subprocess
import tempfile


def inventory(nm, rows, include_weak=False):
    owners = {str(Path(path)): owner for owner, path in rows}
    definitions = defaultdict(dict)
    undefined = defaultdict(set)
    if not owners:
        return definitions, undefined
    output = subprocess.check_output([nm, '-g', '-P', '-A', *owners], text=True)
    for line in output.splitlines():
        origin, sep, record = line.partition(': ')
        fields = record.split()
        if not sep or len(fields) < 2:
            continue
        path = origin.split('[', 1)[0] if '.a[' in origin else origin
        owner = owners[path]
        name, kind = fields[:2]
        # COFF emits these externally visible COMDATs for MinGW data references.
        # They belong to the importing object's relocation, never to an image API.
        if name.startswith(('.', '__imp_')) and kind != 'U':
            continue
        if kind == 'U':
            undefined[owner].add(name.removeprefix('__imp_'))
        elif kind in ('T', 'D', 'R', 'B', 'S', 'G') or (include_weak and kind in ('W', 'V')):
            symbol_is_code = kind in ('T', 'W')
            prior = definitions[owner].setdefault(name, symbol_is_code)
            if prior != symbol_is_code:
                raise ValueError(f'Incompatible COFF declarations of {name} in {owner}')
    return definitions, undefined


def cpp_runtime_symbol(name):
    return name.startswith(('_ZSt', '_ZNSt', '_ZTISt', '_ZTSSt', '_ZTVSt', '_ZTTSt',
                            '_ZTVN10__cxxabiv1', '_Zn', '_Zd', '__cxa_', '__gxx_', '_Unwind_'))


def write(path, data):
    if not path.exists() or path.read_text() != data:
        path.write_text(data)


def contract(args):
    args.output = args.output.resolve()
    modules = {}
    rows = []
    for line in args.manifest.read_text().splitlines():
        owner, filename, *archives = line.split('\t')
        modules[owner] = filename
        rows.extend((owner, path) for path in archives if path)
    definitions, undefined = inventory(args.nm, rows)
    standard, _ = inventory(args.nm, [('main', path) for path in args.cxx_runtime], include_weak=True)
    providers = {}
    for owner in modules:
        for name in definitions[owner]:
            if name == '__clang_call_terminate' or cpp_runtime_symbol(name):
                continue
            prior = providers.setdefault(name, owner)
            if prior != owner:
                raise ValueError(f'Competing COFF providers for {name}: {prior}, {owner}')
    imports = defaultdict(lambda: defaultdict(set))
    exports = defaultdict(dict)
    for owner in modules:
        for name in sorted(undefined[owner] - definitions[owner].keys()):
            provider = providers.get(name)
            if provider is not None:
                imports[owner][provider].add(name)
                exports[provider][name] = definitions[provider][name]
            elif owner != 'main' and cpp_runtime_symbol(name) and name in standard['main']:
                # Keep exception TLS and C++ allocator state in the launcher.
                imports[owner]['main'].add(name)
                exports['main'][name] = standard['main'][name]
        if owner != 'main':
            exports[owner][f'HG_NativeOverlay{owner}_ID'] = False
            exports[owner]['HG_OverlayCRTBegin'] = False
            exports[owner]['HG_OverlayCRTEnd'] = False
            exports[owner]['HG_OverlayLinkABI'] = False

    args.output.mkdir(parents=True, exist_ok=True)
    for owner, filename in modules.items():
        definition = args.output / f'{owner}.def'
        functions = [f'    {name}' if code else f'    {name} DATA'
                     for name, code in sorted(exports[owner].items())]
        write(definition, '\n'.join(['EXPORTS', *functions, '']))
        output = args.output / f'{owner}.lib'
        with tempfile.TemporaryDirectory(dir=args.output) as temp:
            staged = Path(temp) / output.name
            subprocess.run([args.dlltool, '-m', args.machine, '-D', filename,
                            '-d', definition, '-l', staged], check=True)
            if not output.exists() or output.read_bytes() != staged.read_bytes():
                staged.replace(output)
        links = sorted(imports[owner])
        if owner == 'main':
            # The reference registers every original logical image, including
            # archives that are reached only through the cartridge overlay ID.
            links.extend(key for key in modules if key != 'main' and key not in links)
        paths = [definition, *(args.output / f'{key}.lib' for key in links)]
        write(args.output / f'{owner}.rsp', ''.join(json.dumps(str(path)) + '\n' for path in paths))

    write(args.output / 'providers.json', json.dumps({
        'modules': modules,
        'imports': {owner: {dep: sorted(names) for dep, names in edges.items()}
                    for owner, edges in imports.items()},
        'exports': {owner: sorted(values) for owner, values in exports.items()},
    }, indent=2, sort_keys=True) + '\n')
    print(f'PE import contracts for {len(modules) - 1} overlay images, '
          f'{sum(len(names) for edges in imports.values() for names in edges.values())} symbol bindings')


def pe_sections(path):
    data = path.read_bytes()
    header = struct.unpack_from('<I', data, 0x3c)[0]
    if data[header:header + 4] != b'PE\0\0':
        raise ValueError(f'Invalid PE image: {path}')
    coff = header + 4
    count = struct.unpack_from('<H', data, coff + 2)[0]
    optional_size = struct.unpack_from('<H', data, coff + 16)[0]
    first = coff + 20 + optional_size
    for offset in range(first, first + count * 40, 40):
        name, size, *_, flags = struct.unpack_from('<8sIIIIIIHHI', data, offset)
        if size:
            yield name.rstrip(b'\0').decode(), size, flags


def audit_runtime_data(path):
    crt_storage = {
        'lib64_libmingw32_a-pseudo-reloc.o:(.bss)',
        'lib64_libmingw32_a-pseudo-reloc-list.o:(.bss)',
        'lib64_libucrt_extra_a-ucrt___local_stdio_printf_options.o:(.data)',
        'lib64_libucrt_extra_a-ucrt___local_stdio_scanf_options.o:(.data)',
    }
    in_data = False
    for line in path.read_text().splitlines():
        output = re.fullmatch(r'[0-9a-f]+ [0-9a-f]+ +\d+ (\.[\w.]+)', line)
        if output:
            in_data = output[1] == '.data'
        elif in_data and ':(' in line:
            _, size, _, member = line.split(maxsplit=3)
            if int(size, 16) and member not in crt_storage:
                raise ValueError(f'{path.name} has writable storage outside the overlay reset ranges: {member}')


def audit(args):
    providers = json.loads((args.output / 'providers.json').read_text())
    names = {filename: owner for owner, filename in providers['modules'].items()}
    initializers = json.loads(args.initializers.read_text()) if args.initializers else {}
    inputs = {args.bin / name: owner for name, owner in names.items() if owner != 'main'}
    for image, owner in inputs.items():
        count = 0
        for name, size, flags in pe_sections(image):
            if name == '.ntrinit':
                if size % 8:
                    raise ValueError(f'{image.name} has a partial initializer pointer')
                count = size // 8
            if flags & 0x80000000 and name not in {'.data', '.idata', '.ntrdata', '.ntrbss'}:
                raise ValueError(f'{image.name} has unsupported writable PE section {name}')
            if name == '.data':
                audit_runtime_data(args.maps / f'{image.stem}.map')
        expected = initializers.get(owner, 0)
        if args.initializers and count != expected:
            raise ValueError(f'{image.name} has {count} initializers, expected {expected}')

    output = subprocess.check_output([args.readobj, '--coff-imports', *inputs], text=True)
    actual_count = 0
    owner = provider = None
    for line in output.splitlines():
        if line.startswith('File: '):
            owner = inputs[Path(line.removeprefix('File: '))]
        elif line.startswith('  Name: '):
            provider = names.get(line.removeprefix('  Name: '))
        elif provider is not None and line.startswith('  Symbol: '):
            name = line.removeprefix('  Symbol: ').rsplit(' (', 1)[0]
            if name not in providers['imports'].get(owner, {}).get(provider, ()):
                raise ValueError(f'Unexpected PE provider for {name}: image {owner} imports it from {provider}')
            actual_count += 1
    print(f'Validated {len(inputs)} PE overlays and {actual_count} live cross-image imports')


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--manifest', type=Path)
    p.add_argument('--nm')
    p.add_argument('--dlltool')
    p.add_argument('--machine')
    p.add_argument('--cxx-runtime', action='append', default=[])
    p.add_argument('--bin', type=Path)
    p.add_argument('--maps', type=Path)
    p.add_argument('--readobj')
    p.add_argument('--initializers', type=Path)
    args = p.parse_args()
    if args.bin:
        audit(args)
    else:
        contract(args)


if __name__ == '__main__':
    main()
