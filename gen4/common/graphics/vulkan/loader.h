/* SPDX-License-Identifier: MIT */
#pragma once
#include <vulkan/vulkan.h>

#ifdef __cplusplus
extern "C" {
#endif
void *HG_VulkanOpenLoader(void);
PFN_vkGetInstanceProcAddr HG_VulkanLoaderEntry(void *loader);
void HG_VulkanCloseLoader(void *loader);
#ifdef __cplusplus
}
#endif
