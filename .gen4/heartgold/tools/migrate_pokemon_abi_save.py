#!/usr/bin/env -S uv run --managed-python --script

import hashlib
import argparse
import struct
from pathlib import Path

# Measured engine save-array sizes after the Nintendo DS Pokemon ABI correction.
# This layout is version-specific; it is not proof of full DS save compatibility.
SIZES = (108, 48, 1460, 1952, 1104, 132, 836, 484, 2180, 740, 5124, 36, 2104, 1124, 268, 1572, 452, 372, 1008, 5676, 20, 108, 252, 3020, 3748, 2244, 4092, 5764, 1676, 44, 12, 68, 12, 12, 1628, 1540, 4760, 2948, 132, 312, 3844, 74496)

MAGIC = 0x20060623
BANK_SIZE = 0x40000
EXTRA_START = 0x23000
FOOTER = struct.Struct("<IIIHH")

DELTAS = {
    2: 24,    # Party
    7: 8,     # Daycare
    27: 160,  # Mystery Gift
    28: 24,   # Pal Park
    39: 4,    # Pokewalker
    41: 4,    # PC storage
}

# Reproduce the exact Nitro SDK CRC arithmetic.
TABLE = []

for i in range(256):
    x = i
    for _ in range(8):
        x = (x >> 1) ^ (0xA001 if x & 1 else 0)
    TABLE.append(x)


def crc16(data):
    c = 0xffff
    for b in data:
        c = ((c << 8) & 0xffff) ^ TABLE[((c >> 8) ^ b) & 255]
    return c


def align256(n):
    return (n + 255) & ~255


def make_layout(sizes):
    rows = []
    offset = 0

    for i, size in enumerate(sizes):
        if i == 41:
            offset = align256(offset + FOOTER.size)

        rows.append({
            "id": i,
            "size": size,
            "offset": offset,
            "slot": int(i == 41),
        })

        offset += size

    return rows


def specs(rows):
    return [
        (0, rows[40]["offset"] + rows[40]["size"] + 16),
        (rows[41]["offset"], rows[41]["size"] + 16),
    ]


def validate(bank, rows):
    counters = []

    for slot, (offset, size) in enumerate(specs(rows)):
        end = offset + size
        assert end <= EXTRA_START

        count, stored_size, magic, stored_slot, checksum = (
            FOOTER.unpack_from(bank, end - 16)
        )

        assert stored_size == size, ("size", slot, stored_size, size)
        assert magic == MAGIC, ("magic", slot)
        assert stored_slot == slot, ("slot", slot)
        assert crc16(bank[offset:end-16]) == checksum, ("CRC", slot)

        counters.append(count)

    return counters


def compact_mons(data, count):
    assert len(data) == count * 240

    return b"".join(
        data[i*240:i*240+236]
        for i in range(count)
    )


def migrate_party(data):
    assert len(data) == 1480

    return (
        data[:8]
        + compact_mons(data[8:1448], 6)
        + data[1448:]
    )


def migrate_daycare(data):
    assert len(data) == 488
    return data[:236] + data[240:476] + data[480:]


def migrate_palpark(data):
    assert len(data) == 1696
    return compact_mons(data[:1440], 6) + data[1440:]


def migrate_pokewalker(data):
    assert len(data) == 312
    return data[:4] + data[8:]


def migrate_pc(data):
    assert len(data) == 74496
    return data[:74492]


def migrate_gift_payload(tag, data):
    assert len(data) == 264

    if tag == 1:
        # fixedOT, Pokemon, ribbons, remaining union bytes.
        result = (
            data[:4]
            + data[8:244]
            + data[248:258]
            + data[258:264]
        )

    elif tag in (0, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 14, 15):
        # These union representations begin at offset zero.
        result = data[:256]

    else:
        raise ValueError(
            f"Unverified Mystery Gift union tag: {tag}"
        )

    assert len(result) == 256
    return result


def migrate_gift(data):
    assert len(data) == 272

    tag = struct.unpack_from("<H", data)[0]

    return data[:4] + migrate_gift_payload(tag, data[8:272])


def migrate_card(data):
    assert len(data) == 872

    tag = struct.unpack_from("<H", data)[0]

    return (
        data[:4]
        + migrate_gift_payload(tag, data[8:272])
        + data[272:868]
    )


def migrate_mystery_gift(data):
    assert len(data) == 5920

    out = bytearray(data[:256])

    for i in range(8):
        offset = 256 + i * 272
        out.extend(migrate_gift(data[offset:offset+272]))

    for i in range(4):
        offset = 2432 + i * 872
        out.extend(migrate_card(data[offset:offset+872]))

    assert len(out) == 5760
    return bytes(out)


