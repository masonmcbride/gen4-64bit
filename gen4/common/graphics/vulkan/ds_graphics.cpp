/* SPDX-License-Identifier: MIT */
#include "g2.h"
#include "g3.h"
#include "../metal/graphics_memory.h"
#include "../metal/resolution.h"
#include "../../runtime/windows/desktop.h"
#include <array>
#include <cstdlib>
#include <cstdio>
#include <cstring>
#include <memory>
#include <mutex>
#include <new>
#include <thread>

extern "C" {
extern volatile uint32_t s_reg_G3X_EDGE_COLOR_0, s_reg_G3X_EDGE_COLOR_1;
extern volatile uint32_t s_reg_G3X_EDGE_COLOR_2, s_reg_G3X_EDGE_COLOR_3;
extern volatile uint16_t s_reg_G3X_DISP3DCNT, s_reg_G3X_CLRIMAGE_OFFSET;
}

namespace {
constexpr unsigned width = 256, height = 192, rowBytes = width * 4;
struct Renderer {
    std::mutex mutex;
    HG_Resolution resolution;
    std::array<std::unique_ptr<uint8_t[]>, 4> arenas;
    HG_G3Registers pendingRegisters{};
    HG_GraphicsMemoryStats stats{};
    HGVulkanG3 *native3d{}, *scaled3d{};
    HGVulkanG2 *native2d{}, *scaled2d{};
    const uint8_t *nativeScene{}, *scaledScene{};
    uint64_t submissions{};
    std::thread::id frameOwner;
    HG_G2Scanline *nativeLines{}, *pending2d{};
    bool configured{}, failed{};

