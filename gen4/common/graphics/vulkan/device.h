/* SPDX-License-Identifier: MIT */
#pragma once

#define VK_NO_PROTOTYPES
#include <vulkan/vulkan.h>

struct HGVulkanDevice {
    HGVulkanDevice() = default;
    ~HGVulkanDevice();
    HGVulkanDevice(const HGVulkanDevice &) = delete;
    HGVulkanDevice &operator=(const HGVulkanDevice &) = delete;

    bool open(VkQueueFlags flags, uint32_t width = 0, uint32_t height = 0,
              bool orderedFragments = false);
    bool memoryType(uint32_t bits, VkMemoryPropertyFlags required, uint32_t &index,
                    VkMemoryPropertyFlags preferred = 0) const;

    void *loader{};
    PFN_vkGetInstanceProcAddr GetInstanceProcAddr{};
    PFN_vkGetDeviceProcAddr GetDeviceProcAddr{};
    VkInstance instance{};
    VkPhysicalDevice physical{};
    VkDevice device{};
    uint32_t family{};
    VkPhysicalDeviceProperties properties{};
};

bool HG_VulkanResult(VkResult result, const char *operation);
