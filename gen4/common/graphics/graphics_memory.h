/* SPDX-License-Identifier: MIT */
#pragma once

#include <stddef.h>
#include <stdint.h>
#include <ntr_host.h>
#ifdef __cplusplus
#include <cstring>
#include <memory>
#include <mutex>
#include <new>
#include <thread>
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

/* The clip raster accepts transformed triangles independent of DS geometry. */
typedef struct HG_Raster HG_Raster;

typedef struct HG_ClipVertex {
    float clip_position[4]; /* x, y, z, w in clip coordinates */
    float rgba[4];          /* linear components, 0..1 */
} HG_ClipVertex;

/* Creates an offscreen raster target on the selected GPU. */
HG_Raster *HG_RasterCreate(uint32_t width, uint32_t height);
void HG_RasterDestroy(HG_Raster *raster);

/* Clears to black and draws complete, already triangulated polygons.
 * count must be a multiple of 3; source ownership remains with the caller.
 * Copies the completed GPU frame to rgba with caller-supplied row_stride.
 * Returns 1 only after the driver reports a completed command buffer.
 * Invalid inputs, shader/command failures, or absent GPU return 0.
 */
int HG_RasterDrawClipTriangles(HG_Raster *raster,
                               const HG_ClipVertex *vertices,
                               size_t count,
                               uint8_t *rgba,
                               size_t row_stride);

#ifdef _WIN32
typedef struct HGVulkanG2 HGVulkanG2;
/* Composes the borrowed bottom-up layers into top-down RGBA8 using the
 * DS scanline ABI. The optional 3D scene is top-down RGBA8 at an integral
 * scale less than or equal to the output scale. Use zero with a null scene. */
HGVulkanG2 *HG_VulkanG2Create(unsigned scale);
void HG_VulkanG2Destroy(HGVulkanG2 *compositor);
HG_G2Scanline *HG_VulkanG2Begin(HGVulkanG2 *compositor, const uint8_t *const layers[18]);
const uint8_t *HG_VulkanG2End(HGVulkanG2 *compositor, const uint8_t *scene, unsigned sceneScale);
#endif

typedef enum { HG_VERTEX_ARENA, HG_DRAW_ARENA } HG_GraphicsArenaKind;
/* Fixed-capacity process-lifetime arenas. Reset clears logical vectors, never
 * releases/reallocates their storage. Arena release is intentionally a no-op. */
void *HG_GraphicsAllocateArena(size_t bytes, HG_GraphicsArenaKind kind);
void HG_GraphicsReleaseArena(void *address);
int HG_GraphicsWaitArena(const void *address);
/* CPU must relinquish its borrow before overwriting shared texture VRAM.
 * The native frame adapter does this before HBlank/VBlank callbacks. */
int HG_GraphicsFinishReads(void);
HG_G3Registers *HG_G3BeginSharedRegisters(void);
int HG_G3SubmitShared(const G3NativeVertex *,size_t,const HG_G3Draw *,size_t,
                      const uint8_t *,size_t,const HG_G3Registers *);
typedef struct {
    uint64_t buffers,textures,shared_views,arenas;
    uint64_t allocated_bytes; /* Metal allocations, excluding borrowed CPU views */
    double scene_gpu_ms,composition_gpu_ms; /* Command execution intervals */
    double gpu_frame_ms,cpu_frame_ms; /* Elapsed GPU interval; CPU EndFrame wall time */
    uint32_t render_scale,raster_width,raster_height;
    uint64_t vertex_copy_bytes,draw_copy_bytes,vram_copy_bytes,scanline_copy_bytes,output_copy_bytes;
    uint64_t shared_submissions,presented_frames,texture_borrowed;
    uint64_t memoryless_frames,stored_attribute_frames,tinygrad_dispatches;
} HG_GraphicsMemoryStats;
HG_GraphicsMemoryStats HG_GraphicsGetMemoryStats(void);
#ifdef __cplusplus

