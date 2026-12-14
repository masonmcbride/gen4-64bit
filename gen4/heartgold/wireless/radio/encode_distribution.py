from pathlib import Path
import struct
import hashlib
import argparse
from itertools import permutations

MAC = bytes.fromhex("020009bf0001")
GGID = 0x400318
CHANNEL = 7
INTERVAL_US = 10240


def checksum(data):
    result = 0
    for (word,) in struct.iter_unpack("<H", data):
        result = (result + word) & 0xffff
        result = ((result << 1) | (result >> 15)) & 0xffff
    return result


def make_key(mac, data_id):
    a, b, c = struct.unpack("<3H", mac)
    previous = 0x3fa2
    key = []

    for word in (a, data_id, c, b):
        previous ^= word
        key.append(previous)

    return struct.pack("<4H", *key)


def rc4(data, key):
    s = list(range(256))
    j = 0

    for i in range(256):
        j = (j + s[i] + key[i % len(key)]) & 255
        s[i], s[j] = s[j], s[i]

    i = j = 0
    output = bytearray()

    for byte in data:
        i = (i + 1) & 255
        j = (j + s[i]) & 255
        s[i], s[j] = s[j], s[i]
        output.append(byte ^ s[(s[i] + s[j]) & 255])

    return bytes(output)


def beacon(fragment, index, data_id, sequence):
    assert len(fragment) == 104

    header = struct.pack(
        "<IHHI6HI",
        10, 1, 1, GGID,
        0, 0x70, 0x28, 0x0c,
        data_id, index, 936
    )

    vendor = bytes.fromhex("0009bf00") + header + fragment
    assert len(vendor) == 136

    return (
        struct.pack("<HH", 0x0080, 0)
        + b"\xff" * 6
        + MAC
        + MAC
        + struct.pack("<H", (sequence & 0xfff) << 4)
        + struct.pack("<QHH", sequence * INTERVAL_US, 10, 1)
        + b"\x00\x00"
        + b"\x01\x02\x82\x84"
        + bytes((3, 1, CHANNEL))
        + bytes((0xdd, len(vendor)))
        + vendor
    )


def wc4_to_pcd(card):
    """Restore the encrypted PK4 representation used by on-air Gen IV cards.

    EventsGallery WC4 files store the 236-byte Pokemon in decoded block order.
    The card, Pokemon fields and header are otherwise preserved verbatim.
    """
    if len(card) != 856 or struct.unpack_from('<H', card)[0] not in (1, 2):
        raise ValueError('Expected an 856-byte decoded Pokemon WC4 card')
    mon = bytearray(card[8:244])
    pid, flags, check = struct.unpack_from('<IHH', mon)
    if flags != 0 or sum(struct.unpack_from('<64H', mon, 8)) & 0xffff != check:
        raise ValueError('WC4 Pokemon is corrupt or already encrypted')
    order = list(permutations(range(4)))[((pid >> 13) & 31) % 24]
    blocks = bytes(mon[8:136])
    mon[8:136] = b''.join(blocks[i*32:(i+1)*32] for i in order)
    for start, end, seed in ((8, 136, check), (136, 236, pid)):
        for offset in range(start, end, 2):
            seed = (seed * 0x41c64e6d + 0x6073) & 0xffffffff
            word = struct.unpack_from('<H', mon, offset)[0] ^ (seed >> 16)
            struct.pack_into('<H', mon, offset, word)
    return card[:8] + mon + card[244:]


def main():
    parser = argparse.ArgumentParser(description="Encode a compatible 856-byte Wonder Card as wireless beacon frames.")
    parser.add_argument("card", type=Path)
    parser.add_argument("output", type=Path, help="Station directory selected with HEARTGOLD_RADIO_STATION")
    args = parser.parse_args()
    path = args.card
    pcd = path.read_bytes()
    if path.suffix.lower() == ".wc4":
        pcd = wc4_to_pcd(pcd)

    assert len(pcd) == 856

    title = pcd[0x104:0x154]
    payload = title + pcd

    assert len(payload) == 936

    data_id = checksum(payload)
    key = make_key(MAC, data_id)
    encrypted = rc4(payload, key)

    assert rc4(b"Plaintext", b"Key").hex() == "bbf316e8d940af0ad3"
    assert rc4(encrypted, key) == payload
    assert checksum(rc4(encrypted, key)) == data_id

    output = args.output
    output.mkdir(parents=True, exist_ok=True)

    for i in range(9):
        fragment = encrypted[i * 104:(i + 1) * 104]
        (output / f"{i:02d}.bin").write_bytes(
            beacon(fragment, i, data_id, i)
        )

    (output / "09-title.bin").write_bytes(
        beacon(title.ljust(104, b"\0"), 0xffff, data_id, 9)
    )

    print("PASS: 856-byte Wonder Card")
    print("PASS: 936-byte extended payload")
    print("PASS: RC4 known-answer test")
    print("PASS: encryption roundtrip")
    print("PASS: distribution checksum")
    print("PASS: generated 10 beacon frames")
    print(f"SHA256: {hashlib.sha256(pcd).hexdigest()}")
    print(f"Distribution ID: 0x{data_id:04x}")
    print(f"Station MAC: {MAC.hex(':')}")
    print(f"Channel: {CHANNEL}")
    print(f"Output: {output}")


if __name__ == "__main__":
    main()
