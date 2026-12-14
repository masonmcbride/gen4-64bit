/* SPDX-License-Identifier: MIT */
#ifndef HG_LIGHTING_CAPTURE_H
#define HG_LIGHTING_CAPTURE_H
#if defined(__APPLE__)
#include <simd/simd.h>
using HG_LightVector = simd_float4;
#else
using HG_LightVector = float __attribute__((ext_vector_type(4)));
#endif
#include <simulator/g3_native_math.h>
#include <cstddef>
#include <cstdint>

// Camera-space snapshots, captured before clipping/culling and vertex lighting
// destroys the source information. GPU layout is mirrored in ds_graphics.metal.
struct HG_LightSurface {
    HG_LightVector inverseProjection[4]; // columns
    HG_LightVector direction[4], lightColor[4];
    HG_LightVector diffuse, ambient, specular, emission;
    HG_LightVector position[4], texcoord[4], color[4];
    uint32_t flags[8]; // lights, polygon, texture, palette, control, camera, count, valid
};
struct HG_LightTriangle { uint32_t surface, a, b, c; };
static_assert(sizeof(HG_LightSurface)==480);
static_assert(sizeof(HG_LightTriangle)==16);
constexpr size_t HG_LIGHT_SURFACES=8192;

bool HG_LightingEnabled();
void HG_LightingReset();
uint32_t HG_LightingCapture(const G3NativeMatrix *,const G3NativeLighting *,
    const int32_t (*clip)[4],const int32_t (*uv)[2],const int32_t (*color)[3],
    unsigned count,uint32_t polygon,uint32_t texture,uint32_t palette,uint32_t control);
void HG_LightingSwap();
const HG_LightSurface *HG_LightingPending(size_t *count);
#endif
