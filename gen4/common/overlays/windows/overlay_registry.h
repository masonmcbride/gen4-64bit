/* LLD sorts A and Z around each original overlay in the five COFF sections. */
#pragma once
#include "../overlay_native.h"
#define HG_OVERLAY_MARKERS(n) static char n##_data = 1, n##_bss; \
    static const char n##_rodata = 1; static void n##_text(void) {}
#define HG_OVERLAY_ROW(id, a, z, count) {id, count, \
    (uintptr_t)&a##_data + 1, (uintptr_t)&z##_data, (uintptr_t)&a##_bss + 1, (uintptr_t)&z##_bss, \
    (uintptr_t)&a##_text, (uintptr_t)&z##_text, (uintptr_t)&a##_rodata + 1, (uintptr_t)&z##_rodata, \
    (uintptr_t)(&a##_init + 1), (uintptr_t)&z##_init}
#include "registry.inc"
