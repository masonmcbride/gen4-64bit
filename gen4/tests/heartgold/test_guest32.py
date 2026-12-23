"""Run Guest32 probes in separate processes with shared tool selection and evidence logs."""
import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import statistics
import sys

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS.parent))
from run import CommandLog

ROOT = TESTS.parents[1] / 'heartgold'
sys.path[:0] = [str(ROOT.parent / "common/overlays"), str(ROOT.parent / "common/compiler"), str(ROOT / "compiler"), str(ROOT / "compiler/guest32")]
game = ROOT.parents[1] / "upstream/pokeheartgold"


SANITIZERS = ['-fsanitize=address,undefined', '-fno-sanitize-recover=all']
INCLUDES = ['-I' + str(ROOT.parent / 'common'), '-I' + str(ROOT)]
RUNTIME = ROOT.parent / 'common/guest32/guest32.c'
ARM = ['-target', 'armv5-apple-darwin', '-ffreestanding']
RAW_IR = ['-Xclang', '-disable-O0-optnone', '-Xclang', '-disable-llvm-passes', '-S', '-emit-llvm']


def variants():
    for level in ('O0', 'O2'):
        yield level, ['-' + level], []
        yield level + '.asan', ['-' + level, *SANITIZERS], ['--asan']


def execute(run, binary, negatives, poisoned=None):
    result = run([binary]).strip()
    for case, message in negatives.items():
        diagnostic = run([binary, case], expected=-signal.SIGABRT)
        assert message in diagnostic, diagnostic
    if poisoned:
        assert 'AddressSanitizer: use-after-poison' in run([binary, poisoned], expected=(1, -signal.SIGABRT))
    return result


def image_runs(args, out, run, units, abi, native, catalog, host, negatives, *,
               data=None, libraries=(), inspect=None, poisoned=None):
    """Exercise the same guest entry points in every native build mode."""
    llvm = args.llvm_bin
    options = ['--abi', abi, '--native-ir', native, '--image', catalog, '--guest-externals', '--prefix', 'guest32_']

    def check(run, tag, flags, instrumentation):
        compiler = [llvm / 'clang', *flags]
        objects = []
        for name, ir, roots in units:
            lowered = out / f'{name}.{tag}.ll'
            run([args.lowerer, ir, lowered, *options, *roots, *instrumentation])
            run([llvm / 'opt', '-passes=verify', '-disable-output', lowered])
            obj = lowered.with_suffix('.o')
            run([*compiler, '-c', lowered, '-o', obj])
            objects.append(obj)
            if inspect:
                inspect(run, name, lowered, obj)
        if data is None:
            objects.insert(0, RUNTIME)
        else:
            for name, source in data:
                obj = out / f'{name}.{tag}.o'
                run([*compiler, '-c', source, '-o', obj])
                objects.append(obj)
            runtime = out / f'runtime.{tag}.o'
            run([*compiler, *INCLUDES, '-c', RUNTIME, '-o', runtime])
            objects.append(runtime)
        exe = out / f'test.{tag}'
        run([*compiler, *INCLUDES, '-I' + str(out), TESTS / host, *objects, *libraries, '-Wl,-dead_strip', '-o', exe])
        return execute(run, exe, negatives, poisoned if instrumentation else None)

    return run.modes(check, variants())


def ptr(role='borrow', nullable=False, **properties):
    return dict(type='ptr', role=role, nullable=nullable, **properties)


def scalar(name):
    return dict(type=name)


def signature(native, args, result):
    return dict(native=native, args=args, result=result)


def call_results(args, out, run):
    """Execute evidenced call-result homes and pointer register recovery. MIT."""
    from guest_link import allocate_code_addresses as allocate
    from image import validate_machine_edges
    spec = json.loads((ROOT/'compiler/guest32/catalogue.json').read_text())['ovy45_registers']
    validate_machine_edges(ROOT.parents[1]/'upstream/pokeheartgold', spec)
    for edit in ('result_bytes', 'arm_result_offset', 'evidence'):
        invalid = copy.deepcopy(spec)
        edge = next(e for e in invalid['edges'] if e['mode'] == 'indirect-result')
        edge[edit] = {'result_bytes': 8, 'arm_result_offset': '0x68',
                      'evidence': '\tbl '+edge['arm_target']}[edit]
        try:
            validate_machine_edges(ROOT.parents[1]/'upstream/pokeheartgold', invalid)
        except ValueError:
            pass
        else:
            raise AssertionError('invalid ARM result-home proof accepted')
    provider = out/'provider.c'
    provider.write_text('void *gated;\nvoid fill(unsigned *out,unsigned a,unsigned b){*out=a*17+b;}\nunsigned echo(unsigned x){return x;}\n')
    caller = out/'caller.c'
    caller.write_text('extern unsigned fill(unsigned,unsigned);\nextern unsigned echo();\nextern void *gated;\nunsigned call(unsigned a,unsigned b){unsigned value=0;for(unsigned i=0;i<200000;++i)value=fill(a,b);return value;}\nunsigned gate(void){if(gated)return echo();return 0;}\n')
    descriptions = [guest_member(args, out, run, f.stem, f, sdk=False)[1] for f in (provider, caller)]
    # A separate build volume can leave only the root in the DWARF directory.
    _, rooted = guest_member(args, out, run, 'rooted', provider, '-fdebug-compilation-dir=/', sdk=False)
    assert {f['origin'] for f in rooted['functions'] if f['definition']} == {str(provider)}
    functions = {f['key']: f for d in descriptions for f in d['functions'] if f['definition']}
    addresses = allocate(functions)
    codes = [dict(f, address=addresses[key], native='fixture_'+f['name'],
                  used_flat=[True]*len(f['params'])) for key, f in functions.items()]
    edges = [dict(source=str(caller), function='call', target='fill', line=4,
                  mode='indirect-result', result_bytes=4),
             dict(source=str(caller), function='gate', target='echo', line=5,
                  mode='dominating-global', **{'global': 'gated'}, offset=0)]
    catalog = dict(codes=codes, register_edges=edges)
    image = out/'image.json'
    image.write_text(json.dumps(catalog))
    abi = out/'abi.json'
    abi.write_text(json.dumps(dict(version=1, calls={}, exports={},
                                  globals={'gated': dict(offset=0x02001000, size=4)})))
    native = out/'abi.ll'
    native.write_text('target datalayout = "e-p:64:64"\n')
    common = ['--abi', abi, '--native-ir', native, '--guest-externals']
    for mode in ('width', 'provider', 'missing-proof', 'wrong-global'):
        bad = copy.deepcopy(catalog)
        if mode == 'width':
            bad['register_edges'][0]['result_bytes'] = 8
        elif mode == 'provider':
            next(f for f in bad['codes'] if f['name'] == 'fill')['params'][0] = 'i32'
        elif mode == 'missing-proof':
            bad['register_edges'].pop(0)
        else:
            bad['register_edges'][1]['offset'] = 4
        path = out/(mode+'.json')
        path.write_text(json.dumps(bad))
        run([args.lowerer, caller.with_suffix('.ll'), out/'invalid.ll',
             *common, '--image', path], expected=1)
    for opt in ('0', '2'):
        objects = []
        for source in (provider, caller):
            lowered = source.with_suffix('.native.ll')
            run([args.lowerer, source.with_suffix('.ll'), lowered,
                 *common, '--image', image, '--asan'])
            obj = source.with_suffix('.O'+opt+'.o')
            run([args.llvm_bin/'clang', '-O'+opt, *SANITIZERS, '-c', lowered, '-o', obj])
            objects.append(obj)
        host = out/'host.c'
        host.write_text('#include "guest32/guest32.h"\n#include <assert.h>\n#include <stdint.h>\n'
                        'extern unsigned fixture_call(void*,unsigned,unsigned),fixture_gate(void*);\n'
                        'int main(void){void*r=g32_create_ds(0x02002000);assert(r);'
                        'assert(fixture_call(r,11,29)==216);'
                        'uint32_t*p=g32_resolve(r,0x02001000,4,0);'
                        '*p=0;assert(fixture_gate(r)==0);'
                        '*p=0x02001010;assert(fixture_gate(r)==*p);g32_destroy(r);}\n')
        exe = out/('execute.O'+opt)
        run([args.llvm_bin/'clang', '-O'+opt, *SANITIZERS,
             *INCLUDES, host,
             RUNTIME, *objects, '-o', exe])
        run([exe])
    print('PASS original ARM result-home proofs, rejection cases, loop reuse and pointer-word recovery at O0/O2 ASan/UBSan')


def native_flags(build, source):
    commands = json.loads((build / 'compile_commands.json').read_text())
    entry = next(row for row in commands if row['file'].endswith('/' + source))
    args = entry.get('arguments') or shlex.split(entry['command'])
    output = args.index('-o')
    del args[output:output + 2]
    return [arg for arg in args[1:] if arg not in ('-c', entry['file'])]


