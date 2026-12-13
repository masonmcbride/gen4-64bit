#!/usr/bin/env -S uv run --managed-python --script
"""Local ARM/Thumb overlap census. No LLM or game runtime dependencies.

Each JSON manifest contains modules: [{name, binary, base, symbols}]. Binary is
an extracted, decompressed module; symbols is a dsd symbols.txt. Paths resolve
relative to the manifest. All function addresses/sizes are checked before use.
Requires the LLVM shared library from the existing compiler toolchain.
"""
import argparse
import collections
import ctypes as C
import hashlib
import json
from pathlib import Path
import re
import subprocess

FUNCTION = re.compile(r'^(\S+) kind:function\((arm|thumb),size=(0x[0-9a-fA-F]+)\) addr:(0x[0-9a-fA-F]+)\s*$')
REG = re.compile(r'\br(?:[4-9]|1[01])\b')


def normalize(instructions):
    # Preserve ABI argument registers, SP/LR/PC, r12, register relationships,
    # condition codes, constants, and offsets. No address masking without proof.
    names = {}
    def reg(m):
        return names.setdefault(m[0], 'v'+str(len(names)))
    return tuple(REG.sub(reg, re.sub(r'\s+', ' ', i.strip().lower())) for i in instructions)


class Decoder:
    def __init__(self, library=None):
        if library is None:
            directory=subprocess.check_output(['llvm-config','--libdir'],text=True).strip()
            library=Path(directory)/'libLLVM.dylib'
        self.lib=C.CDLL(str(library))
        for name in ('LLVMInitializeARMTargetInfo','LLVMInitializeARMTarget','LLVMInitializeARMTargetMC','LLVMInitializeARMDisassembler'):
            getattr(self.lib,name)()
        self.lib.LLVMCreateDisasm.argtypes=[C.c_char_p,C.c_void_p,C.c_int,C.c_void_p,C.c_void_p]
        self.lib.LLVMCreateDisasm.restype=C.c_void_p
        self.lib.LLVMDisasmInstruction.argtypes=[C.c_void_p,C.POINTER(C.c_uint8),C.c_uint64,C.c_uint64,C.c_char_p,C.c_size_t]
        self.lib.LLVMDisasmInstruction.restype=C.c_size_t
        self.lib.LLVMDisasmDispose.argtypes=[C.c_void_p]
        self.contexts={mode:self.lib.LLVMCreateDisasm(triple,None,0,None,None)
                       for mode,triple in [('arm',b'armv5-none-eabi'),('thumb',b'thumbv5-none-eabi')]}
        if not all(self.contexts.values()): raise ValueError('LLVM ARM disassembler unavailable')

    def decode(self, data, mode):
        raw=(C.c_uint8*len(data)).from_buffer_copy(data)
        result=[];offset=0
        while offset<len(data):
            text=C.create_string_buffer(512)
            # Use a function-relative PC. Preserve branch displacements; no
            # guessed relocation masking or embedded-data interpretation.
            count=self.lib.LLVMDisasmInstruction(self.contexts[mode],C.cast(C.byref(raw,offset),C.POINTER(C.c_uint8)),len(data)-offset,offset,text,len(text))
            if not count: return None
            result.append(text.value.decode());offset+=count
        return result

    def close(self):
        for context in self.contexts.values():
            if context:self.lib.LLVMDisasmDispose(context)
        self.contexts={}


def digest(data): return hashlib.sha256(data).hexdigest()


