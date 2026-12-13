"""Mach-O preflight rejects forbidden sections and malformed command extents."""
import contextlib
import io
from pathlib import Path
import struct
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'cmake'))
from native_overlay_link import overlay_preflight_validate as validate

class PreflightTests(unittest.TestCase):
    def image(self,kind):
        data=bytearray(184)
        struct.pack_into('<8I',data,0,0xfeedfacf,0x100000c,0,6,1,152,0,0)
        struct.pack_into('<II',data,32,0x19,152)
        struct.pack_into('<I',data,96,1)
        struct.pack_into('<I',data,168,kind)
        return data

    def check(self,data,rejected):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'image.dylib';path.write_bytes(data)
            with contextlib.redirect_stdout(io.StringIO()):
                if rejected:
                    with self.assertRaises(SystemExit):validate(path)
                else:validate(path)

    def test_section_types(self):
        for kind in (9,10,17,18,19,20,21,22):
            with self.subTest(kind=kind):self.check(self.image(kind),True)
        for kind in (0,1,6,7,8,11,16):
            with self.subTest(kind=kind):self.check(self.image(kind),False)

    def test_truncation(self):
        data=self.image(0)
        for length in (0,16,31,32,40,100,183):
            with self.subTest(length=length):self.check(data[:length],True)

    def test_invalid_section_count_and_command_size(self):
        data=self.image(0);struct.pack_into('<I',data,96,2);self.check(data,True)
        data=self.image(0);struct.pack_into('<I',data,36,0);self.check(data,True)

if __name__=='__main__':unittest.main()