def callbacks(a, out, run):
    """Execute original SysTask callbacks across strict-linked native images. MIT."""
    from image import incremental_frontend_flags as flags
    from guest_link import allocate_code_addresses as allocate
    from native_overlay_link import recorded_link_tokens
    from native_image_graph import source_record
    from source_rules import image_manifest
    b, llvm = a.build, a.llvm_bin
    # Every extracted definition is compiled from its complete untouched TU.
    # Extraction bounds this executable regression; it is not full-image admission.
    specs = [
        ('main', 'src/sys_task.o', None),
        ('main', 'src/sys_task_api.o', ['SysTask_Destroy']),
        ('OVY_112', 'src/application/pokewalker/pokewalker_link.o', ['PokewalkerApp_ScrollSubBgTask']),
        ('main', 'src/screen_fade_effects.o', ['LineMask_CommitTask']),
        ('main', 'lib/MSL_C/src/msl_mem.o', ['memcpy']),
        ('main', 'src/map_object.o', ['MapObject_CallMovementUpdate']),
    ]
    manifest = image_manifest(game/'main.lsf')
    units, functions, evidence = [], {}, []
    for i, (owner, member, entries) in enumerate(specs):
        assert member in manifest[owner]['objects'], (owner, member)
        source = game/source_record(game, member)['source']
        ir, desc, sliced = [out/(str(i)+s) for s in ('.ll', '.json', '.slice.ll')]
        run([llvm/'clang', *flags(game, b), '-S', '-emit-llvm', source, '-o', ir])
        run([a.lowerer, ir, out/'unused.ll', '--diagnose', desc])
        original = json.loads(desc.read_text())
        if entries is None:
            entries = [f['name'] for f in original['functions'] if f['definition'] and f['origin'] == str(source)]
        run([llvm/'llvm-extract', '-S', '--recursive', *['--func='+n for n in entries], ir, '-o', sliced])
        run([llvm/'opt', '-S', '-passes=globaldce', sliced, '-o', sliced])
        # llvm-extract externalizes selected locals. Restore their original
        # linkage before diagnosis so source-qualified stable keys survive.
        text = sliced.read_text()
        for f in original['functions']:
            if f['definition'] and f['local']:
                text = re.sub(r'(?m)^define (?!internal)([^\n]*@'+re.escape(f['name'])+r'\()', r'define internal \1', text)
        sliced.write_text(text.replace('define internal hidden ', 'define internal '))
        run([a.lowerer, sliced, out/'unused.ll', '--diagnose', out/'slice.json'])
        selected = json.loads((out/'slice.json').read_text())
        for f in selected['functions']:
            if f['definition']:
                original_f = next(v for v in original['functions'] if v['key'] == f['key'])
                assert original_f['body_hash'] == f['body_hash']
                f['address_taken'] = original_f['address_taken']
                functions[f['key']] = dict(f, owner=owner)
        units.append((i, owner, sliced))
        evidence.append(dict(owner=owner, member=member, source=str(source), sha256=hashlib.sha256(source.read_bytes()).hexdigest(), entries=entries))

    # Reuse an existing execution catalog when present, including this test's
    # own pinned plan. A fresh configured build needs no prior closure outputs.
    previous = []
    for path in (out/'catalog.json', b/'provider-closure170/catalog.json', b/'guest32-shared/shared.json'):
        if path.is_file():
            previous = json.loads(path.read_text())['codes']
            break
    ids = allocate(functions, [f for f in previous if f['address']])
    callbacks = ('PokewalkerApp_ScrollSubBgTask', 'LineMask_CommitTask')
    codes = []
    for k, f in functions.items():
        native = 'guest32_'+f['name'] if not f['local'] else 'guest32_local_'+hashlib.sha256(k.encode()).hexdigest()[:16]
        c = dict(f, address=ids[k], native=native, executable=True, address_taken=f['name'] in callbacks)
        if c['address_taken']:
            assert f['address_taken'], 'callback identity lacks original address-taken evidence'
        if f['owner'] == 'OVY_112':
            c['overlay_owner'] = 112
        codes.append(c)
    catalog = out/'catalog.json'
    catalog.write_text(json.dumps(dict(codes=codes), indent=2)+'\n')
    byname = {f['name']:f for f in codes}
    abi, native = out/'abi.json', out/'abi.ll'
    abi.write_text(json.dumps(dict(version=1, calls={}, exports={}, globals={})))
    native.write_text('target datalayout = "e-p:64:64"\n')

    # Obtain all byte observations from authoritative original ARM32 declarations.
    probe = out/'layout.c'
    probe.write_text('''#include "sys_task.h"
#include "application/pokewalker/pokewalker_app.h"
#include "screen_fade_effects.h"
#include "map_object.h"
#define O(T,f) __builtin_offsetof(T,f)
const unsigned layout[]={sizeof(SysTask),sizeof(SysTaskQueue),O(SysTask,func),O(SysTask,data),O(SysTaskQueue,activeCount),sizeof(PokewalkerApp),O(PokewalkerApp,subBgScrollX),sizeof(LineMaskWindow),O(LineMaskWindow,latched),sizeof(((LineMaskWindow*)0)->lines),sizeof(LocalMapObject),O(LocalMapObject,movementUpdate)};
''')
    run([llvm/'clang', *flags(game, b), '-S', '-emit-llvm', probe, '-o', out/'layout.ll'])
    line = next(s for s in (out/'layout.ll').read_text().splitlines() if s.startswith('@layout ='))
    layout = list(map(int, re.findall(r'i32 (\d+)', line)))
    assert len(layout) == 12 and layout[0] == 28 and layout[2] == 20
    (out/'layout.json').write_text(json.dumps(layout))
    define = '\n'.join('#define '+n+' '+str(v) for n,v in zip(('TASK_SIZE','QUEUE_SIZE','FUNC','DATA','ACTIVE','APP_SIZE','SCROLL','WINDOW_SIZE','LATCHED','LINES','OBJECT_SIZE','MOVEMENT'),layout))
    host = out/'host.c'
    host.write_text('''#include <nitro.h>
#include "guest32/guest32.h"
#include "overlays/overlay_native.h"
#include <assert.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>
'''+define+'''
extern uint32_t guest32_SysTaskQueue_GetArenaSize(void*,uint32_t);
extern uint32_t guest32_SysTaskQueue_PlacementNew(void*,uint32_t,uint32_t);
extern uint32_t guest32_SysTaskQueue_InsertTask(void*,uint32_t,uint32_t,uint32_t,uint32_t);
extern void guest32_SysTaskQueue_RunTasks(void*,uint32_t);
extern void guest32_MapObject_CallMovementUpdate(void*,uint32_t);
extern void guest32_PokewalkerApp_ScrollSubBgTask(void*,uint32_t,uint32_t);
static void *ram;
static uint32_t alloc(unsigned n){void *p=g32_allocate(ram,n,4);assert(p);assert((uintptr_t)p>UINT32_MAX);return g32_encode(ram,p,n,0);}
static void put32(uint32_t p,uint32_t v){memcpy(g32_resolve(ram,p,4,0),&v,4);}
static unsigned get16(uint32_t p){uint16_t v;memcpy(&v,g32_resolve(ram,p,2,0),2);return v;}
static void rejected(uint32_t q,uint32_t object,int wrong){pid_t p=fork();assert(p>=0);if(!p){if(wrong==2)g32_check_code_image(ram,CROSS_ID,112,guest32_SysTaskQueue_RunTasks);else if(wrong)guest32_MapObject_CallMovementUpdate(ram,object);else guest32_SysTaskQueue_RunTasks(ram,q);_exit(0);}int s;assert(waitpid(p,&s,0)==p);assert(WIFSIGNALED(s)&&WTERMSIG(s)==SIGABRT);}
int main(void){
ram=g32_create_ds(G32_MAIN_RAM_BASE+0x10000);assert(ram);
HG_OverlayImage *image=HG_InspectOverlayImage(guest32_PokewalkerApp_ScrollSubBgTask);assert(image);assert(HG_BindOverlayID(112,image));assert(!HG_OverlayIsResident(image));
FSOverlayInfo info={0};info.header.id=112;info.target=MI_PROCESSOR_ARM9;
uint32_t size=guest32_SysTaskQueue_GetArenaSize(ram,2);assert(size==QUEUE_SIZE+2*(TASK_SIZE+4));
uint32_t q=alloc(size);assert(guest32_SysTaskQueue_PlacementNew(ram,2,q)==q);
uint32_t app=alloc(APP_SIZE),object=alloc(OBJECT_SIZE);
uint32_t task=guest32_SysTaskQueue_InsertTask(ram,q,CROSS_ID,app,2);assert(task);assert(get16(q+ACTIVE)==1);
uint32_t word;memcpy(&word,g32_resolve(ram,task+FUNC,4,0),4);assert(word==CROSS_ID);
memcpy(&word,g32_resolve(ram,task+DATA,4,0),4);assert(word==app);
rejected(q,object,0); /* bound but not loaded */
assert(FS_LoadOverlayImage(&info));assert(HG_OverlayIsResident(image));FS_StartOverlay(&info);
assert(HG_OverlayOwnsAddress(image,guest32_PokewalkerApp_ScrollSubBgTask));assert(!HG_OverlayOwnsAddress(image,guest32_SysTaskQueue_RunTasks));rejected(q,object,2);
/* Wrong caller signature supplies only one guest argument. */
put32(object+MOVEMENT,CROSS_ID);rejected(q,object,1);
put32(task+FUNC,0x12345678);rejected(q,object,0);
put32(task+FUNC,0x02001234);rejected(q,object,0); /* original ARM PC is not a synthetic ID */
put32(task+FUNC,0);guest32_SysTaskQueue_RunTasks(ram,q);assert(get16(app+SCROLL)==0); /* original queue skips null */
put32(task+FUNC,CROSS_ID);
for(unsigned i=1;i<=17;i++){guest32_SysTaskQueue_RunTasks(ram,q);assert(get16(app+SCROLL)==(i<17?i*16:256));assert(get16(q+ACTIVE)==(i<17));}
for(unsigned i=0;i<APP_SIZE;i++)if(i!=SCROLL&&i!=SCROLL+1)assert(!*(unsigned char*)g32_resolve(ram,app+i,1,0));
assert(get16(task+FUNC)==0);guest32_SysTaskQueue_RunTasks(ram,q);assert(get16(app+SCROLL)==256);
task=guest32_SysTaskQueue_InsertTask(ram,q,CROSS_ID,app,2);assert(task);assert(FS_UnloadOverlayImage(&info));assert(!HG_OverlayIsResident(image));rejected(q,object,0);
assert(FS_LoadOverlayImage(&info));FS_StartOverlay(&info);guest32_SysTaskQueue_RunTasks(ram,q);assert(!get16(q+ACTIVE));
assert(FS_UnloadOverlayImage(&info));assert(HG_ReleaseOverlayImage(image));rejected(q,object,0); /* empty queue remains valid */
/* Original main-image LineMask callback copies both windows and destroys itself. */
uint32_t windows=alloc(2*WINDOW_SIZE);unsigned char expected[2*WINDOW_SIZE];
memset(expected,0,sizeof expected);
for(unsigned w=0;w<2;w++)for(unsigned i=0;i<LINES;i++){unsigned char v=(i*13+w*71)&255;*(unsigned char*)g32_resolve(ram,windows+w*WINDOW_SIZE+i,1,0)=v;expected[w*WINDOW_SIZE+i]=expected[w*WINDOW_SIZE+LATCHED+i]=v;}
task=guest32_SysTaskQueue_InsertTask(ram,q,LOCAL_ID,windows,2);assert(task);
guest32_SysTaskQueue_RunTasks(ram,q);assert(!get16(q+ACTIVE));assert(!memcmp(g32_resolve(ram,windows,sizeof expected,0),expected,sizeof expected));
g32_destroy(ram);puts("original cross-image SysTask callback/lifetime passed");return 0;}
'''.replace('CROSS_ID',str(byname['PokewalkerApp_ScrollSubBgTask']['address'])).replace('LOCAL_ID',str(byname['LineMask_CommitTask']['address'])).replace('rejected(q,object,0); /* empty queue remains valid */','guest32_SysTaskQueue_RunTasks(ram,q); /* empty queue remains valid */'))

    # SDK compile/link arguments come from the configured SDK regression.
    sdkflags = [flag for flag in native_flags(b, 'tests/test_sdk.c')
                if flag != '-DNDEBUG' and not flag.startswith('-fsanitize=')]
    link = recorded_link_tokens(b, 'test_sdk')
    libraries = link[link.index('libntr/libntr_os.a'):]
    libraries = [str(b/x) if x.endswith('.a') else x for x in libraries]

    def check(run, optimization):
        directory = out/('O'+optimization)
        directory.mkdir(exist_ok=True)
        runtime = directory/'runtime.dylib'
        run([llvm/'clang',*sdkflags,*SANITIZERS,'-dynamiclib','-O'+optimization,RUNTIME,ROOT.parent/'common/guest32/guest32_overlay.c',ROOT.parent/'common/overlays/overlay_native.c','-o',runtime])
        objs = []
        for i,owner,sliced in units:
            lowered, obj = directory/(str(i)+'.ll'),directory/(str(i)+'.o')
            run([a.lowerer,sliced,lowered,'--abi',abi,'--native-ir',native,'--image',catalog,'--guest-externals','--prefix','guest32_',*(['--asan'] if owner == 'main' else [])])
            run([llvm/'opt','-passes=verify','-disable-output',lowered])
            run([llvm/'clang','-O'+optimization,*(SANITIZERS if owner == 'main' else []),'-c',lowered,'-o',obj])
            objs.append(obj)
        # A temporary interface is backed by exact compiled resident exports;
        # final dyld execution must resolve the cyclic original call graph.
        resident,overlay = directory/'resident.dylib',directory/'overlay112.dylib'
        names = []
        for obj in [o for i,o in enumerate(objs) if i != 2]:
            names += re.findall(r'\b(_\w+)$',run([llvm/'llvm-nm','--defined-only','--extern-only',obj]),re.M)
        tbd = directory/'resident.tbd'
        tbd.write_text('--- !tapi-tbd\ntbd-version: 4\ntargets: [ arm64-macos ]\ninstall-name: '+str(resident)+'\nexports:\n  - targets: [ arm64-macos ]\n    symbols: [ '+', '.join(sorted(set(names)))+' ]\n...\n')
        run([llvm/'clang','-dynamiclib',objs[2],tbd,runtime,'-o',overlay])
        run([llvm/'clang',*SANITIZERS,'-dynamiclib',*[o for i,o in enumerate(objs) if i != 2],overlay,runtime,'-o',resident])
        run([sys.executable,ROOT.parent/'common/overlays/native_overlay_link.py', "--task", 'native_overlay_preflight','--otool','/usr/bin/otool',overlay])
        assert '___asan_report_' in run([llvm/'llvm-nm','--undefined-only',objs[0]])
        assert '___asan_report_' not in run([llvm/'llvm-nm','--undefined-only',objs[2]])
        exe = directory/'callbacks'
        run([llvm/'clang',*sdkflags,*INCLUDES,host,resident,overlay,runtime,*libraries,'-lc++','-fsanitize=address,undefined','-Wl,-dead_strip','-o',exe])
        run([exe])
        # The same original callback closure can share one executable. Original
        # FS activation still gates the exact overlay entries, independent of
        # Mach-O topology; no dylib range can stand in for logical ownership.
        consolidated_host = directory/'consolidated.c'
        old = 'HG_OverlayImage *image=HG_InspectOverlayImage(guest32_PokewalkerApp_ScrollSubBgTask);'
        new = ('const void *entries[]={guest32_PokewalkerApp_ScrollSubBgTask};'
               'HG_OverlayImage *image=HG_RegisterResidentOverlay(ram,entries,1,NULL,0,NULL,NULL);')
        assert old in host.read_text()
        consolidated_host.write_text(host.read_text().replace(old, new))
        consolidated = directory/'consolidated-callbacks'
        run([llvm/'clang',*sdkflags,*INCLUDES,
             consolidated_host,*objs,RUNTIME,
             ROOT.parent/'common/guest32/guest32_overlay.c',ROOT.parent/'common/overlays/overlay_native.c',
             *libraries,'-lc++',*SANITIZERS,'-Wl,-dead_strip','-o',consolidated])
        run([consolidated])
        overlay_bindings = run(['/usr/bin/xcrun','dyld_info','-imports',overlay])
        resident_bindings = run(['/usr/bin/xcrun','dyld_info','-imports',resident])
        assert re.search(r'_guest32_SysTask_Destroy\s+\(from resident\)', overlay_bindings)
        assert re.search(r'_guest32_PokewalkerApp_ScrollSubBgTask\s+\(from overlay112\)', resident_bindings)
        return dict(optimization=optimization, executable=str(exe),
                    consolidated_executable=str(consolidated),
                    overlay_imports=run(['/usr/bin/otool', '-L', overlay]),
                    overlay_bindings=overlay_bindings, resident_bindings=resident_bindings)

    results = run.modes(check, [('0',), ('2',)])
    primitive = run([a.lowerer,units[0][2],out/'primitive.ll'],expected=1)
    assert 'indirect call' in primitive
    for invalid in (-1, 2**32, '112'):
        malformed = json.loads(catalog.read_text())
        next(c for c in malformed['codes'] if c['name'] == callbacks[0])['overlay_owner'] = invalid
        path = out/'invalid-owner.json'
        path.write_text(json.dumps(malformed))
        diagnostic = run([a.lowerer,units[0][2],out/'invalid.ll','--abi',abi,'--native-ir',native,'--image',path,'--guest-externals'],expected=1)
        assert 'invalid guest callback overlay owner' in diagnostic
    executed = ['SysTaskQueue_'+n for n in ('InitTask','InitStack','CreateTask','DeleteTask','GetArenaSize','PlacementNew','Init','RunTasks','InsertTask','InsertTaskCore')]
    executed += ['SysTask_Unlink','SysTask_Destroy','PokewalkerApp_ScrollSubBgTask','LineMask_CommitTask','memcpy','MapObject_CallMovementUpdate']
    (out/'report.json').write_text(json.dumps(dict(originals=evidence,executed=executed,layout=layout,results=results,scope='original function closure, not complete overlay112 admission',sanitizers='ASan/UBSan host/runtime; ASan original resident functions; overlay slice uninstrumented because automatic sanitizer initializers are rejected'),indent=2)+'\n')
    print('PASS original cross-image guest callback at O0/O2; real FS load/start/unload/reload')


