/* Keep the protocol's lvalues. A physical SPI access has no host mapping
 * and must fail before any register is read or written. */
#pragma once
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

static inline volatile uint16_t *HG_CardSpiRegister(unsigned offset) {
    fprintf(stderr, "Unsupported physical DS cartridge SPI register 0x%08x: no host transport\n",
            0x04000000u + offset);
    abort();
}

#undef reg_MI_MCCNT0
#undef reg_MI_MCD0
#define reg_MI_MCCNT0 (*HG_CardSpiRegister(0x1a0))
#define reg_MI_MCD0 (*HG_CardSpiRegister(0x1a2))
