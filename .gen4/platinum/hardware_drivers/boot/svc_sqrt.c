/* SPDX-License-Identifier: MIT */
#include <nitro/os/common/systemCall.h>

/* BIOS SWI 0x0d returns the integer square root without touching CP state. */
u16 SVC_Sqrt(u32 input)
{
    u32 root = 0;
    u32 bit = 1u << 30;
    while (bit > input) {
        bit >>= 2;
    }
    while (bit) {
        if (input >= root + bit) {
            input -= root + bit;
            root = (root >> 1) + bit;
        } else {
            root >>= 1;
        }
        bit >>= 2;
    }
    return (u16)root;
}
