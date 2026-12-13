/* Native CPU/device boundaries for original, compiled ARM7 WL/WMSP and OS. */
#include <nitro.h>
#include "../../guest32/guest32.h"
#include "../../guest32/guest32_context.h"
#include "../../guest32/guest32_device.h"
#include "../../firmware/nvram.h"
#include "../radio/wifi_guest32.h"
#include "../radio/distribution_station.h"
#include "runtime.h"
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <limits.h>
#include <stdatomic.h>
#include "hw_masks.h"

extern void SIM_pxiInit(void), SIM_procPXI(void), SIM_procPXI7to9(void);
extern void HG_Wl32_LoadOriginalData(void *),HG_Arm7InitializeGlobals(void *);
extern unsigned HG_Wl32_HG_Arm7Boot(void *,unsigned);
extern void HG_Wl32_OSi_RescheduleThread(void *),HG_Wl32_OSi_ArrangeTimer(void *);
extern const uint32_t HG_Wl32_address_OS_IRQTable,HG_Wl32_address_OSi_ThreadInfo;
extern uint64_t _ll_udiv(uint64_t,uint64_t);
extern void guest32_OS_SpinWait(void *,uint32_t);
extern void guest32_MIi_CpuClear32(void *,uint32_t,uint32_t,uint32_t);
void HG_Wl32_MIi_CpuClear32(void *ram,uint32_t value,uint32_t out,uint32_t size){guest32_MIi_CpuClear32(ram,value,out,size);}


