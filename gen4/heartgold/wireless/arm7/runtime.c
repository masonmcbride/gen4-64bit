/* Native CPU/device boundaries for original, compiled ARM7 WL/WMSP and OS. */
#include <nitro.h>
#include "../../../common/guest32/guest32.h"
#include "firmware/nvram.h"
#include "runtime/ntr_native.h"
#include <nitro/wm/native_compat.h>
#include "runtime/arm7.h"
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <limits.h>
#include <stdatomic.h>
#include "hw_masks.h"

extern void SIM_pxiInit(void), SIM_procPXI(void), SIM_procPXI7to9(void);
extern void HG_Wl32_LoadOriginalData(void *),HG_Arm7InitializeGlobals(void *);
extern unsigned HG_Wl32_HG_Arm7Boot(void *,unsigned);
extern void HG_Wl32_OSi_RescheduleThread(void *),HG_Wl32_OSi_ArrangeTimer(void *);
extern const uint32_t HG_Wl32_address_OS_IRQTable,HG_Wl32_address_OSi_ThreadInfo;
extern void guest32_OS_SpinWait(void *,uint32_t);
extern void guest32_MIi_CpuClear32(void *,uint32_t,uint32_t,uint32_t);
void HG_Wl32_MIi_CpuClear32(void *ram,uint32_t value,uint32_t out,uint32_t size){guest32_MIi_CpuClear32(ram,value,out,size);}


typedef struct {
    HG_Arm7Bus bus;
    void *ram;
    uint32_t wm_callback;
    struct {uint32_t count;int pattern;} blink;
    uint32_t shared_status;
    void *native_status;
} Arm7;
static Arm7 *active;
static atomic_uint ready;
int HG_Arm7Ready(void){return atomic_load(&ready);}
static void fatal(const char *why)
{
    fprintf(stderr, "ARM7 boundary: %s\n", why);
    abort();
}

static void poll(void *context, void *ram)
{
    HG_Arm7Bus *bus = context;
    if (bus->polling) return;
    bus->polling = true;
    HG_Arm7ConsumeWmAcknowledgement(ram);
    uint32_t pending = HG_Arm7Pending(bus);
    if (pending && !(*g32_cpsr(ram) & 0x80)) {
        unsigned bit = __builtin_ctz(pending);
        bus->io[0x214 / 4] &= ~(1u << bit);
        uint32_t handler = g32_load_ram(ram, HG_Wl32_address_OS_IRQTable + 4 * bit, 4, 0);
        uint16_t *depth = g32_resolve(ram, HG_Wl32_address_OSi_ThreadInfo + 2, 2, 0);
        uint32_t psr = *g32_cpsr(ram);
        ++*depth;
        *g32_cpsr(ram) |= 0x80;
        guest32_thread_entry(ram, handler, 0);
        --*depth;
        *g32_cpsr(ram) = psr;
        bus->polling = false;
        HG_Wl32_OSi_RescheduleThread(ram);
    } else bus->polling = false;
}

/* The existing native FIFO owns transport and readiness. The guest callback is
 * dispatched only on this ARM7 owner, with a checked guest address. */
