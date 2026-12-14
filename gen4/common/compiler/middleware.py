"""Native providers derived from the pinned NitroSDK and middleware sources."""

import argparse
import hashlib
import json
from pathlib import Path

from source_rules import apply_patch_record, write_if_changed


CATALOGUE = Path(__file__).parent / 'data/middleware.json'
RULES = json.loads(CATALOGUE.read_text())


def adapt(name, text):
    if name not in RULES:
        raise ValueError('Unknown middleware source: ' + name)
    return apply_patch_record(name, text, RULES[name])


def hash1_function(source, signature):
    token = signature + " {"
    if source.count(token) != 1:
        raise ValueError(f"Original Hash1 signature changed: {signature}")
    start = source.index(token)
    opening = source.index("{", start)
    depth = 0
    for pos in range(opening, len(source)):
        if source[pos] == "{":
            depth += 1
        elif source[pos] == "}":
            depth -= 1
            if depth == 0:
                return source[start:pos + 1]
    raise ValueError(f"Unterminated original function: {signature}")


def hash1_data_bytes(asm, first, following):
    a = first + ":\n"
    b = following + ":"
    if asm.count(a) != 1:
        raise ValueError(f"Missing or duplicate original symbol: {first}")
    chunk = asm.split(a, 1)[1].split(b, 1)[0]
    data = []
    for line in chunk.splitlines():
        if ".byte" in line:
            data.extend(int(x.strip(), 0)
                        for x in line.split(".byte", 1)[1].split(","))
    if any(not 0 <= x <= 255 for x in data):
        raise ValueError(f"Invalid original byte data: {first}")
    return data


def hash1_words(asm, first, following, count):
    raw = hash1_data_bytes(asm, first, following)
    if len(raw) != count * 4:
        raise ValueError(f"Unexpected original table size: {first}")
    return [
        int.from_bytes(bytes(raw[i:i+4]), "little")
        for i in range(0, len(raw), 4)
    ]


def hash1_generate(source, asm):
    macros_start = source.index("#define ROTATE_LEFT(")
    macros_end = source.index("// HmacCalc's view", macros_start)
    macros = source[macros_start:macros_end].rstrip()

    order = hash1_words(asm, "gDgtHash1MessageOrder", "gDgtHash1Constants", 48)
    constants = hash1_words(asm, "gDgtHash1Constants", "_02110E6C", 64)
    padding = hash1_data_bytes(asm, "gDgtHash1Padding", "gDgtHash1MessageOrder")

    if not padding or padding[0] != 0x80:
        raise ValueError("Original MD5 padding changed")
    if constants[0] != 0xD76AA478 or constants[-1] != 0xEB86D391:
        raise ValueError("Original MD5 constants changed")

    reset_sig = "void DGT_Hash1Reset(struct DGTHash1Context *context)"
    update_sig = (
        "void DGT_Hash1SetSource("
        "struct DGTHash1Context *context, u8 *input, u32 length)"
    )
    digest_sig = (
        "void DGT_Hash1GetDigest_R("
        "u8 *digest, struct DGTHash1Context *context)"
    )
    block_sig = "void ProcessBlock(struct DGTHash1Context *context)"

    reset = hash1_function(source, reset_sig)
    update = hash1_function(source, update_sig).replace(
        update_sig,
        "static void HG_DGT_Hash1SetSource32("
        "struct DGTHash1Context *context, const void *input, u32 length)",
        1,
    )
    digest = hash1_function(source, digest_sig).replace(
        digest_sig,
        "void DGT_Hash1GetDigest_R("
        "void *digest, struct DGTHash1Context *context)",
        1,
    )
    block = hash1_function(source, block_sig).replace(
        block_sig, "static " + block_sig, 1
    )

    def table(name, values):
        entries = ",\n    ".join(
            ", ".join(f"0x{x:08x}" for x in values[i:i+8])
            for i in range(0, len(values), 8)
        )
        return f"static const u32 {name}[] = {{\n    {entries}\n}};"

    wrapper = """
void DGT_Hash1SetSource(
    DGTHash1Context *context, const void *input, unsigned long length)
{
    const u8 *bytes = input;
    while (length > 0xffffffffUL) {
        HG_DGT_Hash1SetSource32(context, bytes, 0xffffffffU);
        bytes += 0xffffffffU;
        length -= 0xffffffffUL;
    }
    HG_DGT_Hash1SetSource32(context, bytes, (u32)length);
}
""".strip()

    parts = [
        "/* Generated from pinned original HeartGold sources. */",
        "#include <nitro.h>",
        '#include <nitro/dgt/dgt.h>',
        "_Static_assert(sizeof(DGTHash1Context) == 88, "
        '"Original Hash1 context layout");',
        macros,
        "static const u8 gDgtHash1Padding[] = {0x80};",
        table("gDgtHash1MessageOrder", order),
        table("gDgtHash1Constants", constants),
        "static void ProcessBlock(struct DGTHash1Context *context);",
        reset, update, wrapper, digest, block,
    ]
    return "\n\n".join(parts) + "\n"


def mi_clear_fast(text):
    if (hashlib.sha256(text.encode()).hexdigest()
            != "7bfc34240ca43ec5c45773a7dad14547b0bb38fe7638c055a0f735e0aa0eb592"):
        raise ValueError("Original MI clear algorithm changed")
    # MIi_CpuClearFast: eight ascending word stores per 32-byte block,
    # then individual word stores while the cursor is below the end.
    # Valid SDK inputs are word aligned and a multiple of four bytes.
    # Keep the original final full-word write for a partial trailing word.
    return '''#include <stdint.h>
void MIi_CpuClearFast(uint32_t data, void *destp, uint32_t size) {
    uint32_t *dest = destp;
    uint32_t blocks = size >> 5;
    while (blocks--) {
        dest[0] = data; dest[1] = data; dest[2] = data; dest[3] = data;
        dest[4] = data; dest[5] = data; dest[6] = data; dest[7] = data;
        dest += 8;
    }
    for (uint32_t tail = 0; tail < (size & 31); tail += 4)
        *dest++ = data;
}
'''


def generate(root, name):
    source = (root / name).resolve()
    source.relative_to(root.resolve())
    text = source.read_text()
    if name == 'lib/NitroSDK/src/dgt_hash.c':
        return hash1_generate(text, (root / 'lib/asm/nitro_sdk_data.s').read_text())
    result = mi_clear_fast(text) if name == 'lib/NitroSDK/src/mi/mi_memory.c' else adapt(name, text)
    return f'#line 1 {json.dumps(str(source), ensure_ascii=False)}\n' + result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('name')
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    if args.output.resolve().is_relative_to(args.root.resolve()):
        parser.error('Generated files must stay outside the original source tree')
    write_if_changed(args.output, generate(args.root, args.name))
