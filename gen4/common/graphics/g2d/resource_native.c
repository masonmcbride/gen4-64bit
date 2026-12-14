/* DS serialized resource -> owner-scoped, aligned ARM64 descriptors.
 * No relocation writes are made to the original file or any payload. */
#include <nitro.h>
#ifdef GEN4_PLATINUM_G2D
#include <nnsys/g2d.h>
#include <nnsys/g2d/fmt/g2d_Font_data.h>
#include "constants/heap.h"
typedef NNSG2dFontInformation G2dFontInfo;
typedef NNSG2dFontWidth G2dFontWidthBlock;
typedef NNSG2dFontCodeMap G2dFontCodeMap;
typedef NNSG2dFontGlyph G2dFontGlyph;
typedef NNSG2dCharacterDataMappingType CellMapping;
#define GLYPH_FLAGS flags
#define CHARACTER_MAPPING mappingType
#else
#include <nnsys/g2d_internal.h>
#include <nnsys/g2d_canvas_internal.h>
#include "heap.h"
typedef NNSG2dCharacterDataMapingType CellMapping;
#define GLYPH_FLAGS rotation
#define CHARACTER_MAPPING mapingType
#endif
#include "resource_native.h"
#include "resource_decode.h"
#include "nanr_decode.h"
#include <pthread.h>
#include <stdlib.h>
#include <stdio.h>
#include <limits.h>

_Static_assert(sizeof(void *)==8,"native resource bridge requires the ARM64 ABI");
_Static_assert(sizeof(NNSG2dCharacterData)==32 && offsetof(NNSG2dCharacterData,pRawData)==24,"native NCGR ABI");
_Static_assert(sizeof(NNSG2dPaletteData)==24 && offsetof(NNSG2dPaletteData,pRawData)==16,"native NCLR ABI");
_Static_assert(sizeof(NNSG2dScreenData)==16 && offsetof(NNSG2dScreenData,rawData)==12,"fixed NSCR ABI");
_Static_assert(sizeof(NNSG2dCellData)==16 && sizeof(NNSG2dCellDataBank)==48,"native NCER ABI");
_Static_assert(sizeof(NNSG2dAnimBankData)==sizeof(HG_NANR_Bank) && sizeof(NNSG2dAnimSequenceData)==24 && sizeof(NNSG2dAnimFrameData)==16,"native animation ABI");
_Static_assert(sizeof(NNSG2dMultiCellDataBank)==40 && sizeof(NNSG2dMultiCellData)==16 && sizeof(NNSG2dMultiCellHierarchyData)==8,"native NMCR ABI");
_Static_assert(sizeof(G2dFontInfo)==32 && offsetof(G2dFontWidthBlock,widthTable)==16 && offsetof(G2dFontCodeMap,mapInfo)==16,"native NFTR ABI");

