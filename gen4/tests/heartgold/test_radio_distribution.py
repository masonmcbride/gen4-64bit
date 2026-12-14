"""Event cards decode with Nintendo's actual block selector and cipher functions."""
import hashlib
import importlib.util
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2] / 'heartgold'
BUILD = ROOT / "build/game"
DIST = Path(os.environ.get('HG_TEST_DISTRIBUTIONS', ROOT.parents[1] / 'profile/test-fixtures/heartgold/distributions'))
spec = importlib.util.spec_from_file_location('distribution', ROOT / 'wireless/radio/encode_distribution.py')
radio = importlib.util.module_from_spec(spec)
spec.loader.exec_module(radio)
EVENTS = (
    ('raikou-shinsegae', 9180, 28, '337f35083bbc089019c7b3b6b2dbc69d0954566d39c7bf828ac4a66106380486'),
    ('raikou-cgv', 12160, 30, 'ec35c46d91b05828b87e5540a46795f94b65cd34ed18c51bb527a658422820f6'),
)


def function(path, name):
    source = path.read_text()
    match = re.search(r'(?m)^(?:static )?[^\n;{}]*\b' + name + r'\([^;{}]*\)\s*\{', source)
    if not match:
        raise AssertionError('Original function missing: ' + name)
    end, depth = match.end(), 1
    while depth:
        depth += (source[end] == '{') - (source[end] == '}')
        end += 1
    return source[match.start():end]


