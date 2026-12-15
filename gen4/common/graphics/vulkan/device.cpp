/* SPDX-License-Identifier: MIT */
#include "device.h"
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <cstdio>
#include <cstring>
#include <new>
#include <memory>

bool HG_VulkanResult(VkResult result, const char *operation)
{
    if (result == VK_SUCCESS)
        return true;
    std::fprintf(stderr, "Vulkan %s failed: %d\n", operation, int(result));
    return false;
}

#define CHECK(call) do { if (!HG_VulkanResult((call), #call)) return false; } while (0)

bool HGVulkanDevice::open(VkQueueFlags flags, uint32_t width, uint32_t height, bool orderedFragments)
{
    loader = LoadLibraryExW(L"vulkan-1.dll", nullptr, LOAD_LIBRARY_SEARCH_SYSTEM32);
    if (!loader) {
        std::fprintf(stderr, "Vulkan: installed system loader unavailable (%lu)\n", GetLastError());
        return false;
    }
    GetInstanceProcAddr = reinterpret_cast<PFN_vkGetInstanceProcAddr>(
        GetProcAddress(static_cast<HMODULE>(loader), "vkGetInstanceProcAddr"));
    if (!GetInstanceProcAddr)
        return false;

    auto createInstance = reinterpret_cast<PFN_vkCreateInstance>(
        GetInstanceProcAddr(nullptr, "vkCreateInstance"));
    if (!createInstance)
        return false;
    VkApplicationInfo application{VK_STRUCTURE_TYPE_APPLICATION_INFO};
    application.pApplicationName = "gen4-64bit";
    application.apiVersion = VK_API_VERSION_1_1;
    VkInstanceCreateInfo instanceInfo{VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO};
    instanceInfo.pApplicationInfo = &application;
    if (!HG_VulkanResult(createInstance(&instanceInfo, nullptr, &instance), "create instance"))
        return false;

#define LOAD_INSTANCE(name) \
    auto name = reinterpret_cast<PFN_vk##name>(GetInstanceProcAddr(instance, "vk" #name)); \
    if (!name) return false
    LOAD_INSTANCE(EnumeratePhysicalDevices);
    LOAD_INSTANCE(GetPhysicalDeviceQueueFamilyProperties);
    LOAD_INSTANCE(GetPhysicalDeviceProperties);
    LOAD_INSTANCE(GetPhysicalDeviceFeatures2);
    LOAD_INSTANCE(EnumerateDeviceExtensionProperties);
    LOAD_INSTANCE(CreateDevice);
#undef LOAD_INSTANCE
    GetDeviceProcAddr = reinterpret_cast<PFN_vkGetDeviceProcAddr>(
        GetInstanceProcAddr(instance, "vkGetDeviceProcAddr"));
    if (!GetDeviceProcAddr)
        return false;

    uint32_t count = 0;
    if (!HG_VulkanResult(EnumeratePhysicalDevices(instance, &count, nullptr), "count devices"))
        return false;
    auto devices = std::unique_ptr<VkPhysicalDevice[]>(new (std::nothrow) VkPhysicalDevice[count]);
    if (!devices || !HG_VulkanResult(EnumeratePhysicalDevices(instance, &count, devices.get()), "list devices"))
        return false;
    for (uint32_t i = 0; i < count && !physical; ++i) {
        VkPhysicalDeviceProperties candidate;
        GetPhysicalDeviceProperties(devices[i], &candidate);
        if (candidate.deviceType == VK_PHYSICAL_DEVICE_TYPE_CPU ||
            candidate.apiVersion < VK_API_VERSION_1_1 ||
            width > candidate.limits.maxImageDimension2D || height > candidate.limits.maxImageDimension2D)
            continue;
        if (orderedFragments) {
            uint32_t extensionCount = 0;
            if (EnumerateDeviceExtensionProperties(devices[i], nullptr, &extensionCount, nullptr) != VK_SUCCESS)
                continue;
            auto extensions = std::unique_ptr<VkExtensionProperties[]>(
                new (std::nothrow) VkExtensionProperties[extensionCount]);
            if (!extensions || EnumerateDeviceExtensionProperties(devices[i], nullptr, &extensionCount,
                                                                  extensions.get()) != VK_SUCCESS)
                continue;
            bool supported = false;
            for (uint32_t j = 0; j < extensionCount; ++j)
                supported |= std::strcmp(extensions[j].extensionName, VK_EXT_FRAGMENT_SHADER_INTERLOCK_EXTENSION_NAME) == 0;
            if (!supported)
                continue;
            VkPhysicalDeviceFragmentShaderInterlockFeaturesEXT interlock{
                VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FRAGMENT_SHADER_INTERLOCK_FEATURES_EXT};
            VkPhysicalDeviceFeatures2 features{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FEATURES_2, &interlock};
            GetPhysicalDeviceFeatures2(devices[i], &features);
            if (!interlock.fragmentShaderPixelInterlock || !features.features.fragmentStoresAndAtomics ||
                !features.features.shaderInt64)
                continue;
        }
        uint32_t queues = 0;
        GetPhysicalDeviceQueueFamilyProperties(devices[i], &queues, nullptr);
        auto families = std::unique_ptr<VkQueueFamilyProperties[]>(
            new (std::nothrow) VkQueueFamilyProperties[queues]);
        if (!families)
            continue;
        GetPhysicalDeviceQueueFamilyProperties(devices[i], &queues, families.get());
        for (uint32_t j = 0; j < queues; ++j) {
            if (families[j].queueCount && (families[j].queueFlags & flags) == flags) {
                physical = devices[i];
                properties = candidate;
                family = j;
                break;
            }
        }
    }
    if (!physical) {
        std::fprintf(stderr, "Vulkan: no hardware queue with the required%s features\n",
                     orderedFragments ? " ordered fragment" : "");
        return false;
    }
    float priority = 1.0f;
    VkDeviceQueueCreateInfo queueInfo{VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO};
    queueInfo.queueFamilyIndex = family;
    queueInfo.queueCount = 1;
    queueInfo.pQueuePriorities = &priority;
    VkDeviceCreateInfo deviceInfo{VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO};
    deviceInfo.queueCreateInfoCount = 1;
    deviceInfo.pQueueCreateInfos = &queueInfo;
    const char *extension = VK_EXT_FRAGMENT_SHADER_INTERLOCK_EXTENSION_NAME;
    VkPhysicalDeviceFragmentShaderInterlockFeaturesEXT interlock{
        VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FRAGMENT_SHADER_INTERLOCK_FEATURES_EXT};
    VkPhysicalDeviceFeatures features{};
    if (orderedFragments) {
        features.shaderInt64 = VK_TRUE;
        features.fragmentStoresAndAtomics = VK_TRUE;
        interlock.fragmentShaderPixelInterlock = VK_TRUE;
        deviceInfo.pNext = &interlock;
        deviceInfo.pEnabledFeatures = &features;
        deviceInfo.enabledExtensionCount = 1;
        deviceInfo.ppEnabledExtensionNames = &extension;
    }
    if (!HG_VulkanResult(CreateDevice(physical, &deviceInfo, nullptr, &device), "create device"))
        return false;
#define LOAD(name) \
    name = reinterpret_cast<PFN_vk##name>(GetDeviceProcAddr(device, "vk" #name)); \
    if (!name) return false;
    GEN4_VK_CORE(LOAD)
    if (flags & VK_QUEUE_GRAPHICS_BIT) {
        GEN4_VK_GRAPHICS(LOAD)
        if (orderedFragments) {
            GEN4_VK_SCENE(LOAD)
        } else {
            GEN4_VK_RASTER(LOAD)
        }
    }
    if (flags & VK_QUEUE_COMPUTE_BIT) {
        GEN4_VK_COMPUTE(LOAD)
    }
#undef LOAD
    GetDeviceQueue(device, family, 0, &queue);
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
    std::fprintf(stderr, "Vulkan driver device: %s\n", properties.deviceName);
    return true;
}

