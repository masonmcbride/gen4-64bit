#include <nitro.h>

#include <stdint.h>
#include <stdio.h>
#include "native_network.h"

#ifdef HG_USE_ORIGINAL_WM
#include <nitro/wm/wm_internal.h>

WmWork gWmWork;
WmCommandBuffer gWmCommandBuffers[WM_COMMAND_BUFFER_COUNT];
u8 gWmGameInfo[0x80];
u32 gWmNextTgid = 0x00010000u;

_Static_assert(sizeof(gWmCommandQueue) >= 32 && sizeof(gWmCommandMessages) >= 40, "WM command queue");
_Static_assert(sizeof(gWmPortEvent) >= 0x44, "WM port event");
_Static_assert(sizeof(gWmPortEventMacAddress) == 6 && sizeof(gWmPortEventData) == 24, "WM notice payload");
_Static_assert(sizeof(gWmCommandBuffers) >= 2560, "WM command buffers");
_Static_assert(sizeof(gWmGameInfo) == 128 && sizeof(gWmNextTgid) == 4, "WM game info and TGID");
#endif

/* ARM7 acknowledges a host socket session. Radio association and remote
 * login are separate operations and require their own providers. */
static WVRResult wireless_command(u32 word)
{
    if (word == WVR_PXI_COMMAND_TERMINATE)
        return HG_NetRelease(HG_NET_WVR) ? WVR_RESULT_ILLEGAL_STATUS : WVR_RESULT_SUCCESS;
    if (word != WVR_PXI_COMMAND_STARTUP)
        return WVR_RESULT_FATAL_ERROR;
    int status = HG_NetAcquire(HG_NET_WVR);
    if (status < 0) return WVR_RESULT_FATAL_ERROR;
    if (status) return WVR_RESULT_ILLEGAL_STATUS;
#ifdef _WIN32
    fputs("Native wireless: WinSock initialized\n", stderr);
#else
    fputs("Native wireless: macOS sockets initialized; remote login not established\n", stderr);
#endif
    return WVR_RESULT_SUCCESS;
}

static void wireless_receive(PXIFifoTag tag, uPtr word, BOOL err)
{
    if (word > UINT32_MAX || err) __builtin_trap();
    u32 reply = (u32)word | wireless_command((u32)word);
    while (PXI_SendWordByFifo7(tag, reply, FALSE) < 0) {}
}

void HG_NativeWirelessInitialize(void)
{
    PXI_SetFifoRecvCallback7(PXI_FIFO_TAG_WVR, wireless_receive);
}
