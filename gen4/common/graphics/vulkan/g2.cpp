/* SPDX-License-Identifier: MIT */
#include "device.h"
#include "g2.h"
#include "g2_spirv.h"
#include <array>
#include <cstring>
#include <memory>
#include <new>

namespace {
constexpr unsigned width = 256, height = 192;
constexpr unsigned layerCount = 18, layersSize = layerCount * width * height * 2 * 4;
static_assert(sizeof(HG_G2Engine) == 17 * sizeof(uint32_t));
static_assert(sizeof(HG_G2Scanline) == 35 * sizeof(uint32_t));

#define G2_DEVICE_FUNCTIONS(X) \
    X(GetDeviceQueue) X(DeviceWaitIdle) X(CreateBuffer) X(DestroyBuffer) \
    X(GetBufferMemoryRequirements) X(AllocateMemory) X(FreeMemory) X(BindBufferMemory) \
    X(MapMemory) X(UnmapMemory) X(CreateShaderModule) X(DestroyShaderModule) \
    X(CreateDescriptorSetLayout) X(DestroyDescriptorSetLayout) X(CreatePipelineLayout) \
    X(DestroyPipelineLayout) X(CreateComputePipelines) X(DestroyPipeline) \
    X(CreateDescriptorPool) X(DestroyDescriptorPool) X(AllocateDescriptorSets) \
    X(UpdateDescriptorSets) X(CreateCommandPool) X(DestroyCommandPool) X(ResetCommandPool) \
    X(AllocateCommandBuffers) X(BeginCommandBuffer) X(EndCommandBuffer) X(CmdBindPipeline) \
    X(CmdBindDescriptorSets) X(CmdPushConstants) X(CmdDispatch) X(CmdPipelineBarrier) \
    X(QueueSubmit) X(CreateFence) X(DestroyFence) X(WaitForFences) X(ResetFences)

#define CHECK(call) do { if (!HG_VulkanResult((call), #call)) return false; } while (0)
} // namespace

struct HGVulkanG2 : HGVulkanDevice {
    explicit HGVulkanG2(unsigned scale) : scale(scale) {}
    ~HGVulkanG2();
    bool initialize();
    bool dispatch(unsigned sceneScale);

#define MEMBER(name) PFN_vk##name name{};
    G2_DEVICE_FUNCTIONS(MEMBER)
#undef MEMBER
    const unsigned scale;
    std::array<const uint8_t *, layerCount> layers{};
    bool frameOpen{}, usable{};
    VkQueue queue{};
    VkBuffer buffer{};
    VkDeviceMemory memory{};
    uint8_t *mapped{};
    std::array<VkDescriptorBufferInfo, 4> ranges{};
    VkDescriptorSetLayout descriptorLayout{};
    VkDescriptorPool descriptorPool{};
    VkDescriptorSet descriptors{};
    VkPipelineLayout layout{};
    VkPipeline pipeline{};
    VkCommandPool commands{};
    VkCommandBuffer command{};
    VkFence fence{};
};

