"""Save reset preserves every byte outside Mystery Gift and required CRCs."""
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import clear_mystery_gift as reset


def fixture():
    data = bytearray((i * 17 + 31) & 255 for i in range(2 * reset.BANK_SIZE))
    for bank in range(2):
        base = bank * reset.BANK_SIZE
        start = base + reset.GIFT['offset']
        end = start + reset.GIFT['size'] - 4
        data[start + 255] = (data[start + 255] & 0x7f) | (0x80 if bank == 0 else 0)
        struct.pack_into('<H', data, end, reset.crc16(data[start:end]))
        for slot, (offset, size) in enumerate(reset.SECTORS):
            footer = base + offset + size - reset.FOOTER.size
            reset.FOOTER.pack_into(data, footer, 73 + bank, size, reset.MAGIC, slot,
                                   reset.crc16(data[base + offset:footer]))
    return bytes(data)


class ClearMysteryGift(unittest.TestCase):
    def test_selective_events_preserve_other_cards_gifts_and_save(self):
        original = bytearray(fixture())
        for bank in range(2):
            start = bank * reset.BANK_SIZE + reset.GIFT['offset']
            original[start + 0x100:start + 0x1328] = bytes(0x1228)
            for slot, card_id in enumerate((19, 28, 30)):
                card = start + 0x920 + slot * 856
                struct.pack_into('<HH', original, card, 1, 0)
                struct.pack_into('<H', original, card + 0x150, card_id)
                struct.pack_into('<HH', original, start + 0x100 + slot * 260, 1, slot)
                original[start + card_id // 8] |= 1 << (card_id % 8)
            end = start + reset.GIFT['size'] - 4
            struct.pack_into('<H', original, end, reset.crc16(original[start:end]))
            footer = bank * reset.BANK_SIZE + reset.SECTORS[0][1] - reset.FOOTER.size
            struct.pack_into('<H', original, footer + reset.FOOTER.size - 2,
                             reset.crc16(original[bank * reset.BANK_SIZE:footer]))
        original = bytes(original)
        for ids in reset.EVENTS.values():
            with self.subTest(ids=ids):
                cleared = reset.clear_mystery_gift(original, ids)
                allowed = set()
                for bank in range(2):
                    start = bank * reset.BANK_SIZE + reset.GIFT['offset']
                    for slot, card_id in enumerate((19, 28, 30)):
                        card, gift = start + 0x920 + slot * 856, start + 0x100 + slot * 260
                        if card_id in ids:
                            self.assertEqual(cleared[card:card+856], bytes(856))
                            self.assertEqual(cleared[gift:gift+260], bytes(260))
                            allowed.update(range(card, card+856))
                            allowed.update(range(gift, gift+260))
                            allowed.add(start + card_id // 8)
                            self.assertFalse(cleared[start + card_id // 8] & (1 << (card_id % 8)))
                        else:
                            self.assertEqual(cleared[card:card+856], original[card:card+856])
                            self.assertEqual(cleared[gift:gift+260], original[gift:gift+260])
                    end = start + reset.GIFT['size'] - 4
                    allowed.update((end, end+1))
                    footer_end = bank * reset.BANK_SIZE + reset.SECTORS[0][1]
                    allowed.update((footer_end-2, footer_end-1))
                self.assertTrue(all(i in allowed or a == b for i, (a,b) in enumerate(zip(original,cleared))))
                reset.validate(cleared)
                self.assertEqual(reset.clear_mystery_gift(cleared, ids), cleared)
        for ids in ((), (-1,), (2047,), ('28',), (True,)):
            with self.assertRaises(ValueError): reset.clear_mystery_gift(original, ids)

    def test_clear_both_banks_and_preserve_other_data(self):
        original = fixture()
        cleared = reset.clear_mystery_gift(original)
        allowed = set()
        for bank in range(2):
            base = bank * reset.BANK_SIZE
            start = base + reset.GIFT['offset']
            end = start + reset.GIFT['size'] - 4
            expected = bytearray(end - start)
            expected[255] = original[start + 255] & 0x80
            self.assertEqual(cleared[start:end], expected)
            allowed.update(range(start, end + 2))
            offset, size = reset.SECTORS[0]
            allowed.update(range(base + offset + size - 2, base + offset + size))
        self.assertTrue(all(i in allowed or a == b for i, (a, b) in enumerate(zip(original, cleared))))
        reset.validate(cleared)
        self.assertEqual(reset.clear_mystery_gift(cleared), cleared)

    def test_reject_corruption_and_wrong_layout(self):
        data = fixture()
        for address in (0, reset.BANK_SIZE + reset.SECTORS[1][0]):
            corrupted = bytearray(data)
            corrupted[address] ^= 1
            with self.assertRaisesRegex(ValueError, 'checksum mismatch'):
                reset.clear_mystery_gift(corrupted)
        with self.assertRaises(ValueError):
            reset.clear_mystery_gift(data[:-1])
        corrupted = bytearray(data)
        footer = reset.SECTORS[0][1] - reset.FOOTER.size
        struct.pack_into('<I', corrupted, footer + 4, 123)
        with self.assertRaisesRegex(ValueError, 'unsupported layout'):
            reset.clear_mystery_gift(corrupted)

    def test_reject_internal_gift_crc_even_with_valid_sector_crc(self):
        data = bytearray(fixture())
        data[reset.GIFT['offset']] ^= 1
        footer = reset.SECTORS[0][1] - reset.FOOTER.size
        struct.pack_into('<H', data, footer + reset.FOOTER.size - 2, reset.crc16(data[:footer]))
        with self.assertRaisesRegex(ValueError, 'Mystery Gift checksum mismatch'):
            reset.clear_mystery_gift(data)

    def test_cli_replaces_valid_save_but_leaves_invalid_input_untouched(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'test.sav'
            original = fixture()
            path.write_bytes(original)
            path.chmod(0o600)
            command = [sys.executable, str(ROOT / 'tools/clear_mystery_gift.py'), str(path)]
            subprocess.run(command, check=True, capture_output=True)
            self.assertEqual(path.read_bytes(), reset.clear_mystery_gift(original))
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            path.write_bytes(original)
            subprocess.run(command + ['--event', 'raikou'], check=True, capture_output=True)
            self.assertEqual(path.read_bytes(), reset.clear_mystery_gift(original, reset.EVENTS['raikou']))
            path.write_bytes(b'invalid')
            result = subprocess.run(command, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(path.read_bytes(), b'invalid')
            self.assertEqual(list(Path(directory).iterdir()), [path])


if __name__ == '__main__':
    unittest.main()