def sdk_flags(build):
    includes = (build / 'include', game / 'include', game / 'include/library', game / 'lib/include')
    return ['-std=gnu89', '-DSDK_ARM9', '-DSDK_CODE_ARM', '-DSDK_FINALROM',
            *['-I' + str(path) for path in includes]]


def guest_member(args, out, run, name, source, *flags, sdk=True):
    """Keep ARM probes in separate modules, including the two sides of the image call."""
    ir, description = out / f'{name}.ll', out / f'{name}.json'
    options = ['-fno-builtin', *flags, *sdk_flags(args.build), '-O0', '-g'] if sdk else [*flags, '-g', '-O0']
    run([args.llvm_bin / 'clang', *ARM, *options, *RAW_IR, source, '-o', ir])
    run([args.lowerer, ir, out / 'unused.ll', '--diagnose', description])
    return ir, json.loads(description.read_text())


def ds(a, out, run):
    """Original OVY_0/OVY_38 entries sharing checked, original-addressed DS RAM."""
    from assembly import parse, raw_layout, integer
    from guest_link import anchored_sections, verified_sections, MAIN_BASE, MAIN_SIZE
    globals={};sections=[];proof=[]
    for stem,ident in [('dwc_lib_rodata',0),('dwc_lib_data',0),('dwc_lib_bss',0),('dwc_gamespy_bss',0),('http_data',38),('http_socket_bss',38)]:
        source=game/'lib/NitroDWC/asm'/(stem+'.s')
        raw,labels,refs=raw_layout(parse(source));placement=anchored_sections(raw,labels,ident)
        # An unanchored section must stay unknown, never inherit a neighbour.
        if stem=='http_data':assert '.data' not in placement
        historical=json.loads((ROOT/'compiler/guest32/catalogue.json').read_text())['original_data_layouts'].get(str(source.relative_to(game)))
        if historical:placement.update(verified_sections(raw,labels,refs,historical))
        for section,meta in placement.items():
            for name,(s,off) in labels.items():
                if s==section:globals[name]=dict(offset=meta['address']+off,size=len(raw[s])-off)
            proof.append(dict(source=str(source.relative_to(game)),section=section,**meta))
            sections.append((meta['address'],raw[section],[(off,expr,width) for (s,off),(expr,width) in refs.items() if s==section]))
    # Prove disagreement is rejected independently of the original source data.
    try:anchored_sections({'.bss':bytes(16)},{'ov00_02000000':('.bss',0),'ov00_02000008':('.bss',4)},0)
    except ValueError:pass
    else:raise AssertionError('inconsistent anchors accepted')
    units=[];codes={}
    entries={'gt_socket':['gt2Listen'],'gt_connection':['gti2Listen'],
             'http_engine_init':['NdEngine_Base64Encode','NdEngine_Base64Decode']}
    for stem,roots in entries.items():
        ir, data = guest_member(a, out, run, stem, game / f'lib/NitroDWC/src/{stem}.c',
                                '-fsigned-char', '-fno-short-enums')
        for f in data['functions']:
            old=codes.get(f['key'])
            if old and (old['definition'] or not f['definition']):continue
            f=copy.deepcopy(f);f.update(native='guest32_'+f['name'],used_flat=[True]*len(f['params']),coalesce=False,address_taken=False)
            codes[f['key']]=f
        for g in data['globals']:
            if not g['definition']:continue
            m=re.fullmatch('ov38_([0-9A-Fa-f]{8})',g['name'])
            assert m,('unverified original C address',g)
            globals[g['name']]=dict(offset=int(m[1],16),size=g['size'])
        units.append((stem, ir, [arg for entry in roots for arg in ('--entry', entry)]))
    spec=json.loads((ROOT/'compiler/guest32/catalogue.json').read_text())['ovy0_registers']
    import hashlib
    for relative,digest in spec['source_hashes'].items():assert hashlib.sha256((game/relative).read_bytes()).hexdigest()==digest
    edges=[dict(e,source=str(game/e['source'])) for e in spec['edges']]
    for i,f in enumerate(codes.values()):f['address']=0x10000000+i*4
    catalog=out/'image.json';catalog.write_text(json.dumps(dict(codes=list(codes.values()),register_edges=edges)))
    abi=out/'abi.json';abi.write_text(json.dumps(dict(version=1,calls={},exports={},globals=globals)))
    # Load original bytes with genuine DS data relocations. Code references are
    # deliberately excluded here: full code identity/provider admission is separate.
    known={n:v['offset'] for n,v in globals.items()}
    # This regression reserves verified data, not the unimplemented full image
    # text/residency map. Its allocator boundary is a fixture choice.
    static_end=(max(m['address']+m['size'] for m in proof)+15)&~15
    lines=['#define DS_STATIC_END '+str(static_end)+'u','static void load_original_data(void *ram){']
    loaded=[];relocations=0
    for i,(address,data,refs) in enumerate(sections):
        try:values=[(off,integer(expr,known),width) for off,expr,width in refs]
        except ValueError:continue
        lines+=['{ static const unsigned char bytes[]={'+','.join(map(str,data))+'};',
                'unsigned char *p=g32_resolve(ram,'+str(address)+','+str(len(data))+',0);memcpy(p,bytes,sizeof bytes);']
        for off,value,width in values:
            assert width==4
            lines+=['{uint32_t v='+str(value&0xffffffff)+';memcpy(p+'+str(off)+',&v,4);}']
            relocations+=1
        lines+=['}'];loaded.append(address)
    lines+=['}'];assert globals['gNdBase64Alphabet']['offset']>=MAIN_BASE
    assert relocations>0
    assert next(m['address'] for m in proof if m['source'].endswith('http_data.s') and m['section']=='.rodata') in loaded
    (out/'ds_expectations.h').write_text('\n'.join(lines)+'\n')
    native=out/'native.ll';native.write_text('target datalayout = "e-p:64:64"\n')
    negatives = dict.fromkeys(('below', 'above', 'overflow', 'foreign', 'null', 'freed', 'frame'), 'guest32 memory:')
    results = image_runs(a, out, run, units, abi, native, catalog, 'guest32_ds_host.c', negatives,
                         poisoned='asan-freed')
    (out/'results.json').write_text(json.dumps(dict(results=results,placement=proof,loaded_sections=loaded,relocations=relocations,
        scope='selected original entries; not full images, overlay lifecycle, or missing-provider admission'),indent=2)+'\n')
    print('\n'.join(results))


