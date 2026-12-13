"""Real LLVM ARM decoding, conservative register matching and census validation."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from ds_function_overlap import Decoder, compare, load_manifest, normalize

class Overlap(unittest.TestCase):
    def test_register_dependencies_and_roles(self):
        self.assertEqual(normalize(['add r4, r0, r1','str r4, [r5, #12]']),normalize(['add r6, r0, r1','str r6, [r7, #12]']))
        self.assertNotEqual(normalize(['add r4, r4, r1']),normalize(['add r4, r0, r1']))
        self.assertNotEqual(normalize(['ldr r4, [r0, #4]']),normalize(['ldr r4, [r0, #8]']))
        self.assertNotEqual(normalize(['addeq r4, r0, r1']),normalize(['addne r4, r0, r1']))
        self.assertNotEqual(normalize(['mov r0, r4']),normalize(['mov r1, r4']))

    def test_machine_code_census(self):
        lib='/opt/homebrew/opt/llvm/lib/libLLVM.dylib'
        decoder=Decoder(lib if Path(lib).exists() else None)
        try:
            # ARM push/mov/add/mov/pop: same register relationships with r4/r5.
            a=bytes.fromhex('10402de9 0040a0e1 014084e0 0400a0e1 1080bde8')
            b=bytes.fromhex('20402de9 0050a0e1 015085e0 0500a0e1 2080bde8')
            self.assertEqual(normalize(decoder.decode(a,'arm')),normalize(decoder.decode(b,'arm')))
            with tempfile.TemporaryDirectory(prefix='ds-overlap-') as temp:
                root=Path(temp)
                def manifest(name, data):
                    (root/(name+'.bin')).write_bytes(data)
                    (root/(name+'.txt')).write_text('f kind:function(arm,size=0x14) addr:0x02000000\n')
                    p=root/(name+'.json');p.write_text(json.dumps({'modules':[{'name':'main','binary':name+'.bin','base':'0x02000000','symbols':name+'.txt'}]}))
                    return p
                pa,pb=manifest('a',a),manifest('b',b)
                left,_=load_manifest(pa,decoder);right,_=load_manifest(pb,decoder)
                report=compare(left,right)
                self.assertEqual(report['right_coverage']['byte_identical']['functions'],0)
                self.assertEqual(report['right_coverage']['register_normalized'],{'functions':1,'bytes':20})
                exact=compare(left,left)
                self.assertEqual(exact['right_coverage']['byte_identical']['functions'],1)
                self.assertEqual(exact['right_coverage']['register_normalized']['functions'],0)
                ambiguous=compare(left+left,right)
                self.assertTrue(ambiguous['groups'][0]['ambiguous'])
                (root/'b.txt').write_text('f kind:function(arm,size=0x18) addr:0x02000000\n')
                with self.assertRaisesRegex(ValueError,'extent'):load_manifest(pb,decoder)
                (root/'b.txt').write_text('f kind:function(arm,size=0x14) addr:0x02000000\ng kind:function(arm,size=0x4) addr:0x02000004\n')
                with self.assertRaisesRegex(ValueError,'Overlapping'):load_manifest(pb,decoder)
        finally:decoder.close()

if __name__=='__main__':unittest.main()