bool HGVulkanDevice::memoryType(uint32_t bits, VkMemoryPropertyFlags required, uint32_t &index,
                                VkMemoryPropertyFlags preferred) const
{
    auto get = reinterpret_cast<PFN_vkGetPhysicalDeviceMemoryProperties>(
        GetInstanceProcAddr(instance, "vkGetPhysicalDeviceMemoryProperties"));
    if (!get)
        return false;
    VkPhysicalDeviceMemoryProperties memory;
    get(physical, &memory);
    uint32_t fallback = VK_MAX_MEMORY_TYPES;
    for (uint32_t i = 0; i < memory.memoryTypeCount; ++i) {
        VkMemoryPropertyFlags flags = memory.memoryTypes[i].propertyFlags;
        if ((bits & (1u << i)) && (flags & required) == required) {
            if ((flags & preferred) == preferred) {
                index = i;
                return true;
            }
            if (fallback == VK_MAX_MEMORY_TYPES)
                fallback = i;
        }
    }
    if (fallback != VK_MAX_MEMORY_TYPES) {
        index = fallback;
        return true;
    }
    std::fprintf(stderr, "Vulkan: required memory type unavailable\n");
    return false;
}

HGVulkanDevice::~HGVulkanDevice()
{
    if (fence)
        DestroyFence(device, fence, nullptr);
    if (pool)
        DestroyCommandPool(device, pool, nullptr);
    if (device) {
        auto destroy = reinterpret_cast<PFN_vkDestroyDevice>(GetDeviceProcAddr(device, "vkDestroyDevice"));
        if (destroy)
            destroy(device, nullptr);
    }
    if (instance) {
        auto destroy = reinterpret_cast<PFN_vkDestroyInstance>(GetInstanceProcAddr(instance, "vkDestroyInstance"));
        if (destroy)
            destroy(instance, nullptr);
    }
    if (loader)
        FreeLibrary(static_cast<HMODULE>(loader));
}

