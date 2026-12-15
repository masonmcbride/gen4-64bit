/* SPDX-License-Identifier: MIT */
/* DS serialized resource -> owner-scoped, aligned ARM64 descriptors.
 * No relocation writes are made to the original file or any payload. */
#include <nitro.h>
#ifdef GEN4_PLATINUM_G2D
#include <nnsys/g2d.h>
#include <nnsys/g2d/fmt/g2d_Font_data.h>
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
typedef NNSG2dCharacterDataMapingType CellMapping;
#define GLYPH_FLAGS rotation
#define CHARACTER_MAPPING mapingType
#endif
#include "resource_native.h"
#include <string.h>
#include <pthread.h>
#include <stdlib.h>
#include <stdio.h>
#include <limits.h>

/* These are DS records, never host pointers. Parse little-endian scalar fields
 * with the existing decoders; declarations document/assert the disk ABI. */
typedef struct {uint16_t h,w;uint32_t format,mapping,character_format,size,data;} HG_WireNCGR;
typedef struct {uint32_t format,extended,size,data;} HG_WireNCLR;
typedef struct {uint16_t width,height,color,format;uint32_t size;} HG_WireNSCR;
typedef struct {uint16_t count,attributes;uint32_t cells,mapping,transfer,strings,extended;} HG_WireNCER;
typedef struct {uint16_t oams,attributes;uint32_t data;} HG_WireCell;
typedef struct {uint16_t sequences,frames;uint32_t sequence_array,frame_array,contents,strings,extended;} HG_WireNANR;
typedef struct {uint16_t frames,loop;uint32_t type,mode,array;} HG_WireSequence;
typedef struct {uint32_t content;uint16_t duration,pad;} HG_WireFrame;
typedef struct {uint16_t count,pad;uint32_t cells,hierarchy,strings,extended;} HG_WireNMCR;
typedef struct {uint16_t nodes,animations;uint32_t hierarchy;} HG_WireMultiCell;
typedef struct {uint8_t type;int8_t linefeed;uint16_t alternate;uint8_t widths[3],encoding;uint32_t glyph,width,map;} HG_WireFINF;
_Static_assert(sizeof(HG_WireNCGR)==24 && offsetof(HG_WireNCGR,data)==20,"NCGR wire ABI");
_Static_assert(sizeof(HG_WireNCLR)==16 && offsetof(HG_WireNCLR,data)==12,"NCLR wire ABI");
_Static_assert(sizeof(HG_WireNSCR)==12,"NSCR wire ABI");
_Static_assert(sizeof(HG_WireNCER)==24 && sizeof(HG_WireCell)==8,"NCER wire ABI");
_Static_assert(sizeof(HG_WireNANR)==24 && sizeof(HG_WireSequence)==16 && sizeof(HG_WireFrame)==8,"NANR/NMAR wire ABI");
_Static_assert(sizeof(HG_WireNMCR)==20 && sizeof(HG_WireMultiCell)==8,"NMCR wire ABI");
_Static_assert(sizeof(HG_WireFINF)==20,"NFTR FINF wire ABI");

static inline bool hg_g2d_region(size_t size, size_t offset, size_t count, size_t stride) {
    return offset <= size && stride && count <= (size - offset) / stride;
}

// HeartGold's battle backgrounds (a/0/0/7, members 3..25) omit the final
// 16-byte position block but retain it in both NCGR header counts. Require
// the complete 32x32, 8bpp character block before accepting the shorter file.
static bool battle_ncgr(const unsigned char *file, size_t length) {
    return length == 0x10030 && !memcmp(file, "RGCN", 4) &&
        HG_ReadLE16(file+4) == 0xfeff && HG_ReadLE16(file+6) == 0x101 &&
        HG_ReadLE32(file+8) == length+16 && HG_ReadLE16(file+12) == 16 &&
        HG_ReadLE16(file+14) == 2 && !memcmp(file+16, "RAHC", 4) &&
        HG_ReadLE32(file+20) == length-16 && HG_ReadLE16(file+24) == 32 &&
        HG_ReadLE16(file+26) == 32 && HG_ReadLE32(file+28) == 4 &&
        HG_ReadLE32(file+40) == 0x10000 && HG_ReadLE32(file+44) == 24;
}