typedef struct Part {struct Part *next;void *data;} Part;
typedef struct View {struct View *next;const void *file;uint32_t kind;void *descriptor;Part *parts;} View;
typedef struct Owner {struct Owner *next;void *base;size_t size;unsigned heap;View *views;} Owner;
static Owner *owners[1024];
static pthread_mutex_t lock;
static pthread_once_t once=PTHREAD_ONCE_INIT;
static void init(void){pthread_mutexattr_t a;pthread_mutexattr_init(&a);pthread_mutexattr_settype(&a,PTHREAD_MUTEX_RECURSIVE);pthread_mutex_init(&lock,&a);pthread_mutexattr_destroy(&a);}
static void enter(void){pthread_once(&once,init);pthread_mutex_lock(&lock);}
static void leave(void){pthread_mutex_unlock(&lock);}
static size_t hash(const void *p){return ((uintptr_t)p>>4)%1024;}
static void fail(const char *message){fprintf(stderr,"Nitro resource ABI: %s\n",message);abort();}
static Owner *find(const void *p){for(Owner *o=owners[hash(p)];o;o=o->next)if(o->base==p)return o;return NULL;}
static Owner *containing(const void *p){Owner *o=find(p);if(o)return o;uintptr_t a=(uintptr_t)p;for(size_t i=0;i<1024;i++)for(o=owners[i];o;o=o->next)if(a>=(uintptr_t)o->base&&a-(uintptr_t)o->base<o->size)return o;return NULL;}
static void free_view(View *v){while(v->parts){Part *p=v->parts;v->parts=p->next;free(p->data);free(p);}free(v);}
static void discard(Owner *o){while(o->views){View *v=o->views;o->views=v->next;free_view(v);}}
static void *allocate(View *v,size_t size){Part *p=malloc(sizeof(*p));void *data=calloc(1,size?size:1);if(!p||!data)fail("native view allocation failed");*p=(Part){v->parts,data};v->parts=p;return data;}
void HG_ResourceTrack(void *base,size_t size,unsigned heap){if(!base)return;enter();if(find(base))fail("allocation address reused without destruction");Owner *o=calloc(1,sizeof(*o));if(!o)fail("owner allocation failed");*o=(Owner){owners[hash(base)],base,size,heap,NULL};owners[hash(base)]=o;leave();}
void HG_ResourceRelease(void *base){if(!base)return;enter();Owner **p=&owners[hash(base)];while(*p&&(*p)->base!=base)p=&(*p)->next;if(*p){Owner *o=*p;*p=o->next;discard(o);free(o);}leave();}
void HG_ResourceReleaseHeap(unsigned heap){enter();for(size_t i=0;i<1024;i++){Owner **p=&owners[i];while(*p){Owner *o=*p;if(o->heap==heap){*p=o->next;discard(o);free(o);}else p=&o->next;}}leave();}
void HG_ResourceResize(void *base,size_t size){enter();Owner *o=find(base);if(o){for(View *v=o->views;v;v=v->next){size_t start=(uintptr_t)v->file-(uintptr_t)base;size_t length=hg_nclr_u32((const u8 *)v->file+8);if(start>size||length>size-start)fail("resize would truncate a retained resource");}o->size=size;}leave();}
size_t HG_ResourceViewCount(void){size_t n=0;enter();for(size_t i=0;i<1024;i++)for(Owner *o=owners[i];o;o=o->next)for(View *v=o->views;v;v=v->next)n++;leave();return n;}
size_t HG_ResourceFileSize(const void *file){if(!file)return 0;enter();Owner *o=containing(file);size_t available=o?o->size-((uintptr_t)file-(uintptr_t)o->base):SIZE_MAX;size_t n=available>=16?hg_nclr_u32((const u8 *)file+8):0;if(n<16||n>available)n=0;leave();return n;}
int HG_ResourceIsNative(const void *p){int yes=0;enter();for(size_t i=0;i<1024&&!yes;i++)for(Owner *o=owners[i];o&&!yes;o=o->next)for(View *v=o->views;v;v=v->next){
    if(v->descriptor==p){yes=1;break;}
    void *extended=NULL;
    if(v->kind==(u32)'CEBK')extended=((NNSG2dCellDataBank *)v->descriptor)->pExtendedData;
    else if(v->kind==(u32)'MCBK')extended=((NNSG2dMultiCellDataBank *)v->descriptor)->pExtendedData;
    if(extended && (const u8 *)extended+8==(const u8 *)p){yes=1;break;}
}leave();return yes;}
void HG_ResourceRequireNative(const void *p){if(!HG_ResourceIsNative(p))fail("legacy in-place unpack requires an already-decoded native descriptor; use GetUnpacked on the original file");}

/* Cell descriptors borrow their OAM data from the original resource. */
typedef struct HGNativeCellWithBR {
    NNSG2dCellData cell;
    uint8_t bounds[8];
} HGNativeCellWithBR;
_Static_assert(sizeof(HGNativeCellWithBR) == 24, "native bounding-cell stride");

static void *allocate_cells(unsigned heap, size_t bytes) {
    (void)heap;
    return malloc(bytes);
}

typedef struct HGNativeCellAttrBlock {
    u32 signature;
    u32 size;
    struct {
        u16 numCells;
        u16 numAttribute;
        const u32 **pCellAttrArray;
    } attributes;
} HGNativeCellAttrBlock;

