"""Run Guest32 probes in separate processes with shared tool selection and evidence logs."""
import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parents[1] / 'heartgold'
sys.path[:0] = [str(ROOT.parent / "common/compiler"), str(ROOT / "compiler"), str(ROOT / "compiler/guest32")]
game = ROOT.parents[1] / "upstream/pokeheartgold"


def call_results(args, out, run):
    """Execute evidenced call-result homes and pointer register recovery. MIT."""
    from image import original_layout_allocate as allocate
    from image import original_layout_validate_machine_edges as validate_machine_edges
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
    descriptions = []
    for source in (provider, caller):
        run([args.llvm_bin/'clang', '-target', 'armv5-apple-darwin',
             '-ffreestanding', '-g', '-O0', '-Xclang', '-disable-O0-optnone',
             '-Xclang', '-disable-llvm-passes', '-S', '-emit-llvm', source,
             '-o', source.with_suffix('.ll')])
        run([args.lowerer, source.with_suffix('.ll'), out/'unused.ll',
             '--diagnose', source.with_suffix('.json')])
        descriptions.append(json.loads(source.with_suffix('.json').read_text()))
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
             *common, '--image', path], ok=False)
    san = ['-fsanitize=address,undefined', '-fno-sanitize-recover=all']
    for opt in ('0', '2'):
        objects = []
        for source in (provider, caller):
            lowered = source.with_suffix('.native.ll')
            run([args.lowerer, source.with_suffix('.ll'), lowered,
                 *common, '--image', image, '--asan'])
            obj = source.with_suffix('.O'+opt+'.o')
            run([args.llvm_bin/'clang', '-O'+opt, *san, '-c', lowered, '-o', obj])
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
        run([args.llvm_bin/'clang', '-O'+opt, *san,
             '-I'+str(ROOT.parent/'common'),'-I'+str(ROOT), host,
             ROOT.parent/'common/guest32/guest32.c', *objects, '-o', exe])
        run([exe])
    print('PASS original ARM result-home proofs, rejection cases, loop reuse and pointer-word recovery at O0/O2 ASan/UBSan')


