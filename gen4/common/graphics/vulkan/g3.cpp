/* SPDX-License-Identifier: MIT */
#include "device.h"
#include "g3.h"
#include "g3_spirv.h"
#include <array>
#include <cstring>
#include <memory>
#include <new>

namespace {
static_assert(sizeof(HGVulkanG3Registers) == 344);
static_assert(sizeof(G3NativeVertex) == 48);
static_assert(sizeof(HG_G3Draw) == 32);
constexpr VkShaderStageFlags stages = VK_SHADER_STAGE_VERTEX_BIT | VK_SHADER_STAGE_FRAGMENT_BIT |
                                       VK_SHADER_STAGE_COMPUTE_BIT;
#define DEVICE_FUNCTIONS(X) \
    X(DeviceWaitIdle) X(GetDeviceQueue) X(CreateBuffer) X(DestroyBuffer) \
    X(GetBufferMemoryRequirements) X(AllocateMemory) X(FreeMemory) X(BindBufferMemory) X(MapMemory) X(UnmapMemory) \
    X(CreateShaderModule) X(DestroyShaderModule) X(CreateDescriptorSetLayout) X(DestroyDescriptorSetLayout) \
    X(CreatePipelineLayout) X(DestroyPipelineLayout) X(CreateComputePipelines) X(CreateGraphicsPipelines) \
    X(DestroyPipeline) X(CreateRenderPass) X(DestroyRenderPass) X(CreateFramebuffer) X(DestroyFramebuffer) \
    X(CreateDescriptorPool) X(DestroyDescriptorPool) X(AllocateDescriptorSets) X(UpdateDescriptorSets) \
    X(CreateCommandPool) X(DestroyCommandPool) X(ResetCommandPool) X(AllocateCommandBuffers) \
    X(BeginCommandBuffer) X(EndCommandBuffer) X(CmdBindPipeline) X(CmdBindDescriptorSets) X(CmdPushConstants) \
    X(CmdDispatch) X(CmdCopyBuffer) X(CmdPipelineBarrier) X(CmdBeginRenderPass) X(CmdEndRenderPass) X(CmdSetViewport) \
    X(CmdSetScissor) X(CmdDraw) X(QueueSubmit) X(CreateFence) X(DestroyFence) X(WaitForFences) X(ResetFences)
#define CHECK(call) do { if (!HG_VulkanResult((call), #call)) return false; } while (0)
} // namespace

struct HGVulkanG3 : HGVulkanDevice {
    explicit HGVulkanG3(unsigned scale) : scale(scale), width(256u * scale), height(192u * scale) {}
    ~HGVulkanG3();
    bool initialize();
    bool createBuffers();
    bool allocateBuffer(VkDeviceSize size, VkBufferUsageFlags usage,
                        VkMemoryPropertyFlags required, VkMemoryPropertyFlags preferred,
                        VkBuffer &storage, VkDeviceMemory &allocation);
    bool createPipelines();
    bool render(size_t vertexCount, const HG_G3Draw *draws, size_t drawCount);
    VkShaderModule shader(const uint32_t *words, size_t size);

#define MEMBER(name) PFN_vk##name name{};
    DEVICE_FUNCTIONS(MEMBER)
#undef MEMBER
    const uint32_t scale, width, height;
    VkQueue queue{};
    VkBuffer buffer{};
    VkDeviceMemory memory{};
    VkBuffer staging{};
    VkDeviceMemory stagingMemory{};
    VkDeviceSize readbackOffset{};
    uint8_t *mapped{};
    std::array<VkDescriptorBufferInfo, 6> ranges{};
    VkDescriptorSetLayout descriptorsLayout{};
    VkDescriptorPool descriptorsPool{};
    VkDescriptorSet descriptors{};
    VkPipelineLayout layout{};
    VkPipeline graphics{}, compute{};
    VkRenderPass renderPass{};
    VkFramebuffer framebuffer{};
    VkCommandPool pool{};
    VkCommandBuffer command{};
    VkFence fence{};
    bool usable{};
};

