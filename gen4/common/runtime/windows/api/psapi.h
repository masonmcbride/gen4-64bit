/* SPDX-License-Identifier: MIT */
#pragma once
#include <windows.h>
/* glslang includes this header even with its diagnostic counters disabled. */
typedef struct {
    DWORD cb, PageFaultCount;
    size_t PeakWorkingSetSize, WorkingSetSize, pool[4], pageFile, peakPageFile;
} PROCESS_MEMORY_COUNTERS;
GEN4_IMPORT(psapi, BOOL, GetProcessMemoryInfo, HANDLE, PROCESS_MEMORY_COUNTERS *, DWORD);