    ~Renderer() {
        HG_VulkanG2Destroy(scaled2d);
        HG_VulkanG2Destroy(native2d);
        HG_VulkanG3Destroy(scaled3d);
        HG_VulkanG3Destroy(native3d);
    }
    bool configure() {
        if (configured || failed)
            return configured;
        const char *value = std::getenv("HEARTGOLD_RENDER_SCALE");
        if (!HG_Resolution::parse(value, resolution.scale)) {
            std::fputs("HEARTGOLD_RENDER_SCALE must be an integer from 1 through 16\n", stderr);
            failed = true;
            return false;
        }
        const char *backend = std::getenv("HEARTGOLD_GRAPHICS_BACKEND");
        const char *lighting = std::getenv("HEARTGOLD_LIGHTING");
        if ((backend && std::strcmp(backend, "vulkan")) || (lighting && std::strcmp(lighting, "original"))) {
            std::fputs("Windows graphics requires the Vulkan backend and original lighting\n", stderr);
            failed = true;
            return false;
        }
        stats.render_scale = resolution.scale;
        stats.raster_width = resolution.rasterWidth();
        stats.raster_height = resolution.rasterHeight();
        configured = true;
        return true;
    }
};

Renderer &renderer()
{
    static Renderer instance;
    return instance;
}

size_t arenaCapacity(HG_GraphicsArenaKind kind)
{
    return kind == HG_VERTEX_ARENA ? HG_VULKAN_VERTICES * sizeof(G3NativeVertex) :
           kind == HG_DRAW_ARENA ? HG_VULKAN_DRAWS * sizeof(HG_G3Draw) : 0;
}

bool matchesArena(const Renderer &r, const void *address, unsigned first)
{
    return address && (r.arenas[first].get() == address || r.arenas[first + 1].get() == address);
}

int submit(const G3NativeVertex *vertices, size_t vertexCount, const HG_G3Draw *draws, size_t drawCount,
           const uint8_t *vram, size_t bytes, const HG_G3Registers *registers, bool shared)
{
    if (bytes != HG_VULKAN_VRAM || !registers || !HG_VulkanG3ValidFrame(vertices, vertexCount, draws, drawCount, vram))
        return 0;
    auto &r = renderer();
    std::lock_guard<std::mutex> lock(r.mutex);
    if (r.failed || !r.configure() || (shared && (!matchesArena(r, vertices, 0) || !matchesArena(r, draws, 2))))
        return 0;
    if (!r.native3d) {
        HG_StartupMark("vulkan_g3_begin");
        r.native3d = HG_VulkanG3Create(1);
        HG_StartupMark("vulkan_g3_ready");
    }
    if (shared && r.resolution.scale > 1 && !r.scaled3d) {
        HG_StartupMark("vulkan_scaled_g3_begin");
        r.scaled3d = HG_VulkanG3Create(r.resolution.scale);
        HG_StartupMark("vulkan_scaled_g3_ready");
    }

    HGVulkanG3Registers state{*registers, {}, s_reg_G3X_DISP3DCNT, s_reg_G3X_CLRIMAGE_OFFSET};
    const uint32_t edges[] = {s_reg_G3X_EDGE_COLOR_0, s_reg_G3X_EDGE_COLOR_1, s_reg_G3X_EDGE_COLOR_2, s_reg_G3X_EDGE_COLOR_3};
    for (unsigned i = 0; i < 4; ++i) {
        state.edges[2 * i] = edges[i] & 65535;
        state.edges[2 * i + 1] = edges[i] >> 16;
    }
    r.nativeScene = HG_VulkanG3Render(r.native3d, vertices, vertexCount, draws, drawCount, vram, state);
    r.scaledScene = nullptr;
    if (shared && r.resolution.scale > 1 && r.nativeScene)
        r.scaledScene = HG_VulkanG3Render(r.scaled3d, vertices, vertexCount, draws, drawCount, vram, state);
    r.failed = !r.nativeScene || (shared && r.resolution.scale > 1 && !r.scaledScene);
    if (r.failed)
        return 0;
    unsigned uploads = r.scaledScene ? 2 : 1;
    r.stats.vertex_copy_bytes += uploads * vertexCount * sizeof(*vertices);
    r.stats.draw_copy_bytes += uploads * drawCount * sizeof(*draws);
    r.stats.vram_copy_bytes += uploads * bytes;
    r.stats.shared_submissions += shared;
    ++r.submissions;
    return 1;
}

HG_G2Scanline *begin2d(Renderer &r, const uint8_t *const layers[18])
{
    if (r.failed || r.frameOwner != std::thread::id{} || !r.configure())
        return nullptr;
    if (!r.native2d) {
        HG_StartupMark("vulkan_g2_begin");
        r.native2d = HG_VulkanG2Create(1);
        HG_StartupMark("vulkan_g2_ready");
    }
    if (r.resolution.scale > 1 && !r.scaled2d) {
        HG_StartupMark("vulkan_scaled_g2_begin");
        r.scaled2d = HG_VulkanG2Create(r.resolution.scale);
        HG_StartupMark("vulkan_scaled_g2_ready");
    }
    if (!r.native2d || (r.resolution.scale > 1 && !r.scaled2d)) {
        r.failed = true;
        return nullptr;
    }
    HG_G2Scanline *lines = HG_VulkanG2Begin(r.native2d, layers);
    if (!lines)
        return nullptr;
    if (r.scaled2d)
        r.pending2d = HG_VulkanG2Begin(r.scaled2d, layers);
    r.frameOwner = std::this_thread::get_id();
    r.nativeLines = lines;
    return lines;
}

const uint8_t *end2d(Renderer &r, bool present)
{
    if (r.frameOwner != std::this_thread::get_id())
        return nullptr;
    r.frameOwner = {};
    if (r.pending2d)
        std::memcpy(r.pending2d, r.nativeLines, sizeof(HG_G2Scanline) * height);
    const uint8_t *logical = HG_VulkanG2End(r.native2d, r.nativeScene, r.nativeScene ? 1 : 0);
    const uint8_t *display = logical;
    unsigned scale = 1;
    if (r.pending2d) {
        const uint8_t *scene = r.scaledScene ? r.scaledScene : r.nativeScene;
        unsigned sceneScale = r.scaledScene ? r.resolution.scale : r.nativeScene ? 1 : 0;
        display = HG_VulkanG2End(r.scaled2d, scene, sceneScale);
        scale = r.resolution.scale;
        r.pending2d = nullptr;
    }
    if (!logical || !display) {
        r.failed = true;
        return nullptr;
    }
    if (present && HG_RuntimeActive()) {
        if (!HG_RuntimePresentScaled(display, scale))
            return nullptr;
        ++r.stats.presented_frames;
    }
    return logical;
}
} // namespace

