/* SPDX-License-Identifier: MIT */
#pragma once
#include <ntr_host.h>

struct HGVulkanG3;
struct HGVulkanG3Registers {
    HG_G3Registers ds;
    uint32_t edges[8], control, image_offset;
};

HGVulkanG3 *HG_VulkanG3Create(unsigned scale);
void HG_VulkanG3Destroy(HGVulkanG3 *renderer);
bool HG_VulkanG3ValidFrame(const G3NativeVertex *vertices, size_t vertexCount,
                          const HG_G3Draw *draws, size_t drawCount, const uint8_t *vram);
const uint8_t *HG_VulkanG3Render(HGVulkanG3 *renderer,
    const G3NativeVertex *vertices, size_t vertexCount,
    const HG_G3Draw *draws, size_t drawCount, const uint8_t *vram,
    const HGVulkanG3Registers &registers);

constexpr size_t HG_VULKAN_VERTICES = 6144 * 8;
constexpr size_t HG_VULKAN_DRAWS = 2048;
constexpr size_t HG_VULKAN_VRAM = 0xa4000;