void *HGDecodeCellBank(void *resource, unsigned heap,
                       void *(*allocateBank)(unsigned, size_t), void (*releaseBank)(void *))
{
    u8 *block;
    const u8 *p, *extension = NULL;
    u32 blockSize, size, cellsOffset, mapping;
    u32 count, attributes, wireStride, nativeStride;
    u32 recordBytes, oamOffset, oamEnd;
    u32 transferOffset, stringOffset, extendedOffset;
    u32 arrayOffset = 0, maximum = 0;
    u32 extensionSize = 0, attrArrayOffset = 0;
    u32 attributeCount = 0, i;
    size_t allocation;
    NNSG2dCellDataBank *bank;
    u8 *cells, *cursor;

    if (!resource || !allocateBank || !releaseBank)
        return NULL;

    block = NNS_G2dFindBinaryBlock(resource, (u32)'CEBK');
    if (!block)
        return NULL;

    blockSize = hg_nclr_u32(block + 4);
    if (blockSize < 32)
        return NULL;

    p = block + 8;
    size = blockSize - 8;

    count = hg_nclr_u16(p);
    attributes = hg_nclr_u16(p + 2);
    cellsOffset = hg_nclr_u32(p + 4);
    mapping = hg_nclr_u32(p + 8);
    transferOffset = hg_nclr_u32(p + 12);
    stringOffset = hg_nclr_u32(p + 16);
    extendedOffset = hg_nclr_u32(p + 20);

    if (!count || (attributes & ~1u) || stringOffset)
        return NULL;

    wireStride = (attributes & 1) ? 16 : 8;
    nativeStride = (attributes & 1)
        ? sizeof(HGNativeCellWithBR)
        : sizeof(NNSG2dCellData);

    if (cellsOffset < 24 || cellsOffset > size ||
        count > (size - cellsOffset) / wireStride)
        return NULL;

    recordBytes = count * wireStride;
    oamOffset = cellsOffset + recordBytes;
    oamEnd = size;

    if (transferOffset) {
        if (transferOffset < oamOffset ||
            transferOffset > size ||
            size - transferOffset < 8)
            return NULL;

        maximum = hg_nclr_u32(p + transferOffset);
        arrayOffset = hg_nclr_u32(p + transferOffset + 4);

        if (!maximum || arrayOffset < 8 ||
            arrayOffset > size - transferOffset ||
            count > (size - transferOffset - arrayOffset) / 8)
            return NULL;

        oamEnd = transferOffset;
    }

    if (extendedOffset) {
        u32 n, attributeArray;

        if (extendedOffset < oamOffset ||
            extendedOffset > size ||
            size - extendedOffset < 16)
            return NULL;

        extension = p + extendedOffset;
        extensionSize = hg_nclr_u32(extension + 4);

        /* TACU is Nintendo's user-extended cell-attribute block. */
        if (hg_nclr_u32(extension) != 0x55434154u ||
            extensionSize < 16 ||
            extensionSize > size - extendedOffset ||
            hg_nclr_u16(extension + 8) != count)
            return NULL;

        attributeCount = hg_nclr_u16(extension + 10);
        attributeArray = hg_nclr_u32(extension + 12);

        if (!attributeCount ||
            attributeArray < 8 ||
            attributeArray > extensionSize - 8 ||
            count > (extensionSize - 8 - attributeArray) / 4)
            return NULL;

        attrArrayOffset = 8 + attributeArray;

        for (n = 0; n < count; ++n) {
            u32 relative = hg_nclr_u32(
                extension + attrArrayOffset + n * 4);
            u32 offset;

            if (relative > extensionSize - 8)
                return NULL;

            offset = 8 + relative;

            if (offset < attrArrayOffset + count * 4 ||
                attributeCount >
                    (extensionSize - offset) / sizeof(u32))
                return NULL;
        }

        if (extendedOffset < oamEnd)
            oamEnd = extendedOffset;
    }

    if (oamEnd < oamOffset)
        return NULL;

    allocation = sizeof(*bank) + (size_t)count * nativeStride;

    if (transferOffset)
        allocation += sizeof(NNSG2dVramTransferData)
            + (size_t)count * sizeof(NNSG2dCellVramTransferData);

    if (extendedOffset)
        allocation += sizeof(HGNativeCellAttrBlock)
            + (size_t)count * sizeof(const u32 *);

    bank = allocateBank(heap, allocation);
    if (!bank)
        return NULL;

    memset(bank, 0, allocation);
    cells = (u8 *)(bank + 1);

    for (i = 0; i < count; ++i) {
        const u8 *wire = p + cellsOffset + i * wireStride;
        NNSG2dCellData *cell =
            (NNSG2dCellData *)(cells + i * nativeStride);
        u32 numOam = hg_nclr_u16(wire);
        u32 relative = hg_nclr_u32(wire + 4);

        if (relative > oamEnd - oamOffset ||
            numOam > (oamEnd - oamOffset - relative) / 6) {
            releaseBank(bank);
            return NULL;
        }

        cell->numOAMAttrs = (u16)numOam;
        cell->cellAttr = hg_nclr_u16(wire + 2);
        cell->pOamAttrArray = (NNSG2dCellOAMAttrData *)
            (p + oamOffset + relative);

        if (attributes & 1)
            memcpy(((HGNativeCellWithBR *)cell)->bounds,
                   wire + 8, 8);
    }

    bank->numCells = (u16)count;
    bank->cellBankAttr = (u16)attributes;
    bank->pCellDataArrayHead = (NNSG2dCellData *)cells;
    bank->mappingMode = (CellMapping)mapping;

    cursor = cells + (size_t)count * nativeStride;

    if (transferOffset) {
        NNSG2dVramTransferData *transfer =
            (NNSG2dVramTransferData *)cursor;
        NNSG2dCellVramTransferData *records =
            (NNSG2dCellVramTransferData *)(transfer + 1);
        const u8 *wire =
            p + transferOffset + arrayOffset;

        transfer->szByteMax = maximum;
        transfer->pCellTransferDataArray = records;

        for (i = 0; i < count; ++i) {
            records[i].srcDataOffset =
                hg_nclr_u32(wire + i * 8);
            records[i].szByte =
                hg_nclr_u32(wire + i * 8 + 4);

            if (records[i].szByte > maximum) {
                releaseBank(bank);
                return NULL;
            }
        }

        bank->pVramTransferData = transfer;
        cursor = (u8 *)(records + count);
    }

    if (extendedOffset) {
        HGNativeCellAttrBlock *ext =
            (HGNativeCellAttrBlock *)cursor;
        const u32 **references =
            (const u32 **)(ext + 1);

        ext->signature = hg_nclr_u32(extension);
        ext->size = (u32)(
            sizeof(*ext) + count * sizeof(*references));
        ext->attributes.numCells = (u16)count;
        ext->attributes.numAttribute = (u16)attributeCount;
        ext->attributes.pCellAttrArray = references;

        for (i = 0; i < count; ++i) {
            u32 relative = hg_nclr_u32(
                extension + attrArrayOffset + i * 4);

            references[i] = (const u32 *)(
                extension + 8 + relative);
        }

        bank->pExtendedData = ext;
    }

    return bank;
}