const unsigned char *hg_g2d_block(const void *bytes, size_t length,
        const char magic[4], const char tag[4], size_t *payload_size) {
    *payload_size=0;
    if (!bytes || length < 16) return NULL;
    const unsigned char *file=bytes;
    if (memcmp(file,magic,4) || HG_ReadLE16(file+4)!=0xfeff) return NULL;
    size_t end=HG_ReadLE32(file+8), cursor=HG_ReadLE16(file+12);
    unsigned blocks=HG_ReadLE16(file+14);
    if (end > length && battle_ncgr(file, length)) {
        end = length;
        blocks = 1;
    }
    if (end>length || cursor<16 || cursor>end) return NULL;
    const unsigned char *found=NULL;
    for (unsigned i=0;i<blocks;++i) {
        if (end-cursor<8) return NULL;
        const unsigned char *block=file+cursor;
        size_t size=HG_ReadLE32(block+4);
        if (size<8 || size>end-cursor) return NULL;
        if (!memcmp(block,tag,4)) {
            if (found) return NULL;
            found=block+8;*payload_size=size-8;
        }
        cursor+=size;
    }
    if (!found || cursor!=end) return NULL;
    return found;
}
bool hg_nclr_decode(const void *bytes, size_t length, HG_NCLR_View *out) {
    if (!out) return false;
    memset(out,0,sizeof(*out));
    size_t size;
    const unsigned char *payload=hg_g2d_block(bytes,length,"RLCN","TTLP",&size);
    if (!payload || size<16) return false;
    size_t offset=HG_ReadLE32(payload+12), raw=HG_ReadLE32(payload+8);
    if (offset<16 || offset>size || (offset&1) || (raw&1))
        return false;

    // NCLR compressed palette resources distinguish declared palette
    // capacity from the physically stored palette entries.
    if (raw > size-offset) {
        size_t cmpSize = 0;
        const unsigned char *cmp =
            hg_g2d_block(bytes,length,"RLCN","PMCP",&cmpSize);

        if (!cmp || cmpSize < 8)
            return false;

        const size_t count = HG_ReadLE16(cmp);
        const size_t tableOffset = HG_ReadLE32(cmp+4);
        const uint32_t format = HG_ReadLE32(payload);
        const size_t paletteBytes =
            format == 3 ? 32 : format == 4 ? 512 : 0;

        if (!paletteBytes || !count ||
            tableOffset < 8 || (tableOffset & 1) ||
            tableOffset > cmpSize ||
            count > (cmpSize-tableOffset)/2 ||
            count > (size-offset)/paletteBytes ||
            count > raw/paletteBytes)
            return false;

        raw = count * paletteBytes;
    }
    out->format=HG_ReadLE32(payload);out->extended=HG_ReadLE32(payload+4);
    out->size=(uint32_t)raw;out->colors=payload+offset;return true;
}

bool hg_ncgr_decode(const void *bytes, size_t length, HG_NCGR_View *out) {
    if (!out) return false;
    memset(out,0,sizeof(*out));
    size_t size;
    const unsigned char *payload=hg_g2d_block(bytes,length,"RGCN","RAHC",&size);
    if (!payload || size<24) return false;
    size_t offset=HG_ReadLE32(payload+20), raw=HG_ReadLE32(payload+16);
    if (offset<24 || offset>size || raw>size-offset) return false;
    out->height=HG_ReadLE16(payload);out->width=HG_ReadLE16(payload+2);
    out->pixel_format=HG_ReadLE32(payload+4);out->mapping=HG_ReadLE32(payload+8);
    out->character_format=HG_ReadLE32(payload+12);
    out->size=(uint32_t)raw;out->pixels=payload+offset;return true;
}

