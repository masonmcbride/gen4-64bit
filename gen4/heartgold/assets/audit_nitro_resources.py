#!/usr/bin/env -S uv run --managed-python --script
"""Inventory authentic Nitro resources without changing cartridge/source files."""
import argparse
import hashlib
import json
from pathlib import Path
import struct

FORMATS={b'RGCN':'NCGR',b'RLCN':'NCLR',b'RCSN':'NSCR',b'RECN':'NCER',
         b'RNAN':'NANR',b'RCMN':'NMCR',b'RAMN':'NMAR',b'RTFN':'NFTR',
         b'BTX0':'NSBTX',b'BMD0':'NSBMD',b'BCA0':'NSBCA',b'BTA0':'NSBTA',
         b'BTP0':'NSBTP',b'BMA0':'NSBMA',b'BVA0':'NSBVA'}

def lz10(data):
    size=int.from_bytes(data[1:4],'little')
    if not size or size>16*1024*1024:raise ValueError('Unreasonable LZ size')
    out=bytearray();i=4
    while len(out)<size:
        flags=data[i];i+=1
        for bit in range(7,-1,-1):
            if len(out)==size:break
            if flags&(1<<bit):
                a,b=data[i:i+2];i+=2;distance=((a&15)<<8|b)+1
                for _ in range((a>>4)+3):out.append(out[-distance])
            else:out.append(data[i]);i+=1
            if len(out)>size:raise ValueError('LZ output overflow')
    return bytes(out)

def members(data):
    if data[:4]!=b'NARC':return
    cursor=struct.unpack_from('<H',data,12)[0];fat=None;blob=None
    while cursor+8<=len(data):
        tag,size=struct.unpack_from('<4sI',data,cursor)
        if size<8 or size>len(data)-cursor:raise ValueError('NARC block bounds')
        if tag==b'BTAF':
            count=struct.unpack_from('<H',data,cursor+8)[0]
            fat=[struct.unpack_from('<II',data,cursor+12+i*8) for i in range(count)]
        if tag==b'GMIF':blob=data[cursor+8:cursor+size]
        cursor+=size
    if fat is None or blob is None:raise ValueError('NARC tables missing')
    for i,(a,b) in enumerate(fat):
        if not 0<=a<=b<=len(blob):raise ValueError('NARC member bounds')
        yield i,blob[a:b]

def scan(root,output):
    output.mkdir(parents=True,exist_ok=True)
    counts={name:0 for name in FORMATS.values()};selected=[];errors=[]
    selected_counts={name:0 for name in counts}
    def inspect(data,source,member=None):
        compressed=False
        if len(data)>4 and data[0]==0x10:
            try:data=lz10(data);compressed=True
            except (ValueError,IndexError):return
        fmt=FORMATS.get(data[:4])
        if not fmt:return
        if len(data)<16:return
        size=struct.unpack_from('<I',data,8)[0]
        if not 16<=size<=len(data):return
        data=data[:size];counts[fmt]+=1
        important=source=='a/1/0/9' and member in (161,164)
        if selected_counts[fmt]>=4 and not important:return
        number=selected_counts[fmt];selected_counts[fmt]+=1
        filename=f'{fmt}-{number}.bin';(output/filename).write_bytes(data)
        selected.append(dict(format=fmt,file=filename,source=source,member=member,
            compressed=compressed,size=size,sha256=hashlib.sha256(data).hexdigest(),wild_transition=important))
    for path in sorted(root.rglob('*')):
        if not path.is_file() or path.name.endswith(('.png','.json','.txt','.mk','.csv','.key')):continue
        data=path.read_bytes();relative=str(path.relative_to(root))
        try:
            if data[:4]==b'NARC':
                for index,payload in members(data):inspect(payload,relative,index)
            else:inspect(data,relative)
        except (ValueError,IndexError,struct.error) as error:errors.append(dict(source=relative,error=str(error)))
    source=(root.parent/'src/field/encounter_effect_wild.c').read_text()
    start=source.index('static void WildEffectBgLoader_VBlankTask(SysTask *task, void *data) {')
    end=source.index('\nstatic void WildEffectBgLoader_Task',start)
    (output/'wild_vblank.inc').write_text(source[start:end])
    result={'counts':counts,'fixtures':selected,'archive_errors':errors}
    (output/'manifest.json').write_text(json.dumps(result,indent=2)+'\n')
    return result

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,default=Path(__file__).resolve().parents[1].parents[1]/'upstream/pokeheartgold/files')
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    if args.output.resolve().is_relative_to(args.root.resolve()):parser.error('Do not write inside pinned resources')
    result=scan(args.root,args.output)
    print(json.dumps({'counts':result['counts'],'fixtures':len(result['fixtures']),'archive_errors':result['archive_errors']},indent=2))
if __name__=='__main__':main()
