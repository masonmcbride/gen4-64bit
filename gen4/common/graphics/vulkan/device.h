/* SPDX-License-Identifier: MIT */
#pragma once

#define VK_NO_PROTOTYPES
#include <vulkan/vulkan.h>
#include <array>
#include <initializer_list>

#define GEN4_VK_CORE(X) \
    X(AllocateCommandBuffers) X(AllocateMemory) X(BeginCommandBuffer) X(BindBufferMemory) \
    X(CmdBindPipeline) X(CmdPipelineBarrier) X(CreateBuffer) X(CreateCommandPool) \
    X(CreateFence) X(CreatePipelineLayout) X(CreateShaderModule) X(DestroyBuffer) \
    X(DestroyCommandPool) X(DestroyFence) X(DestroyPipeline) X(DestroyPipelineLayout) \
    X(DestroyShaderModule) X(DeviceWaitIdle) X(EndCommandBuffer) X(FreeMemory) \
    X(GetBufferMemoryRequirements) X(GetDeviceQueue) X(MapMemory) X(QueueSubmit) \
    X(ResetCommandPool) X(ResetFences) X(UnmapMemory) X(WaitForFences)
#define GEN4_VK_GRAPHICS(X) \
    X(CmdBeginRenderPass) X(CmdDraw) X(CmdEndRenderPass) X(CreateFramebuffer) \
    X(CreateGraphicsPipelines) X(CreateRenderPass) X(DestroyFramebuffer) X(DestroyRenderPass)
#define GEN4_VK_COMPUTE(X) \
    X(AllocateDescriptorSets) X(CmdBindDescriptorSets) X(CmdDispatch) X(CmdPushConstants) \
    X(CreateComputePipelines) X(CreateDescriptorPool) X(CreateDescriptorSetLayout) \
    X(DestroyDescriptorPool) X(DestroyDescriptorSetLayout) X(UpdateDescriptorSets)
#define GEN4_VK_RASTER(X) \
    X(BindImageMemory) X(CmdBindVertexBuffers) X(CmdCopyImageToBuffer) X(CreateImage) \
    X(CreateImageView) X(DestroyImage) X(DestroyImageView) X(GetImageMemoryRequirements)
#define GEN4_VK_SCENE(X) \
    X(CmdCopyBuffer) X(CmdSetScissor) X(CmdSetViewport)

struct HGVulkanDevice {
    HGVulkanDevice() = default;
    ~HGVulkanDevice();
    HGVulkanDevice(const HGVulkanDevice &) = delete;
    HGVulkanDevice &operator=(const HGVulkanDevice &) = delete;

    bool open(VkQueueFlags flags, uint32_t width = 0, uint32_t height = 0,
              bool orderedFragments = false);
    bool memoryType(uint32_t bits, VkMemoryPropertyFlags required, uint32_t &index,
                    VkMemoryPropertyFlags preferred = 0) const;

    bool allocateBuffer(VkDeviceSize size, VkBufferUsageFlags usage,
                        VkMemoryPropertyFlags required, VkMemoryPropertyFlags preferred,
                        VkBuffer &storage, VkDeviceMemory &allocation);
    struct ShaderCode {
        const uint32_t *words;
        size_t size;
        template<size_t N> ShaderCode(const uint32_t (&code)[N]) : words(code), size(sizeof(code)) {}
    };
    VkShaderModule shader(ShaderCode code);
    bool beginCommands();
    bool submitCommands();

    static constexpr VkMemoryPropertyFlags hostMemory =
        VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT;
    VkQueue queue{};
    VkCommandPool pool{};
    VkCommandBuffer command{};
    VkFence fence{};

#define MEMBER(name) PFN_vk##name name{};
    GEN4_VK_CORE(MEMBER)
    GEN4_VK_GRAPHICS(MEMBER)
    GEN4_VK_COMPUTE(MEMBER)
    GEN4_VK_RASTER(MEMBER)
    GEN4_VK_SCENE(MEMBER)
#undef MEMBER

    void *loader{};
    PFN_vkGetInstanceProcAddr GetInstanceProcAddr{};
    PFN_vkGetDeviceProcAddr GetDeviceProcAddr{};
    VkInstance instance{};
    VkPhysicalDevice physical{};
    VkDevice device{};
    uint32_t family{};
    VkPhysicalDeviceProperties properties{};
};

bool HG_VulkanResult(VkResult result, const char *operation);

struct HGVulkanRenderer : HGVulkanDevice {
    struct Binding {
        VkDeviceSize bytes;
        VkShaderStageFlags stages;
    };
    ~HGVulkanRenderer();
    bool createStorage(std::initializer_list<Binding> bindings, bool staged);
    bool createCompute(ShaderCode code, VkShaderStageFlags stages, uint32_t pushSize);
    bool createGraphics(ShaderCode vertex, ShaderCode fragment, VkExtent2D extent,
                        const VkRenderPassCreateInfo &pass, const VkPipelineVertexInputStateCreateInfo &input,
                        bool dynamicViewport);

    VkImage image{};
    VkImageView view{};
    VkDeviceMemory imageMemory{};

    VkBuffer buffer{}, staging{};
    VkDeviceMemory memory{}, stagingMemory{};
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
    bool usable{};
};
