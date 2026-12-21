/* SPDX-License-Identifier: MIT */
#include "device.h"
#include "../graphics_memory.h"
#include "g2_spirv.h"
#include "g3_spirv.h"
#include "../../runtime/desktop.h"
#include <array>
#include <cstdlib>
#include <cstdio>
#include <cstring>
#include <memory>
#include <mutex>
#include <new>
#include <thread>

namespace {
constexpr size_t layerCount = 18;
constexpr size_t layerBytes = HG_Resolution::width * HG_Resolution::height * HG_Resolution::displays * 4;
constexpr size_t lineBytes = HG_Resolution::height * sizeof(HG_G2Scanline);
static_assert(sizeof(HG_G2Engine) == 17 * sizeof(uint32_t));
static_assert(sizeof(HG_G2Scanline) == 35 * sizeof(uint32_t));

// G2 composites two screens. G3 clears and resolves one screen around a
// graphics pass. Both submit the same tiled compute work over scaled pixels.
struct ScreenPass : HGVulkanRenderer {
    explicit ScreenPass(unsigned factor) : scale(factor), width(HG_Resolution::width * factor),
                                           height(HG_Resolution::height * factor) {}
    const uint32_t scale, width, height;

    void barrier(VkPipelineStageFlags from, VkAccessFlags source, VkPipelineStageFlags to, VkAccessFlags destination) {
        VkMemoryBarrier sync{};
        sync.sType = VK_STRUCTURE_TYPE_MEMORY_BARRIER;
        sync.srcAccessMask = source;
        sync.dstAccessMask = destination;
        CmdPipelineBarrier(command, from, to, 0, 1, &sync, 0, nullptr, 0, nullptr);
    }

    void bindCompute() {
        CmdBindPipeline(command, VK_PIPELINE_BIND_POINT_COMPUTE, compute);
        CmdBindDescriptorSets(command, VK_PIPELINE_BIND_POINT_COMPUTE, layout, 0, 1, &descriptors, 0, nullptr);
    }

    template<size_t N>
    void dispatch(VkShaderStageFlags stages, const uint32_t (&push)[N], unsigned screens = 1, unsigned factor = 1) {
        CmdPushConstants(command, layout, stages, 0, sizeof(push), push);
        CmdDispatch(command, width / factor / 16, screens * height / factor / 8, 1);
    }

    uint8_t *storage(unsigned slot) const { return mapped + ranges[slot].offset; }
};

template<class Pass>
std::unique_ptr<Pass> createPass(unsigned scale) {
    if (scale < 1 || scale > 16)
        return nullptr;
    std::unique_ptr<Pass> pass(new (std::nothrow) Pass(scale));
    if (!pass || !pass->initialize())
        return nullptr;
    pass->usable = true;
    return pass;
}
} // namespace

struct HGVulkanG2 : ScreenPass {
    using ScreenPass::ScreenPass;
    std::array<const uint8_t *, layerCount> layers{};
    bool frameOpen{};

    bool initialize() {
        constexpr auto stage = VK_SHADER_STAGE_COMPUTE_BIT;
        const VkDeviceSize scene = width * height * 4;
        return open(VK_QUEUE_COMPUTE_BIT) &&
               createStorage({{lineBytes, stage}, {layerBytes * layerCount, stage},
                              {scene, stage}, {2 * scene, stage}}, false) &&
               createCompute(g2_comp, stage, 2 * sizeof(uint32_t));
    }

    bool compose(unsigned sceneScale) {
        if (!beginCommands())
            return false;
        const uint32_t push[] = {sceneScale, scale};
        bindCompute();
        dispatch(VK_SHADER_STAGE_COMPUTE_BIT, push, HG_Resolution::displays);
        barrier(VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT, VK_ACCESS_SHADER_WRITE_BIT,
                VK_PIPELINE_STAGE_HOST_BIT, VK_ACCESS_HOST_READ_BIT);
        return submitCommands();
    }
};

extern "C" HGVulkanG2 *HG_VulkanG2Create(unsigned scale) { return createPass<HGVulkanG2>(scale).release(); }
extern "C" void HG_VulkanG2Destroy(HGVulkanG2 *compositor) { delete compositor; }