def check_argument_liveness():
    from guest_link import argument_liveness
    def function(params, uses=None):
        return dict(params=params,definition=uses is not None,argument_uses=uses or [])
    def use(observed=False, *dependencies):
        return dict(observed=observed,dependencies=[dict(function=f,argument=i) for f,i in dependencies])
    functions={
        'dead_a':function(['i32'],[use(False,('dead_b',0))]),
        'dead_b':function(['i32'],[use(False,('dead_a',0))]),
        'live_a':function(['i32'],[use(False,('live_b',0))]),
        'live_b':function(['i32'],[use(False,('observed',0))]),
        'observed':function(['i32'],[use(True)]),
        'unknown':function(['ptr'],[use(False,('absent',0))]),
        'declaration':function(['i32']),
        'decl_caller':function(['i32'],[use(False,('declaration',0))]),
        'missing_index':function(['i32'],[use(False,('observed',1))]),
        'arrays':function([dict(array=2,element=dict(array=3,element='i16')),
                           dict(array=0,element='i32'),'ptr'],[use(True),use(True),use()]),
    }
    # Long reverse chains used to require one whole graph scan per edge.
    chain={str(i):function(['i32'],[use(i==3999,*([(str(i+1),0)] if i<3999 else []))])
           for i in range(4000)}
    assert all(slots==[True] for slots in argument_liveness(chain).values())
    expected={name:[True] for name in ('live_a','live_b','observed','unknown','declaration','decl_caller')}
    expected.update(dead_a=[False],dead_b=[False],missing_index=[False],arrays=[True]*6+[False])
    snapshot=copy.deepcopy(functions)
    assert argument_liveness(functions)==expected
    assert argument_liveness(dict(reversed(list(functions.items()))))==expected
    assert functions==snapshot, 'liveness analysis mutated original descriptions'


