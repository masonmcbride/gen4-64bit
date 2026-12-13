"""Native launcher preserves Python command selection, hashes, dependencies and receipts."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'compiler/guest32'))
from closure import semantic_slots_canonical as canonical, semantic_slots_codegen as codegen, semantic_slots_identity as identity, semantic_slots_launch as launch, semantic_slots_publish_approvals as publish_approvals, semantic_slots_approval_path as approval_path

class LauncherTests(unittest.TestCase):
    def test_removed_approval_is_deleted_using_declared_output_ownership(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory(dir=BUILD) as name:
            out=Path(name);ir=out/'members/first/original.bc'
            row=dict(command=['clang','-c','source.c','-o','object.o'],directory=name,ir=str(ir))
            with patch('closure.semantic_slots_approval_text',return_value='{}\n'), patch.object(Path,'glob',side_effect=AssertionError('output discovery')):
                publish_approvals(out,[row])
                approval=ir.with_name('codegen.json')
                self.assertTrue(approval.exists())
                publish_approvals(out,[])
                self.assertFalse(approval.exists())
                self.assertEqual(json.loads((out/'approval-outputs.json').read_text()),[])

    def test_production_command_shapes_match_reference(self):
        registry=BUILD/'semantic-slots/registry.json';seen=set()
        for row in json.loads(registry.read_text()).values():
            ir=row['native_ir'] if row['transformed'] else row['ir']
            expected=codegen(row['command'],ir);shape=tuple(codegen(row['command'],'IR')[:-4])
            if shape in seen:continue
            seen.add(shape)
            actual=subprocess.check_output([str(TOOL),'--approved-object-check',str(registry),*row['command']],cwd=row['directory'],text=True)
            self.assertEqual(json.loads(actual),expected)
        self.assertTrue(seen)

    def test_parallel_fingerprints_match_content_and_reject_aliasing(self):
        with tempfile.TemporaryDirectory(dir=BUILD,prefix='proof fingerprints ') as directory:
            root=Path(directory);source=root/'input';source.write_bytes(b'\0abc\xff')
            request,report=root/'request.json',root/'report.json'
            def run(previous,files=None,target=None):
                request.write_text(json.dumps(dict(files=files or [str(source)],previous=previous,workers=2)))
                return subprocess.run([str(TOOL),'--fingerprint-files',str(request),str(target or report)],capture_output=True,text=True)
            result=run({});self.assertEqual(result.returncode,0,result.stderr)
            first=json.loads(report.read_text());self.assertEqual(first['files'][str(source)]['sha256'],hashlib.sha256(source.read_bytes()).hexdigest())
            result=run(first['files']);self.assertEqual(result.returncode,0,result.stderr)
            self.assertEqual(json.loads(report.read_text())['reused'],1)
            stamp=source.stat();source.write_bytes(b'\0xyz\xff');os.utime(source,ns=(stamp.st_atime_ns,stamp.st_mtime_ns))
            result=run(first['files']);self.assertEqual(result.returncode,0,result.stderr)
            changed=json.loads(report.read_text());self.assertEqual(changed['reused'],0)
            self.assertNotEqual(changed['files'][str(source)]['sha256'],first['files'][str(source)]['sha256'])
            before=source.read_bytes();self.assertNotEqual(run({},target=source).returncode,0);self.assertEqual(source.read_bytes(),before)
            self.assertNotEqual(run({},files=[str(source),str(source)]).returncode,0)

    def test_object_parity_and_fail_closed_inputs(self):
        compiler=json.loads((BUILD/'compile_commands.json').read_text())[0]['command']
        compiler=shlex.split(compiler)[0]
        with tempfile.TemporaryDirectory(dir=BUILD,prefix='native object ') as directory:
            work=Path(directory);source=work/'source with spaces.c';source.write_text('int sample(void){return 42;}\n')
            obj=work/'CMakeFiles/heartgold_main.dir/sample.o';obj.parent.mkdir(parents=True)
            ir=work/'original.bc';dep=obj.with_suffix('.o.d');registry=work/'semantic-slots/registry.json'
            command=[compiler,'-O2','-g','-fPIC','-DIGNORED_FOR_CODEGEN=1','-c',str(source),'-o',str(obj),'-MD','-MF',str(dep)]
            ir=approval_path(registry,command).with_name('original.bc');ir.parent.mkdir(parents=True)
            subprocess.run([compiler,'-g','-emit-llvm','-c',str(source),'-o',str(ir)],check=True)
            row=dict(key=identity(command),command=command,directory=str(work),source=str(source),ir=str(ir),
                ir_sha256=hashlib.sha256(ir.read_bytes()).hexdigest(),transformed=True,native_ir=str(ir),
                native_sha256=hashlib.sha256(ir.read_bytes()).hexdigest(),codegen_inputs={compiler:'fixture'})
            registry.parent.mkdir(exist_ok=True);registry.write_text(json.dumps({row['key']:row}))
            publish_approvals(registry.parent,[row])
            def native(args=command):
                return subprocess.run([str(TOOL),'--approved-object',str(registry),*args],cwd=work,text=True,capture_output=True)
            self.assertEqual(launch(registry,command),0)
            before=obj.read_bytes()
            trace=work/'trace';(trace/'subprocesses').mkdir(parents=True)
            started=time.monotonic()
            result=subprocess.run([str(TOOL),'--approved-object',str(registry),*command],cwd=work,
                env=dict(os.environ,HEARTGOLD_RUN_TRACE=str(trace),HEARTGOLD_TRACE_PHASE='launcher fixture'),
                text=True,capture_output=True)
            finished=time.monotonic()
            self.assertEqual(result.returncode,0,result.stderr)
            records=[json.loads(p.read_text()) for p in (trace/'subprocesses').glob('*.json')]
            self.assertEqual(len(records),1);record=records[0]
            self.assertEqual(record['phase'],'launcher fixture')
            self.assertLessEqual(started,record['start']);self.assertLessEqual(record['end'],finished)
            self.assertEqual(record['command'],codegen(command,str(ir)))
            self.assertEqual(obj.read_bytes(),before)
            receipt=json.loads(Path(str(obj)+'.semantic-slot.json').read_text())
            approval=approval_path(registry,command)
            self.assertEqual(receipt['approval_sha256'],hashlib.sha256(approval.read_bytes()).hexdigest())
            self.assertIn(str(approval).replace(' ','\\ '),dep.read_text())
            changed=list(command);changed[changed.index('-O2')]='-O0'
            self.assertNotEqual(native(changed).returncode,0)
            good=ir.read_bytes();ir.write_bytes(b'corrupt')
            self.assertNotEqual(native().returncode,0);ir.write_bytes(good)
            approval.unlink();self.assertNotEqual(native().returncode,0)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--build',type=Path,required=True);p.add_argument('--tool',type=Path,required=True)
    a,remaining=p.parse_known_args();BUILD=a.build.resolve();TOOL=a.tool.resolve()
    unittest.main(argv=[sys.argv[0],*remaining])
