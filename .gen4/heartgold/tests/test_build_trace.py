"""Focused tests of opt-in process observation; no game builds."""
import importlib.util
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT/'build'
sys.path.insert(0, str(ROOT/'cmake'))
spec = importlib.util.spec_from_file_location('build_trace_report', ROOT/'cmake/trace_build.py')
report = importlib.util.module_from_spec(spec)
spec.loader.exec_module(report)


class TraceTests(unittest.TestCase):
    def test_merged_driver_tasks_keep_distinct_trace_groups(self):
        cases = [
            ('closure.py', 'finish', 'Provider closure pipeline'),
            ('guest32_closure.py', None, 'Provider closure pipeline'),
            ('closure.py', 'semantic_slots', 'ABI census and approval publication'),
            ('closure.py', 'plan', 'Original asset generation'),
        ]
        for script, task, expected in cases:
            with self.subTest(script=script, task=task):
                command = ['python', '/repo/compiler/guest32/' + script]
                if task:
                    command += ['--task', task]
                self.assertEqual(report.group('custom', command), expected)

    def test_resource_counters_and_missing_data(self):
        from trace_build import resources_read as read
        BUILD.mkdir(parents=True,exist_ok=True)
        with tempfile.TemporaryDirectory(dir=BUILD,prefix='trace-counters-') as temp:
            path=Path(temp)/'time.txt'
            path.write_text('        1.23 real         0.40 user         0.05 sys\n'
                '             2097152  maximum resident set size\n'
                '             1000000  instructions retired\n'
                '              500000  cycles elapsed\n'
                '             1900000  peak memory footprint\n')
            result=read(path)
            self.assertEqual(result['values']['peak_rss_bytes'],2097152)
            self.assertEqual(result['values']['instructions_retired'],1000000)
            self.assertEqual(result['values']['cpu_user_seconds'],0.4)
            self.assertFalse(result['allocation_events_recorded'])
            self.assertFalse(read(path)['available'])
            path.write_text('no measurements')
            self.assertFalse(read(path)['available'])
            self.assertFalse(read(None)['available'])

    def test_rule_failure_and_saved_timeline_replay(self):
        BUILD.mkdir(parents=True,exist_ok=True)
        with tempfile.TemporaryDirectory(dir=BUILD,prefix='trace-replay-') as temp:
            trace=Path(temp)
            env=dict(os.environ,HEARTGOLD_COMMAND_TRACE=str(trace/'rules'))
            result=subprocess.run([sys.executable,'-B',str(ROOT/'cmake/trace_build.py'),
                'compile',sys.executable,'-c','raise SystemExit(7)'],env=env)
            self.assertEqual(result.returncode,7)
            row=json.loads(next((trace/'rules').glob('*.json')).read_text())
            self.assertEqual(row['status'],7)
            self.assertEqual(row['elapsed_ns'],row['end_ns']-row['start_ns'])
            stages=[dict(name='Synthetic',start=row['start'],end=row['end'],status=7)]
            (trace/'stages.json').write_text(json.dumps(stages))
            command=[sys.executable,'-B',str(ROOT/'cmake/trace_build.py'),'--task','report',str(trace)]
            subprocess.run(command,check=True,capture_output=True)
            subprocess.run([*command,'--compare',str(trace)],check=True,capture_output=True)
            diff=json.loads((trace/'comparison.json').read_text())
            self.assertEqual(diff['stages']['Synthetic']['change_seconds'],0)
            events=json.loads((trace/'timeline.json').read_text())['traceEvents']
            rule=[event for event in events if event['ph']=='X' and event['pid']==2][0]
            self.assertEqual(rule['args']['status'],7)
            self.assertEqual(rule['dur'],row['elapsed_ns']/1000)

    def test_disabled_observer(self):
        env=dict(os.environ, PYTHONPATH=str(ROOT/'cmake/build_trace'), PYTHONDONTWRITEBYTECODE='1')
        env.pop('HEARTGOLD_RUN_TRACE',None)
        subprocess.run([sys.executable,'-c','import subprocess;assert subprocess.Popen.__name__=="Popen"'],env=env,check=True)

    def test_parent_child_attribution(self):
        BUILD.mkdir(parents=True,exist_ok=True)
        with tempfile.TemporaryDirectory(dir=BUILD,prefix='trace-attribution-') as temp:
            trace=Path(temp)
            (trace/'subprocesses').mkdir()
            parent=dict(start=0,end=10,pid=10,parent_pid=1,phase='Synthetic',command=['python','job.py'],directory=temp,status=0)
            child=dict(start=1,end=7,pid=11,parent_pid=10,phase='Synthetic',command=['clang','-c','input.c','-o','a.o'],directory=temp,status=0)
            child2=dict(child,start=2,end=8,pid=12,command=['clang','-c','input.c','-o','b.o'])
            for i,row in enumerate((parent,child,child2)):
                (trace/'subprocesses'/f'{i}.json').write_text(json.dumps(row))
            result=report.session_report(trace,[dict(name='Synthetic',start=0,end=10,status=0)])
            self.assertEqual(result['parent_child_attribution'][0]['outside_observed_children_seconds'],3)
            self.assertEqual(result['repeated_command_candidates'][0]['invocations'],2)
            self.assertEqual(result['stages']['Synthetic']['subprocess_active_wall_seconds'],10)

    def test_union_and_candidates(self):
        self.assertEqual(report.union([(0,3),(1,2),(2,5),(7,8)]),6)
        a=['clang','-c','input.c','-o','a.o','-MF','a.d']
        b=['clang','-c','input.c','-o','b.o','-MF','b.d']
        self.assertEqual(report.session_compiler_key(a,'/tmp'),report.session_compiler_key(b,'/tmp'))
        self.assertNotEqual(report.session_compiler_key(a,'/tmp'),report.session_compiler_key(b+['-O2'],'/tmp'))
        self.assertIsNone(report.session_compiler_key(['clang','a.o','-o','app'],'/tmp'))

    def test_nested_processes_failure_binary_and_timeout(self):
        build = BUILD
        build.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=build, prefix='trace-test-') as temp:
            trace=Path(temp)
            (trace/'subprocesses').mkdir()
            env=dict(os.environ, HEARTGOLD_RUN_TRACE=temp, HEARTGOLD_TRACE_PHASE='Synthetic',
                     PYTHONPATH=str(ROOT/'cmake/build_trace'), PYTHONDONTWRITEBYTECODE='1')
            code='''
import subprocess,sys
from concurrent.futures import ThreadPoolExecutor
p=subprocess.run([sys.executable,'-c','import sys; sys.stdout.buffer.write(bytes([255,0])); sys.exit(7)'],capture_output=True)
assert p.returncode==7 and p.stdout==bytes([255,0])
with ThreadPoolExecutor(max_workers=2) as pool:
    assert list(pool.map(lambda _:subprocess.run([sys.executable,'-c','pass']).returncode,range(4)))==[0]*4
p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(30)'])
try:
    p.wait(timeout=0.01)
    raise AssertionError('timeout missing')
except subprocess.TimeoutExpired:
    p.kill()
    p.wait()
'''
            start=time.monotonic()
            subprocess.run([sys.executable,'-c',code],env=env,check=True)
            end=time.monotonic()
            records=[json.loads(p.read_text()) for p in (trace/'subprocesses').glob('*.json')]
            self.assertEqual(len(records),6)
            self.assertEqual(sorted(r['status'] for r in records),[-9,0,0,0,0,7])
            self.assertTrue(all(r['end']>=r['start'] and r['phase']=='Synthetic' for r in records))
            result=report.session_report(trace,[dict(name='Synthetic',start=start,end=end,status=0)])
            phase=result['stages']['Synthetic']
            self.assertLessEqual(phase['subprocess_active_wall_seconds'],phase['wall_seconds'])
            self.assertTrue((trace/'summary.txt').exists())

    def test_runner_integration(self):
        spec=importlib.util.spec_from_file_location('profile_build', ROOT/'cmake/profile_build.py')
        module=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        BUILD.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=BUILD,prefix='trace-runner-') as temp:
            previous=os.environ.get('HEARTGOLD_TRACE_BUILD')
            os.environ['HEARTGOLD_TRACE_BUILD']='1'
            try:
                runner=module.Runner(temp)
                runner.run('Synthetic',[sys.executable,'-c',
                    'import subprocess,sys;subprocess.run([sys.executable,"-c","pass"],check=True)'])
                runner.run('Testing',[sys.executable,'-c','print("Start 1: synthetic");print("1/1 Test #1: synthetic Passed")'])
                self.assertEqual(len(list((runner.trace/'subprocesses').glob('*.json'))),1)
                result=json.loads((runner.trace/'summary.json').read_text())
                self.assertEqual(set(result['stages']),{'Synthetic','Testing'})
                self.assertEqual(len(json.loads((runner.trace/'test-events.json').read_text())),2)
                with self.assertRaises(SystemExit):
                    runner.run('Failure',[sys.executable,'-c','raise SystemExit(7)'])
                result=json.loads((runner.trace/'summary.json').read_text())
                self.assertEqual(result['stages']['Failure']['status'],7)
            finally:
                if previous is None:os.environ.pop('HEARTGOLD_TRACE_BUILD',None)
                else:os.environ['HEARTGOLD_TRACE_BUILD']=previous


if __name__=='__main__':
    parser=argparse.ArgumentParser(add_help=False)
    parser.add_argument('--build',type=Path,default=BUILD)
    args,remaining=parser.parse_known_args()
    BUILD=args.build.resolve()
    unittest.main(argv=[sys.argv[0],*remaining])