def load_manifest(path, decoder, min_bytes=16):
    path=Path(path);config=json.loads(path.read_text());records=[];inputs=[]
    module_names=set()
    for module in config['modules']:
        name=module['name']
        if name in module_names:raise ValueError('Duplicate module: '+name)
        module_names.add(name)
        binary=path.parent/module['binary'];symbols=path.parent/module['symbols']
        data=binary.read_bytes();text=symbols.read_text()
        base=int(str(module['base']),0)
        inputs.append(dict(module=name,binary_sha256=digest(data),symbols_sha256=digest(text.encode())))
        seen=set();ranges=[]
        for line in text.splitlines():
            if 'kind:function(' not in line:continue
            match=FUNCTION.fullmatch(line)
            if not match:raise ValueError('Unsupported function record: '+line)
            symbol,mode,size,address=match.groups();size=int(size,0);address=int(address,0)
            if address in seen:raise ValueError('Duplicate function address: '+line)
            seen.add(address);offset=address-base;alignment=4 if mode=='arm' else 2
            if size<=0 or offset<0 or offset+size>len(data) or address%alignment or size%alignment:
                raise ValueError('Invalid function extent/alignment: '+line)
            ranges.append((address,address+size))
            raw=data[offset:offset+size];instructions=decoder.decode(raw,mode)
            normalized=normalize(instructions) if instructions else None
            records.append(dict(module=name,name=symbol,address=hex(address),mode=mode,size=size,
                raw_hash=digest(raw),normalized_hash=digest('\n'.join(normalized).encode()) if normalized else None,
                instructions=len(instructions) if instructions else 0,eligible=size>=min_bytes))
        ordered=sorted(ranges)
        if any(a[1]>b[0] for a,b in zip(ordered,ordered[1:])):raise ValueError('Overlapping function extents: '+name)
    return records,inputs


def compare(left,right):
    groups=[];matched={'byte_identical':set(),'register_normalized':set()}
    for kind,field in [('byte_identical','raw_hash'),('register_normalized','normalized_hash')]:
        index=collections.defaultdict(list)
        for i,f in enumerate(left):
            if f['eligible'] and f[field] and (field=='raw_hash' or f['instructions']>=4):
                index[(f['mode'],f[field])].append(i)
        buckets=collections.defaultdict(list)
        for i,f in enumerate(right):
            if i in matched['byte_identical'] and kind=='register_normalized':continue
            if not f['eligible'] or not f[field] or (field!='raw_hash' and f['instructions']<4):continue
            key=(f['mode'],f[field])
            if key in index:buckets[key].append(i)
        for key,ids in buckets.items():
            candidates=index[key];matched[kind].update(ids)
            groups.append(dict(kind=kind,ambiguous=len(candidates)>1 or len(ids)>1,
                left=[left[i] for i in candidates],right=[right[i] for i in ids]))
    def stats(ids):return dict(functions=len(ids),bytes=sum(right[i]['size'] for i in ids))
    return dict(left_functions=len(left),right_functions=len(right),right_function_bytes=sum(f['size'] for f in right),
        right_coverage={k:stats(v) for k,v in matched.items()},groups=groups,
        limitations=['Similarity is not ABI or behavior equivalence; no automatic replacement.',
        'Register normalization covers r4-r11 only; arguments, constants, flags and offsets remain.',
        'Embedded literal pools may decode as instructions: normalized matches are candidates only.',
        'No fuzzy matching or compiler-version invariance; absence of a match proves nothing.',
        'Minimum size and ARM/Thumb mode partition reduce trivial matches; duplicates stay ambiguous.'])


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('left',type=Path);p.add_argument('right',type=Path)
    p.add_argument('--llvm-library',type=Path);p.add_argument('--min-bytes',type=int,default=16)
    p.add_argument('--output',type=Path,required=True);a=p.parse_args()
    if a.min_bytes<1:p.error('--min-bytes must be positive')
    decoder=Decoder(a.llvm_library)
    try:
        left,li=load_manifest(a.left,decoder,a.min_bytes);right,ri=load_manifest(a.right,decoder,a.min_bytes)
        result=compare(left,right);result['inputs']={'left':li,'right':ri}
        result['schema']=1;result['min_bytes']=a.min_bytes
        a.output.write_text(json.dumps(result,indent=2)+'\n')
        print(json.dumps(result['right_coverage']))
    finally:decoder.close()

if __name__=='__main__':main()