_Static_assert(sizeof(void *) == 8 && sizeof(size_t) == 8, "native resource bridge requires a 64-bit ABI");
_Static_assert(sizeof(NNSG2dCharacterData)==32 && offsetof(NNSG2dCharacterData,pRawData)==24,"native NCGR ABI");
_Static_assert(sizeof(NNSG2dPaletteData)==24 && offsetof(NNSG2dPaletteData,pRawData)==16,"native NCLR ABI");
_Static_assert(sizeof(NNSG2dScreenData)==16 && offsetof(NNSG2dScreenData,rawData)==12,"fixed NSCR ABI");
_Static_assert(sizeof(NNSG2dCellData)==16 && sizeof(NNSG2dCellDataBank)==48,"native NCER ABI");
_Static_assert(sizeof(NNSG2dAnimBankData)==48 && sizeof(NNSG2dAnimSequenceData)==24 && sizeof(NNSG2dAnimFrameData)==16,"native animation ABI");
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
void HG_ResourceResize(void *base,size_t size){enter();Owner *o=find(base);if(o){for(View *v=o->views;v;v=v->next){size_t start=(uintptr_t)v->file-(uintptr_t)base;size_t length=HG_ResourceFileSize(v->file);if(start>size||!length||length>size-start)fail("resize would truncate a retained resource");}o->size=size;}leave();}
size_t HG_ResourceViewCount(void){size_t n=0;enter();for(size_t i=0;i<1024;i++)for(Owner *o=owners[i];o;o=o->next)for(View *v=o->views;v;v=v->next)n++;leave();return n;}
size_t HG_ResourceFileSize(const void *file) {
    if (!file) return 0;
    enter();
    Owner *o = containing(file);
    size_t available = o ? o->size - ((uintptr_t)file - (uintptr_t)o->base) : SIZE_MAX;
    size_t n = available >= 16 ? HG_ReadLE32((const u8 *)file + 8) : 0;
    if (n > available && battle_ncgr(file, available)) n = available;
    if (n < 16 || n > available) n = 0;
    leave();
    return n;
}
int HG_ResourceIsNative(const void *p){int yes=0;enter();for(size_t i=0;i<1024&&!yes;i++)for(Owner *o=owners[i];o&&!yes;o=o->next)for(View *v=o->views;v;v=v->next){
    if(v->descriptor==p){yes=1;break;}
    void *extended=NULL;
    if(v->kind==(u32)'CEBK')extended=((NNSG2dCellDataBank *)v->descriptor)->pExtendedData;
    else if(v->kind==(u32)'MCBK')extended=((NNSG2dMultiCellDataBank *)v->descriptor)->pExtendedData;
    if(extended && (const u8 *)extended+8==(const u8 *)p){yes=1;break;}
}leave();return yes;}
void HG_ResourceRequireNative(const void *p){if(!HG_ResourceIsNative(p))fail("legacy in-place unpack requires an already-decoded native descriptor; use GetUnpacked on the original file");}

/* Extended animation attributes have nested offsets relative to their bank.
 * Keep the native block contiguous so the SDK can advance by blkSize. */
typedef struct {
    NNSG2dUserExDataBlock header;
    NNSG2dUserExAnimAttrBank bank;
} AnimationAttributes;
_Static_assert(offsetof(AnimationAttributes, bank) == 8, "animation attribute header");

typedef struct {
    u8 *storage;
    size_t used;
} AttributeLayout;

static size_t reserve(AttributeLayout *layout, size_t bytes)
{
    const size_t mask = _Alignof(void *) - 1;
    size_t offset = (layout->used + mask) & ~mask;
    layout->used = offset + bytes;
    return offset;
}

static bool attr_region(size_t size, size_t offset, unsigned count, unsigned stride)
{
    return (!count || offset >= 8) && offset % 4 == 0
        && hg_g2d_region(size, offset, count, stride);
}

