"""Execute proved native transports and table views; reject ambiguous domains."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'compiler/guest32'))
sys.path.insert(0, str(ROOT/'cmake'))
from image import original_layout_geometry as geometry

p = argparse.ArgumentParser(description=__doc__)
p.add_argument('--build', type=Path, required=True)
p.add_argument('--lowerer', type=Path, required=True)
p.add_argument('--llvm-bin', type=Path, required=True)
a = p.parse_args()
out = a.build/'native-semantic-tests'
out.mkdir(parents=True, exist_ok=True)

def run(args, **kwargs):
    result = subprocess.run(list(map(str, args)), capture_output=True, text=True, **kwargs)
    if result.returncode:
        raise RuntimeError(' '.join(map(str,args))+'\n'+result.stdout+result.stderr)
    return result

source = out/'views.c'
source.write_text(r'''
typedef unsigned int u32;
typedef unsigned long uptr;
typedef struct Descriptor { unsigned short count; unsigned char x, y; const char *messages; } Descriptor;
typedef struct Nested { Descriptor row; void *owner; } Nested;
extern const Descriptor descriptors[2];
extern void *const vectors[4];
extern const Nested nested[2];
extern const struct Wire { u32 count, address; } wire[2];
#ifdef ORIGINAL_LAYOUT
_Static_assert(sizeof(Descriptor)==8, "original record");
_Static_assert(sizeof(Nested)==12, "original nested record");
#else
_Static_assert(sizeof(Descriptor)==16, "native record");
_Static_assert(sizeof(Nested)==24, "native nested record");
#endif
void *roundtrip(void *p) { u32 word=(u32)(uptr)p; return (void *)(uptr)word; }
void *choose(void *p, void *q, int mode) {
    u32 word;
    if(mode==0)word=(u32)(uptr)p;
    else if(mode==1)word=(u32)(uptr)q;
    else word=0;
    return (void *)(uptr)word;
}
void *alias(void *p) { u32 word=(u32)(uptr)p; u32 *alias=&word; return (void *)(uptr)*alias; }
u32 lowbit(void *p) { u32 word=(u32)(uptr)p; return word&31; }
// These remain obligations: arithmetic, memory escape, scalar union, MMIO.
void *arithmetic(void *p, u32 n) { return (void *)(uptr)((u32)(uptr)p+n); }
void *scalar(void *p,u32 n,int mode) { u32 x=mode?(u32)(uptr)p:n; return (void *)(uptr)x; }
void *mmio(void) { return (void *)(uptr)(u32)(uptr)(void *)0x04000050UL; }
void *subword(void *p) { return (void *)(uptr)(unsigned short)(uptr)p; }
void *unknown_storage(void **p) { return (void *)(uptr)(u32)(uptr)*p; }
extern char external_identity[];
void *external_coordinate(void) { return (void *)(uptr)(u32)(uptr)external_identity; }
unsigned short count(unsigned index) {
    int i=index&1; int offset=i*8;
    return *(const unsigned short *)((const char *)descriptors+offset);
}
const char *messages(unsigned index) {
    int i=index&1; int offset=i*8;
    const Descriptor *r=(const Descriptor *)((const char *)descriptors+offset);
    return r->messages;
}
const char *raw_field(unsigned index) {
    int i=index&1; int offset=i*8+4;
    return *(const char *const *)((const char *)descriptors+offset);
}
void *vector(unsigned index) {
    int i=index&3; return *(void *const *)((const char *)vectors+i*4);
}
void *nested_owner(unsigned index) {
    int i=index&1;
    const Nested *r=(const Nested *)((const char *)nested+i*12);
    return r->owner;
}
void *native_constant(void) { return *(void *const *)((const char *)vectors+8); }
u32 wire_address(unsigned index) {
    int i=index&1;return *(const u32 *)((const char *)wire+i*8+4);
}
unsigned short unbounded(unsigned index) {
    int offset=(int)index*8;
    return *(const unsigned short *)((const char *)descriptors+offset);
}
unsigned short modular(unsigned index) {
    unsigned offset=(index&1)*8;
    return *(const unsigned short *)((const char *)descriptors+offset);
}
extern void escape(const void *);
void untyped(unsigned index) { int i=index&1;escape((const char *)descriptors+i*8); }
''')
clang = a.llvm_bin/'clang'
original = out/'original-arm32.ll'
run([clang, '-target', 'armv5te-none-eabi', '-DORIGINAL_LAYOUT', '-S', '-emit-llvm',
     '-O0', source, '-o', original])
ir = out/'native.ll'
run([clang, '-S', '-emit-llvm', '-O0', '-g0', '-Xclang', '-disable-O0-optnone',
     '-Xclang', '-disable-llvm-passes', source, '-o', ir])
tables = [geometry('descriptors', dict(source_size=16, pointers=[4,12],
             edits=[dict(offset=o, expected=[], replacement=[0]*4) for o in [4,12]])),
          geometry('vectors', dict(source_size=16, pointers=[0,4,8,12])),
          geometry('nested', dict(source_size=24, pointers=[4,8,16,20],
                                 padding={4:4,16:4})),
          geometry('wire', dict(source_size=16, pointers=[]))]
assert tables[0]['native_size']==32 and tables[0]['native_pointers']==[8,24]
# A null relocation still occupies its native pointer slot.
assert tables[1]['native_pointers']==[0,8,16,24]
manifest = out/'inputs.json'
manifest.write_text(json.dumps(dict(modules=[str(ir)],native_tables=tables)))
plan = out/'plan.json'
run([a.lowerer, '--semantic-slots','analyze',manifest,plan])
report = json.loads(plan.read_text())
sites = report['native_sites']
fixed = {r['function'] for r in sites if r['status']=='transformed'}
assert {'roundtrip','choose','alias','count','messages','raw_field','vector','nested_owner'} <= fixed, sites
assert not {'arithmetic','scalar','subword','unknown_storage','external_coordinate','unbounded','modular','untyped','wire_address','native_constant'} & fixed, sites
for name in ['unbounded','modular','untyped']:
    assert any(r['function']==name and r['status']=='blocked' for r in sites), name
promoted = out/'promoted.ll'
run([a.lowerer,'--semantic-slots','apply',plan,ir,promoted])
run([a.llvm_bin/'opt','-passes=verify','-disable-output',promoted])
# Admission cannot silently apply a different site's proof.
bad = out/'bad-plan.json'
tampered=json.loads(plan.read_text());tampered['native_sites'][0]['instruction']+=1
bad.write_text(json.dumps(tampered))
assert subprocess.run([str(a.lowerer),'--semantic-slots','apply',str(bad),str(ir),
                       str(out/'rejected.ll')],capture_output=True).returncode != 0
# Matching pointer offsets and total size cannot admit a split scalar field.
bad_tables=[geometry('descriptors',dict(source_size=16,pointers=[4,12],
                 edits=[dict(offset=o,expected=[],replacement=[0]*4) for o in [1,9]]))]
manifest.write_text(json.dumps(dict(modules=[str(ir)],native_tables=bad_tables)))
run([a.lowerer,'--semantic-slots','analyze',manifest,out/'split-scalar-plan.json'])
split=json.loads((out/'split-scalar-plan.json').read_text())['native_sites']
assert any(s['function']=='count' and 'splits a scalar' in s['reason'] for s in split),split
runtime = out/'runtime.c'
runtime.write_text(r'''
typedef unsigned int u32;
typedef unsigned long uptr;
typedef struct Descriptor { unsigned short count; unsigned char x,y; const char *messages; } Descriptor;
typedef struct Nested { Descriptor row; void *owner; } Nested;
const Descriptor descriptors[2]={{3,0,0,"first"},{2,0,0,"second"}};
void *const vectors[4]={(void *)0x100000010UL,0,(void *)0x200000020UL,0};
const Nested nested[2]={{{1,0,0,0},(void *)0x300000030UL},{{2,0,0,0},(void *)0x400000040UL}};
const struct Wire { u32 count,address; } wire[2]={{3,0x12345678},{2,0xfedcba98}};
char external_identity[1];
void escape(const void *p) {(void)p;}
extern void *roundtrip(void *),*choose(void *,void *,int),*alias(void *),*vector(unsigned),*nested_owner(unsigned);
extern unsigned short count(unsigned);
extern const char *messages(unsigned),*raw_field(unsigned);
extern u32 lowbit(void *),wire_address(unsigned);
int main(void) {
 void *p=(void *)0x123456789abcdef0UL,*q=(void *)0x23456789abcdef00UL;
 if(roundtrip(p)!=p || alias(q)!=q || choose(p,q,0)!=p || choose(p,q,1)!=q || choose(p,q,2)!=0)return 1;
 if(lowbit(p)!=16)return 2;
 for(unsigned i=0;i<2;++i) {
  if(count(i)!=descriptors[i].count || messages(i)!=descriptors[i].messages || raw_field(i)!=descriptors[i].messages)return 3;
  if(nested_owner(i)!=nested[i].owner || wire_address(i)!=wire[i].address)return 4;
 }
 for(unsigned i=0;i<4;++i)if(vector(i)!=vectors[i])return 5;
 return 0;
}
''')
before=out/'before';after=out/'after'
run([clang,ir,runtime,'-o',before]);run([clang,promoted,runtime,'-o',after])
assert subprocess.run([str(before)],capture_output=True).returncode!=0
run([after])
(out/'execution.json').write_text(json.dumps(dict(
    before='fails native address identity',after='passed',
    fixed=sorted(fixed), sites=sites,
    inputs={str(x):hashlib.sha256(x.read_bytes()).hexdigest() for x in [source,ir,original,promoted,runtime,after]}),indent=2))
# SDK rewriting uses service contracts, with unrelated fixture names and types.
fusion_source=out/'fusion.c'
fusion_source.write_text(r'''
typedef struct View { void *data;unsigned size; } View;
extern void *read_asset(int,int,int,int,int);
extern int unpack_asset(void *,View **);
extern void release_asset(void *);
extern void observe_bytes(void *);
int read_view(int member) {
 View *v;void *owner=read_asset(4,member,0,7,0);
 int ok=unpack_asset(owner,&v);int size=ok?(int)v->size:-1;
 release_asset(owner);return size;
}
int tail_view(int member) {
 View *v;void *owner=read_asset(4,member,0,7,1);
 int ok=unpack_asset(owner,&v);release_asset(owner);return ok;
}
int raw_observer(int member) {
 View *v;void *owner=read_asset(4,member,0,7,0);
 int ok=unpack_asset(owner,&v);observe_bytes(owner);release_asset(owner);return ok;
}
void *escaping_owner(int member,View **v) {
 void *owner=read_asset(4,member,0,7,0);unpack_asset(owner,v);return owner;
}
''')
fusion_ir=out/'fusion.ll'
run([clang,'-S','-emit-llvm','-O0','-g0','-Xclang','-disable-O0-optnone',
     '-Xclang','-disable-llvm-passes',fusion_source,'-o',fusion_ir])
fusion_contract=dict(unpack='unpack_asset',load='read_asset',get='retain_asset',
                     release='release_asset',arguments=[0,1,2,'output',3],require_zero_arguments=[4])
manifest.write_text(json.dumps(dict(modules=[str(fusion_ir)],resource_fusions=[fusion_contract])))
fusion_plan=out/'fusion-plan.json';fusion_native=out/'fusion-native.ll'
run([a.lowerer,'--semantic-slots','analyze',manifest,fusion_plan])
fusion_rows=json.loads(fusion_plan.read_text())['native_sites']
assert [r['function'] for r in fusion_rows if r['status']=='transformed']==['read_view'],fusion_rows
run([a.lowerer,'--semantic-slots','apply',fusion_plan,fusion_ir,fusion_native])
run([a.llvm_bin/'opt','-passes=verify','-disable-output',fusion_native])
fusion_runtime=out/'fusion-runtime.c'
fusion_runtime.write_text(r'''
#include <stdlib.h>
#include <stdint.h>
typedef struct View { void *data;unsigned size; } View;
static unsigned retains,releases,raw_calls;
void *read_asset(int a,int b,int c,int d,int e) {++raw_calls;return 0;}
int unpack_asset(void *owner,View **out) {++raw_calls;*out=0;return 0;}
void observe_bytes(void *p) {(void)p;}
void *retain_asset(int archive,int member,int compressed,View **out,int heap) {
 if(archive!=4||compressed||heap!=7)__builtin_trap();++retains;*out=0;
 if(member<0||member>1)return 0;
 View *v=malloc(sizeof(*v)+32);if(!v||(uintptr_t)v<=UINT32_MAX)__builtin_trap();
 v->data=v+1;v->size=member?32:16;*out=v;return v;
}
void release_asset(void *p) {if(p)++releases;free(p);}
extern int read_view(int);
int main(void) {
 for(int i=0;i<8;++i)if(read_view(i&1)!=((i&1)?32:16))return 1;
 if(read_view(-1)!=-1||read_view(2)!=-1)return 2;
 if(retains!=10||releases!=8||raw_calls)return 3;
 return 0;
}
''')
fusion_binary=out/'fusion-runtime'
run([clang,fusion_native,fusion_runtime,'-o',fusion_binary]);run([fusion_binary])
(out/'fusion-execution.json').write_text(json.dumps(dict(sites=fusion_rows,
    executable_sha256=hashlib.sha256(fusion_binary.read_bytes()).hexdigest(),
    repeat=8,invalid_members=[-1,2],status='passed'),indent=2))

allocation_source=out/'allocation.c'
allocation_source.write_text(r'''
extern void *allocate_storage(int,unsigned);
extern void release_storage(void *);
typedef struct Node { unsigned count;void *value; } Node;
typedef struct NestedNode { Node node;void *owner; } NestedNode;
void original_extent(void) {Node *n=allocate_storage(3,8);n->value=(void *)1;release_storage(n);}
void native_extent(void) {Node *n=allocate_storage(3,sizeof(Node));n->value=(void *)1;release_storage(n);}
void nested_extent(void) {NestedNode *n=allocate_storage(3,12);n->owner=(void *)1;release_storage(n);}
void pointer_array(void) {void **p=allocate_storage(3,16);p[3]=(void *)1;release_storage(p);}
void wire_extent(void) {struct Wire {unsigned a,b;} *p=allocate_storage(3,8);p->b=1;release_storage(p);}
''')
allocation_ir=out/'allocation.ll'
run([clang,'-S','-emit-llvm','-O0','-g0','-Xclang','-disable-O0-optnone',
     '-Xclang','-disable-llvm-passes',allocation_source,'-o',allocation_ir])
manifest.write_text(json.dumps(dict(modules=[str(allocation_ir)],allocation_contracts=[
    dict(function='allocate_storage',size_argument=1,minimum_alignment=4)])))
run([a.lowerer,'--semantic-slots','analyze',manifest,out/'allocation-plan.json'])
allocation_sites=json.loads((out/'allocation-plan.json').read_text())['native_sites']
assert {s['function'] for s in allocation_sites if s['status']=='blocked'}=={'original_extent','nested_extent'},allocation_sites
assert all(s['status']!='transformed' for s in allocation_sites)

# A separate authoritative provider proves direct pointer-call arguments even
# when the caller retains a legacy integer declaration. No promoted slot needed.
api_provider=out/'api-provider.c';api_caller=out/'api-caller.c'
api_provider.write_text('int native_global;\nunsigned long address_api(void *p,unsigned n) {return (unsigned long)p+n;}\n')
caller_text=r'''
extern unsigned long address_api(unsigned,unsigned);
extern int native_global;
unsigned long transport(void *p) {return address_api((unsigned)(unsigned long)p,7);}
unsigned long transport_null(void) {return address_api(0,0);}
unsigned long transport_global(void) {return address_api((unsigned)(unsigned long)&native_global,0);}
'''
api_caller.write_text(caller_text)
api_provider_ir=out/'api-provider.ll';api_caller_ir=out/'api-caller.ll'
def api_plan():
    for c,ll in [(api_provider,api_provider_ir),(api_caller,api_caller_ir)]:
        run([clang,'-S','-emit-llvm','-O0','-g0','-Xclang','-disable-O0-optnone',
             '-Xclang','-disable-llvm-passes',c,'-o',ll])
    manifest.write_text(json.dumps(dict(modules=[str(api_provider_ir),str(api_caller_ir)])))
    run([a.lowerer,'--semantic-slots','analyze',manifest,out/'api-plan.json'])
    return json.loads((out/'api-plan.json').read_text())
api=api_plan()
assert len([s for s in api['native_sites'] if s['rule']=='R4' and s['status']=='transformed'])==3,api['native_sites']
api_native=out/'api-native.ll'
run([a.lowerer,'--semantic-slots','apply',out/'api-plan.json',api_caller_ir,api_native])
run([a.llvm_bin/'opt','-passes=verify','-disable-output',api_native])
api_runtime=out/'api-runtime.c'
api_runtime.write_text(r'''
extern unsigned long transport(void *),transport_null(void),transport_global(void);
extern int native_global;
int main(void) {
 void *p=(void *)0x23456789abcdef00UL;
 return transport(p)!=(unsigned long)p+7 || transport_null()!=0 || transport_global()!=(unsigned long)&native_global;
}
''')
api_binary=out/'api-runtime';api_before=out/'api-before'
run([clang,api_native,api_provider_ir,api_runtime,'-o',api_binary]);run([api_binary])
run([clang,api_caller_ir,api_provider_ir,api_runtime,'-o',api_before])
assert 'call i64 @address_api(i32' in api_caller_ir.read_text()
assert 'call i64 @address_api(ptr' in api_native.read_text()
# The mismatched original ABI has unspecified high register bits: some ARM64
# codegen happens to retain them. Its runtime failure is not a valid oracle.
before_status=subprocess.run([str(api_before)],capture_output=True).returncode
(out/'api-execution.json').write_text(json.dumps(dict(status='passed',sites=api['native_sites'],
    original_abi_status=before_status,original_abi='mismatched; high register bits unspecified',
    executable_sha256=hashlib.sha256(api_binary.read_bytes()).hexdigest()),indent=2))
for bad_caller in [caller_text+'unsigned long unknown(unsigned n) {return address_api(n,0);}\n',
                   caller_text+'void *code_address=(void *)&address_api;\n']:
    api_caller.write_text(bad_caller);rejected=api_plan()
    assert not any(s['rule']=='R4' and s['status']=='transformed' for s in rejected['native_sites'])
api_caller.write_text(caller_text);api_plan()

effects = [dict(function='destroy', effect='destroy', owner_argument=0, key_argument=1,
                domain='synthetic-resource', cancel_before_destroy=dict(
                    type='struct.Owner', mask_field=1, release='resource_drop')),
           dict(function='schedule', effect='schedule', owner_argument=0, key_argument=1,
                domain='synthetic-resource')]
lifecycle = out/'lifecycle.c'
lifecycle_text = r'''
typedef struct Owner { unsigned short unrelated,pending; void *resources[8]; } Owner;
extern void resource_drop(void *);
void destroy(Owner *o,unsigned key) {
 o->pending &= ~(1u << key);
 if(o->resources[key]) { resource_drop(o->resources[key]);o->resources[key]=0; }
}
void schedule(Owner *o,unsigned key) {o->pending|=1u<<key;}
void bad_producer(Owner *o) {destroy(o,4);schedule(o,4);}
void other_layer(Owner *o) {destroy(o,4);schedule(o,5);}
extern void unknown_effect(Owner *);
void unknown_transition(Owner *o) {destroy(o,4);unknown_effect(o);schedule(o,4);}
'''
lifecycle.write_text(lifecycle_text)
lifecycle_ir=out/'lifecycle.ll'
def resource_plan():
    run([clang,'-S','-emit-llvm','-O0','-g0','-Xclang','-disable-O0-optnone',
         '-Xclang','-disable-llvm-passes',lifecycle,'-o',lifecycle_ir])
    manifest.write_text(json.dumps(dict(modules=[str(lifecycle_ir)],resource_effects=effects)))
    return subprocess.run([str(a.lowerer),'--semantic-slots','analyze',str(manifest),
                           str(out/'lifecycle-plan.json')],capture_output=True,text=True)
assert resource_plan().returncode==0
resource_sites=json.loads((out/'lifecycle-plan.json').read_text())['resource_sites']
assert any(s['function']=='destroy' and s['status']=='validated' for s in resource_sites)
assert any(s['function']=='bad_producer' and s['status']=='violation' for s in resource_sites)
assert not any(s['function'] in ['other_layer','unknown_transition'] and s['status']=='violation'
               for s in resource_sites)
for broken in [lifecycle_text.replace('o->pending &= ~(1u << key);',''),
               lifecycle_text.replace('~(1u << key)','~(1u << (key+1))'),
               lifecycle_text.replace('if(o->resources[key])',
                                      'o->pending |= 1u << key; if(o->resources[key])')]:
    lifecycle.write_text(broken)
    rejected=resource_plan()
    assert rejected.returncode!=0 and 'resource contract rejected' in rejected.stderr, rejected
lifecycle.write_text(lifecycle_text)
assert resource_plan().returncode==0

# Execute the actual selected BG production IR, with only the terminal GPU and
# allocation effects instrumented. This is not a reimplementation of the owner.
from closure import semantic_slots_canonical as canonical
registry=json.loads((a.build/'semantic-slots/registry.json').read_text())
bg=next(r for r in registry.values() if r['source'].endswith('/src/bg_window.c'))
selected=bg.get('native_ir') if bg['transformed'] else bg['ir']
extracted=out/'production-bg.ll'
run([a.llvm_bin/'llvm-extract','-S','--func=FreeBgTilemapBuffer',
     '--func=ScheduleBgTilemapBufferTransfer','--func=DoScheduledBgGpuUpdates',
     '--func=BgConfig_HandleScheduledBufferTransfers',selected,'-o',extracted])
bg_runtime=out/'bg-runtime.c'
bg_runtime.write_text(r'''
#include "bg_window.h"
#define assert(x) do { if(!(x)) __builtin_trap(); } while(0)
static BgConfig *active;
static unsigned dropped,transferred,scrolls;
void Heap_Free(void *p) {
 for(unsigned i=0;i<8;++i)if(active->bgs[i].tilemapBuffer==p) {
  assert(!(active->bufferTransferScheduled&(1u<<i)));dropped|=1u<<i;return;
 }
 assert(0);
}
void BgConfig_HandleScheduledScrolls(BgConfig *o) {assert(o==active);++scrolls;}
void LoadBgVramScr(u8 layer,void *p,u32 offset,u32 bytes) {
 assert(p && p==active->bgs[layer].tilemapBuffer);
 assert(bytes==32 && offset==layer*2);transferred|=1u<<layer;
}
int main(void) {
 BgConfig owner={0};active=&owner;
 for(unsigned victim=0;victim<8;++victim) {
  dropped=transferred=0;owner.scrollScheduled=0x55;
  for(unsigned i=0;i<8;++i) {
   owner.bgs[i].tilemapBuffer=(void *)(0x100000010UL+i*64);
   owner.bgs[i].bufferSize=32;owner.bgs[i].baseTile=i;
   ScheduleBgTilemapBufferTransfer(&owner,i);
  }
  FreeBgTilemapBuffer(&owner,victim);
  assert(dropped==(1u<<victim));assert(owner.scrollScheduled==0x55);
  assert(owner.bufferTransferScheduled==(0xff&~(1u<<victim)));
  FreeBgTilemapBuffer(&owner,victim); // already-null teardown
  assert(dropped==(1u<<victim));
  DoScheduledBgGpuUpdates(&owner);
  assert(transferred==(0xff&~(1u<<victim)));
  assert(owner.bufferTransferScheduled==0 && owner.scrollScheduled==0);
  owner.bgs[victim].tilemapBuffer=(void *)(0x200000010UL+victim*64);
  ScheduleBgTilemapBufferTransfer(&owner,victim);
  transferred=0;DoScheduledBgGpuUpdates(&owner);
  assert(transferred==(1u<<victim));
 }
 assert(scrolls==16);
 return 0;
}
''')
flags,_,_=canonical(bg['command'])
bg_binary=out/'bg-runtime'
run([*flags,bg_runtime,extracted,'-o',bg_binary])
run([bg_binary])
(out/'lifetime-execution.json').write_text(json.dumps(dict(
    selected_ir=selected,selected_ir_sha256=hashlib.sha256(Path(selected).read_bytes()).hexdigest(),
    executable_sha256=hashlib.sha256(bg_binary.read_bytes()).hexdigest(),
    layers_tested=8,cases=['schedule-free-execute','null-free','other-layers','reschedule','scroll-preservation'],
    event_sites=resource_sites),indent=2))
print('native semantic rules: high addresses, bounded layouts, wire/NULL, admission and eight-layer production lifetime passed')