def callbacks(a, out, run):
    """Execute original SysTask callbacks across strict-linked native images. MIT."""
    from image import incremental_frontend_flags as flags
    from image import original_layout_allocate as allocate
    from native_image_graph import link_evidence_recorded_link_tokens as recorded_link_tokens
    from native_image_graph import parse_manifest, source_record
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
    manifest = parse_manifest(game/'main.lsf')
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
    commands = json.loads((b/'compile_commands.json').read_text())
    command = next(c['command'] for c in commands if c['file'].endswith('/tests/heartgold/test_os.c'))
    tokens = shlex.split(command)[1:]
    sdkflags = []
    i = 0
    while i < len(tokens):
        t = tokens[i]
        if t in ('-o','-c'):
            i += 2
            continue
        if t != '-DNDEBUG' and not t.startswith('-fsanitize='):
            sdkflags.append(t)
        i += 1
    link = recorded_link_tokens(b, 'test_os')
    libraries = link[link.index('libntr/libntr_os.a'):]
    libraries = [str(b/x) if x.endswith('.a') else x for x in libraries]
    results = []
    for optimization in ('0','2'):
        directory = out/('O'+optimization)
        directory.mkdir(exist_ok=True)
        runtime = directory/'runtime.dylib'
        san = ['-fsanitize=address,undefined','-fno-sanitize-recover=all']
        run([llvm/'clang',*sdkflags,*san,'-dynamiclib','-O'+optimization,ROOT.parent/'common/guest32/guest32.c',ROOT.parent/'common/guest32/guest32_overlay.c',ROOT.parent/'common/overlays/overlay_native.c','-o',runtime])
        objs = []
        for i,owner,sliced in units:
            lowered, obj = directory/(str(i)+'.ll'),directory/(str(i)+'.o')
            run([a.lowerer,sliced,lowered,'--abi',abi,'--native-ir',native,'--image',catalog,'--guest-externals','--prefix','guest32_',*(['--asan'] if owner == 'main' else [])])
            run([llvm/'opt','-passes=verify','-disable-output',lowered])
            run([llvm/'clang','-O'+optimization,*(san if owner == 'main' else []),'-c',lowered,'-o',obj])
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
        run([llvm/'clang',*san,'-dynamiclib',*[o for i,o in enumerate(objs) if i != 2],overlay,runtime,'-o',resident])
        run([sys.executable,ROOT.parent/'common/overlays/native_overlay_link.py', "--task", 'native_overlay_preflight','--otool','/usr/bin/otool',overlay])
        assert '___asan_report_' in run([llvm/'llvm-nm','--undefined-only',objs[0]])
        assert '___asan_report_' not in run([llvm/'llvm-nm','--undefined-only',objs[2]])
        exe = directory/'callbacks'
        run([llvm/'clang',*sdkflags,'-I'+str(ROOT.parent/'common'),'-I'+str(ROOT),host,resident,overlay,runtime,*libraries,'-lc++','-fsanitize=address,undefined','-Wl,-dead_strip','-o',exe])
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
        run([llvm/'clang',*sdkflags,'-I'+str(ROOT.parent/'common'),'-I'+str(ROOT),
             consolidated_host,*objs,ROOT.parent/'common/guest32/guest32.c',
             ROOT.parent/'common/guest32/guest32_overlay.c',ROOT.parent/'common/overlays/overlay_native.c',
             *libraries,'-lc++',*san,'-Wl,-dead_strip','-o',consolidated])
        run([consolidated])
        overlay_bindings = run(['/usr/bin/xcrun','dyld_info','-imports',overlay])
        resident_bindings = run(['/usr/bin/xcrun','dyld_info','-imports',resident])
        assert re.search(r'_guest32_SysTask_Destroy\s+\(from resident\)', overlay_bindings)
        assert re.search(r'_guest32_PokewalkerApp_ScrollSubBgTask\s+\(from overlay112\)', resident_bindings)
        results.append(dict(optimization=optimization, executable=str(exe),
                            consolidated_executable=str(consolidated),
                            overlay_imports=run(['/usr/bin/otool','-L',overlay]),overlay_bindings=overlay_bindings,resident_bindings=resident_bindings))
    primitive = run([a.lowerer,units[0][2],out/'primitive.ll'],ok=False)
    assert 'indirect call' in primitive
    for invalid in (-1, 2**32, '112'):
        malformed = json.loads(catalog.read_text())
        next(c for c in malformed['codes'] if c['name'] == callbacks[0])['overlay_owner'] = invalid
        path = out/'invalid-owner.json'
        path.write_text(json.dumps(malformed))
        diagnostic = run([a.lowerer,units[0][2],out/'invalid.ll','--abi',abi,'--native-ir',native,'--image',path,'--guest-externals'],ok=False)
        assert 'invalid guest callback overlay owner' in diagnostic
    executed = ['SysTaskQueue_'+n for n in ('InitTask','InitStack','CreateTask','DeleteTask','GetArenaSize','PlacementNew','Init','RunTasks','InsertTask','InsertTaskCore')]
    executed += ['SysTask_Unlink','SysTask_Destroy','PokewalkerApp_ScrollSubBgTask','LineMask_CommitTask','memcpy','MapObject_CallMovementUpdate']
    (out/'report.json').write_text(json.dumps(dict(originals=evidence,executed=executed,layout=layout,results=results,scope='original function closure, not complete overlay112 admission',sanitizers='ASan/UBSan host/runtime; ASan original resident functions; overlay slice uninstrumented because automatic sanitizer initializers are rejected'),indent=2)+'\n')
    print('PASS original cross-image guest callback at O0/O2; real FS load/start/unload/reload')