bool HGVulkanG2::initialize()
{
    if (!open(VK_QUEUE_COMPUTE_BIT))
        return false;
#define LOAD(name) \
    name = reinterpret_cast<PFN_vk##name>(GetDeviceProcAddr(device, "vk" #name)); \
    if (!name) return false;
    G2_DEVICE_FUNCTIONS(LOAD)
#undef LOAD
    GetDeviceQueue(device, family, 0, &queue);

    VkDeviceSize sceneSize = width * height * scale * scale * 4;
    VkDeviceSize size = 0;
    VkDeviceSize alignment = properties.limits.minStorageBufferOffsetAlignment;
    const std::array<VkDeviceSize, 4> sizes{sizeof(HG_G2Scanline) * height, layersSize, sceneSize, sceneSize * 2};
    for (size_t i = 0; i < sizes.size(); ++i) {
        size = (size + alignment - 1) & ~(alignment - 1);
        if (sizes[i] > properties.limits.maxStorageBufferRange)
            return false;
        ranges[i].offset = size;
        ranges[i].range = sizes[i];
        size += sizes[i];
    }
    VkBufferCreateInfo bufferInfo{VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO};
    bufferInfo.size = size;
    bufferInfo.usage = VK_BUFFER_USAGE_STORAGE_BUFFER_BIT;
    CHECK(CreateBuffer(device, &bufferInfo, nullptr, &buffer));
    for (auto &range : ranges)
        range.buffer = buffer;
    VkMemoryRequirements requirements;
    GetBufferMemoryRequirements(device, buffer, &requirements);
    VkMemoryAllocateInfo allocation{VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO};
    allocation.allocationSize = requirements.size;
    if (!memoryType(requirements.memoryTypeBits,
                    VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT,
                    allocation.memoryTypeIndex, VK_MEMORY_PROPERTY_HOST_CACHED_BIT))
        return false;
    CHECK(AllocateMemory(device, &allocation, nullptr, &memory));
    CHECK(BindBufferMemory(device, buffer, memory, 0));
    void *address = nullptr;
    CHECK(MapMemory(device, memory, 0, VK_WHOLE_SIZE, 0, &address));
    mapped = static_cast<uint8_t *>(address);

    std::array<VkDescriptorSetLayoutBinding, 4> bindings{};
    for (uint32_t i = 0; i < bindings.size(); ++i)
        bindings[i] = {i, VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, 1, VK_SHADER_STAGE_COMPUTE_BIT, nullptr};
    VkDescriptorSetLayoutCreateInfo descriptorInfo{VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO};
    descriptorInfo.bindingCount = bindings.size();
    descriptorInfo.pBindings = bindings.data();
    CHECK(CreateDescriptorSetLayout(device, &descriptorInfo, nullptr, &descriptorLayout));
    VkDescriptorPoolSize poolSize{VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, uint32_t(bindings.size())};
    VkDescriptorPoolCreateInfo poolInfo{VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO};
    poolInfo.maxSets = 1;
    poolInfo.poolSizeCount = 1;
    poolInfo.pPoolSizes = &poolSize;
    CHECK(CreateDescriptorPool(device, &poolInfo, nullptr, &descriptorPool));
    VkDescriptorSetAllocateInfo setInfo{VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO};
    setInfo.descriptorPool = descriptorPool;
    setInfo.descriptorSetCount = 1;
    setInfo.pSetLayouts = &descriptorLayout;
    CHECK(AllocateDescriptorSets(device, &setInfo, &descriptors));
    std::array<VkWriteDescriptorSet, 4> writes{};
    for (uint32_t i = 0; i < writes.size(); ++i) {
        writes[i].sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET;
        writes[i].dstSet = descriptors;
        writes[i].dstBinding = i;
        writes[i].descriptorCount = 1;
        writes[i].descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER;
        writes[i].pBufferInfo = &ranges[i];
    }
    UpdateDescriptorSets(device, writes.size(), writes.data(), 0, nullptr);

    VkPushConstantRange push{VK_SHADER_STAGE_COMPUTE_BIT, 0, 2 * sizeof(uint32_t)};
    VkPipelineLayoutCreateInfo layoutInfo{VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO};
    layoutInfo.setLayoutCount = 1;
    layoutInfo.pSetLayouts = &descriptorLayout;
    layoutInfo.pushConstantRangeCount = 1;
    layoutInfo.pPushConstantRanges = &push;
    CHECK(CreatePipelineLayout(device, &layoutInfo, nullptr, &layout));
    VkShaderModuleCreateInfo shaderInfo{VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO};
    shaderInfo.codeSize = sizeof(g2_comp);
    shaderInfo.pCode = g2_comp;
    VkShaderModule shader{};
    CHECK(CreateShaderModule(device, &shaderInfo, nullptr, &shader));
    VkComputePipelineCreateInfo pipelineInfo{VK_STRUCTURE_TYPE_COMPUTE_PIPELINE_CREATE_INFO};
    pipelineInfo.stage = {VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO, nullptr, 0,
                          VK_SHADER_STAGE_COMPUTE_BIT, shader, "main", nullptr};
    pipelineInfo.layout = layout;
    VkResult status = CreateComputePipelines(device, VK_NULL_HANDLE, 1, &pipelineInfo, nullptr, &pipeline);
    DestroyShaderModule(device, shader, nullptr);
    CHECK(status);

    VkCommandPoolCreateInfo commandInfo{VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO};
    commandInfo.queueFamilyIndex = family;
    CHECK(CreateCommandPool(device, &commandInfo, nullptr, &commands));
    VkCommandBufferAllocateInfo commandAllocation{VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO};
    commandAllocation.commandPool = commands;
    commandAllocation.level = VK_COMMAND_BUFFER_LEVEL_PRIMARY;
    commandAllocation.commandBufferCount = 1;
    CHECK(AllocateCommandBuffers(device, &commandAllocation, &command));
    VkFenceCreateInfo fenceInfo{VK_STRUCTURE_TYPE_FENCE_CREATE_INFO};
    CHECK(CreateFence(device, &fenceInfo, nullptr, &fence));
    usable = true;
    return true;
}