extern "C" HG_G2Scanline *HG_VulkanG2Begin(HGVulkanG2 *compositor, const uint8_t *const layers[18])
{
    if (!compositor || !compositor->usable || compositor->frameOpen || !layers)
        return nullptr;
    for (unsigned i = 0; i < layerCount; ++i) {
        if (!layers[i])
            return nullptr;
        compositor->layers[i] = layers[i];
    }
    compositor->frameOpen = true;
    return reinterpret_cast<HG_G2Scanline *>(compositor->storage(0));
}

extern "C" const uint8_t *HG_VulkanG2End(HGVulkanG2 *compositor, const uint8_t *scene, unsigned sceneScale)
{
    if (!compositor || !compositor->frameOpen)
        return nullptr;
    compositor->frameOpen = false;
    if ((sceneScale != 0) != (scene != nullptr) || sceneScale > compositor->scale)
        return nullptr;
    auto *layers = compositor->storage(1);
    for (unsigned i = 0; i < layerCount; ++i)
        std::memcpy(layers + i * layerBytes, compositor->layers[i], layerBytes);
    if (scene)
        std::memcpy(compositor->storage(2), scene,
                    HG_Resolution::width * HG_Resolution::height * sceneScale * sceneScale * 4);
    compositor->usable = compositor->compose(sceneScale);
    return compositor->usable ? compositor->storage(3) : nullptr;
}