def image(a, out, run):
    """Executable whole-image mechanisms and original-function regressions."""
    from assembly import header_constants, parse, raw_layout, integer
    check_argument_liveness()
    header = out / 'assembly-constants.h'
    header.write_text('#define START 8\n#define END (START + STRIDE)\n#define MASK (END << 2)\n')
    assert header_constants({'MASK'}, [header], {'STRIDE': 3}) == {'MASK': 44}
    for definitions, reason in [('#define A B\n#define B A\n', 'cyclic'),
                                ('#define A 7\n#define A 8\n', 'conflicting')]:
        header.write_text(definitions)
        try:
            header_constants({'A'}, [header], {})
        except ValueError as error:
            assert reason in str(error)
        else:
            raise AssertionError('accepted ' + reason + ' assembly constant')
    build, image, tool = a.build, a.image_dir, a.lowerer
    llvm, clang = a.llvm_bin, a.llvm_bin / 'clang'
    if not (image/'coverage.json').exists():
        run([sys.executable,'-B',ROOT/'compiler/guest32/image.py','--build',build,'--out',image,
             '--llvm-bin',llvm,'--lowerer',tool,'--report-only'])
    coverage=json.loads((image/'coverage.json').read_text());original=json.loads((image/'image.json').read_text())
    assert coverage['summary']['c_total']==42 and coverage['summary']['data_total']==4
    # Independent raw source snapshots, with only original relocation equations.
    placements=original['assembly_globals'];known={k:v['offset'] for k,v in placements.items()}
    known.update({k:v['offset'] for k,v in original['c_globals'].items() if '|' not in k})
    known.update({f['name']:f['address'] for f in original['codes'] if not f['local']})
    header=['#define STATIC_END '+str(original['static_end']),
            '#define RNG_ADDRESS '+str(original['c_globals']['ov00_0221A76C']['offset']),
            '#define WEIGHTS_ADDRESS '+str(placements['gDwcServerPickWeights']['offset'])]
    loader=[];index=0
    for member in coverage['members']:
        if member['kind']!='assembly':continue
        raw,labels,refs=raw_layout(parse(game/member['source']))
        for section,data in raw.items():
            expected=bytearray(data)
            for (s,offset),(expr,width) in refs.items():
                if s==section:expected[offset:offset+width]=(integer(expr,known)&((1<<(width*8))-1)).to_bytes(width,'little')
            first=next((name,off) for name,(s,off) in labels.items() if s==section)
            base=placements[first[0]]['offset']-first[1]
            name='guest32_data_'+str(index)
            header+=['extern void '+name+'_load(void*);',
                     'static const unsigned char expected_'+str(index)+'[]={'+','.join(map(str,expected))+'};']
            loader+= [name+'_load(ram);CHECK(!memcmp((unsigned char*)ram+'+str(base)+',expected_'+str(index)+','+str(len(expected))+'));']
            index+=1
    header+=['static void load_and_check_data(void *ram){'+''.join(loader)+'}']
    (out/'image_expectations.h').write_text('\n'.join(header)+'\n')
    native_ir=out/'native.ll'
    run([clang,'-O0',*INCLUDES,'-I'+str(out),'-S','-emit-llvm',
         TESTS/'guest32_image.c','-o',native_ir])
    inputs = {name: guest_member(a, out, run, name, TESTS / 'guest32_image.c', '-DIMAGE_' + name.upper())
              for name in ('left', 'right', 'setup')}
    catalog=copy.deepcopy(original)
    # The closed regression has its own callback set. Original image IDs remain
    # unchanged, but unrelated callback targets are not imported into this test.
    for f in catalog['codes']:f['address_taken']=False
    by_key={f['key']:f for f in catalog['codes']}
    address=max(f['address'] for f in catalog['codes'])+4
    for ir,desc in inputs.values():
        for f in desc['functions']:
            previous=by_key.get(f['key'])
            # Match production catalog selection: a declaration must not mask
            # the actual definition's parameter/register contract.
            if previous and (previous['definition'] or not f['definition']):continue
            f=copy.deepcopy(f)
            f['address']=previous['address'] if previous else address
            if not previous:address+=4
            f['used_flat']=[True]*len(f['params']);f['coalesce']=False
            f['native']='guest32_'+f['name']
            if f['local']:f['native']='guest32_local_'+hashlib.sha256(f['key'].encode()).hexdigest()[:16]+'_'+f['name']
            if previous:
                previous.clear();previous.update(f)
                by_key[f['key']]=previous
            else:
                by_key[f['key']]=f;catalog['codes'].append(f)
    for f in catalog['codes']:
        if f['name']=='LiveIn':f['params']=['i32'];f['used_flat']=[True]
    for ir,desc in inputs.values():
        for call in desc['calls']:
            if call['function'] in ('Carry','LiveIn') and call['target']=='Consumer':
                catalog['register_edges'].append(dict(source=call['source'],function=call['function'],line=call['line'],target='Consumer',
                    mode='previous-result' if call['function']=='Carry' else 'live-in',previous='Producer' if call['function']=='Carry' else ''))
    catalog_path=out/'image.json';catalog_path.write_text(json.dumps(catalog,indent=2)+'\n')
    calls={
        'Observe':signature('observe',[ptr(bytes=16),scalar('i32')],scalar('i32')),
        'HostTouch':signature('host_touch',[ptr(bytes=4),scalar('i32')],ptr('alias',bytes=4,argument=0)),
        'ServerBrowserCount':signature('browser_count',[ptr(bytes=0)],scalar('i32')),
        'ServerBrowserGetServer':signature('browser_server',[ptr(bytes=0),scalar('i32')],ptr('alias',bytes=4,argument=0)),
        'SBServerGetIntValueA':signature('browser_get',[ptr(bytes=4),ptr(bytes=0),scalar('i32')],scalar('i32')),
        'SBServerAddIntKeyValue':signature('browser_add',[ptr(bytes=4),ptr(bytes=0),scalar('i32')],scalar('void')),
        'ServerBrowserSortA':signature('browser_sort',[ptr(bytes=0),scalar('i32'),ptr(bytes=0),scalar('i32')],scalar('void')),
        'OS_GetTick':signature('native_tick',[],scalar('i64')),
        'OS_GetMacAddress':signature('native_mac',[ptr(bytes=6)],scalar('void')),
    }
    globals=dict(original['assembly_globals']);globals.update({k:v for k,v in original['c_globals'].items() if '|' not in k})
    abi=out/'abi.json';abi.write_text(json.dumps(dict(version=1,calls=calls,exports={},globals=globals),indent=2)+'\n')
    selected=[
        ('left',inputs['left'][0],[]),('right',inputs['right'][0],[]),
        ('setup',inputs['setup'][0],['--entry','WorkSize','--entry','SetupWork']),
        ('pick',image/'lib/NitroDWC/src/match_browse.o/guest.ll',['--entry','DWCi_PickRandomServer']),
        ('work',image/'lib/NitroDWC/src/transport.o/guest.ll',['--entry','DWCi_GetMatchWork']),
        ('listen',image/'lib/NitroDWC/src/gt_socket.o/guest.ll',['--entry','gt2Listen']),
        ('listen_impl',image/'lib/NitroDWC/src/gt_connection.o/guest.ll',['--entry','gti2Listen']),
        ('random',image/'lib/NitroDWC/src/net_common.o/guest.ll',['--entry','DWCi_GetRandom']),
    ]
    def inspect(run, name, lowered, obj):
        asm = run([llvm / 'llvm-objdump', '-dr', obj])
        obj.with_suffix('.asm').write_text(asm)
        if name == 'pick':
            assert '_g32_stack_alloc' in asm and '_g32_frame_leave' in asm
        if name == 'left':
            body = lowered.read_text().split('@guest32_Scalar(')[1].split('\n}')[0]
            assert 'g32_frame_enter' not in body

    data = [(Path(m['object']).stem, image / m['object'] / 'data.c')
            for m in coverage['members'] if m['kind'] == 'assembly']
    frameworks = ['Metal', 'Foundation', 'AppKit', 'QuartzCore', 'AudioToolbox']
    libraries = [build / f'libntr/libntr_{name}.a' for name in ('os', 'mi', 'sim_state')]
    libraries.extend(build / f'lib{name}.a' for name in ('native_host', 'hg_g3_metal', 'hg_desktop'))
    libraries.extend(['-lc++', *(arg for name in frameworks for arg in ('-framework', name))])
    negatives = dict(wrong='incompatible indirect signature', escape='escaped pointer', stale='unmapped, freed')
    results = image_runs(a, out, run, selected, abi, native_ir, catalog_path, 'guest32_image.c', negatives,
                         data=data, libraries=libraries, inspect=inspect)
    # Replacing a provider list must also remove former members.
    from guest_link import write_archive
    archive = out / 'selection.a'
    parts = [out / f'{name}.O2.o' for name, _ in data]
    for selected_parts in (parts, parts[:2]):
        write_archive(llvm / 'llvm-ar', archive, selected_parts, run=run)
    assert run([llvm / 'llvm-ar', 't', archive]).splitlines() == [p.name for p in parts[:2]]
    # Discovery of a source definition does not authorize executing an
    # unadmitted provider. Keep the coordinate but reject it at dispatch.
    unavailable=copy.deepcopy(catalog)
    secret=next(f for f in unavailable['codes'] if f['name']=='secret')
    secret['executable']=False
    disabled=out/'unavailable.json';disabled.write_text(json.dumps(unavailable))
    ir,desc=inputs['right']
    lowered=out/'unavailable.ll'
    run([tool,ir,lowered,'--abi',abi,'--native-ir',native_ir,'--image',disabled,'--guest-externals','--prefix','guest32_','--entry','Invoke'])
    assert '@'+secret['native']+'(' not in lowered.read_text(),'unavailable definition synthesized an import'
    host=out/'unavailable.c';host.write_text('#include "guest32/guest32.h"\n#include <stdint.h>\nextern unsigned guest32_Invoke(void*,unsigned,unsigned,unsigned);\nvoid *host_touch(void *ram,void *p,unsigned n){(void)ram;*(unsigned*)p+=n;return p;}\nint main(void){void *ram=g32_create(65536,4096);unsigned *p=g32_allocate(ram,8,4);p[0]='+str(secret['address'])+';p[1]=7;unsigned a=g32_encode(ram,p,8,0);return guest32_Invoke(ram,a,a+4,1);}')
    exe=out/'unavailable'
    run([clang,*INCLUDES,host,lowered,RUNTIME,'-o',exe])
    diagnostic=run([exe], expected=-signal.SIGABRT);assert 'unknown identity' in diagnostic,diagnostic
    (out/'results.json').write_text(json.dumps(dict(results=results,complete_image=coverage['summary']['complete_compilation'],
        fixture_scope='controlled browser input/event boundaries; genuine original random/work providers; all four original assembly snapshots'),indent=2)+'\n')
    print('\n'.join(results))


