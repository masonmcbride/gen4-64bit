#include <nitro/rtc.h>
#include <dwc/dwc_main_internal.h>
#include <stddef.h>

/* Original DWC control word and socket error, with the native pointer ABI. */
DwcControl *gDwcControl = NULL;
int gDwcGt2SocketError;

/* The original server-time timestamps are consecutive four-byte aligned records. */
__asm__(".section .ntrdata,\"dw\"\n"
        ".p2align 2\n.globl gDwcServerTime, ov00_0221A738, ov00_0221A740\n"
        "gDwcServerTime: .space 4\nov00_0221A738: .space 8\nov00_0221A740: .space 8");