bool HGVulkanG3::allocateBuffer(VkDeviceSize size, VkBufferUsageFlags usage,
                                VkMemoryPropertyFlags required, VkMemoryPropertyFlags preferred,
                                VkBuffer &storage, VkDeviceMemory &allocation)
{
    VkBufferCreateInfo bufferInfo{VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO};
    bufferInfo.size = size;
    bufferInfo.usage = usage;
    CHECK(CreateBuffer(device, &bufferInfo, nullptr, &storage));
    VkMemoryRequirements requirements;
    GetBufferMemoryRequirements(device, storage, &requirements);
    VkMemoryAllocateInfo memoryInfo{VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO};
    memoryInfo.allocationSize = requirements.size;
    if (!memoryType(requirements.memoryTypeBits, required, memoryInfo.memoryTypeIndex, preferred))
        return false;
    CHECK(AllocateMemory(device, &memoryInfo, nullptr, &allocation));
    CHECK(BindBufferMemory(device, storage, allocation, 0));
    return true;
}

bool HGVulkanG3::createBuffers()
{
    VkDeviceSize pixelCount = VkDeviceSize(width) * height;
    const std::array<VkDeviceSize, 6> sizes{HG_VULKAN_VERTICES * sizeof(G3NativeVertex),
        HG_VULKAN_DRAWS * sizeof(HG_G3Draw), HG_VULKAN_VRAM, sizeof(HGVulkanG3Registers),
        pixelCount * 3 * sizeof(uint32_t), pixelCount * sizeof(uint32_t)};
    VkDeviceSize size = 0;
    VkDeviceSize alignment = properties.limits.minStorageBufferOffsetAlignment;
    for (size_t i = 0; i < sizes.size(); ++i) {
        size = (size + alignment - 1) & ~(alignment - 1);
        if (sizes[i] > properties.limits.maxStorageBufferRange)
            return false;
        ranges[i].offset = size;
        ranges[i].range = sizes[i];
        size += sizes[i];
    }
    // Ordered fragments repeatedly read and write the same raster pixels.
    // Use device-local storage for the shader and stage just input and RGBA.
    VkBufferUsageFlags transfer = VK_BUFFER_USAGE_TRANSFER_SRC_BIT | VK_BUFFER_USAGE_TRANSFER_DST_BIT;
    if (!allocateBuffer(size, transfer | VK_BUFFER_USAGE_STORAGE_BUFFER_BIT,
                        VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT, 0, buffer, memory))
        return false;
    for (auto &range : ranges)
        range.buffer = buffer;
    readbackOffset = ranges[4].offset;
    if (!allocateBuffer(readbackOffset + ranges[5].range, transfer,
                        VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT,
                        VK_MEMORY_PROPERTY_HOST_CACHED_BIT, staging, stagingMemory))
        return false;
    void *address = nullptr;
    CHECK(MapMemory(device, stagingMemory, 0, VK_WHOLE_SIZE, 0, &address));
    mapped = static_cast<uint8_t *>(address);

    std::array<VkDescriptorSetLayoutBinding, 6> bindings{};
    bindings[0] = {0, VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, 1, VK_SHADER_STAGE_VERTEX_BIT, nullptr};
    bindings[1] = {1, VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, 1,
                   VK_SHADER_STAGE_VERTEX_BIT | VK_SHADER_STAGE_FRAGMENT_BIT, nullptr};
    for (uint32_t i = 2; i < 5; ++i) {
        bindings[i] = {i, VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, 1,
                       VK_SHADER_STAGE_FRAGMENT_BIT | VK_SHADER_STAGE_COMPUTE_BIT, nullptr};
    }
    bindings[5] = {5, VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, 1, VK_SHADER_STAGE_COMPUTE_BIT, nullptr};
    VkDescriptorSetLayoutCreateInfo descriptorInfo{VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO};
    descriptorInfo.bindingCount = bindings.size();
    descriptorInfo.pBindings = bindings.data();
    CHECK(CreateDescriptorSetLayout(device, &descriptorInfo, nullptr, &descriptorsLayout));
    VkDescriptorPoolSize poolSize{VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, uint32_t(bindings.size())};
    VkDescriptorPoolCreateInfo poolInfo{VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO};
    poolInfo.maxSets = 1;
    poolInfo.poolSizeCount = 1;
    poolInfo.pPoolSizes = &poolSize;
    CHECK(CreateDescriptorPool(device, &poolInfo, nullptr, &descriptorsPool));
    VkDescriptorSetAllocateInfo setInfo{VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO};
    setInfo.descriptorPool = descriptorsPool;
    setInfo.descriptorSetCount = 1;
    setInfo.pSetLayouts = &descriptorsLayout;
    CHECK(AllocateDescriptorSets(device, &setInfo, &descriptors));
    std::array<VkWriteDescriptorSet, 6> writes{};
    for (uint32_t i = 0; i < writes.size(); ++i) {
        writes[i].sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET;
        writes[i].dstSet = descriptors;
        writes[i].dstBinding = i;
        writes[i].descriptorCount = 1;
        writes[i].descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER;
        writes[i].pBufferInfo = &ranges[i];
    }
    UpdateDescriptorSets(device, writes.size(), writes.data(), 0, nullptr);
    return true;
}

