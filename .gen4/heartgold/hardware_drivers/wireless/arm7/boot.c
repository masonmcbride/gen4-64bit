/* ARM7 environment entry. All queue, heap, scheduler and driver logic is SDK C. */
#include "wl_internal.h"
#include <nitro/os/alloc.h>
#include <nitro/os/tick.h>
#include <stddef.h>
typedef char check_context[sizeof(OSContext)==72?1:-1];
typedef char check_thread[sizeof(OSThread)==164?1:-1];
typedef char check_state[offsetof(OSThread,state)==72?1:-1];
typedef char check_top[offsetof(OSThread,stackTop)==116?1:-1];
typedef char check_bottom[offsetof(OSThread,stackBottom)==120?1:-1];
extern void WMSP_Init(u8 *,u32 *);
static WlWork driver;
static u32 stack[0x600/4], stations[0x1c0/4];
static WlInitParam parameters;
static OSMessageQueue request,indicate;
static OSMessage request_messages[2],indicate_messages[4];
static u32 config[]={3,7,3,9,5,8,4};

/* Original NitroSpMain wireless firmware publication.
 * Source: sub/lib/src/sp_main.c.
 * All addresses remain original ARM7 guest coordinates. */
extern void NVRAM_ReadDataBytes(u32, u32, u8 *);
extern u16 WMSP_GetAllowedChannel(u16);

static void HG_Arm7PublishWirelessSettings(void) {
    u8 mac[6];
    u16 channels;

    NVRAM_ReadDataBytes(0x36, 6, mac);
    {
        u8 *dst = (u8 *)0x027ffcf4;
        MI_CpuCopy8(mac, dst, 6);
        NVRAM_ReadDataBytes(0x3c, 2, (u8 *)&channels);
        *(u16 *)(dst + 6) =
            WMSP_GetAllowedChannel(((u32)channels << 15) >> 16);
    }
}

u32 HG_Arm7Boot(u32 manager) {
    OS_InitThread();
    HG_Arm7PublishWirelessSettings();
    void *heap=OS_InitAlloc(OS_ARENA_WRAM_SUBPRIV,(void *)0x03800000,(void *)0x0380e000,1);
    OSHeapHandle id=OS_CreateHeap(OS_ARENA_WRAM_SUBPRIV,heap,(void *)0x0380e000);
    OS_SetCurrentHeap(OS_ARENA_WRAM_SUBPRIV,id);
    OS_InitTick();OS_InitAlarm();
    parameters.work=&driver;parameters.stack=stack+0x600/4;
    parameters.stackSize=sizeof(stack);parameters.priority=4;
    parameters.heap.mode=0;parameters.heap.source.arena=OS_ARENA_WRAM_SUBPRIV;parameters.heap.sink.heap=id;
    parameters.camTable=stations;parameters.camTableSize=sizeof(stations);parameters.unk_1c=0x40;
    if(manager)WMSP_Init((u8 *)&parameters,config);
    else {
        OS_InitMessageQueue(&request,request_messages,2);
        OS_InitMessageQueue(&indicate,indicate_messages,4);
        parameters.requestQueue=&request;parameters.indicateQueue=&indicate;
        return WL_InitDriver(&parameters);
    }
    return driver.param.errors;
}
