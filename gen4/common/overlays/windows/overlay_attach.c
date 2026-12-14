/* SPDX-License-Identifier: MIT */
#include <stdint.h>
#include "overlay_link_abi.h"

/* Use the MinGW loader's external-data relocation pass. The original DS
 * initializers remain explicit overlay lifecycle callbacks. */
void _pei386_runtime_relocator(void);

__attribute__((used, section(".CRT$XAA"))) const void *const HG_OverlayCRTBegin = 0;
__attribute__((used, section(".CRT$XZZ"))) const void *const HG_OverlayCRTEnd = 0;
const uint32_t HG_OverlayLinkABI = NTR_PE_OVERLAY_LINK_ABI;
const unsigned HG_OVERLAY_ANCHOR = HG_OVERLAY_ID;

int HG_OverlayAttach(void *module, unsigned reason, void *reserved)
{
    (void)module;
    (void)reserved;
    if (reason == 1) /* DLL_PROCESS_ATTACH */
        _pei386_runtime_relocator();
    return 1;
}
