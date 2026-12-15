/* Host SPI firmware service for original NitroDWC. */
#include "../runtime/image_file.h"
#include <nitro/pxi/common/fifo.h>
#include "nvram.h"
#include <stdint.h>
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define FLASH_SIZE 0x40000u
#define BIND_CAP 32
static int wel;
static uint16_t words[16];
static unsigned expected, bad, active;
static struct {uint32_t id, bytes; void *ptr;} binds[BIND_CAP];
static uint32_t serial;

static HGImageFile flash;
static HGFileLock transaction_lock = HG_FILE_LOCK;
static HGFileLock io_lock = HG_FILE_LOCK;

static void acquire(void) { HG_FileAcquire(&transaction_lock); }
static void release(void) { HG_FileRelease(&transaction_lock); }

static int io(uint32_t pos, void *ptr, uint32_t bytes, int writing) {
    HG_FileAcquire(&io_lock);
    int ok = HG_ImageTransfer(&flash, pos, ptr, bytes, writing ? HG_WRITE : HG_READ);
    HG_FileRelease(&io_lock);
    return ok;
}

static _Thread_local uint32_t transaction_owner;
void HG_NVRAM_Lock(uint32_t owner) {
    if (!owner || transaction_owner) abort();
    acquire(); transaction_owner=owner;
}
void HG_NVRAM_Unlock(uint32_t owner) {
    if (!owner || transaction_owner!=owner) abort();
    transaction_owner=0; release();
}
uint8_t HG_NVRAM_ReadStatus(void) {
    if(!transaction_owner)acquire();
    uint8_t status=wel?2:0;
    if(!transaction_owner)release();
    return status;
}
void HG_NVRAM_Reset(void) {
    if(!transaction_owner)acquire();
    wel=0;
    if(!transaction_owner)release();
}

static int span(uint32_t pos, uint32_t bytes) {
    return bytes && pos <= flash.size && bytes <= flash.size-pos;
}
int HG_NVRAM_ReadBytes(uint32_t address,void *out,uint32_t bytes){
    if(!out||!flash.initialized||!span(address,bytes))return 0;
    if(!transaction_owner)acquire();
    int result=io(address,out,bytes,0);
    if(!transaction_owner)release();
    return result;
}
uint32_t HG_NVRAM_BindBuffer(void *p, uint32_t bytes) {
    if (!flash.initialized || !p || !bytes) return 0;
    uint32_t id = 0;
    acquire();
    for (unsigned i=0;i<BIND_CAP;i++) if (!binds[i].ptr && serial < 0x0fffffffu) {
        id = 0xe0000000u | ++serial;
        binds[i].id=id; binds[i].ptr=p; binds[i].bytes=bytes; break;
    }
    release();
    return id;
}
void HG_NVRAM_UnbindBuffer(uint32_t id, void *p, uint32_t bytes) {
    if (!id) return;
    int found=0;
    acquire();
    for (unsigned i=0;i<BIND_CAP;i++) if (binds[i].id==id && binds[i].ptr==p && binds[i].bytes==bytes) {
        memset(&binds[i],0,sizeof binds[i]); found=1; break;
    }
    release();
    if (!found) abort();
}
static void *resolve(uint32_t id, uint32_t bytes) {
    void *p=NULL;
    acquire();
    for (unsigned i=0;i<BIND_CAP;i++) if (binds[i].id==id && binds[i].ptr && bytes<=binds[i].bytes) {
        p=binds[i].ptr; break;
    }
    release();
    return p;
}
static uint8_t execute(uint8_t command, unsigned count) {
    uint32_t addr=((uint32_t)(words[0]&255)<<16)|words[1], size=0, id=0;
    void *ptr;
    switch (command) {
    case 0x20: if(count!=1)return 2; wel=1; return 0; // WREN
    case 0x21: case 0x2d: if(count!=1)return 2; wel=0; return 0; // WRDI/reset
    case 0x22: // RDSR, split pointer in three original SPI words
        if(count!=3)return 2;
        id=((uint32_t)(words[0]&255)<<24)|((uint32_t)words[1]<<8)|(words[2]>>8);
        ptr=resolve(id,1); if(!ptr)return 2;
        *(uint8_t *)ptr=wel?2:0; return 0;
    case 0x23: case 0x24: // READ
        if(count!=6)return 2;
        size=((uint32_t)words[2]<<16)|words[3];
        id=((uint32_t)words[4]<<16)|words[5];
        if(!span(addr,size) || !(ptr=resolve(id,size)))return 2;
        return io(addr,ptr,size,0)?0:3;
    case 0x25: case 0x26: // original page-write protocol
        if(count!=5)return 2;
        size=words[2]; id=((uint32_t)words[3]<<16)|words[4];
        if(!span(addr,size) || !(ptr=resolve(id,size)))return 2;
        if(!wel)return 3;
        wel=0;
        if(size > 256-(addr&255))size=256-(addr&255);
        return io(addr, ptr, size, 1) ? 0:3;
    default: return 1; // do not invent unsupported firmware operations
    }
}
static void on_nvram(PXIFifoTag tag, uPtr raw, BOOL err) {
    if (tag!=PXI_FIFO_TAG_NVRAM || raw>UINT32_MAX) abort();
    uint32_t word=(uint32_t)raw;
    if(word&0x02000000u) {expected=bad=0; active=1; memset(words,0,sizeof words);}
    if(!active)return;
    unsigned index=(word>>16)&15u;
    if(err || index!=expected || expected>=16)bad=1;
    else {words[index]=(uint16_t)word; expected++;}
    if(!(word&0x01000000u))return;
    uint8_t cmd=(uint8_t)(words[0]>>8);
    uint8_t status=bad?2:execute(cmd,expected);
    active=0;
    uint32_t answer=0x03000000u|((uint32_t)(cmd|0x80)<<8)|status;
    if(PXI_SendWordByFifo7(PXI_FIFO_TAG_NVRAM,answer,FALSE)!=PXI_FIFO_SUCCESS)abort();
}

int HG_NVRAM_Initialize(const char *path)
{
    if (!HG_ImageOpen(&flash, path, HG_IMAGE_FIRMWARE, FLASH_SIZE)) return 0;
    if (flash.created) {
        uint8_t location[2] = {0xc0, 0x7f}; /* 0x3fe00 / 8; DWC pages start at 0x3fa00. */
        if (!io(0x20, location, sizeof location, 1)) goto fail;
    }
    PXI_SetFifoRecvCallback7(PXI_FIFO_TAG_NVRAM, on_nvram);
    if (PXI_IsCallbackReady(PXI_FIFO_TAG_NVRAM, PXI_PROC_ARM7)) return 1;
    PXI_SetFifoRecvCallback7(PXI_FIFO_TAG_NVRAM, NULL);
fail:
    HG_ImageRollback(&flash, path);
    return 0;
}

void HG_NVRAM_Shutdown(void)
{
    if (!flash.initialized) return;
    PXI_SetFifoRecvCallback7(PXI_FIFO_TAG_NVRAM, NULL);
    HG_ImageClose(&flash);
}