static void wm_receive(PXIFifoTag tag,uPtr data,BOOL error){
    Arm7 *r=active;if(!r||!r->wm_callback)fatal("WM callback has no original owner");
    void *native=(void*)data;
    uint16_t api;memcpy(&api,native,2);
    uint32_t guest=g32_borrow_native_bytes(r->ram,native,256);
    if(api==0){
        WMPortInitRequest request;memcpy(&request,native,sizeof request);
        if(r->shared_status)fatal("repeated initialization requires original teardown");
        void *work=g32_allocate(r->ram,0x300,32);
        void *status=g32_allocate(r->ram,0x7d0,32);
        r->shared_status=g32_encode(r->ram,status,0x7d0,0);r->native_status=request.status;
        uint32_t wire[]={0,g32_encode(r->ram,work,0x300,0),r->shared_status,
            g32_borrow_native_bytes(r->ram,request.fifo,256),request.flags};
        memcpy(native,wire,sizeof wire);
    }else if(api==10){
        /* Measured native WmScanRequest: pointer at 8, time at 16.
         * Original ARM32 request: pointer at 4, time at 8. */
        uint8_t input[24],wire[16]={0};void *buffer;
        memcpy(input,native,sizeof input);memcpy(&buffer,input+8,sizeof buffer);
        memcpy(wire,input,4);
        uint32_t out=g32_borrow_native_bytes(r->ram,buffer,192);
        memcpy(wire+4,&out,4);memcpy(wire+8,input+16,8);memcpy(native,wire,sizeof wire);
    }else if(api!=1&&api!=2&&api!=11)fatal("WM operation outside passive scan boundary");
    extern void HG_Wl32_WmspPxiCallback(void *,uint32_t,uint32_t,uint32_t);
    HG_Wl32_WmspPxiCallback(r->ram,tag,guest,error);
}
void HG_Wl32_PXI_Init(void *ram){(void)ram;PXI_Init();}
void HG_Wl32_PXI_SetFifoRecvCallback(void *ram,unsigned tag,unsigned code){
    if(!active||active->ram!=ram||tag!=PXI_FIFO_TAG_WM)fatal("unproved ARM7 PXI callback domain");
    active->wm_callback=code;PXI_SetFifoRecvCallback7(tag,code?wm_receive:NULL);
}
int HG_Wl32_PXI_SendWordByFifo(void *ram,unsigned tag,unsigned data,unsigned error){
    if(!active||active->ram!=ram)fatal("PXI owner mismatch");
    /* Raw guest words remain coordinates. Typed ARM9 integration supplies the
     * corresponding coherent view; never reinterpret one as a native pointer. */
    if(active->native_status){
        uint8_t *src=g32_resolve(ram,active->shared_status,0x7d0,0),*dst=active->native_status;
        /* WmStatus scalar ranges around its sole native pointer. */
        memcpy(dst,src,0x7c);
        uint32_t pointer;memcpy(&pointer,src+0x7c,4);
        if(pointer)fatal("MP status pointer outside passive scan boundary");
        void *empty=NULL;memcpy(dst+0x80,&empty,sizeof empty);
        memcpy(dst+0x88,src+0x80,0x7d0-0x80);
    }
    /* Publish the original ARM7 firmware-derived channel mask
     * into native ARM9 shared memory before FIFO notification. */
    uint16_t allowed;
    memcpy(&allowed,g32_resolve(ram,0x027ffcfa,2,0),2);
    memcpy((void *)((uintptr_t)HW_MAIN_MEM_SHARED+0xcfa),
           &allowed,2);

    void *reply=g32_resolve(ram,data,256,0);
    return PXI_SendWordByFifo7(tag,(uPtr)reply,error);
}
int HG_Wl32_OS_GetLockID(void *ram){(void)ram;return OS_GetLockIDForProcessor(1);}
void HG_Wl32_SPI_Lock(void *ram,unsigned id){(void)ram;HG_NVRAM_Lock(id);}
void HG_Wl32_SPI_Unlock(void *ram,unsigned id){(void)ram;HG_NVRAM_Unlock(id);}
void HG_Wl32_NVRAM_ReadDataBytes(void *ram,unsigned address,unsigned bytes,unsigned out){
    if(!HG_NVRAM_ReadBytes(address,g32_resolve(ram,out,bytes,0),bytes))fatal("firmware read outside existing owner/extent");
}
void HG_Wl32_NVRAM_ReadStatusRegister(void *ram,unsigned out){*(uint8_t*)g32_resolve(ram,out,1,0)=HG_NVRAM_ReadStatus();}
void HG_Wl32_NVRAM_SoftwareReset(void *ram){(void)ram;HG_NVRAM_Reset();}
void HG_Wl32_MI_WaitDma(void *ram,unsigned channel){(void)ram;MI_WaitDma(channel);}
/* Original power_manager_driver.c PM_SetLEDPattern stores; this device owns
 * the ARM7 indicator state. No PM transport or firmware owner is duplicated. */
