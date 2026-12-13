"""Persistent source compilation must match the installed Clang exactly."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'compiler/guest32'))
from image import incremental_source_compiler_PrefixSession as PrefixSession
from image import incremental_dependency_paths as dependency_paths


class FrontendBatchTests(unittest.TestCase):
    def test_trace_index_preserves_containment_across_threads(self):
        from image import incremental_source_compiler_split_trace as split_trace
        with tempfile.TemporaryDirectory(dir=BUILD,prefix='trace index ') as name:
            work=Path(name);events=[];jobs=[]
            for tid in (1,2):
                for start in (0,100):
                    output=f'{tid}-{start}.bc'
                    events.extend([dict(ph='X',name='Source frontend',tid=tid,ts=start,dur=100,
                                        args=dict(detail=output)),
                                   dict(ph='X',name='Parse',tid=tid,ts=start+10,dur=50),
                                   dict(ph='X',name='Total Parse',tid=tid,ts=start,dur=100)])
                    jobs.append(dict(output=output,source=output+'.c',trace=str(work/(output+'.json'))))
            # An enclosing event starts in the first TU but crosses its boundary.
            events.append(dict(ph='X',name='Outside',tid=1,ts=50,dur=160))
            events.reverse();trace=work/'full.json';trace.write_text(json.dumps(dict(traceEvents=events)))
            split_trace(trace,jobs)
            for job in jobs:
                span=next(e for e in events if e.get('args',{}).get('detail')==job['output'])
                expected=[e for e in events if e['tid']==span['tid'] and
                          not e['name'].startswith('Total ') and span['ts']<=e['ts'] and
                          e['ts']+e['dur']<=span['ts']+span['dur']]
                actual=json.loads(Path(job['trace']).read_text())['traceEvents']
                canonical=lambda rows:sorted(json.dumps(e,sort_keys=True) for e in rows)
                self.assertEqual(canonical(actual),canonical(expected))

    def test_bitcode_dependency_owner_and_real_trace(self):
        from image import incremental_source_compiler_run as run, incremental_source_compiler_split_trace as split_trace
        with tempfile.TemporaryDirectory(dir=BUILD,prefix='bitcode batch ') as name:
            work=Path(name);jobs=[];references=[]
            for target in ('armv5-apple-darwin','arm64-apple-macosx15.0'):
                for extension in ('c','cpp'):
                    source=work/(target+'.'+extension)
                    source.write_text('typedef __UINTPTR_TYPE__ Word;\n'
                        'Word f(Word n){for(Word i=0;i<100;++i)n=n*3+i;return n;}\n'+
                        ('__asm__(".text\\n.globl _batch_bridge\\n_batch_bridge:\\nret\\n");\n'
                         if target.startswith('arm64') and extension=='cpp' else ''))
                    flags=[str(CLANG),'-target',target,'-ffreestanding','-g','-O0',
                           '-Xclang','-disable-llvm-passes']
                    reference=source.with_suffix('.'+extension+'.reference.bc')
                    result=subprocess.run([*flags,'-c','-emit-llvm',str(source),'-o',str(reference)],
                                          cwd=BUILD,capture_output=True,text=True)
                    self.assertEqual(result.returncode,0,result.stderr)
                    references.append(reference)
                    jobs.append(dict(flags=flags,source=str(source),format='bc',
                        output=str(source)+'.pending.bc',depfile=str(source)+'.d',
                        dep_target=str(source)+'.approved.bc',trace=str(source)+'.trace.json'))
            records,profile=run(jobs,work/'batch',CODEGEN,workers=2,directory=BUILD,trace=True)
            split_trace(profile['trace'],jobs)
            for job,reference in zip(jobs,references):
                self.assertEqual(Path(job['output']).read_bytes(),reference.read_bytes())
                self.assertIn('approved.bc:',Path(job['depfile']).read_text())
                events=json.loads(Path(job['trace']).read_text())['traceEvents']
                self.assertTrue(any(e['name']=='Source frontend' for e in events))
                self.assertFalse(any(e['name'].startswith('Total ') for e in events))
            self.assertEqual(len(records),len(jobs))

    def test_cohort_receipts_invalidate_headers_and_damaged_ir(self):
        from closure import discovery_compile_frontends as compile_frontends
        from image import incremental_InputEpoch as InputEpoch, incremental_snapshot_tools as snapshot_tools, incremental_verify_tools as verify_tools
        with tempfile.TemporaryDirectory(dir=BUILD,prefix='frontend receipts ') as name:
            work=Path(name);header=work/'value.h';source=work/'source.c'
            header.write_text('#ifndef VALUE_H\n#define VALUE_H\n#define VALUE 3\n#endif\n')
            source.write_text('#include "value.h"\nint value(void){return VALUE;}\n')
            flags=['-target','armv5-apple-darwin','-ffreestanding','-I'+str(work)]
            jobs=[dict(member='source.o',source=source,cache=work/'cache',destination=work/'published')]
            def compile():
                epoch=InputEpoch();tools=snapshot_tools([str(CLANG)])
                prefix=PrefixSession(work/'prefix', [([str(CLANG),*flags],source,Path.cwd())],input_epoch=epoch)
                result=compile_frontends(jobs,work/'batch',CLANG,flags,{},tools,epoch,
                    lambda *_:None,prefix,codegen=CODEGEN,workers=2)['source.o']
                verify_tools(tools);prefix.verify()
                return result
            self.assertFalse(compile().cache_hit)
            original=(work/'cache/guest.ll').read_bytes()
            self.assertTrue(compile().cache_hit)
            header.write_text('#ifndef VALUE_H\n#define VALUE_H\n#define VALUE 9\n#endif\n')
            self.assertFalse(compile().cache_hit)
            self.assertNotEqual(original,(work/'cache/guest.ll').read_bytes())
            (work/'cache/guest.ll').write_text('damaged IR')
            self.assertFalse(compile().cache_hit)

    def test_both_layouts_macro_isolation_pch_vfs_and_dependency_targets(self):
        with tempfile.TemporaryDirectory(dir=BUILD, prefix='source batch ') as name:
            work=Path(name);header=work/'types.h'
            contents=('#ifndef TYPES_H\n#define TYPES_H\n#ifndef COUNT\n#define COUNT 3\n#endif\n'
                      'typedef __UINTPTR_TYPE__ Word;\n'
                      'typedef struct {void *p; Word n; int values[COUNT];} Record;\n#endif\n')
            header.write_text(contents)
            jobs=[]
            for target in ('armv5-apple-darwin','arm64-apple-macosx15.0'):
                flags=[str(CLANG),'-target',target,'-ffreestanding','-O0','-g',
                       '-Xclang','-disable-O0-optnone','-Xclang','-disable-llvm-passes','-I'+str(work)]
                for index in range(8):
                    source=work/(target+str(index)+'.c')
                    source.write_text((f'#define COUNT {index+1}\n' if index<4 else '')+
                        '#include "types.h"\nconst char *file=__FILE__, *base=__BASE_FILE__;\n'
                        'Word evaluate(Record r, ...) {__builtin_va_list a;\n'
                        ' __builtin_va_start(a,r); Word n=__builtin_va_arg(a,Word);\n'
                        ' __builtin_va_end(a);return r.n+(Word)r.p+n+sizeof(r);}\n')
                    jobs.append(dict(flags=flags,source=source))
            prefix=PrefixSession(work/'prefix',[(j['flags'],j['source'],BUILD) for j in jobs])
            for j in jobs:j['flags'],_=prefix.apply(j['flags'],j['source'],BUILD)
            # The same logical header has different contents in each VFS view.
            for index in range(2):
                effective=work/('effective'+str(index)+'.h');effective.write_text(contents.replace('COUNT 3',f'COUNT {9+index}'))
                overlay=work/('overlay'+str(index)+'.json')
                overlay.write_text(json.dumps(dict(version=0,roots=[dict(type='file',name=str(header),
                    **{'external-contents':str(effective),'use-external-name':False})])))
                source=work/('virtual'+str(index)+'.c');source.write_text('#include "types.h"\nint size(void){return sizeof(Record);}\n')
                jobs.append(dict(flags=[str(CLANG),'-g','-I'+str(work),'-ivfsoverlay',str(overlay)],source=source))
            requests=[];references=[]
            for index,j in enumerate(jobs):
                reference=work/(str(index)+'-reference.ll');dep=work/(str(index)+'-reference.d')
                command=[*j['flags'],'-S','-emit-llvm',str(j['source']),'-o',str(reference),'-MD','-MF',str(dep)]
                result=subprocess.run(command,cwd=BUILD,capture_output=True,text=True)
                self.assertEqual(result.returncode,0,result.stderr)
                references.append((reference,dep))
                requests.append(dict(flags=j['flags'],source=str(j['source']),
                    output=str(work/(str(index)+'-batch.ll')),depfile=str(work/(str(index)+'-batch.d'))))
            request,report=work/'request.json',work/'report.json'
            request.write_text(json.dumps(dict(workers=2,jobs=requests)))
            result=subprocess.run([CODEGEN,'--frontend',request,report],cwd=BUILD,capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stderr)
            data=json.loads(report.read_text());self.assertLess(data['driver_expansions'],len(jobs))
            self.assertEqual(len(data['jobs']),len(jobs))
            for req,(reference,dep) in zip(requests,references):
                self.assertEqual(Path(req['output']).read_bytes(),reference.read_bytes(),req['source'])
                self.assertEqual(set(dependency_paths(Path(req['depfile']).read_text())),set(dependency_paths(dep.read_text())))
                # The output target must be Make-escaped, independently of sources.
                target=Path(req['depfile']).read_text().partition(':')[0]
                self.assertIn('source\\ batch\\ ',target)
            prefix.verify()

    def test_duplicate_outputs_and_wrong_compiler_are_rejected(self):
        with tempfile.TemporaryDirectory(dir=BUILD,prefix='frontend protocol ') as name:
            work=Path(name);source=work/'source.c';source.write_text('int f(void){return 3;}\n')
            row=dict(flags=[str(CLANG)],source=str(source),output=str(work/'out.ll'),depfile=str(work/'out.d'))
            request,report=work/'request.json',work/'report.json'
            for jobs in ([row,row],[dict(row,output=str(source))],[dict(row,flags=['/usr/bin/clang'])]):
                request.write_text(json.dumps(dict(workers=2,jobs=jobs)))
                result=subprocess.run([CODEGEN,'--frontend',request,report],cwd=BUILD,capture_output=True,text=True)
                self.assertNotEqual(result.returncode,0)
                self.assertFalse(report.exists())
                self.assertEqual(source.read_text(),'int f(void){return 3;}\n')


if __name__=='__main__':
    p=argparse.ArgumentParser(add_help=False)
    p.add_argument('--build',type=Path,required=True);p.add_argument('--clang',type=Path,required=True)
    p.add_argument('--codegen',type=Path,required=True)
    a,remaining=p.parse_known_args();BUILD,CLANG,CODEGEN=a.build.resolve(),a.clang.resolve(),a.codegen.resolve()
    unittest.main(argv=[sys.argv[0],*remaining])
