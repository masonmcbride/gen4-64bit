"""Real compiler dependency and output invalidation in a path containing spaces."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'compiler/guest32'))
from image import incremental_run as run


def unpack_abi_request(data):
    import json
    magic, length, rest = data.split(b'\n', 2)
    assert magic == b'HGABI1'
    size = int(length); header = json.loads(rest[:size]); rest = rest[size:]
    buffers = []
    for length in header.pop('abi_lengths'):
        buffers.append(rest[:length].decode('utf-8')); rest = rest[length:]
    assert not rest
    return header, buffers


class IncrementalTests(unittest.TestCase):
    def test_published_input_facts_require_current_full_file_identity(self):
        import hashlib,json
        import image as incremental
        from unittest.mock import patch
        root=Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(dir=root/'build/game') as directory:
            source=Path(directory)/'input';source.write_bytes(b'one')
            snapshot=Path(directory)/'inputs.json'
            snapshot.write_text(json.dumps(dict(inputs={str(source):dict(
                identity=incremental.incremental_file_identity(source),sha256=hashlib.sha256(b'one').hexdigest())})))
            with patch.dict(os.environ,{'HEARTGOLD_INPUT_SNAPSHOT':str(snapshot)}):
                self.assertEqual(incremental.incremental_digest(source),hashlib.sha256(b'one').hexdigest())
                with patch.object(Path,'open',side_effect=AssertionError('unchanged input reread')):
                    self.assertEqual(incremental.incremental_digest(source),hashlib.sha256(b'one').hexdigest())
                before=source.stat();source.write_bytes(b'two')
                os.utime(source,ns=(before.st_atime_ns,before.st_mtime_ns))
                self.assertEqual(incremental.incremental_digest(source),hashlib.sha256(b'two').hexdigest())

    def test_shared_fixture_variants_headers_and_runtime_execution(self):
        from fixture_state import workspace,run as fixture_run
        root=Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(dir=root/'build/game') as directory:
            with workspace(directory,self) as name:
                work=Path(name);source=work/'probe.c';header=work/'value.h';exe=work/'probe'
                header.write_text('#define VALUE 3\n')
                source.write_text('#include "value.h"\nint main(void){return VALUE;}\n')
                command=['/usr/bin/clang','-O0',str(source),'-o',str(exe)]
                self.assertFalse(fixture_run(command,capture_output=True,text=True).cache_hit)
                self.assertTrue(fixture_run(command,capture_output=True,text=True).cache_hit)
                optimized=command.copy();optimized[1]='-O2'
                self.assertFalse(fixture_run(optimized,capture_output=True,text=True).cache_hit)
                self.assertTrue(fixture_run(command,capture_output=True,text=True).cache_hit)
                self.assertEqual(subprocess.run([exe]).returncode,3)
                exe.write_bytes(b'corrupt private execution copy')
                self.assertTrue(fixture_run(command,capture_output=True,text=True).cache_hit)
                self.assertEqual(subprocess.run([exe]).returncode,3)
                before=header.stat();header.write_text('#define VALUE 7\n')
                os.utime(header,ns=(before.st_atime_ns,before.st_mtime_ns))
                self.assertFalse(fixture_run(command,capture_output=True,text=True).cache_hit)
                self.assertEqual(subprocess.run([exe]).returncode,7)

    def test_shared_fixture_consumer_cannot_start_a_compiler(self):
        from fixture_state import workspace,run as fixture_run
        from unittest.mock import patch
        root=Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(dir=root/'build/game') as directory:
            with workspace(directory,self) as name:
                source=Path(name)/'probe.c';source.write_text('int main(void){return 0;}\n')
                command=['/usr/bin/clang',str(source),'-o',str(Path(name)/'probe')]
                fixture_run(command,check=True,capture_output=True)
                with patch.dict(os.environ,{'HEARTGOLD_TEST_STATE':'consume'}), \
                     patch('image.subprocess.run',side_effect=AssertionError('compiler started')):
                    self.assertTrue(fixture_run(command,capture_output=True).cache_hit)
                    source.write_text('int main(void){return 1;}\n')
                    with self.assertRaisesRegex(RuntimeError,'missing or stale'):
                        fixture_run(command,capture_output=True)

    def test_shared_fixture_tracks_replaced_virtual_header_bytes(self):
        import json
        from fixture_state import workspace,run as fixture_run
        root=Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(dir=root/'build/game') as directory:
            with workspace(directory,self) as name:
                work=Path(name);source=work/'probe.c';header=work/'value.h'
                replacement=work/'replacement.h';overlay=work/'overlay.json';exe=work/'probe'
                header.write_text('#define VALUE 1\n');replacement.write_text('#define VALUE 3\n')
                source.write_text('#include "value.h"\nint main(void){return VALUE;}\n')
                overlay.write_text(json.dumps(dict(version=0,roots=[{'type':'file','name':str(header),
                    'external-contents':str(replacement),'use-external-name':False}])))
                command=['/usr/bin/clang','-ivfsoverlay',str(overlay),str(source),'-o',str(exe)]
                fixture_run(command,check=True,capture_output=True)
                self.assertEqual(subprocess.run([exe]).returncode,3)
                self.assertTrue(fixture_run(command,capture_output=True).cache_hit)
                replacement.write_text('#define VALUE 7\n')
                self.assertFalse(fixture_run(command,capture_output=True).cache_hit)
                self.assertEqual(subprocess.run([exe]).returncode,7)

    def test_standalone_compiler_hash_is_shared_and_observes_replacement(self):
        from unittest.mock import patch
        import image as incremental
        root=Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(dir=root/'build/game') as name:
            tool=Path(name)/'compiler';output=Path(name)/'output'
            tool.write_text('#!/bin/sh\nprintf one > "$1"\n');tool.chmod(0o755)
            command=[str(tool),str(output)]
            with patch.object(incremental,'incremental_digest',wraps=incremental.incremental_digest) as digest:
                self.assertEqual(run(command,[output]).returncode,0)
                self.assertTrue(run(command,[output]).cache_hit)
                reads=[c for c in digest.call_args_list if str(c.args[0])==str(tool)]
                self.assertEqual(len(reads),1)
                before=tool.stat()
                tool.write_text('#!/bin/sh\nprintf two > "$1"\n')
                os.utime(tool,ns=(before.st_atime_ns,before.st_mtime_ns))
                self.assertFalse(run(command,[output]).cache_hit)
                self.assertEqual(output.read_text(),'two')
                self.assertTrue(run(command,[output]).cache_hit)
                reads=[c for c in digest.call_args_list if str(c.args[0])==str(tool)]
                self.assertEqual(len(reads),2)

    def test_shared_abi_buffers_preserve_member_overrides(self):
        import json
        from image import original_layout_ABIBuffers as ABIBuffers, original_layout_lower_request as lower_request
        from types import SimpleNamespace
        placements={'shared':dict(offset=4096,size=4),'local':dict(offset=4100,size=8)}
        pool=ABIBuffers(placements,{'constant':7},{'private':dict(offset=8192,size=8)})
        first=pool.render([])
        self.assertIs(first,pool.render([]))
        changed=pool.render([dict(name='local',key='private')])
        self.assertEqual(json.loads(changed)['globals'],dict(placements,local=dict(offset=8192,size=8)))
        self.assertEqual(json.loads(first)['globals'],placements)
        pending=[(dict(abi=Path(name),abi_text=text),SimpleNamespace(command=['lower',name,name+'.ll']))
                 for name,text in [('a',first),('b',first),('c',changed)]]
        request,buffers=unpack_abi_request(lower_request(2,pending))
        self.assertEqual(len(buffers),2)
        self.assertEqual(request['abi_paths'],{'a':0,'b':0,'c':1})

    def test_shared_abi_batch_matches_standalone_and_validates_native(self):
        import json
        from image import original_layout_lower_request as lower_request, original_layout_pack_request as pack_request
        from types import SimpleNamespace
        root=Path(__file__).resolve().parents[1]
        build=Path(os.environ.get('HEARTGOLD_TEST_BINARY_DIR',root/'build/game'))
        lowerer=build/'guest32-compiler/guest32-lower'
        with tempfile.TemporaryDirectory(dir=build,prefix='shared ABI ') as name:
            work=Path(name);source=work/'source.ll';native=work/'native.ll'
            source.write_text('target datalayout = "e-p:32:32"\n@value = global i32 3\ndefine i32 @f() { %v = load i32, ptr @value\nret i32 %v }\n')
            native.write_text('target datalayout = "e-p:64:64"\n')
            pending=[]
            for i in range(3):
                abi=work/(str(i)+'.json')
                text=json.dumps(dict(version=1,globals={'value':dict(offset=4096+(4 if i==2 else 0),size=4)}))
                abi.write_text(text)
                args=list(map(str,[lowerer,source,work/(str(i)+'.ll'),'--abi',abi,'--native-ir',native,'--guest-externals']))
                pending.append((dict(abi=abi,abi_text=text),SimpleNamespace(command=args)))
                reference=args.copy();reference[2]=str(work/(str(i)+'.reference.ll'))
                result=subprocess.run(reference,capture_output=True,text=True)
                self.assertEqual(result.returncode,0,result.stderr)
            request=work/'batch.json';report=work/'report.json'
            request.write_bytes(lower_request(2,pending))
            result=subprocess.run([str(lowerer),'--lower-batch',str(request),str(report)],capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertEqual(json.loads(report.read_text())['abi_loads'],2)
            for i in range(3):
                self.assertEqual((work/(str(i)+'.ll')).read_bytes(),(work/(str(i)+'.reference.ll')).read_bytes())
            valid=request.read_bytes()
            for malformed in (valid[:-1],valid+b'garbage',b'HGABI1\n999999999\n{}'):
                report.unlink(missing_ok=True)
                request.write_bytes(malformed)
                result=subprocess.run([str(lowerer),'--lower-batch',str(request),str(report)],capture_output=True,text=True)
                self.assertNotEqual(result.returncode,0)
                self.assertFalse(report.exists())
            request.write_bytes(valid)
            data,buffers=unpack_abi_request(request.read_bytes())
            bad=json.loads(buffers[0])
            bad['calls']={'missing':dict(native='missing',args=[],result=dict(type='void'))}
            buffers[0]=json.dumps(bad)
            request.write_bytes(pack_request(data,buffers))
            result=subprocess.run([str(lowerer),'--lower-batch',str(request),str(report)],capture_output=True,text=True)
            self.assertNotEqual(result.returncode,0)
            self.assertIn('native ABI signature',result.stderr)
            self.assertFalse(report.exists())

    def test_parallel_epoch_scopes_share_preparation_and_acceptance(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from unittest.mock import patch
        import image as incremental, time
        root=Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(dir=os.environ.get('HEARTGOLD_TEST_BINARY_DIR',root/'build/game')) as name:
            source=Path(name)/'shared.h';source.write_text('shared bytes')
            parent=incremental.incremental_InputEpoch();barrier=Barrier(8);original=incremental.incremental_digest
            def read(path):
                time.sleep(0.01)
                return original(path)
            def worker(_):
                scope=parent.fork();barrier.wait();sha=scope.fingerprint(source)
                incremental.incremental_verify_tools(scope,kind='input')
                self.assertEqual(set(scope),{str(source)})
                return sha
            with patch.object(incremental,'incremental_digest',side_effect=read) as digest:
                with ThreadPoolExecutor(max_workers=8) as workers:results=list(workers.map(worker,range(8)))
                self.assertEqual(digest.call_count,2) # Initial read + first acceptance.
                self.assertEqual(len(set(results)),1)
            self.assertFalse(parent) # Consumer read sets remain independent.
            child=parent.fork();child.fingerprint(source);before=source.stat()
            source.write_text('changed byte');os.utime(source,ns=(before.st_atime_ns,before.st_mtime_ns))
            with self.assertRaisesRegex(ValueError,'input changed'):incremental.incremental_verify_tools(child,kind='input')

    def test_epoch_scope_preserves_symlink_destination_checks(self):
        from image import incremental_InputEpoch as InputEpoch, incremental_verify_tools as verify_tools, incremental_file_identity as file_identity
        root=Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(dir=os.environ.get('HEARTGOLD_TEST_BINARY_DIR',root/'build/game')) as name:
            p=Path(name);first=p/'first';second=p/'second';alias=p/'alias'
            first.write_text('same');second.hardlink_to(first);alias.symlink_to(first)
            parent=InputEpoch();parent.resolve(alias);verify_tools(parent)
            child=parent.fork();self.assertEqual(child.resolve(alias),first)
            before=file_identity(alias);alias.unlink();alias.symlink_to(second)
            self.assertEqual(file_identity(alias),before)
            with self.assertRaisesRegex(ValueError,'path changed'):verify_tools(child)

    def test_epoch_parallel_readers_prepare_one_fingerprint(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from unittest.mock import patch
        import time
        import image as incremental
        root=Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(dir=os.environ.get('HEARTGOLD_TEST_BINARY_DIR',root/'build/game')) as name:
            source=Path(name)/'shared.h';source.write_text('shared source bytes')
            epoch=incremental.incremental_InputEpoch();barrier=Barrier(8);original=incremental.incremental_digest
            def read(path):
                time.sleep(0.01)
                return original(path)
            def worker(_):
                barrier.wait()
                return epoch.fingerprint(source)
            with patch.object(incremental,'incremental_digest',side_effect=read) as digest:
                with ThreadPoolExecutor(max_workers=8) as workers:
                    results=list(workers.map(worker,range(8)))
                self.assertEqual(digest.call_count,1)
                self.assertEqual(len(set(results)),1)
            incremental.incremental_verify_tools(epoch,kind='input')

    def test_epoch_refuses_changed_inputs_before_batch_acceptance(self):
        from image import incremental_InputEpoch as InputEpoch, incremental_verify_tools as verify_tools
        compiler=subprocess.check_output(['xcrun','--find','clang'],text=True).strip()
        root=Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(dir=os.environ.get('HEARTGOLD_TEST_BINARY_DIR',root/'build/game')) as name:
            work=Path(name);source=work/'source.c';header=work/'value.h';obj=work/'source.o';dep=work/'source.d'
            source.write_text('#include "value.h"\nint value(void){return VALUE;}\n')
            header.write_text('#define VALUE 3\n')
            command=[compiler,'-c',str(source),'-o',str(obj),'-MD','-MF',str(dep)]
            epoch=InputEpoch()
            self.assertEqual(run(command,[obj],[source],dep,input_snapshot=epoch).returncode,0)
            verify_tools(epoch,kind='input')
            self.assertTrue(run(command,[obj],[source],dep,input_snapshot=epoch).cache_hit)
            header.write_text('#define VALUE 9\n')
            # An epoch defers its shared checks to the transaction boundary.
            # Even identical cached receipts cannot authorize publication now.
            with self.assertRaisesRegex(ValueError,'input changed'):
                verify_tools(epoch,kind='input')
            fresh=InputEpoch()
            self.assertFalse(run(command,[obj],[source],dep,input_snapshot=fresh).cache_hit)
            verify_tools(fresh,kind='input')

    def test_epoch_rejects_symlink_retarget_even_with_identical_file_identity(self):
        from image import incremental_InputEpoch as InputEpoch, incremental_file_identity as file_identity, incremental_verify_tools as verify_tools
        root=Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(dir=os.environ.get('HEARTGOLD_TEST_BINARY_DIR',root/'build/game')) as name:
            work=Path(name);first=work/'first.h';second=work/'second.h';alias=work/'alias.h'
            first.write_text('#define VALUE 3\n');second.hardlink_to(first);alias.symlink_to(first)
            epoch=InputEpoch();self.assertEqual(epoch.resolve(alias),first)
            before=file_identity(alias);alias.unlink();alias.symlink_to(second)
            self.assertEqual(file_identity(alias),before)
            with self.assertRaisesRegex(ValueError,'input path changed'):
                verify_tools(epoch,kind='input')

    def test_shared_frontend_reuses_only_identical_validated_inputs(self):
        import json
        from concurrent.futures import ThreadPoolExecutor
        from image import incremental_source_compiler_compile_shared as compile_shared
        compiler=subprocess.check_output(['xcrun','--find','clang'],text=True).strip()
        root=Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(dir=os.environ.get('HEARTGOLD_TEST_BINARY_DIR',root/'build/game')) as name:
            work=Path(name);source=work/'input.c';header=work/'value.h';base=work/'base.h'
            source.write_text('#include "value.h"\nint value(void){return VALUE+BASE;}\n')
            header.write_text('#error original header must be hidden\n')
            base.write_text('#define BASE 3\n')
            def compile_image(index,value=17,extra=()):
                directory=work/str(index);directory.mkdir(exist_ok=True)
                adapted=directory/'adapted.h'
                adapted.write_text('#include "base.h"\n#define VALUE '+str(value)+'\n')
                overlay=directory/'frontend.json'
                overlay.write_text(json.dumps(dict(version=0,roots=[dict(type='file',name=str(header),
                    **{'external-contents':str(adapted),'use-external-name':False})])))
                output=directory/'guest.bc';dep=directory/'guest.d'
                command=[compiler,'-ivfsoverlay',str(overlay),*extra,'-c','-emit-llvm',
                    str(source),'-o',str(output),'-MD','-MF',str(dep)]
                result=compile_shared(command,output,work,inputs=[source],depfile=dep,
                    virtual_files={str(header):str(adapted)})
                self.assertEqual(result.returncode,0,result.stderr)
                receipt=json.loads(output.with_name('guest.bc.receipt.json').read_text())
                self.assertEqual(receipt['command'],command)
                self.assertIn(str(base),receipt['inputs'])
                self.assertEqual(receipt['outputs'][str(output)],__import__('hashlib').sha256(output.read_bytes()).hexdigest())
                return result,output.read_bytes()
            with ThreadPoolExecutor(max_workers=2) as pool:
                results=list(pool.map(compile_image,(1,2)))
            self.assertEqual(sum(r.shared_frontend_hit for r,_ in results),1)
            self.assertEqual(results[0][1],results[1][1])
            self.assertTrue(compile_image(3)[0].shared_frontend_hit)
            base.write_text('#define BASE 4\n')
            changed,changed_ir=compile_image(4)
            self.assertFalse(changed.shared_frontend_hit)
            self.assertNotEqual(changed_ir,results[0][1])
            self.assertFalse(compile_image(5,value=18)[0].shared_frontend_hit)
            self.assertFalse(compile_image(6,extra=('-DANOTHER_CONTRACT=1',))[0].shared_frontend_hit)
            # Any damaged entry must be repaired before it can be consumed.
            for file in (work/'guest32-frontend').glob('*/guest.bc'):
                file.write_bytes(b'corrupt bitcode')
            repaired,ir=compile_image(7)
            self.assertFalse(repaired.shared_frontend_hit)
            self.assertEqual(ir,changed_ir)
            from unittest.mock import patch
            with patch.dict(os.environ, {'CPATH':str(work)}):
                self.assertFalse(compile_image(8)[0].shared_frontend_hit)

    def test_deferred_command_rejects_changed_declared_input(self):
        from image import incremental_prepare as prepare, incremental_Pending as Pending
        compiler=subprocess.check_output(['xcrun','--find','clang'],text=True).strip()
        root=Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(dir=os.environ.get('HEARTGOLD_TEST_BINARY_DIR',root/'build')) as name:
            work=Path(name);source=work/'input.c';obj=work/'input.o'
            source.write_text('int value(void){return 1;}\n')
            operation=prepare([compiler,'-c',str(source),'-o',str(obj)],[obj],inputs=[source])
            self.assertIsInstance(operation,Pending)
            source.write_text('int value(void){return 2;}\n')
            with self.assertRaisesRegex(ValueError,'input changed'):
                operation.execute()
            self.assertFalse(obj.with_name('input.o.receipt.json').exists())

    def test_batch_input_snapshot_rejects_mid_batch_changes(self):
        from image import incremental_verify_tools as verify_tools
        compiler=subprocess.check_output(['xcrun','--find','clang'],text=True).strip()
        root=Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(dir=os.environ.get('HEARTGOLD_TEST_BINARY_DIR',root/'build')) as name:
            work=Path(name);source=work/'source.c';header=work/'value.h';obj=work/'source.o';dep=work/'source.d'
            source.write_text('#include "value.h"\nint value(void){return VALUE;}\n');header.write_text('#define VALUE 3\n')
            command=[compiler,'-c',str(source),'-o',str(obj),'-MD','-MF',str(dep)]
            snapshot={}
            self.assertEqual(run(command,[obj],[source],dep,input_snapshot=snapshot).returncode,0)
            self.assertTrue(run(command,[obj],[source],dep,input_snapshot=snapshot).cache_hit)
            verify_tools(snapshot,kind='input')
            header.write_text('#define VALUE 9\n')
            with self.assertRaisesRegex(ValueError,'input changed'):
                run(command,[obj],[source],dep,input_snapshot=snapshot)
            with self.assertRaisesRegex(ValueError,'input changed'):
                verify_tools(snapshot,kind='input')
            self.assertFalse(run(command,[obj],[source],dep,input_snapshot={}).cache_hit)

    def test_fixture_compilation_reuses_objects_but_observes_headers_and_link_outputs(self):
        from image import incremental_snapshot_tools as snapshot_tools
        from provider_software_execution import compile_step
        compiler=subprocess.check_output(['xcrun','--find','clang'],text=True).strip()
        sdk=subprocess.check_output(['xcrun','--show-sdk-path'],text=True).strip()
        root=Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(dir=os.environ.get('HEARTGOLD_TEST_BINARY_DIR',root/'build'),
                                         prefix='fixture headers ') as name:
            work=Path(name);source=work/'main.c';header=work/'value.h';exe=work/'test'
            source.write_text('#include "value.h"\nint main(void){return VALUE;}\n')
            header.write_text('#define VALUE 0\n');tools=snapshot_tools([compiler])
            command=[compiler,'-isysroot',sdk,'-O0',str(source),'-o',str(exe)]
            first=compile_step(command,tools)
            self.assertEqual(first.returncode,0,first.stderr)
            self.assertFalse(first.cache_hit)
            self.assertTrue(compile_step(command,tools).cache_hit)
            self.assertEqual(subprocess.run([str(exe)]).returncode,0)
            header.write_text('#define VALUE 7\n')
            self.assertFalse(compile_step(command,tools).cache_hit)
            self.assertEqual(subprocess.run([str(exe)]).returncode,7)
            exe.write_bytes(b'corrupted link output')
            self.assertFalse(compile_step(command,tools).cache_hit)
            self.assertEqual(subprocess.run([str(exe)]).returncode,7)
            header.write_text('#error deliberate rejection\n')
            self.assertNotEqual(compile_step(command,tools).returncode,0)

    def test_header_command_output_and_failure_invalidation(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(dir=os.environ.get('HEARTGOLD_TEST_BINARY_DIR', root/'build'),
                                         prefix='incremental test ') as temp:
            work = Path(temp)
            source, header = work/'main.c', work/'value.h'
            output, deps = work/'program', work/'program.d'
            source.write_text('#include "value.h"\nint main(void) { return VALUE; }\n')
            header.write_text('#define VALUE 0\n')
            compiler = subprocess.check_output(['xcrun', '--find', 'clang'], text=True).strip()
            sdk = subprocess.check_output(['xcrun', '--show-sdk-path'], text=True).strip()
            command = [compiler, '-isysroot', sdk, '-MD', '-MF', str(deps), str(source), '-o', str(output)]
            first = run(command, [output], [source], deps)
            self.assertEqual(first.returncode, 0)
            self.assertFalse(first.cache_hit)
            self.assertGreater(first.execution_seconds, 0)
            self.assertGreaterEqual(first.wall_seconds, first.execution_seconds)
            stamp = output.stat().st_mtime_ns
            reused = run(command, [output], [source], deps)
            self.assertEqual(reused.returncode, 0)
            self.assertTrue(reused.cache_hit)
            self.assertEqual(reused.execution_seconds, 0)
            self.assertEqual(reused.wall_seconds, reused.validation_seconds)
            self.assertEqual(output.stat().st_mtime_ns, stamp)
            header.write_text('#define VALUE 7\n')
            self.assertEqual(run(command, [output], [source], deps).returncode, 0)
            self.assertEqual(subprocess.run([str(output)]).returncode, 7)
            output.write_bytes(b'corrupt output')
            self.assertEqual(run(command, [output], [source], deps).returncode, 0)
            self.assertEqual(subprocess.run([str(output)]).returncode, 7)
            header.write_text('#error intentional compilation failure\n')
            self.assertNotEqual(run(command, [output], [source], deps).returncode, 0)
            self.assertFalse(output.with_name(output.name+'.receipt.json').exists())
            source.write_text('int main(void) { return 0; }\n')
            header.unlink()
            self.assertEqual(run(command, [output], [source], deps).returncode, 0)
            self.assertEqual(subprocess.run([str(output)]).returncode, 0)


if __name__ == '__main__':
    unittest.main()