VkShaderModule HGVulkanG3::shader(const uint32_t *words, size_t size)
{
    VkShaderModuleCreateInfo info{VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO};
    info.codeSize = size;
    info.pCode = words;
    VkShaderModule module = VK_NULL_HANDLE;
    return HG_VulkanResult(CreateShaderModule(device, &info, nullptr, &module), "create shader")
        ? module : VK_NULL_HANDLE;
}

bool HGVulkanG3::createPipelines()
{
    VkPushConstantRange push{stages, 0, 4 * sizeof(uint32_t)};
    VkPipelineLayoutCreateInfo layoutInfo{VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO};
    layoutInfo.setLayoutCount = 1;
    layoutInfo.pSetLayouts = &descriptorsLayout;
    layoutInfo.pushConstantRangeCount = 1;
    layoutInfo.pPushConstantRanges = &push;
    CHECK(CreatePipelineLayout(device, &layoutInfo, nullptr, &layout));

    VkShaderModule module = shader(g3_comp, sizeof(g3_comp));
    if (!module)
        return false;
    VkComputePipelineCreateInfo computeInfo{VK_STRUCTURE_TYPE_COMPUTE_PIPELINE_CREATE_INFO};
    computeInfo.stage = {VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO, nullptr, 0,
                         VK_SHADER_STAGE_COMPUTE_BIT, module, "main", nullptr};
    computeInfo.layout = layout;
    VkResult result = CreateComputePipelines(device, VK_NULL_HANDLE, 1, &computeInfo, nullptr, &compute);
    DestroyShaderModule(device, module, nullptr);
    CHECK(result);

    VkSubpassDescription subpass{};
    subpass.pipelineBindPoint = VK_PIPELINE_BIND_POINT_GRAPHICS;
    VkRenderPassCreateInfo passInfo{VK_STRUCTURE_TYPE_RENDER_PASS_CREATE_INFO};
    passInfo.subpassCount = 1;
    passInfo.pSubpasses = &subpass;
    CHECK(CreateRenderPass(device, &passInfo, nullptr, &renderPass));
    VkFramebufferCreateInfo frameInfo{VK_STRUCTURE_TYPE_FRAMEBUFFER_CREATE_INFO};
    frameInfo.renderPass = renderPass;
    frameInfo.width = width;
    frameInfo.height = height;
    frameInfo.layers = 1;
    CHECK(CreateFramebuffer(device, &frameInfo, nullptr, &framebuffer));

    VkShaderModule vertex = shader(g3_vert, sizeof(g3_vert));
    if (!vertex)
        return false;
    VkShaderModule fragment = shader(g3_frag, sizeof(g3_frag));
    if (!fragment) {
        DestroyShaderModule(device, vertex, nullptr);
        return false;
    }
    VkPipelineShaderStageCreateInfo shaderStages[] = {
        {VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO, nullptr, 0,
         VK_SHADER_STAGE_VERTEX_BIT, vertex, "main", nullptr},
        {VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO, nullptr, 0,
         VK_SHADER_STAGE_FRAGMENT_BIT, fragment, "main", nullptr},
    };
    VkPipelineVertexInputStateCreateInfo vertexInfo{VK_STRUCTURE_TYPE_PIPELINE_VERTEX_INPUT_STATE_CREATE_INFO};
    VkPipelineInputAssemblyStateCreateInfo assembly{VK_STRUCTURE_TYPE_PIPELINE_INPUT_ASSEMBLY_STATE_CREATE_INFO};
    assembly.topology = VK_PRIMITIVE_TOPOLOGY_TRIANGLE_LIST;
    VkPipelineViewportStateCreateInfo viewport{VK_STRUCTURE_TYPE_PIPELINE_VIEWPORT_STATE_CREATE_INFO};
    viewport.viewportCount = viewport.scissorCount = 1;
    VkPipelineRasterizationStateCreateInfo rasterization{VK_STRUCTURE_TYPE_PIPELINE_RASTERIZATION_STATE_CREATE_INFO};
    rasterization.polygonMode = VK_POLYGON_MODE_FILL;
    rasterization.lineWidth = 1.0f;
    VkPipelineMultisampleStateCreateInfo multisample{VK_STRUCTURE_TYPE_PIPELINE_MULTISAMPLE_STATE_CREATE_INFO};
    multisample.rasterizationSamples = VK_SAMPLE_COUNT_1_BIT;
    VkPipelineColorBlendStateCreateInfo blend{VK_STRUCTURE_TYPE_PIPELINE_COLOR_BLEND_STATE_CREATE_INFO};
    const VkDynamicState dynamicStates[] = {VK_DYNAMIC_STATE_VIEWPORT, VK_DYNAMIC_STATE_SCISSOR};
    VkPipelineDynamicStateCreateInfo dynamic{VK_STRUCTURE_TYPE_PIPELINE_DYNAMIC_STATE_CREATE_INFO};
    dynamic.dynamicStateCount = 2;
    dynamic.pDynamicStates = dynamicStates;
    VkGraphicsPipelineCreateInfo pipeline{VK_STRUCTURE_TYPE_GRAPHICS_PIPELINE_CREATE_INFO};
    pipeline.stageCount = 2;
    pipeline.pStages = shaderStages;
    pipeline.pVertexInputState = &vertexInfo;
    pipeline.pInputAssemblyState = &assembly;
    pipeline.pViewportState = &viewport;
    pipeline.pRasterizationState = &rasterization;
    pipeline.pMultisampleState = &multisample;
    pipeline.pColorBlendState = &blend;
    pipeline.pDynamicState = &dynamic;
    pipeline.layout = layout;
    pipeline.renderPass = renderPass;
    result = CreateGraphicsPipelines(device, VK_NULL_HANDLE, 1, &pipeline, nullptr, &graphics);
    DestroyShaderModule(device, fragment, nullptr);
    DestroyShaderModule(device, vertex, nullptr);
    return HG_VulkanResult(result, "create DS raster pipeline");
}