bool HGVulkanDevice::beginCommands()
{
    CHECK(ResetCommandPool(device, pool, 0));
    VkCommandBufferBeginInfo begin{VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO};
    begin.flags = VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT;
    CHECK(BeginCommandBuffer(command, &begin));
    return true;
}

bool HGVulkanDevice::submitCommands()
{
    CHECK(EndCommandBuffer(command));
    CHECK(ResetFences(device, 1, &fence));
    VkSubmitInfo submit{VK_STRUCTURE_TYPE_SUBMIT_INFO};
    submit.commandBufferCount = 1;
    submit.pCommandBuffers = &command;
    CHECK(QueueSubmit(queue, 1, &submit, fence));
    CHECK(WaitForFences(device, 1, &fence, VK_TRUE, UINT64_MAX));
    return true;
}

bool HGVulkanDevice::allocateBuffer(VkDeviceSize size, VkBufferUsageFlags usage,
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

VkShaderModule HGVulkanDevice::shader(ShaderCode code)
{
    VkShaderModuleCreateInfo info{VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO};
    info.codeSize = code.size;
    info.pCode = code.words;
    VkShaderModule module = VK_NULL_HANDLE;
    return HG_VulkanResult(CreateShaderModule(device, &info, nullptr, &module), "create shader")
        ? module : VK_NULL_HANDLE;
}

bool HGVulkanRenderer::createStorage(std::initializer_list<Binding> spec, bool staged)
{
    const uint32_t count = static_cast<uint32_t>(spec.size());
    if (!count || count > ranges.size() || (staged && count < 2))
        return false;
    VkDeviceSize size = 0;
    const VkDeviceSize alignment = properties.limits.minStorageBufferOffsetAlignment;
    std::array<VkDescriptorSetLayoutBinding, 6> bindings{};
    for (uint32_t i = 0; i < count; ++i) {
        const Binding &entry = spec.begin()[i];
        if (!entry.bytes || entry.bytes > properties.limits.maxStorageBufferRange)
            return false;
        size = (size + alignment - 1) & ~(alignment - 1);
        ranges[i].offset = size;
        ranges[i].range = entry.bytes;
        size += entry.bytes;
        bindings[i] = {i, VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, 1, entry.stages, nullptr};
    }

    // G3 keeps the penultimate binding (raster scratch) on the GPU. Stage the
    // inputs and final output in one mapping. G2 maps the shader buffer directly.
    if (staged) {
        const VkBufferUsageFlags transfer = VK_BUFFER_USAGE_TRANSFER_SRC_BIT | VK_BUFFER_USAGE_TRANSFER_DST_BIT;
        readbackOffset = ranges[count - 2].offset;
        if (!allocateBuffer(size, transfer | VK_BUFFER_USAGE_STORAGE_BUFFER_BIT,
                            VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT, 0, buffer, memory) ||
            !allocateBuffer(readbackOffset + ranges[count - 1].range, transfer,
                            hostMemory, VK_MEMORY_PROPERTY_HOST_CACHED_BIT, staging, stagingMemory))
            return false;
    } else if (!allocateBuffer(size, VK_BUFFER_USAGE_STORAGE_BUFFER_BIT, hostMemory,
                               VK_MEMORY_PROPERTY_HOST_CACHED_BIT, buffer, memory)) {
        return false;
    }
    void *address = nullptr;
    CHECK(MapMemory(device, staged ? stagingMemory : memory, 0, VK_WHOLE_SIZE, 0, &address));
    mapped = static_cast<uint8_t *>(address);

    VkDescriptorSetLayoutCreateInfo descriptorInfo{VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO};
    descriptorInfo.bindingCount = count;
    descriptorInfo.pBindings = bindings.data();
    CHECK(CreateDescriptorSetLayout(device, &descriptorInfo, nullptr, &descriptorsLayout));
    VkDescriptorPoolSize poolSize{VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, count};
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
    for (uint32_t i = 0; i < count; ++i) {
        ranges[i].buffer = buffer;
        writes[i].sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET;
        writes[i].dstSet = descriptors;
        writes[i].dstBinding = i;
        writes[i].descriptorCount = 1;
        writes[i].descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER;
        writes[i].pBufferInfo = &ranges[i];
    }
    UpdateDescriptorSets(device, count, writes.data(), 0, nullptr);
    return true;
}

bool HGVulkanRenderer::createCompute(ShaderCode code, VkShaderStageFlags stages, uint32_t pushSize)
{
    VkPushConstantRange push{stages, 0, pushSize};
    VkPipelineLayoutCreateInfo layoutInfo{VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO};
    layoutInfo.setLayoutCount = 1;
    layoutInfo.pSetLayouts = &descriptorsLayout;
    layoutInfo.pushConstantRangeCount = 1;
    layoutInfo.pPushConstantRanges = &push;
    CHECK(CreatePipelineLayout(device, &layoutInfo, nullptr, &layout));

    VkShaderModule module = shader(code);
    if (!module)
        return false;
    VkComputePipelineCreateInfo computeInfo{VK_STRUCTURE_TYPE_COMPUTE_PIPELINE_CREATE_INFO};
    computeInfo.stage = {VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO, nullptr, 0,
                         VK_SHADER_STAGE_COMPUTE_BIT, module, "main", nullptr};
    computeInfo.layout = layout;
    VkResult result = CreateComputePipelines(device, VK_NULL_HANDLE, 1, &computeInfo, nullptr, &compute);
    DestroyShaderModule(device, module, nullptr);
    CHECK(result);

    return true;
}

bool HGVulkanRenderer::createGraphics(ShaderCode vertexCode, ShaderCode fragmentCode, VkExtent2D extent,
                                      const VkRenderPassCreateInfo &passInfo,
                                      const VkPipelineVertexInputStateCreateInfo &input, bool dynamicViewport)
{
    if (!layout) {
        VkPipelineLayoutCreateInfo empty{VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO};
        CHECK(CreatePipelineLayout(device, &empty, nullptr, &layout));
    }
    CHECK(CreateRenderPass(device, &passInfo, nullptr, &renderPass));
    VkFramebufferCreateInfo frameInfo{VK_STRUCTURE_TYPE_FRAMEBUFFER_CREATE_INFO};
    frameInfo.renderPass = renderPass;
    frameInfo.width = extent.width;
    frameInfo.height = extent.height;
    if (view) {
        frameInfo.attachmentCount = 1;
        frameInfo.pAttachments = &view;
    }
    frameInfo.layers = 1;
    CHECK(CreateFramebuffer(device, &frameInfo, nullptr, &framebuffer));

    VkShaderModule vertex = shader(vertexCode);
    if (!vertex)
        return false;
    VkShaderModule fragment = shader(fragmentCode);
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
    VkPipelineInputAssemblyStateCreateInfo assembly{VK_STRUCTURE_TYPE_PIPELINE_INPUT_ASSEMBLY_STATE_CREATE_INFO};
    assembly.topology = VK_PRIMITIVE_TOPOLOGY_TRIANGLE_LIST;
    VkPipelineViewportStateCreateInfo viewport{VK_STRUCTURE_TYPE_PIPELINE_VIEWPORT_STATE_CREATE_INFO};
    VkViewport full{0, 0, float(extent.width), float(extent.height), 0, 1};
    VkRect2D scissor{{0, 0}, extent};
    viewport.viewportCount = viewport.scissorCount = 1;
    viewport.pViewports = dynamicViewport ? nullptr : &full;
    viewport.pScissors = dynamicViewport ? nullptr : &scissor;
    VkPipelineRasterizationStateCreateInfo rasterization{VK_STRUCTURE_TYPE_PIPELINE_RASTERIZATION_STATE_CREATE_INFO};
    rasterization.polygonMode = VK_POLYGON_MODE_FILL;
    rasterization.lineWidth = 1.0f;
    VkPipelineMultisampleStateCreateInfo multisample{VK_STRUCTURE_TYPE_PIPELINE_MULTISAMPLE_STATE_CREATE_INFO};
    multisample.rasterizationSamples = VK_SAMPLE_COUNT_1_BIT;
    VkPipelineColorBlendStateCreateInfo blend{VK_STRUCTURE_TYPE_PIPELINE_COLOR_BLEND_STATE_CREATE_INFO};
    VkPipelineColorBlendAttachmentState color{};
    if (view) {
        color.colorWriteMask = 15;
        blend.attachmentCount = 1;
        blend.pAttachments = &color;
    }
    const VkDynamicState dynamicStates[] = {VK_DYNAMIC_STATE_VIEWPORT, VK_DYNAMIC_STATE_SCISSOR};
    VkPipelineDynamicStateCreateInfo dynamic{VK_STRUCTURE_TYPE_PIPELINE_DYNAMIC_STATE_CREATE_INFO};
    dynamic.dynamicStateCount = 2;
    dynamic.pDynamicStates = dynamicStates;
    VkGraphicsPipelineCreateInfo pipeline{VK_STRUCTURE_TYPE_GRAPHICS_PIPELINE_CREATE_INFO};
    pipeline.stageCount = 2;
    pipeline.pStages = shaderStages;
    pipeline.pVertexInputState = &input;
    pipeline.pInputAssemblyState = &assembly;
    pipeline.pViewportState = &viewport;
    pipeline.pRasterizationState = &rasterization;
    pipeline.pMultisampleState = &multisample;
    pipeline.pColorBlendState = &blend;
    pipeline.pDynamicState = dynamicViewport ? &dynamic : nullptr;
    pipeline.layout = layout;
    pipeline.renderPass = renderPass;
    VkResult result = CreateGraphicsPipelines(device, VK_NULL_HANDLE, 1, &pipeline, nullptr, &graphics);
    DestroyShaderModule(device, fragment, nullptr);
    DestroyShaderModule(device, vertex, nullptr);
    return HG_VulkanResult(result, "create DS raster pipeline");
}

HGVulkanRenderer::~HGVulkanRenderer()
{
    if (device && DeviceWaitIdle)
        DeviceWaitIdle(device);
    if (mapped) UnmapMemory(device, stagingMemory ? stagingMemory : memory);
    if (graphics) DestroyPipeline(device, graphics, nullptr);
    if (compute) DestroyPipeline(device, compute, nullptr);
    if (framebuffer) DestroyFramebuffer(device, framebuffer, nullptr);
    if (renderPass) DestroyRenderPass(device, renderPass, nullptr);
    if (view) DestroyImageView(device, view, nullptr);
    if (image) DestroyImage(device, image, nullptr);
    if (imageMemory) FreeMemory(device, imageMemory, nullptr);
    if (layout) DestroyPipelineLayout(device, layout, nullptr);
    if (descriptorsPool) DestroyDescriptorPool(device, descriptorsPool, nullptr);
    if (descriptorsLayout) DestroyDescriptorSetLayout(device, descriptorsLayout, nullptr);
    if (staging) DestroyBuffer(device, staging, nullptr);
    if (stagingMemory) FreeMemory(device, stagingMemory, nullptr);
    if (buffer) DestroyBuffer(device, buffer, nullptr);
    if (memory) FreeMemory(device, memory, nullptr);
}