extern "C" void *HG_GraphicsAllocateArena(size_t bytes, HG_GraphicsArenaKind kind)
{
    size_t capacity = arenaCapacity(kind);
    if (!bytes || bytes > capacity)
        return nullptr;
    auto &r = renderer();
    std::lock_guard<std::mutex> lock(r.mutex);
    unsigned first = kind == HG_VERTEX_ARENA ? 0 : 2;
    for (unsigned i = first; i < first + 2; ++i) {
        if (!r.arenas[i]) {
            r.arenas[i].reset(new (std::nothrow) uint8_t[capacity]);
            if (r.arenas[i])
                ++r.stats.arenas;
            return r.arenas[i].get();
        }
    }
    return nullptr;
}

extern "C" void HG_GraphicsReleaseArena(void *) { /* Fixed process-lifetime storage. */ }

extern "C" int HG_GraphicsFinishReads()
{
    // Each GPU submission waits before returning. The mutex also fences any
    // concurrent submission that still holds the caller's source snapshots.
    auto &r = renderer();
    std::lock_guard<std::mutex> lock(r.mutex);
    return !r.failed;
}

extern "C" int HG_GraphicsWaitArena(const void *) { return HG_GraphicsFinishReads(); }

extern "C" HG_G3Registers *HG_G3BeginSharedRegisters()
{
    auto &r = renderer();
    std::lock_guard<std::mutex> lock(r.mutex);
    return r.failed ? nullptr : &r.pendingRegisters;
}

extern "C" int HG_G3Submit(const G3NativeVertex *vertices, size_t vertexCount, const HG_G3Draw *draws,
                            size_t drawCount, const uint8_t *vram, size_t bytes, const HG_G3Registers *registers)
{
    return submit(vertices, vertexCount, draws, drawCount, vram, bytes, registers, false);
}

extern "C" int HG_G3SubmitShared(const G3NativeVertex *vertices, size_t vertexCount, const HG_G3Draw *draws,
                                  size_t drawCount, const uint8_t *vram, size_t bytes, const HG_G3Registers *registers)
{
    return submit(vertices, vertexCount, draws, drawCount, vram, bytes, registers, true);
}

extern "C" uint64_t HG_G3SubmittedFrames()
{
    auto &r = renderer();
    std::lock_guard<std::mutex> lock(r.mutex);
    return r.submissions;
}

extern "C" int HG_G3Readback(uint8_t *rgba, size_t stride)
{
    if (!rgba || stride < rowBytes || stride > SIZE_MAX / height)
        return 0;
    auto &r = renderer();
    std::lock_guard<std::mutex> lock(r.mutex);
    if (!r.nativeScene || r.failed)
        return 0;
    for (unsigned y = 0; y < height; ++y)
        std::memcpy(rgba + y * stride, r.nativeScene + y * rowBytes, rowBytes);
    r.stats.output_copy_bytes += height * rowBytes;
    return 1;
}

extern "C" HG_GraphicsMemoryStats HG_GraphicsGetMemoryStats()
{
    auto &r = renderer();
    std::lock_guard<std::mutex> lock(r.mutex);
    return r.stats;
}

extern "C" HG_G2Scanline *HG_G2BeginFrame(const uint8_t *const layers[18])
{
    auto &r = renderer();
    std::lock_guard<std::mutex> lock(r.mutex);
    return begin2d(r, layers);
}

extern "C" const uint8_t *HG_G2EndFrame(int present)
{
    auto &r = renderer();
    std::lock_guard<std::mutex> lock(r.mutex);
    return end2d(r, present != 0);
}

extern "C" int HG_G2Compose(const uint8_t *const layers[18], const HG_G2Scanline lines[192], uint8_t *rgba, size_t stride)
{
    if (!lines || !rgba || stride < rowBytes || stride > SIZE_MAX / (height * 2))
        return 0;
    auto &r = renderer();
    std::lock_guard<std::mutex> lock(r.mutex);
    HG_G2Scanline *destination = begin2d(r, layers);
    if (!destination)
        return 0;
    if (destination != lines)
        std::memcpy(destination, lines, sizeof(HG_G2Scanline) * height);
    const uint8_t *pixels = end2d(r, false);
    if (!pixels)
        return 0;
    for (unsigned y = 0; y < height * 2; ++y)
        std::memcpy(rgba + y * stride, pixels + y * rowBytes, rowBytes);
    r.stats.scanline_copy_bytes += sizeof(HG_G2Scanline) * height;
    r.stats.output_copy_bytes += height * 2 * rowBytes;
    return 1;
}