static void adopt(View *v,void *p){Part *part=malloc(sizeof(*part));if(!part)fail("view allocation failed");*part=(Part){v->parts,p};v->parts=part;}

static void *attributes(View *v,const u8 *b,size_t n,size_t offset,unsigned count){
    if(!offset)return NULL;
    if(!hg_g2d_region(n,offset,1,16))return NULL;
    const u8 *e=b+offset;size_t size=hg_nclr_u32(e+4);unsigned attrs=hg_nclr_u16(e+10);size_t array=hg_nclr_u32(e+12);
    if(hg_nclr_u32(e)!=0x55434154u||size<16||size>n-offset||hg_nclr_u16(e+8)!=count||!attrs||array<8||!hg_g2d_region(size,8+array,count,4))return NULL;
    HGNativeCellAttrBlock *out=allocate(v,sizeof(*out)+(size_t)count*sizeof(u32 *));
    const u32 **values=(const u32 **)(out+1);out->signature=hg_nclr_u32(e);out->size=(u32)(sizeof(*out)+(size_t)count*sizeof(u32 *));
    out->attributes.numCells=count;out->attributes.numAttribute=attrs;out->attributes.pCellAttrArray=values;
    for(unsigned i=0;i<count;i++){size_t a=hg_nclr_u32(e+8+array+4*i);if(a<array+4*count||!hg_g2d_region(size,8+a,attrs,4))return NULL;values[i]=(const u32 *)(e+8+a);}
    return out;
}
static void *multicell(View *v,const u8 *b,size_t n){
    if(n<20)return NULL;unsigned count=hg_nclr_u16(b);size_t cells=hg_nclr_u32(b+4),hier=hg_nclr_u32(b+8),strings=hg_nclr_u32(b+12),ex=hg_nclr_u32(b+16);
    if(!count||cells<20||!hg_g2d_region(n,cells,count,8)||hier<cells+count*8||hier>n||(strings&&strings>=n))return NULL;
    NNSG2dMultiCellDataBank *out=allocate(v,sizeof(*out)+(size_t)count*sizeof(NNSG2dMultiCellData));
    NNSG2dMultiCellData *records=(void *)(out+1);out->numMultiCellData=count;out->pMultiCellDataArray=records;out->pHierarchyDataArray=(void *)(b+hier);out->pStringBank=strings?(void *)(b+strings):NULL;
    size_t end=n;if(ex&&ex<end)end=ex;if(strings&&strings<end)end=strings;
    if(end<hier||(hier&1))return NULL;
    for(unsigned i=0;i<count;i++){const u8 *p=b+cells+i*8;size_t rel=hg_nclr_u32(p+4);unsigned nodes=hg_nclr_u16(p);if((rel&1)||rel>end-hier||!hg_g2d_region(end,hier+rel,nodes,8))return NULL;records[i].numNodes=nodes;records[i].numCellAnim=hg_nclr_u16(p+2);records[i].pHierDataArray=(void *)(b+hier+rel);}
    if(ex){out->pExtendedData=attributes(v,b,n,ex,count);if(!out->pExtendedData)return NULL;}
    return out;
}

