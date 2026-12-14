/* SPDX-License-Identifier: MIT */
#ifndef NTR_HOST_TEXT_H
#define NTR_HOST_TEXT_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

int HG_HostUtf8ToNfc(const char *text, uint16_t *output, size_t capacity);
int HG_HostUtf16ToUtf8(const uint16_t *text, size_t units, char *output, size_t capacity);
int HG_HostRasterGlyph(uint32_t scalar, unsigned height, unsigned width, uint8_t pixels[256]);

#ifdef __cplusplus
}
#endif
#endif
