"""Compile the matching ARM7 WL and WM sources to DS-layout LLVM IR."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import shlex
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / '.gen4/common/cmake'))
from native_sources import write_if_changed


def prepare(game, build, out, compiler):
    checksum, image_path = (game / 'platinum.us/sbins_arm7.sha1').read_text().split()
    image = build / image_path.removeprefix('*')
    if hashlib.sha1(image.read_bytes()).hexdigest() != checksum:
        raise ValueError('ARM7 wireless compilation requires the matching Ichneumon image')
    sdk_path = image.relative_to(build).parents[2]
    meson_dirs = json.loads((build / 'meson-info/meson-info.json').read_text())['directories']
    sdk = Path(meson_dirs['source']).resolve() / sdk_path
    commands = json.loads((build / 'compile_commands.json').read_text())
    rows = [row for row in commands
            if Path(row['output']).is_relative_to(sdk_path)
            and Path(row['output']).parent.name in ('libwm_arm7.a.p', 'libwl_arm7.a.p')
            and row['file'].endswith('.c')]
    originals = [(Path(row['directory']) / row['file']).resolve() for row in rows]
    if len(rows) != 62 or len({p.stem for p in originals}) != len(rows) or not all(
            Path(row['directory']).resolve() == build and source.is_relative_to(sdk)
            for row, source in zip(rows, originals)):
        raise ValueError('Platinum ARM7 wireless compiler inputs changed')

    # Only the freestanding compiler's C-library declarations are needed here.
    # Actual external runtime calls are resolved as separate guest32 providers.
    headers = out / 'headers'
    write_if_changed(headers / 'stdio.h', '#pragma once\n#include <stddef.h>\n#include <stdarg.h>\n'
                     'int printf(const char *, ...);\nint sprintf(char *, const char *, ...);\n'
                     'int snprintf(char *, size_t, const char *, ...);\n')
    write_if_changed(headers / 'string.h', '#pragma once\n#include <stddef.h>\n'
                     'void *memcpy(void *, const void *, size_t);\nvoid *memset(void *, int, size_t);\n'
                     'int memcmp(const void *, const void *, size_t);\nsize_t strlen(const char *);\n')
    write_if_changed(headers / 'stdlib.h', '#pragma once\n#include <stddef.h>\nvoid abort(void);\nint abs(int);\n')

    wl_command = sdk / 'include/nitro_wl/ARM7/WlCmd.h'
    source = wl_command.read_text()
    if source.count('union _element {') != 1:
        raise ValueError('Platinum WL anonymous union declaration changed')
    compatibility_header = headers / wl_command.name
    write_if_changed(compatibility_header, source.replace('union _element {', 'union {'))
    vfs = out / 'vfs.json'
    write_if_changed(vfs, json.dumps({'version': 0, 'use-external-names': False, 'roots': [
        {'type': 'file', 'name': str(wl_command), 'external-contents': str(compatibility_header)}]}))

    def compile_one(item):
        row, source = item
        original_options = [word for word in shlex.split(row['command'])
                            if word.startswith(('-I', '-D')) and word not in {
                                '-DSDK_ARM9', '-DSDK_CW_FORCE_EXPORT_SUPPORT',
                                '-DSP1P3_BUG_FOR_CONDITIONAL_ASM_INSTRUCTIONS'}]
        flags = ['--target=armv5te-none-eabi', '-ffreestanding', '-fno-builtin', '-fsigned-char',
                 '-std=gnu89', '-Wno-incompatible-library-redeclaration', '-g', '-O0',
                 '-Xclang', '-disable-O0-optnone', '-Xclang', '-disable-llvm-passes',
                 *original_options, '-I' + str(headers), '-ivfsoverlay', vfs,
                 '-include', 'nitro.h', '-S', '-emit-llvm']
        result = subprocess.run([compiler, *flags, source, '-o', out / (source.stem + '.ll')],
                                cwd=build, text=True, capture_output=True)
        write_if_changed(out / (source.stem + '.log'), result.stderr)
        if result.returncode:
            raise RuntimeError(f'ARM7 front end failed for {source.name}. See {out / (source.stem + ".log")}')

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(compile_one, zip(rows, originals)))
    write_if_changed(out / 'inventory.json', json.dumps({'arm7_sha1': checksum,
        'members': [str(path.relative_to(sdk)) for path in originals]}, indent=2) + '\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ('game', 'build', 'out', 'compiler'):
        parser.add_argument('--' + option, type=Path, required=True)
    args = parser.parse_args()
    prepare(args.game.resolve(), args.build.resolve(), args.out.resolve(), args.compiler.resolve())


if __name__ == '__main__':
    main()