void HG_Wl32_PM_SetLEDPattern(void *ram,unsigned pattern){
    if(!active||active->ram!=ram)fatal("LED owner mismatch");
    if((int)pattern<=15){active->blink.pattern=(int)pattern;active->blink.count=0;}
}
/* Unsupported terminal hardware transitions.
 * Never return success for an unimplemented operation.
 * Passive scanning must not reach these boundaries. */
void HG_Wl32_CTRDG_VibPulseEdgeUpdate(void *ram, uint32_t pulse)
{
    (void)ram;
    (void)pulse;
    fatal("ARM7 cartridge vibration shutdown not implemented");
}

void HG_Wl32___Veneer_SVC_Halt(void *ram)
{
    (void)ram;
    fatal("ARM7 terminal BIOS halt not implemented");
}

void HG_Wl32_SND_BeginSleep(void *ram)
{
    (void)ram;
    fatal("ARM7 sound sleep transition not implemented");
}
uint64_t HG_Wl32__ll_udiv(void *ram,uint64_t a,uint64_t b){(void)ram;return _ll_udiv(a,b);}
unsigned HG_Wl32__u32_div_f(void *ram,unsigned a,unsigned b){(void)ram;if(!b)fatal("unproved BIOS divide-by-zero result");return a/b;}
int HG_Wl32__s32_div_f(void *ram,int a,int b){(void)ram;if(!b||(a==INT_MIN&&b==-1))fatal("unproved exceptional signed BIOS division");return a/b;}
void HG_Wl32_VENEER_SVC_WaitByLoop(void *ram,unsigned count){guest32_OS_SpinWait(ram,count);}

int HG_Arm7Start(void){
    if(active)return HG_Arm7Ready();
    Arm7 *r=calloc(1,sizeof *r);if(!r)return 2;
    r->ram = g32_create_ds(0x02001000);
    if (!r->ram) {
        free(r);
        return 2;
    }
    active = r;
    G32_Device device = HG_Arm7Device(&r->bus, r->ram, hg_arm7_reg_mask, poll);
    if (!device.context) fatal("virtual radio initialization");
    const char *station = getenv("HEARTGOLD_RADIO_STATION");
    if (station && *station) {
        if (!HG_StationLoad(&r->bus.station, station, 0)) fatal("station input");
        r->bus.station_loaded = true;
    }
    if(!g32_bind_device(r->ram,&device))fatal("device address space rejected");
    g32_context_arm7(r->ram);HG_Wl32_LoadOriginalData(r->ram);HG_Arm7InitializeGlobals(r->ram);
    r->bus.io[0x208/4]=1;unsigned manager=1;
    fprintf(stderr,"ARM7 executing original %s\n",manager?"WMSP_Init -> WL_InitDriver":"WL_InitDriver");
    unsigned result=HG_Wl32_HG_Arm7Boot(r->ram,manager);
    fprintf(stderr,"ARM7 original initialization returned errors=0x%x WM_callback_ready=%d\n",result,PXI_IsCallbackReady(PXI_FIFO_TAG_WM,PXI_PROC_ARM7));
    atomic_store(&ready,!result&&manager&&PXI_IsCallbackReady(PXI_FIFO_TAG_WM,PXI_PROC_ARM7));
    return !result;
}
void HG_Arm7Poll(void){if(active)poll(&active->bus,active->ram);}

void HG_InitializeArm7Wireless(void)
{
    const char *station = getenv("HEARTGOLD_RADIO_STATION");
    if (!station || !*station) return;
    OS_Init();
    HG_ConfigureArm7Runtime(HG_Arm7Start, HG_Arm7Poll);
}