bool HGVulkanG3::initialize()
{
    if (!open(VK_QUEUE_GRAPHICS_BIT | VK_QUEUE_COMPUTE_BIT, width, height, true))
        return false;
#define LOAD(name) \
    name = reinterpret_cast<PFN_vk##name>(GetDeviceProcAddr(device, "vk" #name)); \
    if (!name) return false;
    DEVICE_FUNCTIONS(LOAD)
#undef LOAD
    GetDeviceQueue(device, family, 0, &queue);
    if (!createBuffers() || !createPipelines())
        return false;
    VkCommandPoolCreateInfo poolInfo{VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO};
    poolInfo.queueFamilyIndex = family;
    CHECK(CreateCommandPool(device, &poolInfo, nullptr, &pool));
    VkCommandBufferAllocateInfo allocation{VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO};
    allocation.commandPool = pool;
    allocation.level = VK_COMMAND_BUFFER_LEVEL_PRIMARY;
    allocation.commandBufferCount = 1;
    CHECK(AllocateCommandBuffers(device, &allocation, &command));
    VkFenceCreateInfo fenceInfo{VK_STRUCTURE_TYPE_FENCE_CREATE_INFO};
    CHECK(CreateFence(device, &fenceInfo, nullptr, &fence));
    usable = true;
    return true;
}

