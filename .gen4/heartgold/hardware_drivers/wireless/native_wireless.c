/* Native replacement for the DS wireless-loader transport. WVR completion
 * means that real host socket resources were initialized, not that an AP,
 * Nintendo service, or Plaza login has succeeded. */
#include <nitro.h>
#include <stdint.h>
#include <stdio.h>
#include "native_network.h"

static int active;
#ifndef _WIN32
int HG_NativeWirelessCanScanDSBeacons(void) { return 0; }
#endif
static void nativeWvrReceive(PXIFifoTag tag, uPtr word, BOOL err) {
    if (word > UINT32_MAX || err) __builtin_trap();
    u32 result;
    switch (word) {
    case 0x10000:
        if (active) result = 5;
        else {
            int status = HG_NetStart();
            result = status < 0 ? 7 : 0;
            if (!result) {
                active = 1;
#ifdef _WIN32
                fputs("Native wireless: WinSock initialized\n", stderr);
#else
                fputs("Native wireless: macOS sockets initialized; remote login not established\n", stderr);
#endif
            }
        }
        break;
    case 0x20000:
        if (!active) result = 5;
        else { HG_NetStop(); active = 0; result = 0; }
        break;
    default: result = 7; break;
    }
    while (PXI_SendWordByFifo7(PXI_FIFO_TAG_WVR, (u32)word | result, FALSE) < 0) {}
}
void HG_NativeWirelessInitialize(void) {
    /* Real registered consumers establish PXI readiness, never a forced bit. */
    PXI_SetFifoRecvCallback7(PXI_FIFO_TAG_WVR, nativeWvrReceive);
    /* No WM radio consumer is registered: unsupported DS local radio must
     * not advertise readiness or accept commands it cannot execute. */
}