extern volatile uint32_t s_reg_G3X_EDGE_COLOR_0, s_reg_G3X_EDGE_COLOR_1;
extern volatile uint32_t s_reg_G3X_EDGE_COLOR_2, s_reg_G3X_EDGE_COLOR_3;
extern volatile uint16_t s_reg_G3X_DISP3DCNT, s_reg_G3X_CLRIMAGE_OFFSET;
}

#if defined(__APPLE__)
#include <simd/simd.h>
using HG_LightVector = simd_float4;
#else
using HG_LightVector = float __attribute__((ext_vector_type(4)));
#endif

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

static_assert(sizeof(HG_ClipVertex) == 8 * sizeof(float), "vertex shader ABI");

struct RasterExtent {
    uint32_t width, height;

    template<class Backend>
    static Backend *create(uint32_t w, uint32_t h, bool (*initialize)(Backend *)) {
        if (!w || !h || size_t(w) > SIZE_MAX / 4 || size_t(h) > SIZE_MAX / (size_t(w) * 4))
            return nullptr;
        std::unique_ptr<Backend> target(new (std::nothrow) Backend{});
        if (!target)
            return nullptr;
        target->width = w;
        target->height = h;
        return initialize(target.get()) ? target.release() : nullptr;
    }

    bool accepts(const HG_ClipVertex *vertices, size_t count, uint8_t *rgba, size_t stride) const {
        return rgba && (!count || vertices) && count % 3 == 0 && count <= UINT32_MAX &&
               count <= SIZE_MAX / sizeof(*vertices) && stride >= size_t(width) * 4 &&
               size_t(height) <= SIZE_MAX / stride;
    }
};

/* The same register block is bound to Metal and Vulkan. Shared submissions
 * can write the DS prefix directly into a mapped buffer before capture. */
struct HG_G3State {
    HG_G3Registers ds;
    uint32_t edges[8], control, image_offset;

    void capture(const HG_G3Registers *input) {
        if (&ds != input) ds = *input;
        const uint32_t packed[] = {s_reg_G3X_EDGE_COLOR_0, s_reg_G3X_EDGE_COLOR_1,
                                   s_reg_G3X_EDGE_COLOR_2, s_reg_G3X_EDGE_COLOR_3};
        for (unsigned i = 0; i < 4; ++i) {
            edges[2*i] = packed[i] & 65535;
            edges[2*i+1] = packed[i] >> 16;
        }
        control = s_reg_G3X_DISP3DCNT;
        image_offset = s_reg_G3X_CLRIMAGE_OFFSET;
    }
};
static_assert(sizeof(HG_G3State) == 344 && sizeof(G3NativeVertex) == 48 && sizeof(HG_G3Draw) == 32,
              "G3 shader input layout");

namespace g3 {
constexpr size_t vertexCapacity = 6144 * 8, drawCapacity = 2048, vramBytes = 0xa4000;
constexpr size_t arenaBytes(HG_GraphicsArenaKind kind) {
    return kind == HG_VERTEX_ARENA ? vertexCapacity * sizeof(G3NativeVertex) :
           kind == HG_DRAW_ARENA ? drawCapacity * sizeof(HG_G3Draw) : 0;
}

inline bool validFrame(const G3NativeVertex *vertices, size_t vertexCount, const HG_G3Draw *draws,
                       size_t drawCount, const uint8_t *vram, size_t bytes, const HG_G3Registers *registers) {
    if (!registers || !vram || bytes != vramBytes || (vertexCount && !vertices) || (drawCount && !draws) ||
        vertexCount > vertexCapacity || drawCount > drawCapacity)
        return false;
    for (size_t i = 0; i < drawCount; ++i) {
        const auto &draw = draws[i];
        if (draw.first > vertexCount || draw.count > vertexCount - draw.first ||
            (((draw.polygon >> 16) & 31) && draw.count % 3))
            return false;
    }
    return true;
}
}

/* DS addresses/registers always use logical pixels. Presentation dimensions
 * belong to the drawable and never change these or the raster scale. */