bool HGVulkanG3::render(size_t vertexCount, const HG_G3Draw *draws, size_t drawCount)
{
    CHECK(ResetCommandPool(device, pool, 0));
    VkCommandBufferBeginInfo begin{VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO};
    begin.flags = VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT;
    CHECK(BeginCommandBuffer(command, &begin));
    std::array<VkBufferCopy, 3> uploads{};
    unsigned uploadCount = 0;
    if (vertexCount)
        uploads[uploadCount++] = {ranges[0].offset, ranges[0].offset, vertexCount * sizeof(G3NativeVertex)};
    if (drawCount)
        uploads[uploadCount++] = {ranges[1].offset, ranges[1].offset, drawCount * sizeof(HG_G3Draw)};
    uploads[uploadCount++] = {ranges[2].offset, ranges[2].offset,
                              ranges[3].offset + ranges[3].range - ranges[2].offset};
    CmdCopyBuffer(command, staging, buffer, uploadCount, uploads.data());
    VkMemoryBarrier barrier{VK_STRUCTURE_TYPE_MEMORY_BARRIER};
    barrier.srcAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT;
    barrier.dstAccessMask = VK_ACCESS_SHADER_READ_BIT;
    CmdPipelineBarrier(command, VK_PIPELINE_STAGE_TRANSFER_BIT,
                       VK_PIPELINE_STAGE_VERTEX_SHADER_BIT | VK_PIPELINE_STAGE_FRAGMENT_SHADER_BIT |
                       VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT, 0, 1, &barrier, 0, nullptr, 0, nullptr);
    uint32_t push[] = {width, height, 0, 0};
    CmdBindPipeline(command, VK_PIPELINE_BIND_POINT_COMPUTE, compute);
    CmdBindDescriptorSets(command, VK_PIPELINE_BIND_POINT_COMPUTE, layout, 0, 1, &descriptors, 0, nullptr);
    CmdPushConstants(command, layout, stages, 0, sizeof(push), push);
    CmdDispatch(command, width / 16, height / 8, 1);
    barrier.srcAccessMask = VK_ACCESS_SHADER_WRITE_BIT;
    barrier.dstAccessMask = VK_ACCESS_SHADER_READ_BIT | VK_ACCESS_SHADER_WRITE_BIT;
    CmdPipelineBarrier(command, VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT, VK_PIPELINE_STAGE_FRAGMENT_SHADER_BIT | VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT,
                       0, 1, &barrier, 0, nullptr, 0, nullptr);

    VkRect2D bounds{{0, 0}, {width, height}};
    VkRenderPassBeginInfo pass{VK_STRUCTURE_TYPE_RENDER_PASS_BEGIN_INFO};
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
    barrier.dstAccessMask = VK_ACCESS_SHADER_READ_BIT;
    CmdPipelineBarrier(command, VK_PIPELINE_STAGE_FRAGMENT_SHADER_BIT, VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT,
                       0, 1, &barrier, 0, nullptr, 0, nullptr);
    push[2] = 1;
    CmdPushConstants(command, layout, stages, 0, sizeof(push), push);
    CmdDispatch(command, width / 16, height / 8, 1);
    barrier.dstAccessMask = VK_ACCESS_TRANSFER_READ_BIT;
    CmdPipelineBarrier(command, VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT, VK_PIPELINE_STAGE_TRANSFER_BIT,
                       0, 1, &barrier, 0, nullptr, 0, nullptr);
    VkBufferCopy download{ranges[5].offset, readbackOffset, ranges[5].range};
    CmdCopyBuffer(command, buffer, staging, 1, &download);
    barrier.srcAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT;
    barrier.dstAccessMask = VK_ACCESS_HOST_READ_BIT;
    CmdPipelineBarrier(command, VK_PIPELINE_STAGE_TRANSFER_BIT, VK_PIPELINE_STAGE_HOST_BIT,
                       0, 1, &barrier, 0, nullptr, 0, nullptr);
    CHECK(EndCommandBuffer(command));
    CHECK(ResetFences(device, 1, &fence));
    VkSubmitInfo submit{VK_STRUCTURE_TYPE_SUBMIT_INFO};
    submit.commandBufferCount = 1;
    submit.pCommandBuffers = &command;
    CHECK(QueueSubmit(queue, 1, &submit, fence));
    CHECK(WaitForFences(device, 1, &fence, VK_TRUE, UINT64_MAX));
    return true;
}

