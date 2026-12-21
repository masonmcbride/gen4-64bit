#define _POSIX_C_SOURCE 200809L
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#ifdef _WIN32
#include <io.h>
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include "../common/guest32/guest32.h"
#else
#include <unistd.h>
#endif
#include <nitro/pxi/common/fifo.h>
#include <dwc/dwc_bm_internal.h>
_Static_assert(sizeof(uPtr) == sizeof(void *), "PXI host pointer width");
_Static_assert(PXI_FIFO_TAG_NVRAM == 4 && PXI_PROC_ARM7 == 1 && PXI_FIFO_SUCCESS == 0, "SPI protocol");
#include "nvram.h"
static PXIFifoCallback callback, reply;
DwcBmNvramState gDwcBmNvramState;
_Alignas(32) u8 Work[32];

/* Loop the original ARM9 commands through the host ARM7 endpoint. */
void DC_InvalidateRange(void *address, u32 size) {}
void DC_StoreRange(const void *address, u32 size) {}
OSTick OS_GetTick(void) { return 0; }
void SVC_WaitByLoop(s32 ticks) { abort(); }
void PXI_SetFifoRecvCallback(int tag, PXIFifoCallback fn) {
    assert(tag == PXI_FIFO_TAG_NVRAM);
    reply = fn;
}
int PXI_SendWordByFifo(int tag, uPtr word, BOOL err) {
    assert(reply && tag == PXI_FIFO_TAG_NVRAM && !err);
    callback(tag, word, err);
    return PXI_FIFO_SUCCESS;
}

static uint32_t response;
static int completions;
void PXI_SetFifoRecvCallback7(int tag,PXIFifoCallback fn){assert(tag==PXI_FIFO_TAG_NVRAM);callback=fn;}
BOOL PXI_IsCallbackReady(int tag,PXIProc proc){return tag==PXI_FIFO_TAG_NVRAM && proc==PXI_PROC_ARM7 && callback!=NULL;}
int PXI_SendWordByFifo7(int tag, uPtr word, BOOL err) {
    assert(tag == PXI_FIFO_TAG_NVRAM && !err);
    response = word;
    completions++;
    if (reply) reply(tag, word, err);
    return PXI_FIFO_SUCCESS;
}
static void send(uint16_t *words,int n,int cmd,int status){
    completions=0;
    for(int i=0;i<n;i++)callback(PXI_FIFO_TAG_NVRAM,
       ((uint32_t)i<<16)|words[i] | (i==0 ? 0x02000000u:0)|(i==n-1?0x01000000u:0),FALSE);
    assert(completions==1 && response==(0x03000000u|((cmd|0x80u)<<8)|status));
}
int main(int argc, char **argv){
#ifdef _WIN32
    char path[MAX_PATH];
    assert(argc == 2 && GetTempFileNameA(argv[1], "ntr", 0, path));
    assert(!unlink(path));
#else
    (void)argc; (void)argv;
    /* CTest runs in the build directory. */
    char path[]="hg-compact-fw-XXXXXX";
    int fd=mkstemp(path);assert(fd>=0);close(fd);unlink(path);
#endif
    assert(HG_NVRAM_Initialize(path));
#ifdef _WIN32
    void *pages = NULL;
    assert(!Gen4_AllocateGuestMemory(&pages, 4096, 1024));
    char *buf = pages;
#else
    char *buf = malloc(1024);
#endif
    assert(buf && (uintptr_t)buf > UINT32_MAX);
    uint32_t id=HG_NVRAM_BindBuffer(buf,1024);assert(id>=0xe0000000u);
    uint16_t rd[6]={0x2300,0x20,0,32,(uint16_t)(id>>16),(uint16_t)id};
    send(rd,6,0x23,0);assert((uint8_t)buf[0]==0xc0 && (uint8_t)buf[1]==0x7f);
    rd[0]=0x2303;rd[1]=0xfa00;rd[3]=256;
    send(rd,6,0x23,0); for(int i=0;i<256;i++)assert((uint8_t)buf[i]==0xff);
    uint16_t wren[]={0x2000};send(wren,1,0x20,0);
    uint16_t status[3]={0x22e0,0,(uint16_t)((id&255)<<8)};status[0]|=(uint16_t)(id>>24);
    status[1]=(uint16_t)(id>>8);send(status,3,0x22,0);assert((uint8_t)buf[0]==2);
    memset(buf,0x5a,256);
    uint16_t wr[5]={0x2503,0xfa00,256,(uint16_t)(id>>16),(uint16_t)id};
    send(wr,5,0x25,0);send(status,3,0x22,0);assert((uint8_t)buf[0]==0);
    memset(buf,0,256);send(rd,6,0x23,0);for(int i=0;i<256;i++)assert((uint8_t)buf[i]==0x5a);
    HG_NVRAM_UnbindBuffer(id,buf,1024);
    send(rd,6,0x23,2);
    HG_NVRAM_Shutdown();
    assert(HG_NVRAM_Initialize(path));
    id=HG_NVRAM_BindBuffer(buf,1024);
    rd[4]=(uint16_t)(id>>16);rd[5]=(uint16_t)id;
    send(rd,6,0x23,0);for(int i=0;i<256;i++)assert((uint8_t)buf[i]==0x5a);
    HG_NVRAM_UnbindBuffer(id,buf,1024);
    assert(verify(buf, 0x3fa00, 256, buf + 256));
    assert(!readNvram(0x3ffff, 2, buf));
    /* Leave room for data but no status token. A failed read must unwind. */
    uint32_t held[31];
    for (unsigned i = 0; i < 31; ++i) {
        held[i] = HG_NVRAM_BindBuffer(buf + i, 1);
        assert(held[i]);
    }
    assert(!readNvram(0x20, 2, buf));
    uint32_t last = HG_NVRAM_BindBuffer(buf, 2);
    assert(last && !HG_NVRAM_BindBuffer(buf, 1));
    HG_NVRAM_UnbindBuffer(last, buf, 2);
    for (unsigned i = 0; i < 31; ++i) HG_NVRAM_UnbindBuffer(held[i], buf + i, 1);
    memset(buf, 0x6c, 256);
    writeNvram(0x3fb00, 256, buf);
    assert(writeDisable() && !HG_NVRAM_ReadStatus());
    HG_NVRAM_Shutdown();
    assert(HG_NVRAM_Initialize(path));
    assert(verify(buf, 0x3fb00, 256, buf + 256));
    HG_NVRAM_Shutdown();
    unlink(path);
#ifdef _WIN32
    Gen4_ReleaseGuestMemory(buf);
#else
    free(buf);
#endif
    puts("PASS native NVRAM: generated layout, protocol, callback, write persistence, ABI");
}
