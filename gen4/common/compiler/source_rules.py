#!/usr/bin/env -S uv run --managed-python --script
"""Generate the guarded native source copies used by the CMake build."""

import argparse
import configparser
import hashlib
import json
import subprocess
import re
import sys
import struct
from pathlib import Path


IMAGE = re.compile(r"^(Static|Autoload|Overlay)\s+(\w+)$")
MEMBER = re.compile(r"^\s+(Object|Library)\s+(\S+)(.*)$")
PLACEHOLDERS = {
    "address_style_symbols": re.compile(r"\b(?:sub_|ov\d{1,3}_)[0-9A-Fa-f]{8}\b"),
    "unknown_type_names": re.compile(r"\bUnk(?:Struct|Union|Enum)_[A-Za-z0-9_]+\b"),
    "unknown_data_names": re.compile(r"\bUnk_[A-Za-z0-9_]+\b"),
    "unknown_member_spellings": re.compile(r"\bunk_[0-9A-Fa-f]{2,}\b"),
}
CODE_SUFFIXES = {".c", ".cpp", ".h", ".hpp"}
ASSEMBLY_SUFFIXES = {".s", ".asm"}


def initializer_count(path):
    data = path.read_bytes()
    magic, cpu, _, image_type, commands = struct.unpack_from('<5I', data)
    if (magic, cpu, image_type) != (0xFEEDFACF, 0x0100000C, 6):
        raise ValueError(f'Expected an ARM64 dylib: {path}')
    cursor = 32
    counts = []
    for _ in range(commands):
        kind, size = struct.unpack_from('<II', data, cursor)
        if kind == 0x19:  # LC_SEGMENT_64
            sections = struct.unpack_from('<I', data, cursor + 64)[0]
            for i in range(sections):
                item = cursor + 72 + i * 80
                name, _, _, length = struct.unpack_from('<16s16sQQ', data, item)
                if name.rstrip(b'\x00') == b'__ntr_sinit':
                    if length % 8:
                        raise ValueError(f'Misaligned native initializer section: {path}')
                    counts.append(length // 8)
        cursor += size
    if len(counts) > 1:
        raise ValueError(f'Multiple native initializer sections: {path}')
    return sum(counts)


def verify_overlays():
    parser = argparse.ArgumentParser(description="Validate native image IDs and initializer tables")
    parser.add_argument("--verify", type=Path, required=True)
    parser.add_argument("--image", action="append", required=True)
    args = parser.parse_args()
    expected = json.loads(args.verify.read_text())
    images = dict(item.split("=", 1) for item in args.image)
    if images.keys() != expected.keys() or len(images) != len(args.image):
        raise ValueError("Registered native overlay IDs differ from the original image graph")
    for ident, path in images.items():
        actual = initializer_count(Path(path))
        if actual != expected[ident]:
            raise ValueError(f"Overlay {ident} has {actual} native initializers, expected {expected[ident]}")


def read_images(path, tracked):
    images = []
    for line in path.read_text().splitlines():
        declaration = IMAGE.fullmatch(line.rstrip())
        if declaration:
            kind, name = declaration.groups()
            images.append({"kind": kind, "name": name, "objects": [], "libraries": []})
            continue
        member = MEMBER.fullmatch(line)
        if member:
            kind, name, attributes = member.groups()
            if kind == "Object":
                if Path(name).suffix != ".o" and name not in tracked:
                    raise ValueError(f"Untracked source input in {path.name}: {name}")
                images[-1]["objects"].append(name)
            else:
                images[-1]["libraries"].append(name + attributes.rstrip())
    if not images or images[0]["kind"] != "Static":
        raise ValueError(f"Missing static image in {path}")
    return images


def census(root):
    def git(*args):
        return subprocess.check_output(["git", "--no-optional-locks", "-C", str(root), *args], text=True)

    if git("status", "--porcelain", "--untracked-files=all"):
        raise ValueError(f"Use a clean source checkout for the baseline: {root}")
    tracked = set(git("ls-tree", "-r", "-z", "--name-only", "HEAD").rstrip("\0").split("\0"))
    manifest = "main.lsf" if "main.lsf" in tracked else "platinum.us/main.lsf.in"
    images = read_images(root / manifest, tracked)
    tokens = {name: set() for name in PLACEHOLDERS}
    occurrences = dict.fromkeys(PLACEHOLDERS, 0)
    assembly = []
    resource_assembly_count = 0
    for name in sorted(tracked):
        path = Path(name)
        suffix = path.suffix.lower()
        if suffix in ASSEMBLY_SUFFIXES:
            if path.parts[0] == "res":
                resource_assembly_count += 1
            else:
                assembly.append(name)
        if suffix in CODE_SUFFIXES and path.parts[0] in {"src", "include", "lib"}:
            source = (root / name).read_text(encoding="utf-8", errors="replace")
            for category, pattern in PLACEHOLDERS.items():
                found = pattern.findall(source)
                tokens[category].update(found)
                occurrences[category] += len(found)

    wraps = {}
    for name in sorted(tracked):
        if not (name.startswith("subprojects/") and name.endswith(".wrap")):
            continue
        wrap = configparser.ConfigParser(interpolation=None)
        wrap.read(root / name)
        for kind in ("wrap-git", "wrap-file"):
            if kind in wrap:
                wraps[Path(name).stem] = {"kind": kind, **dict(wrap[kind])}
                break

    return {
        "revision": git("rev-parse", "HEAD").strip(),
        "images": images,
        "library_names": sorted({item.split()[0] for image in images for item in image["libraries"]}),
        "source_inventory": {
            "c_members_in_link_spec": sum(
                Path(name).suffix == ".c" for image in images for name in image["objects"]
            ),
            "assembly_outside_res": assembly,
            "assembly_under_res": resource_assembly_count,
            "generated_object_members": [
                name for image in images for name in image["objects"] if Path(name).suffix == ".o"
            ],
        },
        "placeholder_spellings": {
            category: {"unique_spellings": len(spellings), "text_occurrences": occurrences[category]}
            for category, spellings in tokens.items()
        },
        "wraps": wraps,
    }


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def apply_patch_record(name, text, record, prepare=None):
    if digest(text) != record['sha256']:
        raise ValueError(f'Native adaptation source drift: {name}')
    if prepare:
        text = prepare(name, text)
    lines = text.splitlines(keepends=True)
    cursor, result = 0, []
    for start, count, replacement in record['edits']:
        if (type(start) is not int or type(count) is not int or start < cursor
                or count < 0 or start + count > len(lines) or not isinstance(replacement, str)):
            raise ValueError(f'Invalid native adaptation patch: {name}')
        result.extend(lines[cursor:start])
        result.append(replacement)
        cursor = start + count
    result.extend(lines[cursor:])
    output = ''.join(result)
    if digest(output) != record['output_sha256']:
        raise ValueError(f'Native adaptation output drift: {name}')
    return output


def write_if_changed(path, text):
    if path.exists() and path.read_text() == text:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def dwc_storage(mode, root, output):
    """Reconstruct the two native DWC work areas from the same DS assembly."""
    asm = root / 'lib/NitroDWC/asm'

    def bss(path):
        section = path.read_text().split('.bss', 1)[1]
        fields = re.findall(r'^(\w+):[^\n]*\n\s*\.space (\w+)', section, re.M)
        return {name: int(size, 0) for name, size in fields}

    # Timestamps keep their interior symbols. Only the control pointer widens.
    if mode == 'control':
        sizes = bss(asm / 'dwc_lib_rodata.s')
        start = list(sizes).index('gDwcServerTime')
        group = list(sizes.items())[start:start + 3]
        if [size for _, size in group] != [4, 8, 8] or bss(asm / 'dwc_lib_bss.s')['gDwcControl'] != 8:
            raise ValueError('DWC control or timestamp layout changed')
        lines = ['#include <nitro/rtc.h>', '#include <dwc/dwc_main_internal.h>', '#include <stddef.h>',
                 '__typeof__(gDwcControl) gDwcControl;', 'int gDwcGt2SocketError;',
                 '__asm__(".section .ntrdata,\\"dw\\"\\n.p2align 2\\n"']
        for name, size in group:
            lines.append(f'        ".globl {name}\\n{name}: .space {size}\\n"')
        lines.append(');')
    else:
        sizes = bss(root / 'asm/wifi_setup_data.s')
        # Result and reply live in the serialized packet records emitted by the
        # overlay adapter. Five other members are fields of native structures.
        names = list(sizes)
        embedded = set(names[names.index('gWifiSetupResult'):names.index('gWifiSetupOwnMacAddress')])
        embedded.update(('gWifiSetupWep64Record', 'gWifiSetupWep128Record', 'gWifiSetupFreeHook',
                         'gWifiSetupConnectApInfo', 'gWifiSetupConnectSetting'))
        for table in sorted(asm.glob('wifi_setup_*_bss.s')):
            sizes.update(bss(table))
        # The original headers leave these array bounds open. The DS element
        # width determines the count even when the native element is a pointer.
        arrays = dict.fromkeys(('ApSsid', 'CipherKey', 'CipherSeed', 'InputHoldFrames', 'JoinReply',
                                'LocalizedPath', 'TransferConfirm', 'TransferFailed'), 1)
        arrays.update(ExtendedRequest=4, OamTemplateFiles=4)
        lines = []
        for name, size in sorted(sizes.items()):
            if not name.startswith('gWifiSetup') or name in embedded:
                continue
            width = arrays.get(name.removeprefix('gWifiSetup'))
            if width:
                if size % width:
                    raise ValueError(f'Misaligned original array: {name}')
                lines.append(f'__typeof__({name}[0]) {name}[{size // width}];')
            else:
                lines.append(f'__typeof__({name}) {name};')
        if len(lines) != 87:
            raise ValueError('Unexpected number of Wi-Fi settings variables')
    write_if_changed(output, '\n'.join(lines) + '\n')


def record_archive():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('game', 'include', 'generated-files', 'json', 'template', 'output', 'work', 'depfile'):
        parser.add_argument('--' + name, type=Path, required=True)
    for name in ('clang', 'jsonproc', 'o2narc', 'sha1'):
        parser.add_argument('--' + name, required=True)
    parser.add_argument('--assembly', action='store_true')
    parser.add_argument('--padding')
    args = parser.parse_args(sys.argv[2:])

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


def main():
    if sys.argv[1:2] == ["--verify"]:
        return verify_overlays()
    if sys.argv[1:2] == ["--storage"]:
        return dwc_storage(sys.argv[2], Path(sys.argv[3]), Path(sys.argv[4]))
    if sys.argv[1:2] == ["--audit"]:
        parser = argparse.ArgumentParser(description="Inventory the pinned DS link manifest and source files")
        parser.add_argument("--audit", type=Path, required=True)
        parser.add_argument("--output", type=Path, required=True)
        args = parser.parse_args()
        write_if_changed(args.output, json.dumps(census(args.audit), indent=2) + "\n")
        return
    if sys.argv[1:2] == ["--archive"]:
        return record_archive()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--catalogue', type=Path, default=Path(__file__).parent / 'data/sdk_patches.json')
    parser.add_argument('--kind', required=True)
    parser.add_argument('--input', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.input.resolve() == args.output.resolve():
        parser.error('Generated output must not overwrite source')
    if args.kind == 'embed-metal':
        values = ''.join(f'0x{byte:02x},' for byte in args.input.read_bytes())
        write_if_changed(args.output, '#pragma once\nstatic const unsigned char hg_metal_library[] = {'
                         + values + '};\n')
        return
    catalogue = json.loads(args.catalogue.read_text())
    write_if_changed(args.output, apply_patch_record(args.kind, args.input.read_text(), catalogue[args.kind]))


if __name__ == '__main__':
    main()
