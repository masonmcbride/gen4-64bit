/* Real Nintendo resource bytes, public SDK entry points, no low-address mapping. */
#include <nitro.h>
#include <nnsys/g2d_internal.h>
#include <nnsys/g2d_canvas_internal.h>
#include <nnsys/g3d/binres/res_struct.h>
#include <nnsys/g3d/binres/res_struct_accessor.h>
#include <nnsys/g3d_util_internal.h>
#include <nnsys/g3d_internal.h>
#include <nnsys/g3d/model.h>
#include <nnsys/g3d/binres/res_struct_accessor_inline.h>
#include "g2d/resource_native.h"
#undef assert
#define assert(x) do { if (!(x)) { fprintf(stderr,"%s:%d: %s\n",__FILE__,__LINE__,#x); abort(); } } while (0)
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <dirent.h>
extern void *NNS_G3dGetAnmByIdx(const void *,u32);
void OS_Terminate(void){abort();}
_Static_assert(sizeof(NNSG3dResFileHeader)==16,"3D file header remains wire layout");
_Static_assert(sizeof(NNSG3dResDict)==12 && offsetof(NNSG3dResDict,node)==8,"3D dictionary wire stride");
_Static_assert(sizeof(NNSG3dResTexInfo)==16 && offsetof(NNSG3dResTexInfo,ofsTex)==12,"3D texture offsets remain u32");
_Static_assert(sizeof(NNSG3dResTex4x4Info)==20 && sizeof(NNSG3dResPlttInfo)==16,"3D compressed texture and palette wire layout");
_Static_assert(offsetof(NNSG3dResTex,dict)==60 && sizeof(NNSG3dResTex)==72,"3D TEX0 wire ABI");
static unsigned files,transfers,destroyed;
static const void *expected_pixels[2];
static size_t expected_sizes[2];
typedef struct {void *bgConfig;} TestFieldSystem;
typedef struct {TestFieldSystem *fieldSystem;} EncounterEffectTask;
typedef struct TestSysTask {int unused;} SysTask;
typedef struct {EncounterEffectTask *effect;NNSG2dCharacterData *charData1,*charData3;int vBlankState;SysTask *vBlankTask;} WildEffectBgLoader;
enum {BG_LOADER_VBLANK_BG1_CHARS,BG_LOADER_VBLANK_BG3_CHARS,BG_LOADER_VBLANK_END};
enum {GF_BG_LYR_MAIN_1=1,GF_BG_LYR_MAIN_3=3};
#define GF_ASSERT assert
static void BG_LoadCharTilesData(void *bg,int layer,const void *pixels,size_t size,int offset){
    assert(bg && !offset && transfers<2);assert(layer==(transfers?3:1));
    assert(pixels==expected_pixels[transfers] && size==expected_sizes[transfers]);
    void *vram=malloc(size);assert(vram);memcpy(vram,pixels,size);assert(!memcmp(vram,pixels,size));free(vram);transfers++;
}
static void SysTask_Destroy(SysTask *t){assert(t);destroyed++;}
#include "wild_vblank.inc"
static unsigned char *readfile(const char *path, size_t *size) {
    FILE *file = fopen(path, "rb");
    assert(file && !fseek(file, 0, SEEK_END));
    long n = ftell(file);
    assert(n >= 16);
    rewind(file);
    unsigned char *data = malloc(n);
    assert(data && (uintptr_t)data > UINT32_MAX);
    assert(fread(data, 1, n, file) == (size_t)n);
    assert(fclose(file) == 0);
    *size = (size_t)n;
    return data;
}