def bridge(a, out, run):
    """Typed call/lifetime regression against the full original OVY_0 translation unit."""
    build = a.build
    os.chdir(build)
    bindir, clang = a.llvm_bin, a.llvm_bin / 'clang'
    original=game/'lib/NitroDWC/src/match_browse.c'
    ir=a.original_ir.resolve() if a.original_ir else out/'match_browse.ll'
    if not a.original_ir:
        run([clang, *ARM, '-fno-builtin', '-fsigned-char', '-fno-short-enums', *sdk_flags(build),
             '-I' + str(game / 'lib/NitroSDK/include'), '-O0', *RAW_IR, original, '-o', ir])
    bridge_source = TESTS / 'guest32_bridge.c'
    guest_ir = out / 'regression.ll'
    run([clang, *ARM, '-fno-builtin', '-O0', *RAW_IR, bridge_source, '-o', guest_ir])
    native_irs=[]
    providers = {'dwc': ROOT.parent / 'common/guest32/bridges.c', 'services': bridge_source}
    def native_input(source):
        if source == providers['dwc']:
            return ['-DHG_BRIDGE_DWC', source]
        return ['-DBRIDGE_SERVICES', source] if source == bridge_source else [source]

    for stem, source in providers.items():
        dest=out/(stem+'.native.ll')
        run([clang, *INCLUDES, '-O0', '-S', '-emit-llvm', *native_input(source), '-o', dest])
        native_irs.append(dest)
    native_ir=out/'native.ll'
    run([bindir/'llvm-link','-S',*native_irs,'-o',native_ir])
    contract=json.loads((ROOT/'compiler/guest32/catalogue.json').read_text())['dwc_abi']
    extra={
        'HostAlias':signature('test_alias',[ptr(nullable=True,bytes=0),scalar('i32')],ptr('alias',True,bytes=0,argument=0)),
        'HostReenter':signature('test_reenter',[ptr(bytes=64),scalar('i32')],ptr('alias',bytes=4,argument=0)),
        'HostMixed':signature('test_mixed',[scalar('i32'),ptr(bytes=4),scalar('i64'),scalar('f32'),scalar('f64')],scalar('i64')),
        'HostUpdate':signature('test_update',[ptr(bytes=64),scalar('i32'),scalar('i64')],scalar('void')),
        'HostForeign':signature('test_foreign',[ptr(bytes=0)],ptr('alias',bytes=0,argument=0)),
        'HostNoFree':signature('test_no_free',[ptr('consume',bytes=0)],scalar('void')),
        'HostOldOwned':signature('test_old_owned',[ptr(bytes=0)],ptr('owned',bytes=0)),
        'HostWrongAlias':signature('test_wrong_alias',[ptr(bytes=0),ptr(bytes=0)],ptr('alias',bytes=0,argument=0)),
        'HostFloat32':signature('test_float32',[scalar('f32')],scalar('f32')),
        'HostFloat64':signature('test_float64',[scalar('f64')],scalar('f64')),
    }
    test_contract=copy.deepcopy(contract);test_contract['calls'].update(extra)
    test_contract['exports']['GuestCallback']=signature('GuestCallbackHost',[ptr(bytes=64),scalar('i32'),scalar('i64')],ptr('alias',bytes=4,argument=0))
    abi=out/'test-abi.json';abi.write_text(json.dumps(test_contract,indent=2)+'\n')
    base_abi=build/'guest32-abi/dwc.json'
    common=['--native-ir',native_ir,'--prefix','guest32_']
    roots=['--entry','DWCi_GetNewMatchKeyID','--entry','DWCi_ClearMatchKeys']
    # Full-member admission is mandatory for game providers; preserve its exact
    # failure separately from the deliberately bounded executable function test.
    full=run([a.lowerer,ir,out/'complete-member.ll','--abi',base_abi,*common],expected=1)
    (out/'complete-member.blocker.txt').write_text(full)
    # Reuse native game flags and its genuine complete original allocator object.
    flags = native_flags(build, 'soc_inet.c')
    sdk = build / 'native-sdk'
    mi_sources = [sdk / 'mi_memory.c', sdk / 'mi_clear_fast.c']
    mi_flags = native_flags(build, 'native-sdk/mi_memory.c')
    runtime_negatives = {
        'foreign':'foreign native pointer','no-free':'consume boundary did not release',
        'old-owned':'owned result is not a new live allocation',
        'wrong-alias':'result does not alias declared allocation',
        'interior-free':'release must match allocation base and size',
        'span':'unmapped, freed, or out-of-bounds guest span',
        'double-free':'unmapped, freed, or out-of-bounds guest span',
        'use-after-free':'unmapped, freed, or out-of-bounds guest span',
        'mi-load':'unaligned original memory instruction',
        'mi-store':'unaligned original memory instruction',
        'mi-width':'invalid RAM word size',
        'mi-span':'guest32 MI: requires aligned full-word span'}

    def check(run, tag, options, instrumentation):
        lowered = []
        for name, source, interface, entries in [('original', ir, base_abi, roots), ('test', guest_ir, abi, [])]:
            dest = out / f'{name}.{tag}.ll'
            run([a.lowerer, source, dest, '--abi', interface, *common, *entries, *instrumentation])
            run([bindir / 'opt', '-passes=verify', '-disable-output', dest])
            lowered.append(dest)
        text = lowered[0].read_text()
        assert 'call void @g32_dwc_free(ptr' in text and 'call void @g32_check_consumed' in text
        compiler = [clang, *flags, *INCLUDES, *options]
        objects = []
        for source in [*lowered, RUNTIME, *providers.values(),
                       *mi_sources, build / 'native/lib/NitroDWC/src/net_common.c']:
            obj = out / f'{source.name}.{tag}.o'
            cc = [clang, *mi_flags, *options] if source in mi_sources else compiler
            run([*cc, '-c', *native_input(source), '-o', obj])
            objects.append(obj)
        asm = run([bindir / 'llvm-objdump', '-dr', objects[0]])
        (out / f'original.{tag}.asm').write_text(asm)
        assert '_g32_dwc_free' in asm and '_g32_mi_clear32' in asm and 'ldr\tw' in asm
        if instrumentation:
            instrumented = out / f'instrumented.{tag}.ll'
            run([clang, options[0], '-fsanitize=address', '-S', '-emit-llvm', lowered[0], '-o', instrumented])
            assert 'call void @__asan_report_load_n' in instrumented.read_text()
        exe = out / f'test.{tag}'
        run([*compiler, bridge_source, *objects, build / 'libntr/libntr_sim_state.a',
             '-Wl,-dead_strip', '-o', exe])
        return execute(run, exe, runtime_negatives, 'asan-stale-host' if instrumentation else None)

    results = run.modes(check, variants())
    bad_contracts = {
        'guest-signature': ('DWC_Free', 'args', 1, {'type': 'i32'}),
        'native-signature': ('DWC_Free', 'native', 'g32_dwc_alloc'),
        'retention': ('DWC_Free', 'args', 1, 'role', 'retain'),
        'extent': ('MIi_CpuClear32', 'args', 1, 'bytes_arg', 9),
        'unknown-key': ('DWC_Free', 'typo', True),
    }
    for name, (*route, key, value) in bad_contracts.items():
        invalid = copy.deepcopy(contract)
        node = invalid['calls']
        for field in route:
            node = node[field]
        node[key] = value
        path = out / f'{name}.json'
        path.write_text(json.dumps(invalid))
        diagnostic=run([a.lowerer,ir,out/(name+'.rejected.ll'),'--abi',path,*common,*roots],expected=1)
        assert 'guest32: unsupported:' in diagnostic,diagnostic
    evidence=dict(results=results,original_source=str(original),original_sha256=hashlib.sha256(original.read_bytes()).hexdigest(),
                  complete_member_blocker=full,runtime_rejections=list(runtime_negatives),
                  signature_rejections=list(bad_contracts),native_allocator='complete original net_common.c object',
                  data_scope='isolated native NetAllocator test state; no complete rodata/image claim')
    (out/'results.json').write_text(json.dumps(evidence,indent=2)+'\n')
    print('\n'.join(results));print('PASS typed signatures, ownership, reentrant callbacks, runtime rejection controls')


