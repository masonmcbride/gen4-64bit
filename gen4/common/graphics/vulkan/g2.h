/* SPDX-License-Identifier: MIT */
#pragma once
#include "../metal/g2_metal.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef struct HGVulkanG2 HGVulkanG2;
/* Composes the borrowed bottom-up layers into top-down RGBA8 using the
 * Silicon scanline ABI. The optional 3D scene is top-down RGBA8 at an integral
 * scale less than or equal to the output scale. Use zero with a null scene. */
HGVulkanG2 *HG_VulkanG2Create(unsigned scale);
void HG_VulkanG2Destroy(HGVulkanG2 *compositor);
HG_G2Scanline *HG_VulkanG2Begin(HGVulkanG2 *compositor, const uint8_t *const layers[18]);
const uint8_t *HG_VulkanG2End(HGVulkanG2 *compositor, const uint8_t *scene, unsigned sceneScale);

#ifdef __cplusplus
}
#endif