def ds(a, out, run):
    """Original OVY_0/OVY_38 entries sharing checked, original-addressed DS RAM."""
    from assembly import parse, raw_layout, integer
    from image import original_layout_anchored_sections as anchored_sections, original_layout_verified_sections as verified_sections, original_layout_MAIN_BASE as MAIN_BASE, original_layout_MAIN_SIZE as MAIN_SIZE
    build, llvm, clang = a.build, a.llvm_bin, a.llvm_bin / 'clang'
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
        source=game/'lib/NitroDWC/src'/(stem+'.c');ir=out/(stem+'.ll')
        run([clang,'-target','armv5-apple-darwin','-ffreestanding','-fno-builtin','-fsigned-char','-fno-short-enums','-std=gnu89',
             '-DSDK_ARM9','-DSDK_CODE_ARM','-DSDK_FINALROM',
             '-I'+str(build/'include'),'-I'+str(game/'include'),'-I'+str(game/'include/library'),'-I'+str(game/'lib/include'),
             '-O0','-g','-Xclang','-disable-O0-optnone','-Xclang','-disable-llvm-passes','-S','-emit-llvm',source,'-o',ir])
        desc=out/(stem+'.json');run([a.lowerer,ir,out/'unused.ll','--diagnose',desc])
        data=json.loads(desc.read_text())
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
        units.append((stem,ir,roots))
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
    results=[]
    for opt in ['0','2']:
        for sanitized in [False,True]:
            tag='O'+opt+('.asan' if sanitized else '')
            san=['-fsanitize=address,undefined','-fno-sanitize-recover=all'] if sanitized else []
            objects=[]
            for stem,ir,roots in units:
                dest=out/(stem+'.'+tag+'.ll')
                run([a.lowerer,ir,dest,'--abi',abi,'--native-ir',native,'--image',catalog,'--guest-externals',
                     '--prefix','guest32_',*[arg for entry in roots for arg in ['--entry',entry]],*(['--asan'] if sanitized else [])])
                run([llvm/'opt','-passes=verify','-disable-output',dest])
                obj=out/(stem+'.'+tag+'.o');run([clang,'-O'+opt,*san,'-c',dest,'-o',obj]);objects.append(obj)
            exe=out/('test.'+tag)
            run([clang,'-O'+opt,*san,'-I'+str(ROOT.parent/'common'),'-I'+str(ROOT),'-I'+str(out),TESTS/'guest32_ds_host.c',
                 ROOT.parent/'common/guest32/guest32.c',*objects,'-Wl,-dead_strip','-o',exe])
            results.append(run([exe]).strip())
            for mode in ['below','above','overflow','foreign','null','freed','frame']:
                diagnostic=run([exe,mode],ok=False);assert 'guest32 memory:' in diagnostic,diagnostic
            if sanitized:assert 'AddressSanitizer: use-after-poison' in run([exe,'asan-freed'],ok=False)
    (out/'results.json').write_text(json.dumps(dict(results=results,placement=proof,loaded_sections=loaded,relocations=relocations,
        scope='selected original entries; not full images, overlay lifecycle, or missing-provider admission'),indent=2)+'\n')
    print('\n'.join(results))


