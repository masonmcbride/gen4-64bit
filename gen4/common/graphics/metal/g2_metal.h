/* SPDX-License-Identifier: MIT */
#ifndef HG_G2_METAL_H
#define HG_G2_METAL_H
#include <stddef.h>
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
/* Snapshot each scanline before its HBlank callback. CPU tile/OBJ decoding
 * remains the original implementation; composition consumes these registers
 * and eighteen decoded RGBA layers in a single GPU dispatch. */
typedef struct {
    uint32_t display, background[4], blend, alpha, fade, brightness;
    uint32_t win0h, win0v, win1h, win1v, winin, winout, backdrop, scroll;
} HG_G2Engine;
typedef struct { HG_G2Engine engine[2]; uint32_t power; } HG_G2Scanline;
/* Layer order: main BG0..3, sub BG0..3, main OBJ0..3, sub OBJ0..3,
 * main/sub OBJ windows. Each holds 256x384 RGBA8 pixels, bottom-up.
 * OBJ alpha encodes 0 transparent, 255 normal, 254 semitransparent,
 * and 1..16 bitmap alpha. BG/window alpha retains ordinary coverage.
 * Borrowed input memory must remain valid and unchanged until return.
 * Output is top-down RGBA8. Rendering failure returns zero, never fake pixels. */
int HG_G2Compose(const uint8_t *const layers[18], const HG_G2Scanline lines[192],
                 uint8_t *rgba, size_t row_stride);
/* Production frame API: CPU writes scanlines directly into persistent shared
 * storage. End returns the shared output view, valid until the next Begin.
 * Present samples the full physical 3D raster and original 2D pixels, using
 * direct or materialized composition according to presentation dimensions. The returned native-size view is diagnostic, not presentation.
 * No output/bitmap copy or antialiasing filter is performed.
 * Begin fences previous composition before changing decoded layers. Texture
 * VRAM remains read-only until HG_GraphicsFinishReads; the SDK adapter fences
 * before HBlank callbacks and End completes the GPU borrow for VBlank. */
HG_G2Scanline *HG_G2BeginFrame(const uint8_t *const layers[18]);
const uint8_t *HG_G2EndFrame(int present);
#ifdef __cplusplus
}
#endif
#ifdef __OBJC__
#import <Metal/Metal.h>
/* Encode the same scaling/letterboxing used by the window into a caller-owned
 * BGRA8 render target. Caller commits the command and retains its resources. */
/* Diagnostic oracle: materialize the full composite before point presentation.
 * Both encode APIs require completion before another graphics frame, because
 * caller-owned commands borrow the persistent layers and parameter storage. */
int HG_G2EncodeReferencePresentation(id<MTLCommandBuffer> command,id<MTLTexture> destination);
int HG_G2EncodePresentation(id<MTLCommandBuffer> command,id<MTLTexture> destination);
const uint8_t *HG_G2EndFrameToTexture(id<MTLTexture> destination);
#endif
#endif