namespace {
struct HGVulkanG3 : ScreenPass {
    using ScreenPass::ScreenPass;
    unsigned displayScale{};
    static constexpr VkShaderStageFlags stages = VK_SHADER_STAGE_VERTEX_BIT | VK_SHADER_STAGE_FRAGMENT_BIT |
                                                 VK_SHADER_STAGE_COMPUTE_BIT;
    bool initialize();
    bool createPipelines();
    bool render(size_t vertexCount, const HG_G3Draw *draws, size_t drawCount);
};

bool HGVulkanG3::createPipelines()
{
    if (!createCompute(g3_comp, stages, 4 * sizeof(uint32_t)))
        return false;

    VkSubpassDescription subpass{};
    subpass.pipelineBindPoint = VK_PIPELINE_BIND_POINT_GRAPHICS;
    VkRenderPassCreateInfo passInfo{};
    passInfo.sType = VK_STRUCTURE_TYPE_RENDER_PASS_CREATE_INFO;
    passInfo.subpassCount = 1;
    passInfo.pSubpasses = &subpass;
    VkPipelineVertexInputStateCreateInfo input{};
    input.sType = VK_STRUCTURE_TYPE_PIPELINE_VERTEX_INPUT_STATE_CREATE_INFO;
    return createGraphics(g3_vert, g3_frag, {width, height}, passInfo, input, true);
}

bool HGVulkanG3::initialize()
{
    if (!open(VK_QUEUE_GRAPHICS_BIT | VK_QUEUE_COMPUTE_BIT, width, height, true))
        return false;
    constexpr auto vertex = VK_SHADER_STAGE_VERTEX_BIT;
    constexpr auto fragment = VK_SHADER_STAGE_FRAGMENT_BIT;
    constexpr auto resolve = VK_SHADER_STAGE_COMPUTE_BIT;
    VkDeviceSize bytes = VkDeviceSize(width) * height * sizeof(uint32_t);
    return createStorage({
        {g3::arenaBytes(HG_VERTEX_ARENA), vertex},
        {g3::arenaBytes(HG_DRAW_ARENA), vertex | fragment},
        {g3::vramBytes, fragment | resolve},
        {sizeof(HG_G3State), fragment | resolve},
        {3 * bytes, fragment | resolve},
        {bytes, resolve},
    }, true) && createPipelines();
}

bool HGVulkanG3::render(size_t vertexCount, const HG_G3Draw *draws, size_t drawCount)
{
    if (!beginCommands())
        return false;
    std::array<VkBufferCopy, 3> uploads{};
    unsigned uploadCount = 0;
    if (vertexCount)
        uploads[uploadCount++] = {ranges[0].offset, ranges[0].offset, vertexCount * sizeof(G3NativeVertex)};
    if (drawCount)
        uploads[uploadCount++] = {ranges[1].offset, ranges[1].offset, drawCount * sizeof(HG_G3Draw)};
    uploads[uploadCount++] = {ranges[2].offset, ranges[2].offset,
                              ranges[3].offset + ranges[3].range - ranges[2].offset};
    CmdCopyBuffer(command, staging, buffer, uploadCount, uploads.data());
    barrier(VK_PIPELINE_STAGE_TRANSFER_BIT, VK_ACCESS_TRANSFER_WRITE_BIT,
            VK_PIPELINE_STAGE_VERTEX_SHADER_BIT | VK_PIPELINE_STAGE_FRAGMENT_SHADER_BIT |
            VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT, VK_ACCESS_SHADER_READ_BIT);
    bindCompute();
    uint32_t push[] = {width, height, 0, 0};
    dispatch(stages, push);
    barrier(VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT, VK_ACCESS_SHADER_WRITE_BIT,
            VK_PIPELINE_STAGE_FRAGMENT_SHADER_BIT | VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT,
            VK_ACCESS_SHADER_READ_BIT | VK_ACCESS_SHADER_WRITE_BIT);

    VkRect2D bounds{{0, 0}, {width, height}};
    VkRenderPassBeginInfo pass{};
    pass.sType = VK_STRUCTURE_TYPE_RENDER_PASS_BEGIN_INFO;
    pass.renderPass = renderPass;
    pass.framebuffer = framebuffer;
    pass.renderArea = bounds;
    CmdBeginRenderPass(command, &pass, VK_SUBPASS_CONTENTS_INLINE);
    CmdBindPipeline(command, VK_PIPELINE_BIND_POINT_GRAPHICS, graphics);
    CmdBindDescriptorSets(command, VK_PIPELINE_BIND_POINT_GRAPHICS, layout, 0, 1, &descriptors, 0, nullptr);
    CmdSetScissor(command, 0, 1, &bounds);
    for (uint32_t i = 0; i < drawCount; ++i) {
        const auto &draw = draws[i];
        unsigned x = draw.viewport & 255, y = (draw.viewport >> 8) & 255;
        unsigned w = (((draw.viewport >> 16) & 255) - x + 1) & 511;
        unsigned h = ((draw.viewport >> 24) - y + 1) & 255;
        if (!w || !h || draw.count < 2)
            continue;
        VkViewport viewport{float(x * scale), (192.0f - y) * scale,
                            float(w * scale), -float(h * scale), 0, 1};
        CmdSetViewport(command, 0, 1, &viewport);
        push[2] = i;
        push[3] = ((draw.polygon >> 16) & 31) == 0;
        CmdPushConstants(command, layout, stages, 0, sizeof(push), push);
        if (push[3])
            CmdDraw(command, 6, draw.count - 1, 0, 0);
        else
            CmdDraw(command, draw.count, 1, draw.first, 0);
    }
    CmdEndRenderPass(command);
    barrier(VK_PIPELINE_STAGE_FRAGMENT_SHADER_BIT, VK_ACCESS_SHADER_WRITE_BIT,
            VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT, VK_ACCESS_SHADER_READ_BIT);
    // Keep the full-resolution raster on the GPU. Only the resolved scene
    // crosses back to the desktop compositor, including after a resize.
    const unsigned target = HG_RuntimeDisplayScale(scale);
    if (target != displayScale && std::getenv("HEARTGOLD_TIMING_TRACE"))
        std::fprintf(stderr, "Vulkan 3D: raster=%ux%u scale=%ux resolved=%ux%u\n",
                     width, height, scale, target * HG_Resolution::width, target * HG_Resolution::height);
    displayScale = target;
    const unsigned factor = scale / displayScale;
    push[2] = factor;
    dispatch(stages, push, 1, factor);
    barrier(VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT, VK_ACCESS_SHADER_WRITE_BIT,
            VK_PIPELINE_STAGE_TRANSFER_BIT, VK_ACCESS_TRANSFER_READ_BIT);
    VkBufferCopy download{ranges[5].offset, readbackOffset, ranges[5].range / (factor * factor)};
    CmdCopyBuffer(command, buffer, staging, 1, &download);
    barrier(VK_PIPELINE_STAGE_TRANSFER_BIT, VK_ACCESS_TRANSFER_WRITE_BIT,
            VK_PIPELINE_STAGE_HOST_BIT, VK_ACCESS_HOST_READ_BIT);
    return submitCommands();
}

constexpr auto height = HG_Resolution::height;
constexpr auto rowBytes = HG_Resolution::width * 4;

// Each resolution owns a 3D scene, its compositor and the scanlines for the
// current frame. The scaled output can also consume the native scene.
struct Output {
    std::unique_ptr<HGVulkanG3> raster;
    std::unique_ptr<HGVulkanG2> compositor;
    const uint8_t *scene{};
    HG_G2Scanline *lines{};