bool HGVulkanG2::dispatch(unsigned sceneScale)
{
    CHECK(ResetCommandPool(device, commands, 0));
    VkCommandBufferBeginInfo begin{VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO};
    begin.flags = VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT;
    CHECK(BeginCommandBuffer(command, &begin));
    CmdBindPipeline(command, VK_PIPELINE_BIND_POINT_COMPUTE, pipeline);
    CmdBindDescriptorSets(command, VK_PIPELINE_BIND_POINT_COMPUTE, layout, 0, 1, &descriptors, 0, nullptr);
    uint32_t push[] = {sceneScale, scale};
    CmdPushConstants(command, layout, VK_SHADER_STAGE_COMPUTE_BIT, 0, sizeof(push), push);
    CmdDispatch(command, width * scale / 16, height * 2 * scale / 8, 1);
    VkMemoryBarrier complete{VK_STRUCTURE_TYPE_MEMORY_BARRIER};
    complete.srcAccessMask = VK_ACCESS_SHADER_WRITE_BIT;
    complete.dstAccessMask = VK_ACCESS_HOST_READ_BIT;
    CmdPipelineBarrier(command, VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT, VK_PIPELINE_STAGE_HOST_BIT,
                       0, 1, &complete, 0, nullptr, 0, nullptr);
    CHECK(EndCommandBuffer(command));
    CHECK(ResetFences(device, 1, &fence));
    VkSubmitInfo submit{VK_STRUCTURE_TYPE_SUBMIT_INFO};
    submit.commandBufferCount = 1;
    submit.pCommandBuffers = &command;
    CHECK(QueueSubmit(queue, 1, &submit, fence));
    CHECK(WaitForFences(device, 1, &fence, VK_TRUE, UINT64_MAX));
    return true;
}

HGVulkanG2::~HGVulkanG2()
{
    if (device && DeviceWaitIdle)
        DeviceWaitIdle(device);
    if (mapped)
        UnmapMemory(device, memory);
    if (fence)
        DestroyFence(device, fence, nullptr);
    if (commands)
        DestroyCommandPool(device, commands, nullptr);
    if (pipeline)
        DestroyPipeline(device, pipeline, nullptr);
    if (layout)
        DestroyPipelineLayout(device, layout, nullptr);
    if (descriptorPool)
        DestroyDescriptorPool(device, descriptorPool, nullptr);
    if (descriptorLayout)
        DestroyDescriptorSetLayout(device, descriptorLayout, nullptr);
    if (buffer)
        DestroyBuffer(device, buffer, nullptr);
    if (memory)
        FreeMemory(device, memory, nullptr);
}

extern "C" HGVulkanG2 *HG_VulkanG2Create(unsigned scale)
{
    if (scale < 1 || scale > 16)
        return nullptr;
    std::unique_ptr<HGVulkanG2> compositor(new (std::nothrow) HGVulkanG2(scale));
    if (!compositor || !compositor->initialize())
        return nullptr;
    return compositor.release();
}

extern "C" void HG_VulkanG2Destroy(HGVulkanG2 *compositor)
{
    delete compositor;
}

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
    return reinterpret_cast<HG_G2Scanline *>(compositor->mapped + compositor->ranges[0].offset);
}

extern "C" const uint8_t *HG_VulkanG2End(HGVulkanG2 *compositor, const uint8_t *scene, unsigned sceneScale)
{
    if (!compositor || !compositor->frameOpen)
        return nullptr;
    compositor->frameOpen = false;
    if ((sceneScale != 0) != (scene != nullptr) || sceneScale > compositor->scale)
        return nullptr;
    auto *layers = compositor->mapped + compositor->ranges[1].offset;
    constexpr size_t layerBytes = layersSize / layerCount;
    for (unsigned i = 0; i < layerCount; ++i)
        std::memcpy(layers + i * layerBytes, compositor->layers[i], layerBytes);
    if (scene)
        std::memcpy(compositor->mapped + compositor->ranges[2].offset, scene,
                    width * height * sceneScale * sceneScale * 4);
    compositor->usable = compositor->dispatch(sceneScale);
    return compositor->usable ? compositor->mapped + compositor->ranges[3].offset : nullptr;
}
