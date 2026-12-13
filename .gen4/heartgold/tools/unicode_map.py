"""Stable native text codec; existing Generation IV character IDs are retained."""
import argparse
from pathlib import Path

# These are game text opcodes or naming-screen buttons, never character slots.
RESERVED = {0, 0x25bc, 0x25bd, 0xe000, 0xf0fd, 0xf100, 0xfffe, 0xffff,
            *range(0xd001, 0xd005), *range(0xe001, 0xe009), *range(0xd800, 0xdc00)}


def tables(charmap):
    decode = [0] * 65536
    for line in Path(charmap).read_text().splitlines():
        if '=' not in line: continue
        key, value = line.split('=', 1)
        try: key = int(key, 16)
        except ValueError: continue
        if key < 0xd000 and len(value) == 1:
            decode[key] = ord(value)
    # Generation IV's Korean table starts with an empty entry; the pinned
    # charmap's first row and compatibility-jamo row have reconstruction errors.
    # Reference: PKHeX StringConverter4Util.TableKOR (standard game encoding).
    decode[0x400] = 0
    for i, char in enumerate('가각간갇갈갉갊감갑값갓갔강갖갗', 0x401): decode[i] = ord(char)
    for i, char in enumerate('ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎㅏㅐㅑㅒㅓㅔㅕㅖㅗㅛㅜㅠㅡㅣ', 0xd31): decode[i] = ord(char)
    encode = [0] * 65536
    for code, cp in enumerate(decode):
        if cp and code not in RESERVED and not encode[cp]: encode[cp] = code
    available = iter(code for code in range(0xd66, 65534) if code not in RESERVED)
    for cp in range(0x20, 0xfffe):
        if encode[cp] or 0x7f <= cp < 0xa0 or 0xd800 <= cp <= 0xdfff or 0xfdd0 <= cp <= 0xfdef:
            continue
        code = next(available)
        decode[code], encode[cp] = cp, code
    return decode, encode


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--charmap', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    decode, encode = tables(args.charmap)
    chunks = ['/* Generated deterministic native codec, no runtime registry. */\n']
    for name, kind, values in (('HG_GameUnicode', 'uint32_t', decode), ('HG_UnicodeGame', 'uint16_t', encode)):
        chunks.append(f'static const {kind} {name}[65536] = {{\n')
        chunks.extend(','.join(str(v) for v in values[i:i+32]) + ',\n' for i in range(0,65536,32))
        chunks.append('};\n')
    text = ''.join(chunks)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    if not args.output.exists() or args.output.read_text() != text: args.output.write_text(text)


if __name__ == '__main__': main()