def check_argument_liveness():
    from image import argument_liveness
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
    from assembly import parse, raw_layout, integer
    check_argument_liveness()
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
    run([clang,'-O0','-I'+str(ROOT.parent/'common'),'-I'+str(ROOT),'-I'+str(out),'-S','-emit-llvm',
         TESTS/'guest32_image_host.c','-o',native_ir])
    inputs={}
    for stem in ['left','right','setup']:
        source=TESTS/('guest32_image_'+stem+'.c');ir=out/(stem+'.ll')
        run([clang,'-target','armv5-apple-darwin','-ffreestanding','-fno-builtin','-std=gnu89',
             '-DSDK_ARM9','-DSDK_CODE_ARM','-DSDK_FINALROM',
             '-I'+str(build/'include'),'-I'+str(game/'include'),'-I'+str(game/'include/library'),
             '-I'+str(game/'lib/include'),'-O0','-g','-Xclang','-disable-O0-optnone','-Xclang','-disable-llvm-passes',
             '-S','-emit-llvm',source,'-o',ir])
        desc=out/(stem+'.json');run([tool,ir,out/'unused.ll','--diagnose',desc])
        inputs[stem]=(ir,json.loads(desc.read_text()))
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
    ptr=lambda role='borrow',**kw:dict(type='ptr',role=role,nullable=False,**kw)
    scalar=lambda t:dict(type=t)
    signature=lambda native,args,result:dict(native=native,args=args,result=result)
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
    results=[]
    for opt in ['0','2']:
        for sanitized in [False,True]:
            tag='O'+opt+('.asan' if sanitized else '')
            san=['-fsanitize=address,undefined','-fno-sanitize-recover=all'] if sanitized else []
            objects=[]
            for name,ir,roots in selected:
                lowered=out/(name+'.'+tag+'.ll')
                run([tool,ir,lowered,'--abi',abi,'--native-ir',native_ir,'--image',catalog_path,
                     '--guest-externals','--prefix','guest32_',*roots,*(['--asan'] if sanitized else [])])
                run([llvm/'opt','-passes=verify','-disable-output',lowered])
                obj=out/(name+'.'+tag+'.o');run([clang,'-O'+opt,*san,'-c',lowered,'-o',obj]);objects.append(obj)
                asm=run([llvm/'llvm-objdump','-dr',obj]);(out/(name+'.'+tag+'.asm')).write_text(asm)
                if name=='pick':assert '_g32_stack_alloc' in asm and '_g32_frame_leave' in asm
                if name=='left':
                    text=lowered.read_text();body=text.split('@guest32_Scalar(')[1].split('\n}')[0]
                    assert 'g32_frame_enter' not in body
            for member in coverage['members']:
                if member['kind']!='assembly':continue
                obj=out/(Path(member['object']).stem+'.'+tag+'.o')
                run([clang,'-O'+opt,*san,'-c',image/member['object']/'data.c','-o',obj]);objects.append(obj)
            runtime=out/('runtime.'+tag+'.o')
            run([clang,'-O'+opt,*san,'-I'+str(ROOT.parent/'common'),'-I'+str(ROOT),'-c',ROOT.parent/'common/guest32/guest32.c','-o',runtime])
            exe=out/('test.'+tag)
            run([clang,'-O'+opt,*san,'-I'+str(ROOT.parent/'common'),'-I'+str(ROOT),'-I'+str(out),TESTS/'guest32_image_host.c',
                 *objects,runtime,build/'libntr/libntr_os.a',build/'libntr/libntr_mi.a',build/'libntr/libntr_sim_state.a',
                 build/'libnative_host.a',
                 build/'libhg_g3_metal.a',
                 build/'libhg_desktop.a',
                 '-lc++',
                 '-framework','Metal',
                 '-framework','Foundation',
                 '-framework','AppKit',
                 '-framework','QuartzCore',
                 '-framework','AudioToolbox',
                 '-Wl,-dead_strip','-o',exe])
            results.append(run([exe]).strip())
            for name,message in [('wrong','incompatible indirect signature'),('escape','escaped pointer'),('stale','unmapped, freed')]:
                diagnostic=run([exe,name],ok=False);assert message in diagnostic,diagnostic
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
    run([clang,'-I'+str(ROOT.parent/'common'),'-I'+str(ROOT),host,lowered,ROOT.parent/'common/guest32/guest32.c','-o',exe])
    diagnostic=run([exe],ok=False);assert 'unknown identity' in diagnostic,diagnostic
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
        run([clang,'-target','armv5-apple-darwin','-ffreestanding','-fno-builtin','-fsigned-char',
             '-fno-short-enums','-std=gnu89','-DSDK_ARM9','-DSDK_CODE_ARM','-DSDK_FINALROM',
             '-I'+str(build/'include'),'-I'+str(game/'include'),'-I'+str(game/'include/library'),
             '-I'+str(game/'lib/include'),'-I'+str(game/'lib/NitroSDK/include'),
             '-O0','-Xclang','-disable-O0-optnone','-Xclang','-disable-llvm-passes',
             '-S','-emit-llvm',original,'-o',ir])
    guest_ir=out/'regression.ll'
    run([clang,'-target','armv5-apple-darwin','-ffreestanding','-fno-builtin','-O0',
         '-Xclang','-disable-O0-optnone','-Xclang','-disable-llvm-passes','-S','-emit-llvm',
         TESTS/'guest32_bridge_guest.c','-o',guest_ir])
    native_irs=[]
    for stem,source in [('dwc',ROOT/'guest32/guest32_dwc.c'),('services',TESTS/'guest32_bridge_native.c')]:
        dest=out/(stem+'.native.ll')
        run([clang,'-I'+str(ROOT.parent/'common'),'-I'+str(ROOT),'-O0','-S','-emit-llvm',source,'-o',dest]);native_irs.append(dest)
    native_ir=out/'native.ll'
    run([bindir/'llvm-link','-S',*native_irs,'-o',native_ir])
    contract=json.loads((ROOT/'compiler/guest32/catalogue.json').read_text())['dwc_abi']
    ptr=lambda role='borrow',nullable=False,**kw:dict(type='ptr',role=role,nullable=nullable,**kw)
    scalar=lambda t:dict(type=t)
    def call(native,args,result):return dict(native=native,args=args,result=result)
    extra={
        'HostAlias':call('test_alias',[ptr(nullable=True,bytes=0),scalar('i32')],ptr('alias',True,bytes=0,argument=0)),
        'HostReenter':call('test_reenter',[ptr(bytes=64),scalar('i32')],ptr('alias',bytes=4,argument=0)),
        'HostMixed':call('test_mixed',[scalar('i32'),ptr(bytes=4),scalar('i64'),scalar('f32'),scalar('f64')],scalar('i64')),
        'HostUpdate':call('test_update',[ptr(bytes=64),scalar('i32'),scalar('i64')],scalar('void')),
        'HostForeign':call('test_foreign',[ptr(bytes=0)],ptr('alias',bytes=0,argument=0)),
        'HostNoFree':call('test_no_free',[ptr('consume',bytes=0)],scalar('void')),
        'HostOldOwned':call('test_old_owned',[ptr(bytes=0)],ptr('owned',bytes=0)),
        'HostWrongAlias':call('test_wrong_alias',[ptr(bytes=0),ptr(bytes=0)],ptr('alias',bytes=0,argument=0)),
        'HostFloat32':call('test_float32',[scalar('f32')],scalar('f32')),
        'HostFloat64':call('test_float64',[scalar('f64')],scalar('f64')),
    }
    test_contract=copy.deepcopy(contract);test_contract['calls'].update(extra)
    test_contract['exports']['GuestCallback']=call('GuestCallbackHost',[ptr(bytes=64),scalar('i32'),scalar('i64')],ptr('alias',bytes=4,argument=0))
    abi=out/'test-abi.json';abi.write_text(json.dumps(test_contract,indent=2)+'\n')
    base_abi=build/'guest32-abi/dwc.json'
    common=['--native-ir',native_ir,'--prefix','guest32_']
    roots=['--entry','DWCi_GetNewMatchKeyID','--entry','DWCi_ClearMatchKeys']
    # Full-member admission is mandatory for game providers; preserve its exact
    # failure separately from the deliberately bounded executable function test.
    full=run([a.lowerer,ir,out/'complete-member.ll','--abi',base_abi,*common],ok=False)
    (out/'complete-member.blocker.txt').write_text(full)
    # Reuse native game flags and its genuine complete original allocator object.
    entries=json.loads((build/'compile_commands.json').read_text())
    entry=next(e for e in entries if e['file'].endswith('/soc_inet.c'))
    args=entry.get('arguments') or shlex.split(entry['command']);i=args.index('-o');del args[i:i+2]
    flags=[v for v in args[1:] if v not in ('-c',entry['file'])]
    sys.path.insert(0,str(ROOT/'compiler'));import native_sources as native_sources
    mi=out/'mi_memory.c'
    text=(game/'lib/NitroSDK/src/mi/mi_memory.c').read_text()
    mi.write_text(native_sources.asset_types('native-mi-clear32',text,game/'lib/NitroSDK/src/mi/mi_memory.c'))
    results=[];runtime_negatives={
        'foreign':'foreign native pointer','no-free':'consume boundary did not release',
        'old-owned':'owned result is not a new live allocation',
        'wrong-alias':'result does not alias declared allocation',
        'interior-free':'release must match allocation base and size',
        'span':'unmapped, freed, or out-of-bounds guest span',
        'double-free':'unmapped, freed, or out-of-bounds guest span',
        'use-after-free':'unmapped, freed, or out-of-bounds guest span',
        'mi-span':'guest32 MI: requires aligned full-word span'}
    for opt in ['0','2']:
        for sanitized in [False,True]:
            tag='O'+opt+('.asan' if sanitized else '')
            lower_options=['--asan'] if sanitized else []
            lowered=[]
            for name,input_ir,interface,selection in [('original',ir,base_abi,roots),('test',guest_ir,abi,[])]:
                dest=out/(name+'.'+tag+'.ll')
                run([a.lowerer,input_ir,dest,'--abi',interface,*common,*selection,*lower_options])
                run([bindir/'opt','-passes=verify','-disable-output',dest])
                lowered.append(dest)
            assert 'call void @g32_dwc_free(ptr' in lowered[0].read_text()
            assert 'call void @g32_check_consumed' in lowered[0].read_text()
            objects=[];san=['-fsanitize=address,undefined','-fno-sanitize-recover=all'] if sanitized else []
            for source in [*lowered,ROOT.parent/'common/guest32/guest32.c',ROOT/'guest32/guest32_dwc.c',
                           TESTS/'guest32_bridge_native.c',mi,build/'native/lib/NitroDWC/src/net_common.c']:
                obj=out/(source.name+'.'+tag+'.o')
                run([clang,*flags,'-I'+str(ROOT.parent/'common'),'-I'+str(ROOT),'-O'+opt,*san,'-c',source,'-o',obj]);objects.append(obj)
            asm=run([bindir/'llvm-objdump','-dr',objects[0]])
            (out/('original.'+tag+'.asm')).write_text(asm)
            assert '_g32_dwc_free' in asm and '_g32_mi_clear32' in asm and 'ldr\tw' in asm
            if sanitized:
                instrumented=out/('instrumented.'+tag+'.ll')
                run([clang,'-O'+opt,'-fsanitize=address','-S','-emit-llvm',lowered[0],'-o',instrumented])
                assert 'call void @__asan_report_load_n' in instrumented.read_text()
            exe=out/('test.'+tag)
            run([clang,*flags,'-I'+str(ROOT.parent/'common'),'-I'+str(ROOT),'-O'+opt,*san,
                 TESTS/'guest32_bridge_harness.c',*objects,'-Wl,-dead_strip','-o',exe])
            results.append(run([exe]).strip())
            for name,expected in runtime_negatives.items():
                diagnostic=run([exe,name],ok=False);assert expected in diagnostic,diagnostic
            if sanitized:
                diagnostic=run([exe,'asan-stale-host'],ok=False)
                assert 'AddressSanitizer: use-after-poison' in diagnostic,diagnostic
    bad_contracts={}
    c=copy.deepcopy(contract);c['calls']['DWC_Free']['args'][1]={'type':'i32'};bad_contracts['guest-signature']=c
    c=copy.deepcopy(contract);c['calls']['DWC_Free']['native']='g32_dwc_alloc';bad_contracts['native-signature']=c
    c=copy.deepcopy(contract);c['calls']['DWC_Free']['args'][1]['role']='retain';bad_contracts['retention']=c
    c=copy.deepcopy(contract);c['calls']['MIi_CpuClear32']['args'][1]['bytes_arg']=9;bad_contracts['extent']=c
    c=copy.deepcopy(contract);c['calls']['DWC_Free']['typo']=True;bad_contracts['unknown-key']=c
    for name,c in bad_contracts.items():
        path=out/(name+'.json');path.write_text(json.dumps(c))
        diagnostic=run([a.lowerer,ir,out/(name+'.rejected.ll'),'--abi',path,*common,*roots],ok=False)
        assert 'guest32: unsupported:' in diagnostic,diagnostic
    evidence=dict(results=results,original_source=str(original),original_sha256=hashlib.sha256(original.read_bytes()).hexdigest(),
                  complete_member_blocker=full,runtime_rejections=list(runtime_negatives),
                  signature_rejections=list(bad_contracts),native_allocator='complete original net_common.c object',
                  data_scope='isolated native NetAllocator test state; no complete rodata/image claim')
    (out/'results.json').write_text(json.dumps(evidence,indent=2)+'\n')
    print('\n'.join(results));print('PASS typed signatures, ownership, reentrant callbacks, runtime rejection controls')