HGVulkanG3::~HGVulkanG3()
{
    if (device && DeviceWaitIdle)
        DeviceWaitIdle(device);
    if (mapped) UnmapMemory(device, stagingMemory);
    if (fence) DestroyFence(device, fence, nullptr);
    if (pool) DestroyCommandPool(device, pool, nullptr);
    if (graphics) DestroyPipeline(device, graphics, nullptr);
    if (compute) DestroyPipeline(device, compute, nullptr);
    if (framebuffer) DestroyFramebuffer(device, framebuffer, nullptr);
    if (renderPass) DestroyRenderPass(device, renderPass, nullptr);
    if (layout) DestroyPipelineLayout(device, layout, nullptr);
    if (descriptorsPool) DestroyDescriptorPool(device, descriptorsPool, nullptr);
    if (descriptorsLayout) DestroyDescriptorSetLayout(device, descriptorsLayout, nullptr);
    if (staging) DestroyBuffer(device, staging, nullptr);
    if (stagingMemory) FreeMemory(device, stagingMemory, nullptr);
    if (buffer) DestroyBuffer(device, buffer, nullptr);
    if (memory) FreeMemory(device, memory, nullptr);
}

HGVulkanG3 *HG_VulkanG3Create(unsigned scale)
{
    if (scale < 1 || scale > 16)
        return nullptr;
    std::unique_ptr<HGVulkanG3> renderer(new (std::nothrow) HGVulkanG3(scale));
    if (!renderer || !renderer->initialize())
        return nullptr;
    return renderer.release();
}

void HG_VulkanG3Destroy(HGVulkanG3 *renderer)
{
    delete renderer;
}

bool HG_VulkanG3ValidFrame(const G3NativeVertex *vertices, size_t vertexCount,
                          const HG_G3Draw *draws, size_t drawCount, const uint8_t *vram)
{
    if ((vertexCount && !vertices) || (drawCount && !draws) ||
        vertexCount > HG_VULKAN_VERTICES || drawCount > HG_VULKAN_DRAWS || !vram)
        return false;
    for (size_t i = 0; i < drawCount; ++i) {
        const auto &draw = draws[i];
        if (draw.first > vertexCount || draw.count > vertexCount - draw.first ||
            (((draw.polygon >> 16) & 31) && draw.count % 3))
            return false;
    }
    return true;
}

const uint8_t *HG_VulkanG3Render(HGVulkanG3 *renderer,
    const G3NativeVertex *vertices, size_t vertexCount,
    const HG_G3Draw *draws, size_t drawCount, const uint8_t *vram,
    const HGVulkanG3Registers &registers)
{
    if (!renderer || !renderer->usable)
        return nullptr;
    auto *mapped = renderer->mapped;
    const auto &ranges = renderer->ranges;
    if (vertexCount)
        std::memcpy(mapped + ranges[0].offset, vertices, vertexCount * sizeof(*vertices));
    if (drawCount)
        std::memcpy(mapped + ranges[1].offset, draws, drawCount * sizeof(*draws));
    std::memcpy(mapped + ranges[2].offset, vram, HG_VULKAN_VRAM);
    std::memcpy(mapped + ranges[3].offset, &registers, sizeof(registers));
    renderer->usable = renderer->render(vertexCount, draws, drawCount);
    return renderer->usable ? mapped + renderer->readbackOffset : nullptr;
}