/* The measure and write passes visit the same fields. Counts are 16-bit,
 * offsets are 32-bit and the host must fit the expanded layout in size_t. */
static bool animation_attributes(AttributeLayout *layout, const u8 *bank, size_t size)
{
    u16 count = HG_ReadLE16(bank), attributes = HG_ReadLE16(bank + 2);
    size_t table = HG_ReadLE32(bank + 4);
    if (!attr_region(size, table, count, 12))
        return false;

    AnimationAttributes *out = (void *)layout->storage;
    layout->used = sizeof(*out);
    size_t start = reserve(layout, count * sizeof(NNSG2dUserExAnimSequenceAttr));
    NNSG2dUserExAnimSequenceAttr *sequences = out ? (void *)(layout->storage + start) : NULL;
    for (unsigned i = 0; i < count; ++i) {
        const u8 *s = bank + table + i * 12;
        u16 frames = HG_ReadLE16(s);
        size_t values = HG_ReadLE32(s + 4), offsets = HG_ReadLE32(s + 8);
        if (!attr_region(size, values, attributes, 4) || !attr_region(size, offsets, frames, 4))
            return false;
        size_t bytes = attributes * sizeof(u32);
        size_t data = reserve(layout, bytes);
        size_t array = reserve(layout, frames * sizeof(NNSG2dUserExAnimFrameAttr));
        if (out) {
            sequences[i].numFrames = frames;
            sequences[i].pad16 = HG_ReadLE16(s + 2);
            sequences[i].pAttr = (void *)(layout->storage + data);
            sequences[i].pAnmFrmAttrArray = (void *)(layout->storage + array);
            for (unsigned k = 0; k < attributes; ++k)
                sequences[i].pAttr[k] = HG_ReadLE32(bank + values + 4*k);
        }
        for (unsigned j = 0; j < frames; ++j) {
            size_t frame = HG_ReadLE32(bank + offsets + j * 4);
            if (!attr_region(size, frame, attributes, 4))
                return false;
            size_t item = reserve(layout, bytes);
            if (layout->used > UINT32_MAX)
                return false;
            if (out) {
                u32 *dest = (void *)(layout->storage + item);
                sequences[i].pAnmFrmAttrArray[j].pAttr = dest;
                for (unsigned k = 0; k < attributes; ++k)
                    dest[k] = HG_ReadLE32(bank + frame + 4*k);
            }
        }
    }
    if (layout->used > UINT32_MAX)
        return false;
    if (out) {
        out->header.blkTypeID = NNS_G2D_USEREXBLK_ANMATTR;
        out->header.blkSize = (u32)layout->used;
        out->bank.numSequences = count;
        out->bank.numAttribute = attributes;
        out->bank.pAnmSeqAttrArray = sequences;
    }
    return true;
}