    template<class Pass>
    static void ensure(std::unique_ptr<Pass> &pass, unsigned scale, const char *begin, const char *ready) {
        if (pass) return;
        HG_StartupMark(begin);
        pass = createPass<Pass>(scale);
        HG_StartupMark(ready);
    }
};

struct Arena {
    HG_GraphicsArenaKind kind{};
    std::unique_ptr<uint8_t[]> storage;
    void *cpu{};

    bool allocate(size_t bytes) {
        storage.reset(new (std::nothrow) uint8_t[bytes]);
        cpu = storage.get();
        return cpu != nullptr;
    }
};

struct Renderer : HG_FrameState<Arena> {
    HG_G3Registers pendingRegisters{};
    Output native, scaled;
    bool configured{}, failed{}, automaticScale{};

    void setScale(unsigned scale) {
        resolution.scale = scale;
        stats.render_scale = scale;
        stats.raster_width = resolution.rasterWidth();
        stats.raster_height = resolution.rasterHeight();
    }

    bool configure() {
        if (configured || failed)
            return configured;
        const char *value = std::getenv("HEARTGOLD_RENDER_SCALE");
        automaticScale = !value;
        if (!HG_Resolution::parse(value ? value : "16", resolution.scale)) {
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
        setScale(resolution.scale);
        configured = true;
        return true;
    }
};

Renderer &renderer()
{
    static Renderer instance;
    return instance;
}

int submit(const G3NativeVertex *vertices, size_t vertexCount, const HG_G3Draw *draws, size_t drawCount,
           const uint8_t *vram, size_t bytes, const HG_G3Registers *registers, bool shared)
{
    if (!g3::validFrame(vertices, vertexCount, draws, drawCount, vram, bytes, registers))
        return 0;
    auto &r = renderer();
    std::lock_guard lock(r.mutex);
    if (r.failed || !r.configure() || (shared && (!r.owns(vertices, HG_VERTEX_ARENA) || !r.owns(draws, HG_DRAW_ARENA))))
        return 0;
    Output::ensure(r.native.raster, 1, "vulkan_g3_begin", "vulkan_g3_ready");
    while (shared && r.resolution.scale > 1 && !r.scaled.raster) {
        Output::ensure(r.scaled.raster, r.resolution.scale, "vulkan_scaled_g3_begin", "vulkan_scaled_g3_ready");
        if (r.scaled.raster || !r.automaticScale) break;
        // Some Vulkan devices cannot bind a 144 MiB 16x raster.
        r.setScale(r.resolution.scale / 2);
        std::fprintf(stderr, "Vulkan: retrying at %ux render scale\n", r.resolution.scale);
    }
    const bool upscale = shared && r.resolution.scale > 1;

    HG_G3State state;
    state.capture(registers);
    auto render = [&](const std::unique_ptr<HGVulkanG3> &pass) -> const uint8_t * {
        if (!pass || !pass->usable) return nullptr;
        if (vertexCount)
            std::memcpy(pass->storage(0), vertices, vertexCount * sizeof(*vertices));
        if (drawCount)
            std::memcpy(pass->storage(1), draws, drawCount * sizeof(*draws));
        std::memcpy(pass->storage(2), vram, g3::vramBytes);
        std::memcpy(pass->storage(3), &state, sizeof(state));
        pass->usable = pass->render(vertexCount, draws, drawCount);
        return pass->usable ? pass->mapped + pass->readbackOffset : nullptr;
    };
    r.native.scene = render(r.native.raster);
    r.scaled.scene = upscale && r.native.scene ? render(r.scaled.raster) : nullptr;
    r.failed = !r.native.scene || (upscale && !r.scaled.scene);
    if (r.failed)
        return 0;
    unsigned uploads = r.scaled.scene ? 2 : 1;
    r.stats.vertex_copy_bytes += uploads * vertexCount * sizeof(*vertices);
    r.stats.draw_copy_bytes += uploads * drawCount * sizeof(*draws);
    r.stats.vram_copy_bytes += uploads * bytes;
    r.stats.shared_submissions += shared;
    ++r.submitted;
    return 1;
}

HG_G2Scanline *begin2d(Renderer &r, const uint8_t *const layers[18])
{
    if (r.failed || r.frameOwner != std::thread::id{} || !r.configure())
        return nullptr;
    const unsigned scale = r.scaled.scene ? r.scaled.raster->displayScale : HG_RuntimeDisplayScale(r.resolution.scale);
    Output::ensure(r.native.compositor, 1, "vulkan_g2_begin", "vulkan_g2_ready");
    if (r.scaled.compositor && r.scaled.compositor->scale != scale)
        r.scaled.compositor.reset();
    if (scale > 1)
        Output::ensure(r.scaled.compositor, scale, "vulkan_scaled_g2_begin", "vulkan_scaled_g2_ready");
    if (!r.native.compositor || (scale > 1 && !r.scaled.compositor)) {
        r.failed = true;
        return nullptr;
    }
    r.native.lines = HG_VulkanG2Begin(r.native.compositor.get(), layers);
    if (r.native.lines) {
        if (r.scaled.compositor)
            r.scaled.lines = HG_VulkanG2Begin(r.scaled.compositor.get(), layers);
        r.frameOwner = std::this_thread::get_id();
    }
    return r.native.lines;
}

const uint8_t *end2d(Renderer &r, bool present)
{
    if (r.frameOwner != std::this_thread::get_id())
        return nullptr;
    r.frameOwner = {};
    if (r.scaled.lines)
        std::memcpy(r.scaled.lines, r.native.lines, sizeof(HG_G2Scanline) * height);
    const uint8_t *logical = HG_VulkanG2End(r.native.compositor.get(), r.native.scene, r.native.scene ? 1 : 0);
    const uint8_t *display = logical;
    unsigned scale = 1;
    if (r.scaled.lines) {
        const uint8_t *scene = r.scaled.scene ? r.scaled.scene : r.native.scene;
        scale = r.scaled.compositor->scale;
        unsigned sceneScale = r.scaled.scene ? scale : r.native.scene ? 1 : 0;
        display = HG_VulkanG2End(r.scaled.compositor.get(), scene, sceneScale);
        r.scaled.lines = nullptr;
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
    return renderer().allocate(bytes, kind);
}

extern "C" void HG_GraphicsReleaseArena(void *) { /* Fixed process-lifetime storage. */ }

extern "C" int HG_GraphicsFinishReads()
{
    // Each GPU submission waits before returning. The mutex also fences any
    // concurrent submission that still holds the caller's source snapshots.
    auto &r = renderer();
    std::lock_guard lock(r.mutex);
    return !r.failed;
}

extern "C" int HG_GraphicsWaitArena(const void *) { return HG_GraphicsFinishReads(); }

extern "C" HG_G3Registers *HG_G3BeginSharedRegisters()
{
    auto &r = renderer();
    std::lock_guard lock(r.mutex);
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
    return renderer().frameCount();
}

extern "C" int HG_G3Readback(uint8_t *rgba, size_t stride)
{
    if (!rgba || stride < rowBytes || stride > SIZE_MAX / height)
        return 0;
    auto &r = renderer();
    std::lock_guard lock(r.mutex);
    if (!r.native.scene || r.failed)
        return 0;
    return HG_CopyPixels(r.stats, rgba, stride, r.native.scene, height);
}

extern "C" HG_GraphicsMemoryStats HG_GraphicsGetMemoryStats()
{
    auto &r = renderer();
    std::lock_guard lock(r.mutex);
    return r.stats;
}

extern "C" HG_G2Scanline *HG_G2BeginFrame(const uint8_t *const layers[18])
{
    auto &r = renderer();
    std::lock_guard lock(r.mutex);
    return begin2d(r, layers);
}

extern "C" const uint8_t *HG_G2EndFrame(int present)
{
    auto &r = renderer();
    std::lock_guard lock(r.mutex);
    return end2d(r, present != 0);
}

extern "C" int HG_G2Compose(const uint8_t *const layers[18], const HG_G2Scanline lines[192], uint8_t *rgba, size_t stride)
{
    auto &r = renderer();
    std::lock_guard lock(r.mutex);
    return HG_ComposeFrame(r, layers, lines, rgba, stride);
}
