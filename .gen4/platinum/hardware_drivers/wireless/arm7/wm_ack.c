#include "wm_ack.h"
#include "../../guest32/guest32.h"

#include <stdbool.h>
#include <stdatomic.h>

static atomic_bool acknowledge;

void WMi_PortAcknowledge(void)
{
    atomic_store(&acknowledge, true);
}

int HG_Arm7ConsumeWmAcknowledgement(void *arena)
{
    if (!atomic_exchange(&acknowledge, false)) return 0;

    /* Ichneumon WMSP_GetBuffer4Callback2Wm9 sets bit 0 of this shared word. */
    uint16_t *control = g32_resolve(arena, UINT32_C(0x027fff96), sizeof(*control), 0);
    *control &= UINT16_C(0xfffe);
    return 1;
}