class Distributions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(dir=BUILD, prefix='radio-card-tests-')
        cls.work = Path(cls.temp.name)
        game = ROOT.parents[1] / 'upstream/pokeheartgold/src'
        code = '''#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <assert.h>
typedef uint8_t u8; typedef uint16_t u16; typedef uint32_t u32;
typedef union { u8 raw[32]; } PokemonDataBlock;
typedef struct { u32 personality; u16 sanity, checksum; PokemonDataBlock dataBlocks[4]; } BoxPokemon;
#define GF_ASSERT assert
static u16 MonEncryptionLCRNG(u32 *seed);
'''
        for name in ('_MonEncryptSegment', '_MonDecryptSegment', 'MonEncryptionLCRNG'):
            code += function(game / 'math_util.c', name) + '\n'
        code += function(game / 'pokemon.c', 'GetSubstruct') + '\n'
        code += '''int main(int argc, char **argv) {
    assert(argc == 3);
    _Static_assert(sizeof(BoxPokemon) == 136, "Original box layout");
    unsigned char card[856], plain[128];
    FILE *in = fopen(argv[1], "rb"); assert(in);
    assert(fread(card, 1, sizeof(card), in) == sizeof(card)); fclose(in);
    BoxPokemon mon; memcpy(&mon, card + 8, sizeof(mon));
    _MonDecryptSegment((u16 *)mon.dataBlocks, 128, mon.checksum);
    _MonDecryptSegment((u16 *)(card + 8 + 136), 100, mon.personality);
    for (unsigned i = 0; i < 4; ++i)
        memcpy(plain + i * 32, GetSubstruct(&mon, mon.personality, i), 32);
    unsigned check = 0;
    for (unsigned i = 0; i < 128; i += 2) check += plain[i] | (plain[i+1] << 8);
    assert((check & 65535) == mon.checksum);
    memcpy(card + 16, plain, 128);
    FILE *out = fopen(argv[2], "wb"); assert(out);
    assert(fwrite(card, 1, sizeof(card), out) == sizeof(card)); fclose(out);
    return 0;
}'''
        source = cls.work / 'decode.c'; source.write_text(code)
        cls.decoder = cls.work / 'decode'
        subprocess.run(['clang', '-std=c11', '-O2', '-fsanitize=address,undefined',
                        str(source), '-o', str(cls.decoder)], check=True)

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def decode(self, card):
        source, output = self.work / 'card.pcd', self.work / 'decoded.wc4'
        source.write_bytes(card)
        subprocess.run([str(self.decoder), str(source), str(output)], check=True)
        return output.read_bytes()

    def test_archived_raikou_identities_and_all_payload_bytes(self):
        for name, tid, card_id, digest in EVENTS:
            with self.subTest(event=name):
                card = (DIST / (name + '-2010.pcd')).read_bytes()
                decoded = self.decode(card)
                self.assertEqual(hashlib.sha256(decoded).hexdigest(), digest)
                self.assertEqual(radio.wc4_to_pcd(decoded), card)
                mon = decoded[8:244]
                pid, ot = struct.unpack_from('<I', mon)[0], struct.unpack_from('<I', mon, 12)[0]
                self.assertEqual(struct.unpack_from('<H', mon, 8)[0], 243)
                self.assertEqual(ot & 65535, tid)
                self.assertLess((ot >> 16) ^ (ot & 65535) ^ (pid >> 16) ^ (pid & 65535), 8)
                self.assertEqual(pid % 25, 19)  # Rash
                self.assertEqual(mon[0x17], 8)  # Korean
                self.assertEqual(mon[0x84] & 127, 30)
                self.assertEqual(struct.unpack_from('<H', mon, 10)[0], 209)  # Micle Berry
                self.assertEqual(struct.unpack_from('<4H', mon, 40), (192, 396, 245, 311))
                self.assertTrue(mon[0x40] & 1)  # Fateful encounter
                self.assertTrue(struct.unpack_from('<I', card, 0x14c)[0] & (1 << 7))
                self.assertEqual(struct.unpack_from('<H', card, 0x150)[0], card_id)

    def test_all_32_personality_block_selectors_and_corrupt_input(self):
        original = bytearray(self.decode((DIST / 'raikou-shinsegae-2010.pcd').read_bytes()))
        pid = struct.unpack_from('<I', original, 8)[0]
        for selector in range(32):
            struct.pack_into('<I', original, 8, (pid & ~0x3e000) | (selector << 13))
            with self.subTest(selector=selector):
                self.assertEqual(self.decode(radio.wc4_to_pcd(original)), original)
        original[16] ^= 1
        with self.assertRaises(ValueError): radio.wc4_to_pcd(original)
        with self.assertRaises(ValueError): radio.wc4_to_pcd(bytes(100))

    def test_beacons_reassemble_into_the_exact_cards(self):
        for name, _, _, _ in EVENTS:
            card = (DIST / (name + '-2010.pcd')).read_bytes()
            station = DIST / ('beacons-' + name)
            frames = [(station / f'{i:02}.bin').read_bytes() for i in range(9)]
            data_id = struct.unpack_from('<H', frames[0], 71)[0]
            for i, frame in enumerate(frames):
                self.assertEqual(struct.unpack_from('<HHI', frame, 71), (data_id, i, 936))
                self.assertEqual(frame[10:16], radio.MAC)
            payload = radio.rc4(b''.join(frame[79:] for frame in frames), radio.make_key(radio.MAC, data_id))
            self.assertEqual(payload, card[0x104:0x154] + card)
            self.assertEqual(radio.checksum(payload), data_id)
            title = (station / '09-title.bin').read_bytes()
            self.assertEqual(struct.unpack_from('<H', title, 73)[0], 0xffff)
            self.assertEqual(title[79:159], card[0x104:0x154])

    def test_arceus_encoding_is_unchanged(self):
        output = self.work / 'arceus'
        subprocess.run([sys.executable, '-B', str(ROOT / 'wireless/radio/encode_distribution.py'),
                        str(DIST / 'arceus-tru-2009-hgss.pcd'), str(output)], check=True, capture_output=True)
        for frame in (DIST / 'beacons').glob('*.bin'):
            self.assertEqual((output / frame.name).read_bytes(), frame.read_bytes())


if __name__ == '__main__':
    BUILD = Path(sys.argv.pop(1))
    unittest.main()
