"""Assembly batches preserve publication and output ownership guarantees."""
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'cmake'))
import native_data_ir as batch

class BatchTests(unittest.TestCase):
    def fixture(self,root,jobs):
        manifest=root/'jobs.json'
        manifest.write_text(json.dumps(dict(game=str(root),output_root=str(root),jobs=jobs)))
        return manifest

    def test_unchanged_output_keeps_timestamp_and_missing_output_recovers(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);output=root/'a.S'
            manifest=self.fixture(root,[dict(object='a.o',output=str(output))])
            with patch.object(batch,'assembly_batch_emit',return_value='assembly'),contextlib.redirect_stdout(io.StringIO()):
                batch.assembly_batch_run(manifest);before=output.stat().st_mtime_ns
                batch.assembly_batch_run(manifest);self.assertEqual(before,output.stat().st_mtime_ns)
                output.unlink();batch.assembly_batch_run(manifest);self.assertEqual(output.read_text(),'assembly')

    def test_recipe_failure_does_not_publish_other_outputs(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);a=root/'a.S';a.write_text('previous')
            manifest=self.fixture(root,[dict(object='a.o',output=str(a)),dict(object='b.o',output=str(root/'b.S'))])
            with patch.object(batch,'assembly_batch_emit',side_effect=['new',ValueError('invalid recipe')]):
                with self.assertRaises(ValueError):batch.assembly_batch_run(manifest)
            self.assertEqual(a.read_text(),'previous');self.assertFalse((root/'b.S').exists())

    def test_duplicate_and_escaping_outputs_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            for outputs in ((root/'same.S',root/'same.S'),(root.parent/'escape.S',)):
                manifest=self.fixture(root,[dict(object=str(i),output=str(p)) for i,p in enumerate(outputs)])
                with self.assertRaises(ValueError):batch.assembly_batch_run(manifest)

if __name__=='__main__':unittest.main()