CONVERTERS = {
    2: migrate_party,
    7: migrate_daycare,
    27: migrate_mystery_gift,
    28: migrate_palpark,
    39: migrate_pokewalker,
    41: migrate_pc,
}


def migrate_bank(bank, old_rows, new_rows):
    counters = validate(bank, old_rows)

    # Preserve all extra save chunks and unrelated flash data.
    result = bytearray(bank)

    # Remove obsolete main-save data, including old footers.
    for offset, size in specs(old_rows):
        result[offset:offset+size] = b"\xff" * size

    for old, new in zip(old_rows, new_rows):
        i = old["id"]
        assert i == new["id"]

        offset = old["offset"]
        block = bank[offset:offset+old["size"]]

        assert len(block) == old["size"]

        payload = block[:-4]
        trailer = block[-4:]

        if i in CONVERTERS:
            if i == 27:
                stored = struct.unpack_from("<H", trailer)[0]
                assert crc16(payload) == stored, "Mystery Gift CRC"

            payload = CONVERTERS[i](payload)

            if i == 27:
                trailer = struct.pack("<H", crc16(payload)) + trailer[2:]

            print(
                f"  array {i:2}: "
                f"{old['size']-4} -> {len(payload)} bytes"
            )

        converted = payload + trailer
        assert len(converted) == new["size"]

        start = new["offset"]
        result[start:start+len(converted)] = converted

    # Reconstruct sector footers with original save counters.
    for slot, (offset, size) in enumerate(specs(new_rows)):
        footer_offset = offset + size - 16
        checksum = crc16(result[offset:footer_offset])

        FOOTER.pack_into(
            result,
            footer_offset,
            counters[slot],
            size,
            MAGIC,
            slot,
            checksum,
        )

    assert validate(result, new_rows) == counters

    # Confirm every unaffected save array is byte-identical.
    for old, new in zip(old_rows, new_rows):
        if old["id"] not in CONVERTERS:
            a = old["offset"]
            b = new["offset"]
            assert bank[a:a+old["size"]] == result[b:b+new["size"]]

    assert result[EXTRA_START:] == bank[EXTRA_START:]

    print(f"  PASS: sector CRCs, counters {counters}")
    print("  PASS: unaffected arrays preserved")
    print("  PASS: extra save chunks preserved")

    return bytes(result)


def main():
    parser = argparse.ArgumentParser(description="Validate corrected saves or migrate the legacy native Pokemon ABI.")
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path, nargs="?")
    args = parser.parse_args()
    source, destination = args.source, args.destination
    new_rows = make_layout(SIZES)
    original = source.read_bytes()
    assert len(original) == 2 * BANK_SIZE, "Expected a raw 512 KiB HeartGold save"
    if destination is None:
        for i in range(2):
            bank = original[i*BANK_SIZE:(i+1)*BANK_SIZE]
            print(f"Bank {i}: sector CRCs valid, counters {validate(bank, new_rows)}")
            gift = new_rows[27]
            payload = bank[gift["offset"]:gift["offset"]+gift["size"]-4]
            stored = struct.unpack_from("<H", bank, gift["offset"]+gift["size"]-4)[0]
            assert crc16(payload) == stored, "Mystery Gift CRC"
        print("SHA256:", hashlib.sha256(original).hexdigest())
        return
    assert not destination.exists(), f"Destination already exists: {destination}"
    old_rows = make_layout([size + DELTAS.get(i, 0) for i, size in enumerate(SIZES)])

    assert specs(old_rows) == [
        (0, 0xf714),
        (0xf800, 0x12314),
    ]

    original = source.read_bytes()
    assert len(original) == 2 * BANK_SIZE

    original_hash = hashlib.sha256(original).hexdigest()

    # Validate both banks before converting either.
    for i in range(2):
        bank = original[i*BANK_SIZE:(i+1)*BANK_SIZE]
        print(f"Legacy bank {i}: {validate(bank, old_rows)}")

    migrated = bytearray()

    for i in range(2):
        print(f"\n=== MIGRATING BANK {i} ===")

        bank = original[i*BANK_SIZE:(i+1)*BANK_SIZE]
        migrated.extend(migrate_bank(bank, old_rows, new_rows))

    assert len(migrated) == len(original)
    assert source.read_bytes() == original

    # Exclusive creation: never overwrite another save.
    with destination.open("xb") as f:
        f.write(migrated)

    assert destination.read_bytes() == migrated
    assert source.read_bytes() == original

    print("\n=== MIGRATION SUCCESS ===")
    print("Original SHA256:", original_hash)
    print("Migrated SHA256:", hashlib.sha256(migrated).hexdigest())
    print("Original unchanged:", source)
    print("Migrated save:", destination)


if __name__ == "__main__":
    main()
