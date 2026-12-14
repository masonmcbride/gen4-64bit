/* Silicon clip-triangle raster contract implemented with Vulkan.
 * SPDX-License-Identifier: MIT */
#pragma once
#include <stddef.h>
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
typedef struct HGVulkanRaster HGVulkanRaster;
typedef struct HGVulkanClipVertex {
  float clip_position[4];
  float rgba[4];
} HGVulkanClipVertex;
HGVulkanRaster *HG_VulkanRasterCreate(uint32_t width, uint32_t height);
void HG_VulkanRasterDestroy(HGVulkanRaster *raster);
int HG_VulkanRasterDrawClipTriangles(HGVulkanRaster *,
                                     const HGVulkanClipVertex *, size_t count,
                                     uint8_t *rgba, size_t row_stride);
#ifdef __cplusplus
}
#endif
