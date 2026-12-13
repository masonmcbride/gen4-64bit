"""Run original PC thumbnail consumers with real assets and retained native views."""
import importlib.util
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'cmake'))
from native_sources import adapt


def function(text,name):
    match=re.search(r'(?:static )?(?:void \*|void|u32|static void \*)'+re.escape(name)+r'\([^;]*?\) \{',text)
    if not match:
        match=re.search(r'(?:static )?void\s+'+re.escape(name)+r'\([^;]*?\) \{',text)
    assert match,name
    end=text.index('\n}',match.end())+2
    return text[match.start():end]


def members(data):
    cursor=16
    while cursor<len(data):
        tag,size=struct.unpack_from('<4sI',data,cursor)
        if tag==b'BTAF':
            entries=[struct.unpack_from('<II',data,cursor+12+i*8) for i in range(struct.unpack_from('<H',data,cursor+8)[0])]
        if tag==b'GMIF':
            return [data[cursor+8+a:cursor+8+b] for a,b in entries]
        cursor+=size
    raise AssertionError('Missing NARC payload')


class PCBoxNative(unittest.TestCase):
    def test_button_pickup_returns_animation_state(self):
        relative='src/application/pc_box/pc_box_states.c'
        game=ROOT/'upstream/pokeheartgold'
        original=(game/relative).read_text()
        native=adapt(relative,original,game)
        with self.assertRaisesRegex(ValueError,'source drift'):
            adapt(relative,original+'\n',game)
        body=re.search(r'enum PCBoxState PCBox_State_SetupBoxTrayInput\([^;]*?\) \{.*?\n\}',native,re.S).group(0)
        harness=r"""
#include <assert.h>
typedef int s32;
enum PCBoxState { PC_BOX_STATE_INIT, WAIT=5, PC_BOX_STATE_BOX_TRAY_INPUT=41, PC_BOX_STATE_ITEM_MODE_BOX_TRAY_INPUT=120 };
enum { PC_BOX_MODE_MOVE_ITEMS=3 };
typedef struct {int rowCursorPos;} View;
typedef struct {int mode;} Args;
typedef struct {int trayBox,moveWithButtons,moveFromSlot,selectedSlot; View *view; Args *args;} PCBoxWork;
static int pickups,shows;
static void PCBox_CreateGridInput(PCBoxWork *w,int layout,int slot) { assert(layout==4); assert(slot==w->moveFromSlot); }
static enum PCBoxState PCBox_PickUpTrayMon(PCBoxWork *w,int slot) { assert(w->moveWithButtons); assert(w->selectedSlot==slot); ++pickups; return WAIT; }
static void PCBox_ShowSlotMonInfo(PCBoxWork *w,int slot) { ++shows; }
/* STATE */
int main(void) { View v={0}; Args a={0}; PCBoxWork w={7,2,30,255,&v,&a};
for(int i=0;i<1000;i++) { w.moveWithButtons=2; assert(PCBox_State_SetupBoxTrayInput(&w)==WAIT); assert(w.moveWithButtons==0); assert(v.rowCursorPos==38); }
assert(pickups==1000); assert(shows==0);
assert(PCBox_State_SetupBoxTrayInput(&w)==PC_BOX_STATE_BOX_TRAY_INPUT);
a.mode=PC_BOX_MODE_MOVE_ITEMS; assert(PCBox_State_SetupBoxTrayInput(&w)==PC_BOX_STATE_ITEM_MODE_BOX_TRAY_INPUT); assert(shows==2); }
""".replace('/* STATE */',body)
        with tempfile.TemporaryDirectory(prefix='pc-state-') as temp:
            source=Path(temp)/'test.c'; source.write_text(harness)
            binary=Path(temp)/'test'
            subprocess.run(['xcrun','clang','-std=c11','-Werror=return-type','-fsanitize=address,undefined',str(source),'-o',str(binary)],check=True,capture_output=True)
            subprocess.run([str(binary)],check=True,capture_output=True)

    def test_real_thumbnail_owners_and_consumers(self):
        game=ROOT/'upstream/pokeheartgold'
        relative='src/application/pc_box/pc_box_sprites.c'
        original=(game/relative).read_text()
        native=adapt(relative,original,game)
        self.assertNotIn('NNS_G2dGetUnpackedCharacterData(',native)
        with self.assertRaisesRegex(ValueError,'source drift'):
            adapt(relative,original+'\n',game)
        gfx=adapt('src/gf_gfx_loader.c',(game/'src/gf_gfx_loader.c').read_text(),game)
        getter=re.search(r'static void \*GfGfxLoader_GetCharDataInternal\(void \*data, u32 dataSize,[^;]*?\) \{.*?\n\}',gfx,re.S).group(0)
        textRelative='src/application/pc_box/pc_box_text.c'
        textNative=adapt(textRelative,(game/textRelative).read_text(),game)
        self.assertNotIn('(void *)mon.raw',textNative)
        monConsumer=function(textNative,'PCBox_DrawBoxThumbnailMons')
        code=monConsumer+'\n'+'\n'.join(function(native,name)
 for name in (
            'PCBox_ColorWallpaperThumbnail','PCBox_DrawBoxThumbnail',
            'PCBox_DrawAllBoxThumbnails','PCBox_LoadWallpaperThumbnails'))
        build=Path(os.environ.get('HEARTGOLD_TEST_BINARY_DIR',ROOT/'build/game'))
        archive=game/'files/a/0/1/9'
        assets=members(archive.read_bytes())
        with tempfile.TemporaryDirectory(prefix='pc-box-',dir=build) as temp:
            work=Path(temp)
            for member in (70,74):(work/str(member)).write_bytes(assets[member])
            source=work/'test.c'
            source.write_text(HARNESS.replace('/* GETTER */',getter).replace('/* CONSUMERS */',code))
            run=subprocess.run(['xcrun','clang','-std=c11','-O2','-g','-fsanitize=address,undefined',
                '-fno-sanitize-recover=all','-I'+str(ROOT/'hardware_drivers/g2d'),str(source),'-o',str(work/'test')],capture_output=True,text=True)
            self.assertEqual(run.returncode,0,run.stdout+run.stderr)
            run=subprocess.run([str(work/'test'),str(work/'70'),str(work/'74')],capture_output=True,text=True)
            self.assertEqual(run.returncode,0,run.stdout+run.stderr)
            print(run.stdout)