static NNSG2dAnimBankData *animation(View *view, const u8 *b, size_t size)
{
    if (size < sizeof(HG_WireNANR))
        return NULL;
    u16 nseq = HG_ReadLE16(b), nframe = HG_ReadLE16(b + 2);
    size_t seq = HG_ReadLE32(b + 4), frames = HG_ReadLE32(b + 8);
    size_t contents = HG_ReadLE32(b + 12), strings = HG_ReadLE32(b + 16);
    size_t ext = HG_ReadLE32(b + 20);
    if (!hg_g2d_region(size, seq, nseq, 16) || !hg_g2d_region(size, frames, nframe, 8)
        || (nseq && (seq < 24 || !nframe)) || (nframe && (frames < 24 || !contents))
        || contents >= size || strings >= size
        || (nseq && seq < frames + nframe * 8 && frames < seq + nseq * 16))
        return NULL;

    size_t storage = sizeof(NNSG2dAnimBankData) + nseq * sizeof(NNSG2dAnimSequenceData)
                   + nframe * sizeof(NNSG2dAnimFrameData);
    NNSG2dAnimBankData *out = allocate(view, storage);
    out->numSequences = nseq;
    out->numTotalFrames = nframe;
    out->pSequenceArrayHead = (void *)(out + 1);
    out->pFrameArrayHead = (void *)(out->pSequenceArrayHead + nseq);
    out->pAnimContents = contents ? (void *)(b + contents) : NULL;
    out->pStringBank = strings ? (void *)(b + strings) : NULL;
    for (unsigned i = 0; i < nframe; ++i) {
        const u8 *f = b + frames + i * 8;
        size_t offset = HG_ReadLE32(f);
        if (offset >= size - contents)
            return NULL;
        NNSG2dAnimFrameData *frame = &out->pFrameArrayHead[i];
        frame->pContent = (void *)(b + contents + offset);
        frame->frames = HG_ReadLE16(f + 4);
        frame->pad16 = HG_ReadLE16(f + 6);
    }
    for (unsigned i = 0; i < nseq; ++i) {
        const u8 *s = b + seq + i * 16;
        u16 count = HG_ReadLE16(s), loop = HG_ReadLE16(s + 2);
        size_t first = HG_ReadLE32(s + 12);
        if (first % 8 || first / 8 + count > nframe || (count && loop >= count))
            return NULL;
        NNSG2dAnimSequenceData *sequence = &out->pSequenceArrayHead[i];
        sequence->numFrames = count;
        sequence->loopStartFrameIdx = loop;
        sequence->animType = HG_ReadLE32(s + 4);
        sequence->playMode = (NNSG2dAnimationPlayMode)HG_ReadLE32(s + 8);
        sequence->pAnmFrameArray = out->pFrameArrayHead + first / 8;
    }
    if (ext) {
        if (ext < 24 || ext % 4 || !hg_g2d_region(size, ext, 1, 16)
            || HG_ReadLE32(b + ext) != NNS_G2D_USEREXBLK_ANMATTR)
            return NULL;
        size_t length = HG_ReadLE32(b + ext + 4);
        if (length < 16 || length % 4 || length > size - ext)
            return NULL;
        AttributeLayout layout = {0};
        if (!animation_attributes(&layout, b + ext + 8, length - 8))
            return NULL;
        layout.storage = allocate(view, layout.used);
        if (!animation_attributes(&layout, b + ext + 8, length - 8))
            return NULL;
        out->pExtendedData = layout.storage;
    }
    return out;
}

/* Cell descriptors borrow their OAM data from the original resource. */
typedef struct HGNativeCellWithBR {
    NNSG2dCellData cell;
    uint8_t bounds[8];
} HGNativeCellWithBR;
_Static_assert(sizeof(HGNativeCellWithBR) == 24, "native bounding-cell stride");

typedef struct HGNativeCellAttrBlock {
    u32 signature;
    u32 size;
    struct {
        u16 numCells;
        u16 numAttribute;
        const u32 **pCellAttrArray;
    } attributes;
} HGNativeCellAttrBlock;

/* NCER and NMCR both store TACU offsets relative to the bank after the
 * eight-byte header. Validate all ranges before allocating native pointers. */
typedef struct {
    const u8 *bank;
    u16 count, attributes;
    u32 table;
} CellAttributes;

static bool read_attributes(CellAttributes *out, const u8 *data, size_t size, size_t offset, unsigned count)
{
    if (!hg_g2d_region(size, offset, 1, 16))
        return false;
    const u8 *block = data + offset;
    size_t length = HG_ReadLE32(block + 4);
    if (HG_ReadLE32(block) != 0x55434154u || length < 16 || length > size - offset)
        return false;

    const u8 *bank = block + 8;
    size_t payload = length - 8;
    u16 attributes = HG_ReadLE16(bank + 2);
    u32 table = HG_ReadLE32(bank + 4);
    if (HG_ReadLE16(bank) != count || !attributes || table < 8 || !hg_g2d_region(payload, table, count, 4))
        return false;
    for (unsigned i = 0; i < count; ++i) {
        size_t pos = HG_ReadLE32(bank + table + 4*i);
        if (pos < table + 4*count || !hg_g2d_region(payload, pos, attributes, 4))
            return false;
    }
    *out = (CellAttributes){bank, (u16)count, attributes, table};
    return true;
}

