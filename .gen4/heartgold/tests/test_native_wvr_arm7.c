/* Original WVR lifecycle over real native PXI queues, with a test WM backend.
 * This backend exercises loader semantics; it provides no network service. */
#include <nitro.h>
#include <assert.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include "wmsp_internal.h"
#include "wvr_arm7.h"

extern void SIM_pxiInit(void), SIM_procPXI(void), SIM_procPXI7to9(void);
extern void WVR_Init(s32);
extern OSThread wvrThread;
extern PXIFifoCallback FifoRecvCallbackTable7[PXI_MAX_FIFO_TAG];
WmspWork wmspW;
static atomic_int starts;
static int stops, leds, completions;
static WVRResult completed;
static void *completedArg;

static void wmCallback(PXIFifoTag tag, uPtr data, BOOL err) { assert(0); }
void WMSP_Init(WlInitParam *driver, u32 *config) {
    const u32 expected[] = {3, 7, 3, 9, 5, 8, 4};
    assert(!memcmp(config, expected, sizeof(expected)));
    assert((uintptr_t)driver->work > UINT32_MAX && (uintptr_t)driver->stack > UINT32_MAX);
    assert(driver->heap.mode == 0 && driver->heap.source.arena == 8);
    assert(driver->heap.sink.heap == 23);
    assert(driver->stackSize == 0x600 && driver->priority == 4);
    assert(driver->unk_1c == 0x40 && driver->camTableSize == 0x1c0);
    assert((uintptr_t)driver->camTable > UINT32_MAX);
    /* Both queues must fit as native pointers without overlapping DMA/heap. */
    driver->requestQueue = &wmspW.requestQueue;
    driver->indicateQueue = &wmspW.indicateQueue;
    assert(driver->heap.source.arena == 8 && driver->heap.sink.heap == 23);
    OS_InitMessageQueue(&wmspW.pxiQueue, wmspW.pxiMsgs, 32);
    OS_InitMessageQueue(&wmspW.replyQueue, wmspW.replyMsgs, 4);
    OS_InitMessageQueue(&wmspW.requestQueue, wmspW.requestMsgs, 2);
    OS_InitMessageQueue(&wmspW.indicateQueue, wmspW.indicateMsgs, 4);
    PXI_SetFifoRecvCallback7(PXI_FIFO_TAG_WM, wmCallback);
    atomic_fetch_add(&starts, 1);
}
void WMSP_CancelVAlarm(void) { assert(0); }
void WMSP_CancelAllAlarms(void) { assert(0); }
OSThread *WMSP_GetRequestThread(void) { return NULL; }
OSThread *WMSP_GetIndicateThread(void) { return NULL; }
void WL_Terminate(void) { stops++; }
u16 *WMSP_GetBuffer4Callback2Wm9(void) { assert(0); return NULL; }
void WMSP_ReturnResult2Wm9(void *buf) { assert(0); }
void HG_WvrArm7SetLEDPattern(int led) { assert(led == 1); leds++; }
void HG_WvrArm7SetLED(int led) { assert(led == 1); leds++; }
static void done(void *arg, WVRResult result) {
    completions++; completed = result; completedArg = arg;
}
static void finishHelper(void) {
    /* The helper really runs on a native SDK thread; replies remain queued. */
    OS_JoinThread(&wvrThread);
    assert(OS_IsThreadTerminated(&wvrThread));
    assert(completions == 0);
    SIM_procPXI7to9();
    assert(completions == 1 && completed == WVR_RESULT_SUCCESS);
}
int main(void) {
    s32 ids[48];
#ifdef SDK_ARM9
    const int firstId = OS_MAINP_LOCK_ID_START;
#else
    const int firstId = OS_SUBP_LOCK_ID_START;
#endif
    for (int i = 0; i < 48; i++) {
        ids[i] = OS_GetLockID();
        assert(ids[i] == firstId + i);
    }
    assert(OS_GetLockID() == OS_LOCK_ID_ERROR);
    OS_ReleaseLockID(ids[17]);
    assert(OS_GetLockID() == ids[17]);
    for (int i = 0; i < 48; i++) OS_ReleaseLockID(ids[i]);
    SIM_pxiInit();
    OS_Init();
    /* OS_Init may already hold the bus for this processor. The original
     * cartridge reentrancy check must recognize that owner instead of trying
     * to acquire an already-owned lock under a new ID. */
    if (OS_ReadOwnerOfLockCartridge()) {
        assert(OS_ReadOwnerOfLockCartridge() & firstId);
    } else {
        s32 cartridgeOwner = OS_GetLockID();
        assert(cartridgeOwner > 0 && OS_TryLockCartridge((u16)cartridgeOwner) == OS_LOCK_SUCCESS);
        assert(OS_ReadOwnerOfLockCartridge() & firstId);
        assert(OS_UnlockCartridge((u16)cartridgeOwner) == OS_UNLOCK_SUCCESS);
        OS_ReleaseLockID((u16)cartridgeOwner);
    }
    assert(!PXI_IsCallbackReady(PXI_FIFO_TAG_WVR, PXI_PROC_ARM7));
    assert(WVR_StartUpAsync(GX_VRAM_ARM7_128_C, done, NULL) == WVR_RESULT_DISABLE);
    HG_WvrArm7Backend incomplete = {0};
    assert(!HG_WvrArm7Initialize(&incomplete, 23));
    assert(!PXI_IsCallbackReady(PXI_FIFO_TAG_WVR, PXI_PROC_ARM7));
    const HG_WvrArm7Backend backend = {
        &wmspW, WMSP_Init, WMSP_CancelVAlarm, WMSP_CancelAllAlarms,
        WMSP_GetRequestThread, WMSP_GetIndicateThread, WL_Terminate,
        WMSP_GetBuffer4Callback2Wm9, WMSP_ReturnResult2Wm9,
        HG_WvrArm7SetLEDPattern, HG_WvrArm7SetLED
    };
    assert(HG_WvrArm7Initialize(&backend, 23));
    assert(!HG_WvrArm7Initialize(&backend, 23));
    assert(PXI_IsCallbackReady(PXI_FIFO_TAG_WVR, PXI_PROC_ARM7));
    assert(!PXI_IsCallbackReady(PXI_FIFO_TAG_WVR, PXI_PROC_ARM9));
    PXIFifoCallback substitute = FifoRecvCallbackTable7[PXI_FIFO_TAG_WM];
    assert(substitute);
    /* A >4GiB WM request must return disabled through the ARM7 reply queue. */
    u16 request[128] = {42};
    assert((uintptr_t)request > UINT32_MAX);
    substitute(PXI_FIFO_TAG_WM, (uPtr)request, FALSE);
    assert(request[0] == 42 && request[1] == WM_ERRCODE_WM_DISABLE);
    SIM_procPXI7to9();
    void *arg = &request;
    assert(WVR_StartUpAsync(GX_VRAM_ARM7_NONE, done, arg) == WVR_RESULT_INVALID_PARAM);
    assert(WVR_StartUpAsync(GX_VRAM_ARM7_128_C, done, arg) == WVR_RESULT_OPERATING);
    assert(!starts && !completions);
    assert(WVR_StartUpAsync(GX_VRAM_ARM7_128_C, done, arg) == WVR_RESULT_ILLEGAL_STATUS);
    SIM_procPXI();
    finishHelper();
    assert(starts == 1 && completedArg == arg);
    assert(FifoRecvCallbackTable7[PXI_FIFO_TAG_WM] == wmCallback);
    s32 otherLock = OS_GetLockID();
    assert(otherLock > 0);
    assert(!OSi_TryLockVram(GX_VRAM_C, (u16)otherLock));
    /* The ARM9 retains VRAM ownership throughout the active driver lifetime. */
    assert(WVR_StartUpAsync(GX_VRAM_ARM7_128_C, done, arg) == WVR_RESULT_ILLEGAL_STATUS);
    completions = 0;
    assert(WVR_TerminateAsync(done, arg) == WVR_RESULT_OPERATING);
    SIM_procPXI();
    finishHelper();
    assert(stops == 1 && leds == 2);
    assert(FifoRecvCallbackTable7[PXI_FIFO_TAG_WM] == substitute);
    assert(!PXI_IsCallbackReady(PXI_FIFO_TAG_WVR, PXI_PROC_ARM9));
    assert(OSi_TryLockVram(GX_VRAM_C, (u16)otherLock));
    OSi_UnlockVram(GX_VRAM_C, (u16)otherLock);
    OS_ReleaseLockID((u16)otherLock);
    /* A second startup proves successful termination released the VRAM lock. */
    completions = 0;
    assert(WVR_StartUpAsync(GX_VRAM_ARM7_128_C, done, arg) == WVR_RESULT_OPERATING);
    SIM_procPXI(); finishHelper();
    assert(starts == 2);
    puts("PASS original ARM7 WVR: asynchronous PXI, native pointers, WM ownership, terminate/restart");
    return 0;
}