static void inside(const void *p,const void *file,size_t size,size_t bytes){assert((uintptr_t)p>UINT32_MAX);assert((uintptr_t)p>=(uintptr_t)file);size_t offset=(uintptr_t)p-(uintptr_t)file;assert(offset<=size && bytes<=size-offset);}
static void *check(unsigned char *file,size_t size){
    void *out=NULL;size_t n=0;const unsigned char *b;
    if(!memcmp(file,"RGCN",4)){
        NNSG2dCharacterData *c,*again;assert(NNS_G2dGetUnpackedBGCharacterData(file,&c));assert(NNS_G2dGetUnpackedCharacterData(file,&again)&&c==again);
        b=hg_g2d_block(file,size,"RGCN","RAHC",&n);assert(b);assert(c->pRawData==b+HG_ReadLE32(b+20));assert(c->szByte==HG_ReadLE32(b+16));inside(c->pRawData,file,size,c->szByte);NNS_G2dUnpackNCG(c);out=c;
    }else if(!memcmp(file,"RLCN",4)){
        NNSG2dPaletteData *c;assert(NNS_G2dGetUnpackedPaletteData(file,&c));HG_NCLR_View w;assert(hg_nclr_decode(file,size,&w));assert(c->pRawData==w.colors&&c->szByte==w.size);inside(c->pRawData,file,size,c->szByte);NNS_G2dUnpackNCL(c);out=c;
        NNSG2dPaletteCompressInfo *pc;if(NNS_G2dGetUnpackedPaletteCompressInfo(file,&pc)){inside(pc->pPlttIdxTbl,file,size,pc->numPalette*2);NNSi_G2dUnpackNCLCmpInfo(pc);}
    }else if(!memcmp(file,"RCSN",4)){
        NNSG2dScreenData *c;assert(NNS_G2dGetUnpackedScreenData(file,&c));inside(c->rawData,file,size,c->szByte);out=c;
    }else if(!memcmp(file,"RECN",4)){
        NNSG2dCellDataBank *c;assert(NNS_G2dGetUnpackedCellBank(file,&c));assert(c->numCells);size_t stride=sizeof(NNSG2dCellData)+((c->cellBankAttr&1)?8:0);
        for(unsigned i=0;i<c->numCells;i++){const NNSG2dCellData *cell=NNS_G2dGetCellDataByIdx(c,i);assert((const u8 *)cell==(const u8 *)c->pCellDataArrayHead+i*stride);inside(cell->pOamAttrArray,file,size,cell->numOAMAttrs*6);}
        assert(!NNS_G2dGetCellDataByIdx(c,c->numCells));NNS_G2dUnpackNCE(c);out=c;
    }else if(!memcmp(file,"RNAN",4)||!memcmp(file,"RAMN",4)){
        NNSG2dAnimBankData *c;assert(GetUnpackedAnimBankImpl_(file,&c));assert(c->numSequences);
        for(unsigned i=0;i<c->numSequences;i++)for(unsigned j=0;j<c->pSequenceArrayHead[i].numFrames;j++)inside(c->pSequenceArrayHead[i].pAnmFrameArray[j].pContent,file,size,2);
        NNS_G2dUnpackNAN(c);out=c;
    }else if(!memcmp(file,"BTX0",4)||!memcmp(file,"BMD0",4)){
        NNSG3dResTex *tex=NNS_G3dGetTex((void *)file);if(tex){inside(tex,file,size,sizeof(*tex));
            unsigned block=!memcmp(file,"BTX0",4)?0:1;assert((u8 *)tex==file+HG_ReadLE32(file+HG_ReadLE16(file+12)+block*4));
            inside((u8 *)tex+tex->texInfo.ofsTex,file,size,tex->texInfo.sizeTex*8);
            inside((u8 *)tex+tex->tex4x4Info.ofsTex,file,size,tex->tex4x4Info.sizeTex*8);
            inside((u8 *)tex+tex->plttInfo.ofsPlttData,file,size,tex->plttInfo.sizePltt*8);
        }
        if(!memcmp(file,"BMD0",4))inside(NNS_G3dGetMdlSet((void *)file),file,size,8);
    }else {
        const u8 *block=file+HG_ReadLE32(file+HG_ReadLE16(file+12));inside(block,file,size,20);
        const u8 *dict=block+8,*entries=dict+HG_ReadLE16(dict+6);unsigned stride=HG_ReadLE16(entries);
        for(unsigned i=0;i<dict[1];i++){void *a=NNS_G3dGetAnmByIdx(file,i);assert(a==block+HG_ReadLE32(entries+4+i*stride));inside(a,file,size,8);}
        assert(!NNS_G3dGetAnmByIdx(file,dict[1]));
    }
    return out;
}

