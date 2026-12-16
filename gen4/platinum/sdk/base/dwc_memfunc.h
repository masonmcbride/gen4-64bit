#pragma once
#include <stdint.h>
#include <nitro.h>
typedef uintptr_t DWCAllocType;
enum { DWC_ALLOCTYPE_AUTH, DWC_ALLOCTYPE_AC, DWC_ALLOCTYPE_BM, DWC_ALLOCTYPE_UTIL,
       DWC_ALLOCTYPE_BASE, DWC_ALLOCTYPE_GS, DWC_ALLOCTYPE_ND, DWC_ALLOCTYPE_ENC };
void *DWC_Alloc(uintptr_t, u32);
void DWC_Free(uintptr_t, void *, u32);
void *DWC_AllocEx(uintptr_t, u32, int);
