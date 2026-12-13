"""Artifact publication keeps independent inodes and survives copy failures."""
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'compiler/guest32'))
import image as io
class ArtifactTests(unittest.TestCase):
    def test_generation_copy_uses_owned_files_and_independent_inodes(self):
        with tempfile.TemporaryDirectory() as directory:
            source=Path(directory)/'source';target=Path(directory)/'target'
            (source/'nested').mkdir(parents=True);target.mkdir()
            (source/'nested/data').write_bytes(b'original')
            (source/'unowned').write_text('not an output')
            (source/'alias').symlink_to('nested/data')
            with patch.object(io.os,'scandir',side_effect=AssertionError('directory discovery')):
                io.incremental_copy_generation(source,target,['nested/data','alias','missing'])
            self.assertEqual((target/'nested/data').read_bytes(),b'original')
            self.assertTrue((target/'alias').is_symlink())
            self.assertFalse((target/'unowned').exists())
            self.assertNotEqual((source/'nested/data').stat().st_ino,(target/'nested/data').stat().st_ino)
            (target/'nested/data').write_bytes(b'changed')
            self.assertEqual((source/'nested/data').read_bytes(),b'original')

    def test_generation_fallback_preserves_mode_and_rejects_escape(self):
        with tempfile.TemporaryDirectory() as directory:
            source=Path(directory)/'source';target=Path(directory)/'target'
            source.mkdir();target.mkdir();(source/'file').write_bytes(b'bytes')
            (source/'file').chmod(0o750)
            with patch.object(io,'incremental__clone',None):io.incremental_copy_generation(source,target,['file'])
            self.assertEqual((target/'file').stat().st_mode & 0o777,0o750)
            with self.assertRaises(ValueError):io.incremental_copy_generation(source,target,['../escape'])

    def test_published_copy_is_independent(self):
        with tempfile.TemporaryDirectory() as directory:
            a,b=Path(directory)/'source',Path(directory)/'published';a.write_bytes(b'original')
            io.incremental_copy_artifact(a,b);self.assertEqual(b.read_bytes(),a.read_bytes())
            self.assertNotEqual(a.stat().st_ino,b.stat().st_ino)
            b.write_bytes(b'changed');self.assertEqual(a.read_bytes(),b'original')
    def test_portable_fallback_and_failed_copy_preserve_destination(self):
        with tempfile.TemporaryDirectory() as directory:
            a,b=Path(directory)/'source',Path(directory)/'published';a.write_bytes(b'original')
            with patch.object(io,'incremental__clone',None):io.incremental_copy_artifact(a,b)
            with patch.object(io,'incremental__clone',None),patch.object(io.shutil,'copyfile',side_effect=OSError('failed')):
                with self.assertRaises(OSError):io.incremental_copy_artifact(a,b)
            self.assertEqual(b.read_bytes(),b'original');self.assertFalse(Path(str(b)+'.artifact-pending').exists())

if __name__=='__main__':unittest.main()