HARNESS=r'''
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "resource_decode.h"
typedef uint8_t u8;typedef uint16_t u16;typedef uint32_t u32;
typedef int BOOL;typedef int NarcId;typedef int GXTexFmt;typedef int GXOBJVRamModeChar;
enum HeapID { HEAP_ID_10=10 };
#define FALSE 0
#define NARC_a_0_1_9 19
typedef struct { u16 H,W;GXTexFmt pixelFmt;GXOBJVRamModeChar mapingType;u32 characterFmt,szByte;void *pRawData; } NNSG2dCharacterData;
static unsigned live;
static void *Heap_Alloc(enum HeapID heap,u32 size){assert(heap==10);void *p=malloc(size);assert(p&&(uintptr_t)p>UINT32_MAX);++live;return p;}
static void *Heap_AllocAtEnd(enum HeapID heap,u32 size){return Heap_Alloc(heap,size);}
static void Heap_Free(void *p){assert(p&&live);--live;free(p);}
/* GETTER */
static const char *paths[2];
static unsigned calls[2],uploads;
static unsigned char originals[2][2048];static size_t originalSizes[2];
static void *GfGfxLoader_GetCharData(NarcId id,int member,BOOL compressed,NNSG2dCharacterData **view,enum HeapID heap){
    assert(id==19&&!compressed&&(member==70||member==74));unsigned n=member==70?0:1;++calls[n];
    FILE *f=fopen(paths[n],"rb");assert(f);assert(!fseek(f,0,SEEK_END));long bytes=ftell(f);assert(bytes>0&&bytes<2048);rewind(f);
    void *raw=Heap_Alloc(heap,(u32)bytes);assert(fread(raw,1,bytes,f)==(size_t)bytes);fclose(f);
    if(!originalSizes[n]){originalSizes[n]=bytes;memcpy(originals[n],raw,bytes);}else assert(!memcmp(originals[n],raw,bytes));
    void *owner=GfGfxLoader_GetCharDataInternal(raw,(u32)bytes,heap,view);
    assert(owner&&*view&&(uintptr_t)(*view)->pRawData>UINT32_MAX);return owner;
}
typedef struct { unsigned char boxThumbnails[18][1024];unsigned wallpaperSelection;void *personalNarc; } PCBoxView;
typedef struct { PCBoxView *view;void *storage; } PCBoxWork;
static u32 PCBox_GetWallpaperGfxIndex(PCBoxWork *w,int box){(void)w;return box;}
static BOOL PCStorage_IsBonusWallpaperUnlocked(void *storage,u32 wallpaper){(void)storage;return wallpaper&1;}
typedef int s32;
typedef union {void *ptr;u32 raw;} BoxTilePtrSlot;
typedef struct {u32 species,egg,form;int locked;} BoxPokemon;
static BoxPokemon mons[18][30];static unsigned locks,unlocks;
enum { MON_DATA_SPECIES=5, MON_DATA_SPECIES_EXISTS=172, MON_DATA_IS_EGG=173, MON_DATA_FORM=110, SPECIES_MANAPHY=490 };
static BoxPokemon *checked(void *p){uintptr_t a=(uintptr_t)p,b=(uintptr_t)mons;assert(a>UINT32_MAX&&a>=b&&a<b+sizeof mons&&(a-b)%sizeof(BoxPokemon)==0);return p;}
static BoxPokemon *PCStorage_GetMonByIndexPair(void *storage,u32 box,u32 slot){assert(storage==mons&&box<18&&slot<30);return &mons[box][slot];}
static u32 AcquireBoxMonLock(void *p){BoxPokemon *m=checked(p);assert(!m->locked);m->locked=1;++locks;return 7;}
static void ReleaseBoxMonLock(void *p,u32 lock){BoxPokemon *m=checked(p);assert(m->locked&&lock==7);m->locked=0;++unlocks;}
static u32 GetBoxMonData(void *p,int field,void *out){BoxPokemon *m=checked(p);assert(m->locked&&!out);switch(field){case MON_DATA_SPECIES:return m->species;case MON_DATA_SPECIES_EXISTS:return m->species!=0;case MON_DATA_IS_EGG:return m->egg;case MON_DATA_FORM:return m->form;default:abort();}}
static u32 GetMonBaseStatEx_HandleAlternateForm(void *narc,u32 species,u16 form,u32 field){assert(!narc&&field==0x1b);return (species+form)%10;}
static const u8 gPCBoxThumbnailTiles[]={14,15,5,2,13,12,6,11,10,9,0,0};
static void MIi_CpuClear16(u16 value,u16 *dst,u32 size){assert(size==2);memcpy(dst,&value,2);}

static unsigned char uploaded[4][576];
static void PCBox_LoadSpriteCharsMain(PCBoxView *v,int index,void *pixels,u32 size){(void)v;assert(index>=21&&index<=24&&size==576);memcpy(uploaded[index-21],pixels,size);++uploads;}
#define MI_CpuCopy8(src,dst,size) memcpy(dst,src,size)
/* CONSUMERS */
static unsigned char color(unsigned wallpaper){return wallpaper>=16&&!(wallpaper&1)?40:wallpaper+16;}
int main(int argc,char **argv){assert(argc==3);paths[0]=argv[1];paths[1]=argv[2];PCBoxView view;PCBoxWork w={&view,mons};
    for(unsigned b=0;b<18;++b)for(unsigned i=0;i<30;++i){mons[b][i].species=(i%3)?i+b+1:0;mons[b][i].egg=i%7==0;mons[b][i].form=i%4;}
    mons[0][7].species=SPECIES_MANAPHY;mons[0][7].egg=1;

    for(unsigned iteration=0;iteration<32;++iteration){
        memset(&view,0xa5,sizeof view);view.personalNarc=NULL;PCBox_DrawAllBoxThumbnails(&w);assert(!live);
        HG_NCGR_View chr;assert(hg_ncgr_decode(originals[0],originalSizes[0],&chr));assert(chr.size>=1024);
        for(unsigned box=0;box<18;++box){
            u8 expected[1024];for(unsigned i=0;i<1024;++i)expected[i]=chr.pixels[i]==8?color(box):chr.pixels[i];
            for(unsigned slot=0;slot<30;++slot){BoxPokemon *m=&mons[box][slot];assert(!m->locked);if(!m->species)continue;
                unsigned bodyColor=m->egg?(m->species==SPECIES_MANAPHY?1:8):(m->species+m->form)%10;
                unsigned x=10+2*(slot%6),y=11+2*(slot/6);
                for(unsigned dy=0;dy<2;++dy)for(unsigned dx=0;dx<2;++dx){unsigned xx=x+dx,yy=y+dy;expected[((yy/8)*4+xx/8)*64+(yy%8)*8+xx%8]=gPCBoxThumbnailTiles[bodyColor]+32;}
            }
            assert(!memcmp(view.boxThumbnails[box],expected,sizeof expected));
        }

        for(unsigned page=0;page<8;++page){view.wallpaperSelection=page*4;PCBox_LoadWallpaperThumbnails(&w);assert(!live);
            assert(hg_ncgr_decode(originals[1],originalSizes[1],&chr));assert(chr.size>=576);
            for(unsigned n=0;n<4;++n)for(unsigned i=0;i<576;++i)assert(uploaded[n][i]==(chr.pixels[i]==30?color(page*4+n):chr.pixels[i]));
        }
    }
    assert(calls[0]==32*18&&calls[1]==32*8&&uploads==32*8*4&&!live);
    assert(locks==32*18*30&&unlocks==locks);
    puts("PASS PC: 18 box thumbnails, 32 wallpapers including locked bonuses, >4GiB retained pointers, single-owner cleanup; ASan/UBSan");
}
'''

if __name__=='__main__':unittest.main()