def regression(a, out, run):
    """Compile original guest-layout C with LLVM 23 and execute the ARM64 results."""
    config = lambda *args: run([a.llvm_config, *args]).strip()
    assert config('--version').startswith('23.'), 'This compiler is tested against LLVM 23'
    bindir = Path(config('--bindir'))
    clang = bindir/'clang'
    tool = a.lowerer.resolve() if a.lowerer else out/'guest32-lower'
    if not a.lowerer:
        flags = shlex.split(config('--cxxflags', '--ldflags', '--libs', 'core', 'irreader', 'transformutils', 'analysis'))
        run([bindir/'clang++', ROOT.parent/'common/guest32/lower.cpp', '-O2', '-o', tool, *flags])
    # An interior alias must survive pointer widening and new alignment padding.
    heap = TESTS / 'typed_heap.c'
    raw, lowered = out / 'heap.arm.ll', out / 'heap.host.ll'
    run([clang, '-target', 'armv5te-none-eabi', '-ffreestanding', '-DGUEST', *RAW_IR, heap, '-o', raw])
    run([tool, raw, lowered, '--typed-state'])
    run([bindir / 'opt', '-passes=verify', '-disable-output', lowered])
    run([clang, '-O2', *INCLUDES, heap, RUNTIME, lowered, '-o', out / 'heap'])
    run([out / 'heap'])
    header = (game/'lib/include/dwc/match_internal.h').read_text()
    original = (game/'lib/NitroDWC/src/match_browse.c').read_text()
    decl = re.search(r'typedef struct MatchKeyEntry \{.*?\} MatchKeyEntry;', header, re.S)[0]
    function = re.search(r'u8 DWCi_GetNewMatchKeyID\(void\) \{.*?^\}', original, re.S|re.M)[0]
    clear_function = re.search(r'void DWCi_ClearMatchKeys\(void\) \{.*?^\}', original, re.S|re.M)[0]
    from assembly import parse, raw_layout
    _, labels, _ = raw_layout(parse(game/'lib/NitroDWC/asm/dwc_lib_bss.s'))
    assert labels['ov00_0221A950'][1]-labels['gDwcMatchKeys'][1] == 8
    assert labels['gDwcValidAidList'][1]-labels['gDwcMatchKeys'][1] == 1848
    control = out/'native-control.c'
    control.write_text('#include <stdio.h>\n#include <string.h>\n'
        'typedef unsigned char u8;typedef unsigned short u16;\n'+decl+
        '\nMatchKeyEntry gDwcMatchKeys[154];\n'+function+'''
int main(void){
 memset(gDwcMatchKeys,0xa5,sizeof gDwcMatchKeys);
 for(int i=0;i<154;i++)((u8*)gDwcMatchKeys)[i*12]=(i==1?0:1);
 unsigned id=DWCi_GetNewMatchKeyID();
 printf("BLOCKED native_stride=%zu original_function_id=%u guest_expected=101\\n",sizeof(MatchKeyEntry),id);
 return sizeof(MatchKeyEntry)!=24 || id!=0;
}
''')
    native_control = out/'native-control'
    run([clang, '-O2', control, '-o', native_control])
    control_result = run([native_control]).strip()
    assert 'BLOCKED native_stride=24 original_function_id=0' in control_result
    # Exact original declaration and complete original function; no native source
    # adaptation. The definition gives the extern array its original 154 records.
    source = out/'guest.c'
    source.write_text('typedef unsigned char u8; typedef unsigned short u16; typedef unsigned u32;\n'+decl+
        '\nMatchKeyEntry gDwcMatchKeys[154];\n'+function+'''\n
u32 typed_value(MatchKeyEntry *p, int i) { return (u32)p[i].value; }
u32 raw_value(void *p, int i) { return *(u32 *)((u8 *)p + i*12 + 8); }
void set_value(MatchKeyEntry *p, int i, void *v) { p[i].value=v; }
u32 follow_value(MatchKeyEntry *p, int i) { return *(u32 *)p[i].value; }
u32 pointer_roundtrip(void *p) { return (u32)(void *)((u32)p+31 & ~31u); }
u32 pointer_difference(MatchKeyEntry *p, MatchKeyEntry *q) { return p-q; }
u32 alias_word(void *p) { return (u32)*(void **)((u8 *)p-8); }
void socket_error(void *p, int e) { ((int *)p)[1]=e; }
u32 via_call(MatchKeyEntry *p, int i) { return typed_value(p,i); }
u32 matrix(u32 (*p)[7], int i, int j) { return p[i][j]; }
void fill_words(u32 *p, u32 n, u32 v) { for(u32 i=0;i<n;i++)p[i]=v; }
''')
    # Pure host harness: all tested record operations execute in lowered objects.
    harness = out/'harness.c'
    harness.write_text('''#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include "layout.h"
#define CHECK(x) do { if(!(x)){fprintf(stderr,"failed line %d: %s\\n",__LINE__,#x);abort();}}while(0)
extern uint8_t DWCi_GetNewMatchKeyID(void*);
extern uint32_t typed_value(void*,uint32_t,int),raw_value(void*,uint32_t,int);
extern uint32_t follow_value(void*,uint32_t,int),via_call(void*,uint32_t,int);
extern void set_value(void*,uint32_t,int,uint32_t),socket_error(void*,uint32_t,int);
extern uint32_t pointer_roundtrip(void*,uint32_t),pointer_difference(void*,uint32_t,uint32_t);
extern uint32_t alias_word(void*,uint32_t);
extern uint32_t matrix(void*,uint32_t,int,int);
extern void fill_words(void*,uint32_t,uint32_t,uint32_t);
static uint32_t read32(uint8_t*p){uint32_t v;memcpy(&v,p,4);return v;}
static void write32(uint8_t*p,uint32_t v){memcpy(p,&v,4);}
int main(int argc,char **argv){
 uint8_t *ram=calloc(1,65536),*expected=malloc(65536);CHECK(ram&&expected);
 CHECK((uintptr_t)ram>UINT32_MAX);
 if(argc>1)return typed_value(ram,65536,0); // mandatory ASan negative control
 uint32_t base=GUEST_KEYS;
 for(int hole=0;hole<=154;hole++){
  memset(ram,0xa5,65536);
  for(int i=0;i<154;i++)ram[base+i*12]=(i==hole?0:1);
  memcpy(expected,ram,65536);
  CHECK(DWCi_GetNewMatchKeyID(ram)==(hole<154?hole+100:0));
  CHECK(memcmp(expected,ram,65536)==0);
 }
 uint32_t rng=12345;
 for(int n=0;n<10000;n++){
  rng=rng*1664525u+1013904223u;int i=rng%154;uint32_t v=rng;
  memcpy(expected,ram,65536);write32(expected+base+i*12+8,v);
  set_value(ram,base,i,v);CHECK(memcmp(expected,ram,65536)==0);
  CHECK(typed_value(ram,base,i)==v);CHECK(raw_value(ram,base,i)==v);
  CHECK(via_call(ram,base,i)==v);
 }
 set_value(ram,base,153,32001);write32(ram+32001,0x11223344);
 CHECK(follow_value(ram,base,153)==0x11223344);
 CHECK(pointer_difference(ram,base+12*153,base)==153);
 CHECK(pointer_difference(ram,base,base+12*153)==(uint32_t)-153);
 CHECK(typed_value(ram,base+12,152)==typed_value(ram,base,153));
 CHECK(typed_value(ram,base+12,-1)==typed_value(ram,base,0));
 write32(ram+40000+4*(3*7+5),0xfedcba98);
 CHECK(matrix(ram,40000,3,5)==0xfedcba98);
 CHECK(pointer_roundtrip(ram,0xfffffff8)==0);
 CHECK(pointer_roundtrip(ram,32001)==32032);
 // Adjacent words: pointer bits are not native pointer halves.
 write32(ram+30000,0);write32(ram+30004,0);
 socket_error(ram,30000,7);CHECK(read32(ram+30000)==0);
 CHECK(read32(ram+30004)==7);CHECK(alias_word(ram,30008)==0);
 memcpy(expected,ram,65536);for(int i=0;i<462;i++)write32(expected+base+4*i,0x11223344);
 fill_words(ram,base,462,0x11223344);CHECK(memcmp(expected,ram,65536)==0);
 clock_t start=clock();uint32_t sum=0;
 for(int i=0;i<2000000;i++)sum+=typed_value(ram,base,i%154);
 double ns=(double)(clock()-start)/CLOCKS_PER_SEC*1e9/2000000;
 printf("PASS high_host_ram=%p original_cases=155 randomized_cases=10000 sum=%u ns_per_read=%.3f\\n",ram,sum,ns);
 free(expected);free(ram);return 0;
}
''')
    # Always elaborate before optimization: optimizing ARM IR first could introduce
    # ARM intrinsics, alias proofs or call classifications outside this subset.
    raw = out/'guest.ll'
    run([clang, '-target', 'armv5te-none-eabi', '-ffreestanding', '-fno-builtin', '-O0',
         '-fsigned-char', '-fno-short-enums', *RAW_IR, source, '-o', raw])
    lowered = out/'lowered.ll'
    layout = run([tool, raw, lowered])
    assert layout.strip() == 'gDwcMatchKeys 4096 1848', layout
    (out/'layout.h').write_text('#define GUEST_KEYS 4096\n')
    text = lowered.read_text()
    assert 'mul i32' in text and ', 12' in text
    assert 'load i32, ptr' in text and 'zext i32' in text
    assert 'getelementptr inbounds' not in text and '!tbaa' not in text
    results = []
    benchmarks = {}
    for opt in ('0', '2'):
        optimized = out/f'lowered.O{opt}.ll'
        run([bindir/'opt', f'-passes=default<O{opt}>', '-S', lowered, '-o', optimized])
        run([bindir/'opt', '-passes=verify', '-disable-output', optimized])
        obj = out/f'guest.O{opt}.o'
        run([clang, '-c', f'-O{opt}', optimized, '-o', obj])
        asm = run([bindir/'llvm-objdump', '-d', obj])
        (out/f'guest.O{opt}.asm').write_text(asm)
        assert 'ldur\tw' in asm or 'ldr\tw' in asm, asm
        if opt == '2':
            typed = asm.split('<_typed_value>:')[1].split('\n\n')[0]
            assert 'madd\tw' in typed and 'ldr\tw0, [x0, w8, uxtw]' in typed
        exe = out/f'test.O{opt}'
        run([clang, f'-O{opt}', harness, obj, '-o', exe])
        results.append(run([exe]).strip())
        samples = [float(re.search(r'ns_per_read=([0-9.]+)', run([exe]))[1]) for _ in range(5)]
        benchmarks['O'+opt] = dict(reads_per_sample=2000000, samples_ns=samples,
                                  median_ns=statistics.median(samples))
        # IR input needs explicit sanitize_address function attributes; the
        # driver's -fsanitize option alone does not instrument IR loads/stores.
        sanitized = out/'lowered.asan.ll'
        run([tool, raw, sanitized, '--asan'])
        instrumented = out/f'instrumented.O{opt}.ll'
        run([clang, f'-O{opt}', '-fsanitize=address', '-S', '-emit-llvm', sanitized, '-o', instrumented])
        asan_ir = instrumented.read_text()
        assert 'call void @__asan_report_load_n' in asan_ir
        assert 'call void @__asan_report_store_n' in asan_ir
        exe = out/f'test.O{opt}.sanitized'
        run([clang, f'-O{opt}', *SANITIZERS,
             harness, sanitized, '-o', exe])
        results.append(run([exe]).strip())
        overflow = run([exe, 'overflow'], expected=(1, -signal.SIGABRT))
        assert 'AddressSanitizer: heap-buffer-overflow' in overflow, overflow
    # Valid LLVM SSA does not require textual block order to follow dominance.
    # Exercise a forward textual reference, a loop PHI/backedge and retained
    # unreachable code without changing the input CFG or guest pointer widths.
    reordered = out/'reordered.ll'
    reordered.write_text('''target datalayout = "e-p:32:32-i64:64-n32"
define i32 @reordered(ptr %p, i32 %index) {
entry:
  br label %produce
consume:
  %q = getelementptr i32, ptr %base, i32 %index
  %value = load i32, ptr %q, align 4
  br label %loop
loop:
  %n = phi i32 [ 0, %consume ], [ %next, %step ]
  %done = icmp eq i32 %n, 3
  br i1 %done, label %exit, label %step
exit:
  ret i32 %value
step:
  %next = add i32 %n, 1
  br label %loop
produce:
  %base = getelementptr i32, ptr %p, i32 1
  br label %consume
unreachable_block:
  ret i32 99
}
''')
    run([bindir/'opt', '-passes=verify', '-disable-output', reordered])
    reordered_host = out/'reordered-host.c'
    reordered_host.write_text('''#include <assert.h>
#include <stdint.h>
#include <stdlib.h>
extern uint32_t reordered(void *,uint32_t,int);
int main(void){
 uint32_t *ram=calloc(256,4);assert(ram && (uintptr_t)ram>UINT32_MAX);
 for(unsigned i=0;i<256;i++)ram[i]=i*1234567u;
 for(int i=-32;i<32;i++)assert(reordered(ram,512,i)==ram[129+i]);
 free(ram);return 0;
}
''')
    reordered_runs = []
    for tag, flags, instrumentation in variants():
        dest = out / 'reordered-native.ll'
        run([tool, reordered, dest, *instrumentation])
        run([bindir / 'opt', '-passes=verify', '-disable-output', dest])
        assert 'unreachable_block:' in dest.read_text()
        exe = out / f'reordered.{tag}'
        run([clang, *flags, reordered_host, dest, '-o', exe])
        run([exe])
        reordered_runs.append(exe.name)
    negatives = {
        'escaped_stack': 'void sink(int*);void f(void){int x=1;sink(&x);}',
        'indirect_call': 'int f(int(*p)(int)){return p(1);}',
        'volatile': 'int f(volatile int*p){return *p;}',
        'initializer': 'int x=3;int f(void){return x;}',
        'external_global': 'extern int x;int f(void){return x;}',
    }
    for name, code in negatives.items():
        c = out/f'{name}.c'; c.write_text(code)
        ir = out/f'{name}.ll'
        run([clang, '-target', 'armv5te-none-eabi', '-O0', '-S', '-emit-llvm', c, '-o', ir])
        dest = out/f'{name}.rejected.ll'
        if dest.exists(): dest.unlink()
        diagnostic = run([tool, ir, dest], expected=1)
        assert 'guest32: unsupported:' in diagnostic and not dest.exists()
    # Flattening an empty aggregate must not erase its element-type gate.
    empty = out/'empty-array.ll'
    empty.write_text('target datalayout = "e-p:32:32"\n'
                     'declare void @unused([0 x ptr addrspace(1)])\n'
                     'define i32 @main(){ret i32 0}\n')
    rejected = out/'empty-array.rejected.ll'
    rejected.unlink(missing_ok=True)
    diagnostic = run([tool,empty,rejected,'--guest-externals'],expected=1)
    assert 'nondefault address space' in diagnostic and not rejected.exists()
    # Reproduce the next genuine original operation that this primitive cannot
    # yet admit. No DWC_Free or MI provider is replaced by an empty definition.
    clear_source = out/'original-clear.c'
    clear_source.write_text('typedef unsigned char u8;typedef unsigned short u16;typedef unsigned u32;\n'+decl+
        '\nMatchKeyEntry gDwcMatchKeys[154];\nvoid DWC_Free(int,void*,u32);\n'
        'void MIi_CpuClear32(u32,u32*,u32);\n'+clear_function)
    clear_ir = out/'original-clear.ll'
    run([clang, '-target', 'armv5te-none-eabi', '-O0', '-S', '-emit-llvm', clear_source, '-o', clear_ir])
    blocker = run([tool, clear_ir, out/'original-clear.rejected.ll'], expected=1)
    assert 'external/indirect call boundary: DWCi_ClearMatchKeys' in blocker
    (out/'original-clear.blocker.txt').write_text(blocker)
    evidence = dict(results=results, reordered_block_executions=reordered_runs, negative_cases=list(negatives),
                    native_negative_control=control_result,
                    benchmarks=benchmarks,
                    original_function='DWCi_GetNewMatchKeyID',
                    original_sha256=hashlib.sha256(function.encode()).hexdigest(),
                    original_clear_sha256=hashlib.sha256(clear_function.encode()).hexdigest(),
                    declaration_sha256=hashlib.sha256(decl.encode()).hexdigest())
    (out/'results.json').write_text(json.dumps(evidence, indent=2)+'\n')
    print('\n'.join(results))
    print('PASS five unsupported-feature regressions; two ASan overflow controls; exact original clear blocker')

