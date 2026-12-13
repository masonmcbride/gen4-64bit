import sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'cmake'))
import os
import subprocess
from fixture_state import run as fixture_run, workspace as fixture_workspace
import tempfile
import unittest
import native_data_ir as assembly

class FollowDataTests(unittest.TestCase):
    def test_original_fixed_width_bytes_and_native_object(self):
        game=ROOT/'upstream/pokeheartgold'
        blocks=assembly.assembly_data_recipe(game,assembly.assembly_data_FOLLOW_OBJECT)
        self.assertEqual([len(b['bytes']) for b in blocks],[8,12,12,16,16,16,16,192])
        with fixture_workspace(Path(__file__).resolve().parents[1]/'build/game',self) as directory:
            source=Path(directory)/'follow.S'; obj=source.with_suffix('.o')
            source.write_text(assembly.assembly_data_emit(game,assembly.assembly_data_FOLLOW_OBJECT))
            fixture_run(['clang','-arch','arm64','-c',str(source),'-o',str(obj)],check=True)
            result=assembly.assembly_data_validate_object(obj,blocks)
            self.assertEqual(result['numeric_bytes'],288)
            self.assertEqual(result['pointer_count'],0)
            self.assertEqual(len(result['symbols']),8)

    def test_changed_consumer_rejected(self):
        from unittest.mock import patch
        with patch.object(assembly,'assembly_data_digest',return_value='changed'):
            with self.assertRaisesRegex(ValueError,'source/consumer changed'):
                assembly.assembly_data_recipe(ROOT/'upstream/pokeheartgold',assembly.assembly_data_FOLLOW_OBJECT)

if __name__=='__main__': unittest.main()