typedef struct {
    uint16_t count,control;
    uint64_t epoch,delivered;
} Timer;
typedef struct {
    void *ram;
    HG_WifiMac mac;
    G32_Device wifi;
    uint8_t wram[0x18000],ext[0x20000],bbp[256];
    uint32_t io[0x400/4];
    uint64_t epoch;
    Timer timer[4];
    unsigned polling;
    uint32_t wm_callback;
    HG_VirtualRadio radio;
    HG_DistributionStation station;
    unsigned station_loaded;
    struct {uint32_t count;int pattern;} blink;
    uint32_t shared_status;
    void *native_status;
} Arm7;
static Arm7 *active;
static atomic_uint acknowledge, ready;
void WMi_PortAcknowledge(void){atomic_store(&acknowledge,1);}
int HG_Arm7Ready(void){return atomic_load(&ready);}
static uint64_t now(void){struct timespec t;clock_gettime(CLOCK_MONOTONIC,&t);return (uint64_t)t.tv_sec*1000000000+t.tv_nsec;}
static void fatal(const char *why){fprintf(stderr,"ARM7 boundary: %s\n",why);abort();}
static uint32_t word(Arm7 *r,uint32_t a){uint32_t v;memcpy(&v,g32_resolve(r->ram,a,4,0),4);return v;}
static void poll(void *,void *);
static void *span(void *context,uint32_t a,uint32_t n){
    Arm7 *r=context;
    if(a>=0x037f8000 && (uint64_t)a+n<=0x03810000)return r->wram+(a-0x037f8000);
    if(a>=0x06000000 && (uint64_t)a+n<=0x06020000)return r->ext+(a-0x06000000);
    return r->wifi.span(r->wifi.context,a,n);
}
static uint64_t timer_value(Arm7 *r,unsigned i){
    static const unsigned prescale[]={1,64,256,1024};Timer *t=&r->timer[i];
    if(!(t->control&0x80))return t->count;
    return t->count+(now()-t->epoch)*33513982/1000000000/prescale[t->control&3];
}
static int read_bus(void *context,uint32_t a,uint32_t n,uint64_t *value){
    Arm7 *r=context;poll(r,r->ram);
    void *p=span(r,a,n);if(p){*value=0;memcpy(value,p,n);return n<=8;}
    if(a>=0x04808000 && a<0x04809000 && n==2){
        unsigned o=a-0x04808000;r->mac.timestamp_us=(now()-r->epoch)/1000;
        if(o==0){*value=0x1440;return 1;} /* virtual MAC revision */
        if(HG_WifiMacTryRead16(&r->mac,o,(uint16_t *)value))return 1;
        if(o==0x15e||o==0x180){*value=0;return 1;} /* synchronous BB/RF transaction complete */
        if(o==0x15c){*value=r->mac.regs[o/2];return 1;}
        if(o==0x044){*value=(uint16_t)now();return 1;}
        /* Passive RF state: powered down or listening.
         * Packet reception is instantaneous in the virtual MAC. */
        if(o==0x19c||o==0x214){
            unsigned listening=
                !(r->mac.regs[0x03c/2]&0x0300) &&
                (r->mac.regs[0x030/2]&0x8000);
            *value=(o==0x19c)
                ? (listening?0x0084:0x0046)
                : (listening?1:9);
            return 1;
        }
        if(o==0x290){*value=r->mac.regs[o/2];return 1;}
        if(o==0x032||o==0x048||o==0x0d0||o==0x0e0||o==0x1aa||o==0x1ae){*value=r->mac.regs[o/2];return 1;}
        if(o==0x08c||o==0x134||o==0x02c||o==0x036||o==0x168||o==0x040||o==0x03c||o==0x214){*value=r->mac.regs[o/2];return 1;}
        if(hg_arm7_reg_mask[o/2]){*value=r->mac.regs[o/2];return 1;}
    }
    if(a>=0x04000100&&a<0x04000110&&n==2){
        unsigned i=(a-0x04000100)/4;*value=(a&2)?r->timer[i].control:(uint16_t)timer_value(r,i);return 1;
    }
    if(a>=0x04000204&&a+n<=0x04000218){*value=0;memcpy(value,(uint8_t *)r->io+(a-0x04000000),n);return n<=4;}
    if(a==0x04000304&&n==2){*value=r->io[0x304/4];return 1;}
    if(a==0x04000006&&n==2){*value=((now()-r->epoch)/1000*263/16743)%263;return 1;}
    if(a==0x04000004&&n==2){*value=r->io[1];return 1;}
    fprintf(stderr,"ARM7 unsupported read 0x%08x width=%u\n",a,n);return 0;
}
static int write_bus(void *context,uint32_t a,uint32_t n,uint64_t value){
    Arm7 *r=context;poll(r,r->ram);
    /* ARM7 BIOS is physically read-only (0x00000000..0x00003fff).
     * Stores have no effect. Reads require the real BIOS protection semantics
     * and remain unsupported; this aperture never becomes ordinary RAM. */
    if((uint64_t)a+n<=0x4000)return 1;
    void *p=span(r,a,n);if(p){if(n>8)return 0;memcpy(p,&value,n);return 1;}
    if(a>=0x04808000&&a<0x04809000&&n==2){
        unsigned o=a-0x04808000;
        /* TX request-enable clear/set and busy reset. A request enable alone
         * does not transmit; passive scanning never starts a TX descriptor. */
        if(o==0x0ac){r->mac.regs[0x0b0/2]&=~(uint16_t)value;return 1;}
        if(o==0x0ae){r->mac.regs[0x0b0/2]|=(uint16_t)value;return 1;}
        if(o==0x0b4){r->mac.regs[0x0b6/2]&=~(uint16_t)value;return 1;}
        if(o==0x290){r->mac.regs[o/2]=value&1;return 1;}
        if(o==0x032||o==0x048||o==0x0d0||o==0x0e0||o==0x1aa||o==0x1ae){r->mac.regs[o/2]=value;return 1;}
        if(o==0x08c||o==0x134||o==0x02c||o==0x036||o==0x168){r->mac.regs[o/2]=value;return 1;}
        if(o==0x040){r->mac.regs[o/2]=value;r->mac.regs[0x03c/2]=(value&1)?0x200:0;return 1;}
        /* W_POWERSTATE: synchronous virtual RF wakeup.
         * Bit 9 is hardware-owned; IRQ11 signals wakeup completion. */
        if(o==0x03c){
            uint16_t *state=&r->mac.regs[0x03c/2];
            if(value&2){
                unsigned asleep=*state&0x0200;
                *state&=~0x0302;
                if(asleep)
                    r->mac.regs[0x010/2]|=1u<<11;
            }
            return 1;
        }
        if(HG_WifiMacWrite16(&r->mac,o,value))return 1;
        if(o==0x158){
            r->mac.regs[o/2]=value;unsigned index=value&255;
            if((value&0xf000)==0x5000)r->bbp[index]=(uint8_t)r->mac.regs[0x15a/2];
            else if((value&0xf000)==0x6000)r->mac.regs[0x15c/2]=r->bbp[index];
            else return 0;
            return 1;
        }
        if(o==0x17c){
            r->mac.regs[o/2]=value;
            uint32_t rf=((uint32_t)value<<16)|r->mac.regs[0x17e/2];
            if((rf&0xfff00)==0x50000 && (rf&255)>=1 && (rf&255)<=14){
                HG_RadioSetChannel(&r->radio,rf&255);
            }
            return 1;
        }
        if(o==0x15a||o==0x17e||o==0x184||o==0x160){r->mac.regs[o/2]=value;return 1;}
        if(hg_arm7_reg_mask[o/2]){r->mac.regs[o/2]=value&hg_arm7_reg_mask[o/2];return 1;}
    }
    if(a>=0x04000100&&a<0x04000110&&n==2){
        unsigned i=(a-0x04000100)/4;Timer *t=&r->timer[i];
        if(a&2){t->control=value;t->epoch=now();t->delivered=0;}else {t->count=value;t->epoch=now();t->delivered=0;}
        return 1;
    }
    if(a>=0x04000204&&a+n<=0x04000218){
        if(a==0x04000214&&n==4)r->io[0x214/4]&=~(uint32_t)value;
        else memcpy((uint8_t *)r->io+(a-0x04000000),&value,n);
        return n<=4;
    }
    if(a==0x04000304&&n==2){r->io[0x304/4]=value;return 1;}
    if(a==0x04000004&&n==2){r->io[1]=value;return 1;}
    fprintf(stderr,"ARM7 unsupported write 0x%08x width=%u value=0x%llx\n",a,n,(unsigned long long)value);return 0;
}
static void poll(void *context,void *ram){
    Arm7 *r=context;if(r->polling)return;r->polling=1;
    if(atomic_exchange(&acknowledge,0)){
        uint16_t *flag=g32_resolve(ram,0x027fff96,2,0);*flag&=~1;
    }
    if(r->station_loaded){
        uint64_t us=(now()-r->epoch)/1000;
        HG_StationTick(&r->station,&r->radio,us);
        HG_RadioFrame frame;
        while(HG_RadioReceive(&r->radio,&frame)){
            r->mac.timestamp_us=us;
            if(HG_WifiMacReceive(&r->mac,&frame))r->station.received++;
        }
        if(HG_WifiMacIRQPending(&r->mac))r->io[0x214/4]|=1u<<24;
    }
    for(unsigned i=0;i<4;i++)if((r->timer[i].control&0xc0)==0xc0){
        uint64_t overflows=timer_value(r,i)>>16;
        if(overflows>r->timer[i].delivered){r->timer[i].delivered=overflows;r->io[0x214/4]|=1u<<(3+i);}
    }
    uint32_t pending=r->io[0x214/4]&r->io[0x210/4];
    if(pending&&(r->io[0x208/4]&1)&&!(*g32_cpsr(ram)&0x80)){
        unsigned bit=__builtin_ctz(pending);r->io[0x214/4]&=~(1u<<bit);
        uint32_t handler=word(r,HG_Wl32_address_OS_IRQTable+4*bit);
        uint16_t *depth=g32_resolve(ram,HG_Wl32_address_OSi_ThreadInfo+2,2,0);
        uint32_t psr=*g32_cpsr(ram);++*depth;*g32_cpsr(ram)|=0x80;
        guest32_thread_entry(ram,handler,0);
        --*depth;*g32_cpsr(ram)=psr;r->polling=0;
        HG_Wl32_OSi_RescheduleThread(ram);return;
    }
    r->polling=0;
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
    r->ram=g32_create_ds(0x02001000);if(!r->ram)return 2;active=r;r->epoch=now();
    HG_WifiMacReset(&r->mac);r->wifi=HG_WifiGuest32Device(&r->mac);
    if(!HG_RadioInit(&r->radio))fatal("virtual radio initialization");
    const char *station=getenv("HEARTGOLD_RADIO_STATION");
    if(station && *station){if(!HG_StationLoad(&r->station,station,0))fatal("station input");r->station_loaded=1;}
    G32_Device device={.context=r,.begin=0x037f8000,.end=0x06020000,.read=read_bus,.write=write_bus,.span=span,.poll=poll,.low_end=0x4000};
    if(!g32_bind_device(r->ram,&device))fatal("device address space rejected");
    g32_context_arm7(r->ram);HG_Wl32_LoadOriginalData(r->ram);HG_Arm7InitializeGlobals(r->ram);
    r->io[0x208/4]=1;unsigned manager=1;
    fprintf(stderr,"ARM7 executing original %s\n",manager?"WMSP_Init -> WL_InitDriver":"WL_InitDriver");
    unsigned result=HG_Wl32_HG_Arm7Boot(r->ram,manager);
    fprintf(stderr,"ARM7 original initialization returned errors=0x%x WM_callback_ready=%d\n",result,PXI_IsCallbackReady(PXI_FIFO_TAG_WM,PXI_PROC_ARM7));
    atomic_store(&ready,!result&&manager&&PXI_IsCallbackReady(PXI_FIFO_TAG_WM,PXI_PROC_ARM7));
    return !result;
}
void HG_Arm7Poll(void){if(active)poll(active,active->ram);}
