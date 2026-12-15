/* Byte-aligned reads from serialized DS memory and cartridge data. */
#pragma once
#include <stdint.h>

static inline uint16_t HG_ReadLE16(const uint8_t *p) {
    return (uint16_t)(p[0] | (uint16_t)p[1] << 8);
}

static inline uint32_t HG_ReadLE32(const uint8_t *p) {
    return HG_ReadLE16(p) | (uint32_t)HG_ReadLE16(p + 2) << 16;
}
