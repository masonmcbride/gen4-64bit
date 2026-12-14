/* SPDX-License-Identifier: MIT */
#ifndef HG_DESKTOP_METAL_H
#define HG_DESKTOP_METAL_H
#include <stdint.h>
#ifdef __OBJC__
#import <Metal/Metal.h>
#import <QuartzCore/CAMetalLayer.h>
id<CAMetalDrawable> HG_RuntimeNextMetalDrawable(id<MTLDevice> device);
#endif
#ifdef __cplusplus
extern "C" {
#endif
void HG_RuntimeFinishMetalFrame(const uint8_t *capture_pixels);
#ifdef __cplusplus
}
#endif
#endif