static void put16(u8 *p,unsigned v){p[0]=v;p[1]=v>>8;}
static void put32(u8 *p,unsigned v){put16(p,v);put16(p+2,v>>16);}
static void header(u8 *p,const char *magic,unsigned size,unsigned blocks){memcpy(p,magic,4);put16(p+4,0xfeff);put16(p+6,0x100);put32(p+8,size);put16(p+12,16);put16(p+14,blocks);}
static void constructed(void){
    // Complete battle tiles with the position trailer omitted by the archive.
    const size_t bytes = 0x10030;
    u8 *bg = calloc(1, bytes);
    assert(bg);
    header(bg, "RGCN", bytes+16, 2);
    put16(bg+6, 0x101);
    memcpy(bg+16, "RAHC", 4);
    put32(bg+20, bytes-16);
    put16(bg+24, 32); put16(bg+26, 32); put32(bg+28, 4);
    put32(bg+40, 65536); put32(bg+44, 24);
    HG_ResourceTrack(bg, bytes, 99);
    assert(HG_ResourceFileSize(bg) == bytes);
    check(bg, bytes);
    HG_ResourceResize(bg, bytes);
    HG_ResourceRelease(bg);
    HG_NCGR_View tiles;
    assert(!hg_ncgr_decode(bg, bytes-1, &tiles));
    put32(bg+40, 65537);
    assert(!hg_ncgr_decode(bg, bytes, &tiles));
    free(bg);
    /* No NMCR/NFTR exists in this cartridge. Exercise the documented wire ABI. */
    u8 *m=calloc(1,108);assert(m&&(uintptr_t)m>UINT32_MAX);header(m,"RCMN",108,1);memcpy(m+16,"KBCM",4);put32(m+20,92);u8 *b=m+24;
    put16(b,2);put32(b+4,20);put32(b+8,36);put32(b+16,52);
    put16(b+20,1);put16(b+22,1);put16(b+28,1);put16(b+30,1);put32(b+32,8);
    memcpy(b+52,"TACU",4);put32(b+56,32);put16(b+60,2);put16(b+62,1);put32(b+64,8);put32(b+68,16);put32(b+72,20);put32(b+76,123);put32(b+80,456);
    HG_ResourceTrack(m,108,99);NNSG2dMultiCellDataBank *mc,*again;assert(NNS_G2dGetUnpackedMultiCellBank(m,&mc));assert(mc->numMultiCellData==2);assert(mc->pMultiCellDataArray[0].pHierDataArray==(void *)(b+36));assert(mc->pMultiCellDataArray[1].pHierDataArray==(void *)(b+44));assert(mc->pExtendedData);UnpackExtendedData_(mc->pExtendedData);assert(NNS_G2dGetUnpackedMultiCellBank(m,&again)&&mc==again);NNS_G2dUnpackNMC(mc);HG_ResourceRelease(m);free(m);
    u8 *f=calloc(1,112);assert(f);header(f,"RTFN",104,4);memcpy(f+16,"FNIF",4);put32(f+20,28);put32(f+32,52);put32(f+36,68);put32(f+40,88);
    memcpy(f+44,"PLGC",4);put32(f+48,16);f[59]=3;
    memcpy(f+60,"HDWC",4);put32(f+64,20);f[76]=1;f[77]=2;f[78]=3;
    memcpy(f+80,"PAMC",4);put32(f+84,24);put16(f+88,65);put16(f+90,65);put16(f+100,7);
    u8 copy[104];memcpy(copy,f,104);HG_ResourceTrack(f,112,99);G2dFontInfo *font,*repeat;assert(NNSi_G2dGetUnpackedFont(f,&font));assert(font->pGlyph!=(void *)(f+52));assert(font->pWidth->widthTable[0].glyphWidth==2);assert(font->pMap->mapInfo[0]==7);assert(NNSi_G2dGetUnpackedFont(f,&repeat)&&font==repeat);assert(!memcmp(f,copy,104));HG_ResourceResize(f,104);HG_ResourceReleaseHeap(99);free(f);assert(!HG_ResourceViewCount());
}
static unsigned large;
static void materials(void *file,size_t size)
{
    NNSG3dResMdlSet *set=NNS_G3dGetMdlSet(file);assert(set && set->dict.numEntry);
    unsigned char *expected=malloc(size);assert(expected);
    for(unsigned m=0;m<set->dict.numEntry;++m) {
        NNSG3dResMdl *model=NNS_G3dGetMdlByIdx(set,m);assert(model && model->info.numMat);
        G3dResMat *mat=(void *)((u8 *)model+model->ofsMat);
        for(unsigned alpha=0;alpha<=31;alpha+=1) {
            memcpy(expected,file,size);
            for(unsigned i=0;i<model->info.numMat;++i) {
                const u32 *offset=NNS_G3dGetResDataByIdx(&mat->dict,i);assert(offset);
                G3dResMatData *data=(void *)((u8 *)mat+*offset);
                assert((uintptr_t)data>UINT32_MAX);
                size_t at=(u8 *)&data->prmPolygonAttr-(u8 *)file;
                assert(at+sizeof(u32)<=size);
                u32 value=data->prmPolygonAttr;
                value=(value & ~REG_G3_POLYGON_ATTR_ALPHA_MASK) | (alpha<<REG_G3_POLYGON_ATTR_ALPHA_SHIFT);
                memcpy(expected+at,&value,sizeof value);
            }
            NNS_G3dMdlSetMdlAlphaAll(model,alpha);
            assert(!memcmp(file,expected,size));
        }
    }
    free(expected);
}
static void dictionary(const NNSG3dResDict *dict)
{
    assert((uintptr_t)dict>UINT32_MAX);
    const NNSG3dResDictEntryHeader *entries=(void *)((const u8 *)dict+dict->ofsEntry);
    const NNSG3dResName *names=(void *)((const u8 *)entries+entries->ofsName);
    large+=dict->numEntry>=16;
    for(unsigned i=0;i<dict->numEntry;++i) {
        assert(NNS_G3dGetResDataByName(dict,names+i)==entries->data+entries->sizeUnit*i);
        assert(NNS_G3dGetResDictIdxByName(dict,names+i)==(int)i);
    }
    NNSG3dResName absent;memset(&absent,255,sizeof absent);
    assert(NNS_G3dGetResDataByName(dict,&absent)==NULL);
    assert(NNS_G3dGetResDictIdxByName(dict,&absent)==-1);
}
static void intro_models(int count, char **paths)
{
    assert(count == 3);
    for (int i = 0; i < count; ++i) {
        size_t size;
        void *data = readfile(paths[i], &size);
        NNSG3dResTex *tex=NNS_G3dGetTex(data);assert(tex);
        dictionary(&tex->dict);
        dictionary((void *)((u8 *)tex+tex->plttInfo.ofsDict));
        materials(data, size);
        free(data);
    }
    assert(large>0);
    puts("PASS all real Scene 3 texture/palette names and misses through original Patricia traversal above 4GiB");
}