struct HG_Resolution {
    static constexpr unsigned width=256, height=192, displays=2;
    unsigned scale=4;
    unsigned rasterWidth() const { return width*scale; }
    unsigned rasterHeight() const { return height*scale; }
    size_t displayBytes() const { return size_t(rasterWidth())*rasterHeight()*displays*4; }
    static bool parse(const char *value,unsigned &result) {
        if(!value){result=4;return true;}
        unsigned n=0;
        if(!*value)return false;
        for(const char *p=value;*p;++p) {
            if(*p<'0'||*p>'9')return false;
            n=n*10+unsigned(*p-'0');if(n>16)return false;
        }
        if(n<1)return false;
        result=n;return true;
    }
};

/* A frame borrows one of two vertex buffers and one of two draw buffers.
 * Backends own the allocation and synchronization of individual buffers. */
template<class Arena>
struct HG_FrameState {
    std::mutex mutex;
    std::thread::id frameOwner;
    HG_Resolution resolution;
    HG_GraphicsMemoryStats stats{};
    uint64_t submitted{};
    Arena arenas[4];

    void *allocate(size_t bytes, HG_GraphicsArenaKind kind) {
        const size_t capacity = g3::arenaBytes(kind);
        if (!bytes || bytes > capacity)
            return nullptr;
        std::lock_guard lock(mutex);
        unsigned first = kind == HG_VERTEX_ARENA ? 0 : 2;
        for (unsigned i = first; i < first + 2; ++i) {
            if (arenas[i].cpu)
                continue;
            if (!arenas[i].allocate(capacity))
                return nullptr;
            arenas[i].kind = kind;
            ++stats.arenas;
            return arenas[i].cpu;
        }
        return nullptr;
    }

    Arena *arena(const void *address) {
        for (auto &buffer : arenas)
            if (address && buffer.cpu == address)
                return &buffer;
        return nullptr;
    }

    bool owns(const void *address, HG_GraphicsArenaKind kind) {
        auto *buffer = arena(address);
        return buffer && buffer->kind == kind;
    }

    uint64_t frameCount() {
        std::lock_guard lock(mutex);
        return submitted;
    }
};

/* The renderer must hold the frame lock until the last borrowed row is copied. */
inline int HG_CopyPixels(HG_GraphicsMemoryStats &stats, uint8_t *out, size_t stride,
                         const uint8_t *pixels, unsigned rows) {
    constexpr size_t width = HG_Resolution::width * 4;
    for (unsigned y = 0; y < rows; ++y)
        std::memcpy(out + y * stride, pixels + y * width, width);
    stats.output_copy_bytes += rows * width;
    return 1;
}

template<class Renderer>
int HG_ComposeFrame(Renderer &r, const uint8_t *const layers[18], const HG_G2Scanline *lines,
                    uint8_t *rgba, size_t stride) {
    constexpr unsigned rows = HG_Resolution::height * HG_Resolution::displays;
    if (!layers || !lines || !rgba || stride < HG_Resolution::width * 4 || stride > SIZE_MAX / rows)
        return 0;
    HG_G2Scanline *target = begin2d(r, layers);
    if (!target) return 0;
    constexpr size_t bytes = sizeof(*lines) * HG_Resolution::height;
    if (target != lines) std::memcpy(target, lines, bytes);
    const uint8_t *pixels = end2d(r, false);
    if (!pixels) return 0;
    r.stats.scanline_copy_bytes += bytes;
    return HG_CopyPixels(r.stats, rgba, stride, pixels, rows);
}
#endif

#ifdef __OBJC__
#import <Metal/Metal.h>
id<MTLLibrary> HG_MetalLibrary(id<MTLDevice> device, NSError **error);

/* Encode the same scaling/letterboxing used by the window into a caller-owned
 * BGRA8 render target. Caller commits the command and retains its resources. */
/* Diagnostic oracle: materialize the full composite before point presentation.
 * Both encode APIs require completion before another graphics frame, because
 * caller-owned commands borrow the persistent layers and parameter storage. */
int HG_G2EncodeReferencePresentation(id<MTLCommandBuffer> command,id<MTLTexture> destination);
int HG_G2EncodePresentation(id<MTLCommandBuffer> command,id<MTLTexture> destination);
const uint8_t *HG_G2EndFrameToTexture(id<MTLTexture> destination);
#endif