static size_t attribute_bytes(unsigned count)
{
    return sizeof(HGNativeCellAttrBlock) + count * sizeof(const u32 *);
}

static void *bind_attributes(HGNativeCellAttrBlock *block, const CellAttributes *data)
{
    const u32 **values = (const u32 **)(block + 1);
    block->signature = 0x55434154u;
    block->size = (u32)attribute_bytes(data->count);
    block->attributes.numCells = data->count;
    block->attributes.numAttribute = data->attributes;
    block->attributes.pCellAttrArray = values;
    for (unsigned i = 0; i < data->count; ++i)
        values[i] = (const u32 *)(data->bank + HG_ReadLE32(data->bank + data->table + 4*i));
    return block;
}

static NNSG2dCellDataBank *cell_bank(View *v, const u8 *p, size_t size)
{
    if (size < sizeof(HG_WireNCER))
        return NULL;
    u16 count = HG_ReadLE16(p), attributes = HG_ReadLE16(p + 2);
    size_t cellsOffset = HG_ReadLE32(p + 4);
    size_t transferOffset = HG_ReadLE32(p + 12);
    size_t extendedOffset = HG_ReadLE32(p + 20);
    if (!count || (attributes & ~1u) || HG_ReadLE32(p + 16))
        return NULL;

    size_t wireStride = sizeof(HG_WireCell) + (attributes ? 8 : 0);
    size_t nativeStride = attributes ? sizeof(HGNativeCellWithBR) : sizeof(NNSG2dCellData);
    if (cellsOffset < sizeof(HG_WireNCER) || !hg_g2d_region(size, cellsOffset, count, wireStride))
        return NULL;

    size_t oamOffset = cellsOffset + count * wireStride;
    size_t oamEnd = size;
    size_t allocation = sizeof(NNSG2dCellDataBank) + count * nativeStride;
    const u8 *transfers = NULL;
    u32 maximum = 0;
    if (transferOffset) {
        if (transferOffset < oamOffset || !hg_g2d_region(size, transferOffset, 1, 8))
            return NULL;
        maximum = HG_ReadLE32(p + transferOffset);
        size_t array = HG_ReadLE32(p + transferOffset + 4);
        if (!maximum || array < 8 || !hg_g2d_region(size - transferOffset, array, count, 8))
            return NULL;
        transfers = p + transferOffset + array;
        oamEnd = transferOffset;
        allocation += sizeof(NNSG2dVramTransferData) + count * sizeof(NNSG2dCellVramTransferData);
    }

    CellAttributes extension;
    if (extendedOffset) {
        if (extendedOffset < oamOffset || !read_attributes(&extension, p, size, extendedOffset, count))
            return NULL;
        if (extendedOffset < oamEnd)
            oamEnd = extendedOffset;
        allocation += attribute_bytes(count);
    }

    NNSG2dCellDataBank *bank = allocate(v, allocation);
    u8 *cells = (u8 *)(bank + 1);
    bank->numCells = count;
    bank->cellBankAttr = attributes;
    bank->pCellDataArrayHead = (NNSG2dCellData *)cells;
    bank->mappingMode = (CellMapping)HG_ReadLE32(p + 8);

    for (unsigned i = 0; i < count; ++i) {
        const u8 *wire = p + cellsOffset + i * wireStride;
        NNSG2dCellData *cell = (NNSG2dCellData *)(cells + i * nativeStride);
        u16 numOam = HG_ReadLE16(wire);
        size_t relative = HG_ReadLE32(wire + 4);
        if ((relative & 1) || !hg_g2d_region(oamEnd - oamOffset, relative, numOam, 6))
            return NULL;
        cell->numOAMAttrs = numOam;
        cell->cellAttr = HG_ReadLE16(wire + 2);
        cell->pOamAttrArray = (NNSG2dCellOAMAttrData *)(p + oamOffset + relative);
        if (attributes)
            memcpy(((HGNativeCellWithBR *)cell)->bounds, wire + 8, 8);
    }

    u8 *cursor = cells + count * nativeStride;
    if (transfers) {
        NNSG2dVramTransferData *transfer = (NNSG2dVramTransferData *)cursor;
        NNSG2dCellVramTransferData *records = (NNSG2dCellVramTransferData *)(transfer + 1);
        transfer->szByteMax = maximum;
        transfer->pCellTransferDataArray = records;
        for (unsigned i = 0; i < count; ++i) {
            records[i].srcDataOffset = HG_ReadLE32(transfers + 8*i);
            records[i].szByte = HG_ReadLE32(transfers + 8*i + 4);
            if (records[i].szByte > maximum)
                return NULL;
        }
        bank->pVramTransferData = transfer;
        cursor = (u8 *)(records + count);
    }
    if (extendedOffset)
        bank->pExtendedData = bind_attributes((HGNativeCellAttrBlock *)cursor, &extension);
    return bank;
}