int main(int argc, char **argv) {
    if (argc >= 2 && !strcmp(argv[1], "--models")) {
        intro_models(argc - 2, argv + 2);
        return 0;
    }
    constructed();assert(argc==2);DIR *dir=opendir(argv[1]);assert(dir);struct dirent *ent;void *wild[2]={0};
    while((ent=readdir(dir))){if(!strstr(ent->d_name,".bin"))continue;char path[4096];snprintf(path,sizeof path,"%s/%s",argv[1],ent->d_name);size_t size;unsigned char *file=readfile(path,&size);unsigned char *copy=malloc(size);memcpy(copy,file,size);
        HG_ResourceTrack(file,size+0,42);void *a=check(file,size),*b=check(file,size);
        if(!memcmp(file,"RNAN",4)){u8 *nmar=malloc(size);memcpy(nmar,file,size);memcpy(nmar,"RAMN",4);HG_ResourceTrack(nmar,size,43);check(nmar,size);HG_ResourceRelease(nmar);free(nmar);}assert(a==b);assert(!memcmp(file,copy,size));free(copy);files++;
        if(!strcmp(ent->d_name,"NCGR-4.bin")||!strcmp(ent->d_name,"NCGR-5.bin")){int i=ent->d_name[5]-'4';wild[i]=file;continue;}
        HG_ResourceRelease(file);free(file);
    }closedir(dir);
    assert(wild[0]&&wild[1]);NNSG2dCharacterData *a,*b;assert(NNS_G2dGetUnpackedBGCharacterData(wild[0],&a));assert(NNS_G2dGetUnpackedBGCharacterData(wild[1],&b));
    assert(a->szByte==0x3000&&b->szByte==0x1800);expected_pixels[0]=a->pRawData;expected_pixels[1]=b->pRawData;expected_sizes[0]=a->szByte;expected_sizes[1]=b->szByte;
    TestFieldSystem field={&field};EncounterEffectTask effect={&field};SysTask task={0};WildEffectBgLoader loader={&effect,a,b,0,&task};
    WildEffectBgLoader_VBlankTask(&task,&loader);assert(transfers==1&&!destroyed);WildEffectBgLoader_VBlankTask(&task,&loader);assert(transfers==2&&!destroyed);WildEffectBgLoader_VBlankTask(&task,&loader);assert(destroyed==1&&!loader.vBlankTask);
    HG_ResourceReleaseHeap(42);assert(!HG_ResourceViewCount());for(int i=0;i<2;i++)free(wild[i]);
    printf("PASS: %u authentic resources above 4GiB; immutable bytes; repeated decode; owner/heap release; original deferred VBlank task\n",files);return 0;
}