typedef struct FontBlock {size_t offset;u32 tag;void *native;const u8 *wire;size_t size;} FontBlock;
static void *font_lookup(FontBlock *blocks,unsigned count,size_t offset,u32 tag){if(!offset)return NULL;for(unsigned i=0;i<count;i++)if(blocks[i].offset==offset&&blocks[i].tag==tag)return blocks[i].native;return NULL;}
static void *font(View *v,const u8 *file,size_t size){
    if(hg_nclr_u16(file+6)<0x100)return NULL;
    unsigned count=hg_nclr_u16(file+14);size_t pos=hg_nclr_u16(file+12);if(!count||count>size/8)return NULL;
    FontBlock *blocks=allocate(v,count*sizeof(*blocks));G2dFontInfo *info=NULL;const u8 *wireInfo=NULL;
    for(unsigned i=0;i<count;i++){
        if(!hg_g2d_region(size,pos,1,8))return NULL;u32 tag=hg_nclr_u32(file+pos);size_t length=hg_nclr_u32(file+pos+4);if(length<8||length>size-pos)return NULL;
        const u8 *p=file+pos+8;size_t n=length-8;void *native=NULL;
        if(tag==(u32)'FINF'){
            if(n<20||info)return NULL;info=allocate(v,sizeof(*info));memcpy(info,p,8);wireInfo=p;native=info;
        }else if(tag==(u32)'CGLP'){
            if(n<8)return NULL;native=allocate(v,n);memcpy(native,p,n);
            if(hg_nclr_u16(file+6)<0x101)((G2dFontGlyph *)native)->GLYPH_FLAGS=0;
        }else if(tag==(u32)'CWDH'){
            if(n<8)return NULL;unsigned first=hg_nclr_u16(p),last=hg_nclr_u16(p+2);if(last<first||!hg_g2d_region(n,8,last-first+1,3))return NULL;
            G2dFontWidthBlock *w=allocate(v,offsetof(G2dFontWidthBlock,widthTable)+n-8);w->indexBegin=first;w->indexEnd=last;memcpy(w->widthTable,p+8,n-8);native=w;
        }else if(tag==(u32)'CMAP'){
            if(n<14)return NULL;unsigned first=hg_nclr_u16(p),last=hg_nclr_u16(p+2),method=hg_nclr_u16(p+4);if(last<first||method>2)return NULL;
            if(method==1&&!hg_g2d_region(n,12,last-first+1,2))return NULL;
            if(method==2&&!hg_g2d_region(n,14,hg_nclr_u16(p+12),4))return NULL;
            G2dFontCodeMap *m=allocate(v,offsetof(G2dFontCodeMap,mapInfo)+n-12);memcpy(m,p,8);memcpy(m->mapInfo,p+12,n-12);native=m;
        }
        blocks[i]=(FontBlock){pos+8,tag,native,p,n};pos+=length;
    }
    if(pos!=size||!info||!wireInfo)return NULL;
    info->pGlyph=font_lookup(blocks,count,hg_nclr_u32(wireInfo+8),(u32)'CGLP');
    info->pWidth=font_lookup(blocks,count,hg_nclr_u32(wireInfo+12),(u32)'CWDH');
    info->pMap=font_lookup(blocks,count,hg_nclr_u32(wireInfo+16),(u32)'CMAP');
    if(!info->pGlyph||(hg_nclr_u32(wireInfo+12)&&!info->pWidth)||(hg_nclr_u32(wireInfo+16)&&!info->pMap))return NULL;
    for(unsigned i=0;i<count;i++){
        FontBlock *b=&blocks[i];size_t offset=0;
        if(b->tag==(u32)'CWDH')offset=hg_nclr_u32(b->wire+4);
        else if(b->tag==(u32)'CMAP')offset=hg_nclr_u32(b->wire+8);else continue;
        void *next=font_lookup(blocks,count,offset,b->tag);if(offset&&!next)return NULL;
        if(b->tag==(u32)'CWDH')((G2dFontWidthBlock *)b->native)->pNext=next;else ((G2dFontCodeMap *)b->native)->pNext=next;
    }
    unsigned visited=0;for(G2dFontWidthBlock *w=info->pWidth;w;w=w->pNext)if(++visited>count)return NULL;
    visited=0;for(G2dFontCodeMap *m=info->pMap;m;m=m->pNext)if(++visited>count)return NULL;
    return info;
}