static void *multicell(View *v,const u8 *b,size_t n){
    if(n<20)return NULL;unsigned count=HG_ReadLE16(b);size_t cells=HG_ReadLE32(b+4),hier=HG_ReadLE32(b+8),strings=HG_ReadLE32(b+12),ex=HG_ReadLE32(b+16);
    if(!count||cells<20||!hg_g2d_region(n,cells,count,8)||hier<cells+count*8||hier>n||(strings&&strings>=n))return NULL;
    NNSG2dMultiCellDataBank *out=allocate(v,sizeof(*out)+(size_t)count*sizeof(NNSG2dMultiCellData));
    NNSG2dMultiCellData *records=(void *)(out+1);out->numMultiCellData=count;out->pMultiCellDataArray=records;out->pHierarchyDataArray=(void *)(b+hier);out->pStringBank=strings?(void *)(b+strings):NULL;
    size_t end=n;if(ex&&ex<end)end=ex;if(strings&&strings<end)end=strings;
    if(end<hier||(hier&1))return NULL;
    for(unsigned i=0;i<count;i++){const u8 *p=b+cells+i*8;size_t rel=HG_ReadLE32(p+4);unsigned nodes=HG_ReadLE16(p);if((rel&1)||rel>end-hier||!hg_g2d_region(end,hier+rel,nodes,8))return NULL;records[i].numNodes=nodes;records[i].numCellAnim=HG_ReadLE16(p+2);records[i].pHierDataArray=(void *)(b+hier+rel);}
    if (ex) {
        CellAttributes attrs;
        if (!read_attributes(&attrs, b, n, ex, count)) return NULL;
        out->pExtendedData = bind_attributes(allocate(v, attribute_bytes(count)), &attrs);
    }
    return out;
}