PROBES = {
    "call_results": (call_results, "guest32-call-result-tests"),
    "callbacks": (callbacks, "guest32-callback-tests"),
    "ds": (ds, "guest32-ds-tests"),
    "image": (image, "guest32-image-tests"),
    "bridge": (bridge, "guest32-bridge"),
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=PROBES)
    for flag in ("build", "llvm-bin", "lowerer", "image-dir", "original-ir"):
        parser.add_argument("--" + flag, type=lambda path: Path(path).resolve(),
                            required=flag in ("build", "llvm-bin", "lowerer"))
    args = parser.parse_args()
    if args.case == "image" and not args.image_dir:
        parser.error("image requires --image-dir")
    probe, name = PROBES[args.case]
    out = args.build / name
    out.mkdir(parents=True, exist_ok=True)
    commands = []

    def run(command, ok=True):
        argv = list(map(str, command))
        result = subprocess.run(argv, capture_output=True, text=True,
                                timeout=20 if args.case == "callbacks" else None)
        commands.append(dict(command=argv, returncode=result.returncode,
                             stdout=result.stdout, stderr=result.stderr))
        output = result.stdout + result.stderr
        if ok is not None and (result.returncode == 0) != ok:
            raise AssertionError(f"{shlex.join(argv)} returned {result.returncode}\n{output}")
        return output

    try:
        probe(args, out, run)
    finally:
        (out / "commands.json").write_text(json.dumps(commands, indent=2) + "\n")


if __name__ == "__main__":
    main()
