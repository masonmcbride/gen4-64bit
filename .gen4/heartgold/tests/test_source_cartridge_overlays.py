"""Verify the complete ARM9 overlay cartridge serialization."""
import hashlib
import json
import struct
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "cmake"))
from source_cartridge import pack, crc16


def digest(data):
    return hashlib.sha256(data).hexdigest()


def test():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        resource = b"NITROFS-RESOURCE"
        overlay = b"ORIGINAL-OVERLAY-TEST-PAYLOAD"

        resource_path = root / "resource.dat"
        overlay_path = root / "overlay.bin"
        table_path = root / "arm9.y9"
        spec_path = root / "overlay-spec.json"

        resource_path.write_bytes(resource)
        overlay_path.write_bytes(overlay)

        # Synthetic record for format testing, not HeartGold metadata.
        table = struct.pack(
            "<8I", 0, 0x02010000, len(overlay),
            0, 0, 0, 1, 0
        )
        table_path.write_bytes(table)

        spec_path.write_text(json.dumps({
            "table": "arm9.y9",
            "table_sha256": digest(table),
            "files": [{
                "file_id": 1,
                "path": "overlay.bin",
                "sha256": digest(overlay)
            }]
        }))

        entries = [{
            "path": "test.dat",
            "source": str(resource_path)
        }]

        output = root / "cartridge.nds"
        manifest = root / "manifest.json"

        report = pack(entries, output, manifest, spec_path)
        data = output.read_bytes()

        fnt_offset, fnt_size, fat_offset, fat_size = (
            struct.unpack_from("<4I", data, 0x40)
        )
        ovt_offset, ovt_size = struct.unpack_from("<2I", data, 0x50)

        assert fnt_offset == 512
        assert fnt_size > 0
        assert fat_size == 16  # Two FAT entries, eight bytes each
        assert ovt_size == 32
        assert ovt_offset % 4 == 0
        assert fat_offset + fat_size <= ovt_offset
        assert data[ovt_offset:ovt_offset + ovt_size] == table

        resource_start, resource_end = struct.unpack_from(
            "<II", data, fat_offset
        )
        overlay_start, overlay_end = struct.unpack_from(
            "<II", data, fat_offset + 8
        )

        assert ovt_offset + ovt_size <= resource_start
        assert data[resource_start:resource_end] == resource
        assert data[overlay_start:overlay_end] == overlay
        assert resource_end <= overlay_start

        assert struct.unpack_from("<H", data, 0x15e)[0] == (
            crc16(data[:0x15e])
        )
        assert struct.unpack_from("<I", data, 0x80)[0] == overlay_end

        assert report["arm9_overlay_offset"] == ovt_offset
        assert report["arm9_overlay_size"] == 32
        assert report["fat_size"] == 16
        assert report["image_sha256"] == digest(data)

        print("PASS: NDS ARM9 overlay header offsets")
        print("PASS: complete original-format overlay record")
        print("PASS: NitroFS and overlay FAT payload boundaries")
        print("PASS: resource and overlay payload bytes")
        print("PASS: NDS header CRC and ROM size")
        print("PASS: cartridge manifest matches serialized image")

        # Existing behavior must remain unchanged without a spec.
        baseline = root / "baseline.nds"
        baseline_manifest = root / "baseline.json"
        pack(entries, baseline, baseline_manifest)

        plain = baseline.read_bytes()
        assert struct.unpack_from("<2I", plain, 0x50) == (0, 0)
        assert struct.unpack_from("<I", plain, 0x4c)[0] == 8
        assert plain == pack_baseline_again(entries, root)

        print("PASS: no-overlay cartridge remains deterministic")


def pack_baseline_again(entries, root):
    output = root / "baseline-again.nds"
    manifest = root / "baseline-again.json"
    pack(entries, output, manifest)
    return output.read_bytes()


if __name__ == "__main__":
    test()
