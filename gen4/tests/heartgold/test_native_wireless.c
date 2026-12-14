/* Production WVR/PXI consumer and real host sockets, with no test backend. */
#include <nitro.h>
#include "native_network.h"
#include <assert.h>
#include <stdio.h>

extern void SIM_pxiInit(void), SIM_procPXI(void), SIM_procPXI7to9(void);
extern void HG_NativeWirelessInitialize(void);
static int completions;
static WVRResult result;
static void *argument;
static void done(void *arg, WVRResult status) {
    completions++; result = status; argument = arg;
}
int main(void) {
    SIM_pxiInit(); OS_Init(); HG_NativeWirelessInitialize();
    assert(PXI_IsCallbackReady(PXI_FIFO_TAG_WVR, PXI_PROC_ARM7));
    assert(!HG_NativeWirelessCanScanDSBeacons());
    assert(!PXI_IsCallbackReady(PXI_FIFO_TAG_WM, PXI_PROC_ARM7));
    assert(!HG_NetIsStarted());
    assert(WVR_StartUpAsync(GX_VRAM_ARM7_128_D, done, &completions) == WVR_RESULT_OPERATING);
    assert(!HG_NetIsStarted() && !completions);
    SIM_procPXI();
    assert(HG_NetIsStarted() && !completions);
    SIM_procPXI7to9();
    assert(completions == 1 && result == WVR_RESULT_SUCCESS && argument == &completions);
    s32 competitor = OS_GetLockID();
    assert(competitor > 0 && !OSi_TryLockVram(GX_VRAM_D, (u16)competitor));
    int socket = HG_NetSocket(2, 2, 0);
    assert(socket > 0);
    assert(WVR_StartUpAsync(GX_VRAM_ARM7_128_D, done, NULL) == WVR_RESULT_ILLEGAL_STATUS);
    assert(WVR_TerminateAsync(done, NULL) == WVR_RESULT_OPERATING);
    SIM_procPXI();
    assert(!HG_NetIsStarted() && HG_NetClose(socket) < 0 && completions == 1);
    assert(!OSi_TryLockVram(GX_VRAM_D, (u16)competitor));
    SIM_procPXI7to9();
    assert(completions == 2 && result == WVR_RESULT_SUCCESS && argument == NULL);
    assert(OSi_TryLockVram(GX_VRAM_D, (u16)competitor));
    OSi_UnlockVram(GX_VRAM_D, (u16)competitor); OS_ReleaseLockID((u16)competitor);
    assert(WVR_StartUpAsync(GX_VRAM_ARM7_128_D, done, NULL) == WVR_RESULT_OPERATING);
    SIM_procPXI(); SIM_procPXI7to9();
    assert(completions == 3 && result == WVR_RESULT_SUCCESS && HG_NetIsStarted());
    HG_NetStop();
    puts("PASS production native wireless: real socket initialization, queued completion, VRAM ownership, terminate/restart");
    return 0;
}
