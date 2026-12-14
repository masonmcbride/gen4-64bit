/* SPDX-License-Identifier: MIT */
#include "device.h"
#include "loader.h"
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

bool HGVulkanDevice::open(VkQueueFlags flags, uint32_t width, uint32_t height, bool orderedFragments)
{
    loader = HG_VulkanOpenLoader();
    if (!loader)
        return false;
    GetInstanceProcAddr = HG_VulkanLoaderEntry(loader);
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
        HG_VulkanCloseLoader(loader);
}
