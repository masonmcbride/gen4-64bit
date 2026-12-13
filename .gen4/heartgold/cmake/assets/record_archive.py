"""Build an original JSONPROC asset archive with the ARM DS data layout."""
import argparse
import hashlib
from pathlib import Path
import re
import subprocess


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('game', 'include', 'generated-files', 'json', 'template', 'output', 'work', 'depfile'):
        parser.add_argument('--' + name, type=Path, required=True)
    for name in ('clang', 'jsonproc', 'o2narc', 'sha1'):
        parser.add_argument('--' + name, required=True)
    parser.add_argument('--assembly', action='store_true')
    parser.add_argument('--padding')
    args = parser.parse_args()

    args.work.mkdir(parents=True, exist_ok=True)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    translated = args.work / ('records.S' if args.assembly else 'records.c')
    obj = args.work / 'records.o'
    archive = args.work / 'records.narc'
    subprocess.run([args.jsonproc, args.json, args.template, translated], check=True)
    if args.assembly:
        # GNU-style ARM assemblers use @ for comments and % for symbol types.
        text = re.sub(r'(?m)^(\s*\.type\s+[^,\n]+,)\s*@object\b', r'\1%object', translated.read_text())
        translated.write_text(text)
        mode = ['-x', 'assembler-with-cpp', '-DPM_ASM', '-DSDK_ASM']
    else:
        # One pinned SDK header contains a declaration with implicit int.
        mode = ['-include', 'global.h', '-funsigned-char', '-fno-common', '-Wno-implicit-int']
    includes = [args.include, args.game / 'include', args.game / 'lib/include',
                args.game / 'lib/NitroSDK/include', args.game / 'files', args.generated_files]
    compiler = [args.clang, '--target=armv5te-none-eabi', '-DHEARTGOLD', '-DENGLISH',
                '-DSDK_ARM9', '-DSDK_4M', '-DSDK_TS']
    for path in includes:
        compiler.extend(['-I', str(path)])
    subprocess.run([*compiler, *mode, '-MMD', '-MF', args.depfile, '-MQ', args.output,
                    '-c', translated, '-o', obj], check=True)
    padding = ['-p', args.padding] if args.padding is not None else []
    subprocess.run([args.o2narc, obj, archive, '-n', *padding], check=True)
    digest = hashlib.sha1(archive.read_bytes()).hexdigest()
    if digest != args.sha1:
        raise ValueError(f'{args.output.name} produced {digest}, expected {args.sha1}')
    archive.replace(args.output)


if __name__ == '__main__':
    main()
