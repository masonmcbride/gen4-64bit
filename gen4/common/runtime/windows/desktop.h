/* SPDX-License-Identifier: MIT */
#pragma once
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif
int HG_RuntimePresentScaled(const uint8_t *rgba, unsigned scale);
void HG_StartupMark(const char *stage);
#ifdef __cplusplus
}
#endif
