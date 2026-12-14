/* SPDX-License-Identifier: MIT */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdio.h>
#include "loader.h"

void *HG_VulkanOpenLoader(void)
{
    HMODULE library = LoadLibraryExW(L"vulkan-1.dll", NULL, LOAD_LIBRARY_SEARCH_SYSTEM32);
    if (!library)
        fprintf(stderr, "Vulkan: installed system loader unavailable (%lu)\n", GetLastError());
    return library;
}

PFN_vkGetInstanceProcAddr HG_VulkanLoaderEntry(void *loader)
{
    return (PFN_vkGetInstanceProcAddr)GetProcAddress((HMODULE)loader, "vkGetInstanceProcAddr");
}

void HG_VulkanCloseLoader(void *loader)
{
    FreeLibrary((HMODULE)loader);
}
