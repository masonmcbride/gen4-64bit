"""Inventory reconciles aliases, gaps and unobserved actions without double counting."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'cmake'))
from trace_build import inventory_configure_inventory as configure_inventory, inventory_generate as generate, inventory_operation as operation, inventory_profile_metrics as profile_metrics, union

class InventoryTests(unittest.TestCase):
    def test_interval_union_clips_empty_and_overlap(self):
        self.assertEqual(union([(1,4),(2,5),(5,5),(7,8)]),5)

    def test_reconciliation_and_complete_ledger(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            for name in ('rules','subprocesses','inventory-inputs'):(root/name).mkdir()
            (root/'stages.json').write_text(json.dumps([
                dict(name='Native build',start=0,end=10),dict(name='Testing',start=12,end=15)]))
            def row(start,end,command,**kw):return dict(start=start,end=end,command=command,status=0,**kw)
            (root/'rules/one.json').write_text(json.dumps(row(1,5,['clang','-c','a.c'])))
            (root/'subprocesses/one.json').write_text(json.dumps(row(1,5,['python','job.py'],pid=1,parent_pid=0,phase='Native build')))
            (root/'subprocesses/two.json').write_text(json.dumps(row(2,4,['nm','a.o'],pid=2,parent_pid=1,phase='Native build')))
            (root/'inventory-inputs/graph.json').write_text(json.dumps([
                dict(directory=directory,command='cc -c a.c',output='a.o'),
                dict(directory=directory,command='cc -c b.c',output='b.o')]))
            (root/'inventory-inputs/ninja.log').write_text('# ninja log v7\n0\t10\t0\ta.o\tabc\n0\t10\t0\talias.o\tabc\n11\t12\t0\tunmapped\tdef\n')
            result=generate(root)
            self.assertEqual(len(result['ledger']),3)
            self.assertEqual(result['graph_coverage']['ninja_logged_actions'],2)
            self.assertEqual(result['graph_coverage']['mapped_actions'],1)
            self.assertEqual(result['graph_coverage']['matched_percent'],50)
            self.assertEqual(result['between_stages_seconds'],2)
            self.assertEqual(result['stages'][0]['outside_observed_seconds'],6)
            parent=next(r for r in result['ledger'] if r['operation']=='job.py')
            self.assertEqual(parent['outside_observed_children_seconds'],2)
            self.assertFalse(result['graph'][1]['observed'])
            self.assertTrue((root/'inventory.csv').exists())

    def test_configure_scopes_separate_nested_time(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            events=[dict(ph='B',pid=1,tid=0,ts=0,name='root'),
                    dict(ph='B',pid=1,tid=0,ts=1000000,name='child'),
                    dict(ph='E',pid=1,tid=0,ts=3000000),
                    dict(ph='E',pid=1,tid=0,ts=5000000)]
            (root/'configure.json').write_text(json.dumps(events))
            result=configure_inventory(root)
            self.assertEqual(result['commands'],2)
            self.assertEqual(result['unmatched_events'],0)
            parent=next(x for x in result['groups'] if x['name']=='root')
            self.assertEqual(parent['inclusive_seconds'],5)
            self.assertEqual(parent['outside_nested_commands_seconds'],3)
            self.assertTrue((root/'inventory-configure.csv.gz').exists())

    def test_internal_profile_durations_keep_their_scope(self):
        rows=profile_metrics({'work.json':{'phases':{'prepare':2.0},'members':[{'receipt_seconds':.004,'count':9}], 'start_ns':100}})
        self.assertEqual({r['path'] for r in rows},{'phases/prepare','members/0/receipt_seconds'})
        self.assertEqual(len(rows),2)

    def test_compile_and_link_are_separate(self):
        self.assertEqual(operation(['clang','-c','a.c'])[1],'compiler')
        self.assertEqual(operation(['clang','a.o','-o','a'])[1],'linker')

if __name__=='__main__':unittest.main()