PROBES = {
    "regression": (regression, "guest32"),
    "call_results": (call_results, "guest32-call-result-tests"),
    "callbacks": (callbacks, "guest32-callback-tests"),
    "ds": (ds, "guest32-ds-tests"),
    "image": (image, "guest32-image-tests"),
    "bridge": (bridge, "guest32-bridge"),
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=PROBES, default="regression", nargs="?")
    parser.add_argument("--llvm-config", default=shutil.which("llvm-config"))
    for flag in ("build", "llvm-bin", "lowerer", "image-dir", "original-ir"):
        parser.add_argument("--" + flag, type=lambda path: Path(path).resolve())
    args = parser.parse_args()
    if args.case == "regression":
        if not args.llvm_config:
            parser.error("LLVM 23 llvm-config required, supply --llvm-config")
        if not args.build:
            args.build = Path(os.environ.get("HEARTGOLD_TEST_BINARY_DIR", ROOT / "build")).resolve()
    elif not (args.build and args.llvm_bin and args.lowerer):
        parser.error("probe requires --build, --llvm-bin and --lowerer")
    if args.case == "image" and not args.image_dir:
        parser.error("image requires --image-dir")
    probe, name = PROBES[args.case]
    out = args.build / name
    out.mkdir(parents=True, exist_ok=True)
    run = CommandLog(20 if args.case in ("regression", "callbacks") else None)

    try:
        probe(args, out, run)
    finally:
        run.save(out / "commands.json")


if __name__ == "__main__":
    main()