typedef struct FontBlock {size_t offset;u32 tag;void *native;const u8 *wire;size_t size;} FontBlock;
static void *font_lookup(FontBlock *blocks,unsigned count,size_t offset,u32 tag){if(!offset)return NULL;for(unsigned i=0;i<count;i++)if(blocks[i].offset==offset&&blocks[i].tag==tag)return blocks[i].native;return NULL;}
static void *font(View *v,const u8 *file,size_t size){
    if(HG_ReadLE16(file+6)<0x100)return NULL;
    unsigned count=HG_ReadLE16(file+14);size_t pos=HG_ReadLE16(file+12);if(!count||count>size/8)return NULL;
    FontBlock *blocks=allocate(v,count*sizeof(*blocks));G2dFontInfo *info=NULL;const u8 *wireInfo=NULL;
    for(unsigned i=0;i<count;i++){
        if(!hg_g2d_region(size,pos,1,8))return NULL;u32 tag=HG_ReadLE32(file+pos);size_t length=HG_ReadLE32(file+pos+4);if(length<8||length>size-pos)return NULL;
        const u8 *p=file+pos+8;size_t n=length-8;void *native=NULL;
        if(tag==(u32)'FINF'){
            if(n<20||info)return NULL;info=allocate(v,sizeof(*info));memcpy(info,p,8);wireInfo=p;native=info;
        }else if(tag==(u32)'CGLP'){
            if(n<8)return NULL;native=allocate(v,n);memcpy(native,p,n);
            if(HG_ReadLE16(file+6)<0x101)((G2dFontGlyph *)native)->GLYPH_FLAGS=0;
        }else if(tag==(u32)'CWDH'){
            if(n<8)return NULL;unsigned first=HG_ReadLE16(p),last=HG_ReadLE16(p+2);if(last<first||!hg_g2d_region(n,8,last-first+1,3))return NULL;
            G2dFontWidthBlock *w=allocate(v,offsetof(G2dFontWidthBlock,widthTable)+n-8);w->indexBegin=first;w->indexEnd=last;memcpy(w->widthTable,p+8,n-8);native=w;
        }else if(tag==(u32)'CMAP'){
            if(n<14)return NULL;unsigned first=HG_ReadLE16(p),last=HG_ReadLE16(p+2),method=HG_ReadLE16(p+4);if(last<first||method>2)return NULL;
            if(method==1&&!hg_g2d_region(n,12,last-first+1,2))return NULL;
            if(method==2&&!hg_g2d_region(n,14,HG_ReadLE16(p+12),4))return NULL;
            G2dFontCodeMap *m=allocate(v,offsetof(G2dFontCodeMap,mapInfo)+n-12);memcpy(m,p,8);memcpy(m->mapInfo,p+12,n-12);native=m;
        }
        blocks[i]=(FontBlock){pos+8,tag,native,p,n};pos+=length;
    }
    if(pos!=size||!info||!wireInfo)return NULL;
    info->pGlyph=font_lookup(blocks,count,HG_ReadLE32(wireInfo+8),(u32)'CGLP');
    info->pWidth=font_lookup(blocks,count,HG_ReadLE32(wireInfo+12),(u32)'CWDH');
    info->pMap=font_lookup(blocks,count,HG_ReadLE32(wireInfo+16),(u32)'CMAP');
    if(!info->pGlyph||(HG_ReadLE32(wireInfo+12)&&!info->pWidth)||(HG_ReadLE32(wireInfo+16)&&!info->pMap))return NULL;
    for(unsigned i=0;i<count;i++){
        FontBlock *b=&blocks[i];size_t offset=0;
        if(b->tag==(u32)'CWDH')offset=HG_ReadLE32(b->wire+4);
        else if(b->tag==(u32)'CMAP')offset=HG_ReadLE32(b->wire+8);else continue;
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
        unsigned count=HG_ReadLE16(p);size_t offset=HG_ReadLE32(p+4);if(offset>=8&&!(offset&1)&&hg_g2d_region(n,offset,count,2)){NNSG2dPaletteCompressInfo *out=allocate(v,sizeof(*out));out->numPalette=count;out->pPlttIdxTbl=(void *)(p+offset);v->descriptor=out;}
    }else if(p&&kind==(u32)'SCRN'&&n>=12&&HG_ReadLE32(p+8)<=n-12){
        // NSCR has inline u32 rawData[], not a serialized pointer. Its layout
        // is unchanged on ARM64; retain the original descriptor and payload.
        v->descriptor=(void *)p;
    } else if (p && kind == (u32)'ABNK') {
        v->descriptor = animation(v, p, n);
    } else if (p && kind == (u32)'CEBK') {
        v->descriptor = cell_bank(v, p, n);
    } else if (p && kind == (u32)'MCBK') {
        v->descriptor = multicell(v, p, n);
    }
    if(!v->descriptor){free_view(v);leave();return NULL;}
    v->next=owner->views;owner->views=v;void *result=v->descriptor;leave();return result;
}