void *HG_ResourceView(void *file,uint32_t kind){
    if(!file)return NULL;enter();size_t size=HG_ResourceFileSize(file);if(!size){leave();return NULL;}
    Owner *owner=containing(file);
    if(!owner){HG_ResourceTrack(file,size,UINT_MAX);owner=find(file);}
    for(View *v=owner->views;v;v=v->next)if(v->file==file&&v->kind==kind){void *p=v->descriptor;leave();return p;}
    View *v=calloc(1,sizeof(*v));if(!v)fail("view allocation failed");v->file=file;v->kind=kind;
    const u8 *p=NULL;size_t n=0;char tag[4]={(char)kind,(char)(kind>>8),(char)(kind>>16),(char)(kind>>24)};
    char magic[4];memcpy(magic,file,4);p=hg_g2d_block(file,size,magic,tag,&n);
    if(kind==(u32)'FINF'&&!memcmp(file,"RTFN",4))v->descriptor=font(v,file,size);
    else if(p&&kind==(u32)'CHAR'){
        HG_NCGR_View wire;if(hg_ncgr_decode(file,size,&wire)){NNSG2dCharacterData *out=allocate(v,sizeof(*out));out->H=wire.height;out->W=wire.width;out->pixelFmt=wire.pixel_format;out->CHARACTER_MAPPING=wire.mapping;out->characterFmt=wire.character_format;out->szByte=wire.size;out->pRawData=(void *)wire.pixels;v->descriptor=out;}
    }else if(p&&kind==(u32)'PLTT'){
        HG_NCLR_View wire;if(hg_nclr_decode(file,size,&wire)){NNSG2dPaletteData *out=allocate(v,sizeof(*out));out->fmt=wire.format;out->bExtendedPlt=wire.extended;out->szByte=wire.size;out->pRawData=(void *)wire.colors;v->descriptor=out;}
    }else if(p&&kind==(u32)'PCMP'&&n>=8){
        unsigned count=hg_nclr_u16(p);size_t offset=hg_nclr_u32(p+4);if(offset>=8&&!(offset&1)&&hg_g2d_region(n,offset,count,2)){NNSG2dPaletteCompressInfo *out=allocate(v,sizeof(*out));out->numPalette=count;out->pPlttIdxTbl=(void *)(p+offset);v->descriptor=out;}
    }else if(p&&kind==(u32)'SCRN'&&n>=12&&hg_nclr_u32(p+8)<=n-12){
        // NSCR has inline u32 rawData[], not a serialized pointer. Its layout
        // is unchanged on ARM64; retain the original descriptor and payload.
        v->descriptor=(void *)p;
    }else if(p&&kind==(u32)'ABNK'){
        size_t bytes;if(hg_nanr_measure(p,n,&bytes)==HG_NANR_OK){HG_NANR_Bank *out=allocate(v,sizeof(*out));void *storage=allocate(v,bytes);if(hg_nanr_decode_into(p,n,storage,bytes,out)==HG_NANR_OK)v->descriptor=out;}
    }else if(p&&kind==(u32)'CEBK'){
        void *out=HGDecodeCellBank(file, 0, allocate_cells, free);if(out){adopt(v,out);v->descriptor=out;}
    }else if(p&&kind==(u32)'MCBK')v->descriptor=multicell(v,p,n);
    if(!v->descriptor){free_view(v);leave();return NULL;}
    v->next=owner->views;owner->views=v;void *result=v->descriptor;leave();return result;
}
