/* The functions of Vulkan that the driver calls, and nothing else of it: libvulkan.so.1 is opened when the driver
 * starts, so that neither building nor starting it needs Vulkan to be installed. The types are Khronos' own
 * (third_party/vulkan). A function that a device hasn't got is NULL; those that every one has to have are asked for
 * with VK_NEEDED. */
#ifndef VK_DISPATCH_MIN_H
#define VK_DISPATCH_MIN_H

#define VK_NO_PROTOTYPES
#include <stdbool.h>
#include <dlfcn.h>
#include <vulkan/vulkan_core.h>
struct xcb_connection_t;
typedef struct xcb_connection_t xcb_connection_t;
typedef uint32_t xcb_window_t;
typedef uint32_t xcb_visualid_t;
#include <vulkan/vulkan_xcb.h>

/* before there is an instance */
#define VK_GLOBAL_FUNCTIONS(X, Y) \
    X(vkCreateInstance) X(vkEnumerateInstanceVersion) X(vkEnumerateInstanceExtensionProperties) \
    X(vkEnumerateInstanceLayerProperties)

/* X: needed, Y: maybe there */
#define VK_INSTANCE_FUNCTIONS(X, Y) \
    X(vkDestroyInstance) X(vkEnumeratePhysicalDevices) X(vkGetPhysicalDeviceProperties2) \
    X(vkGetPhysicalDeviceFeatures2) X(vkGetPhysicalDeviceMemoryProperties) \
    X(vkGetPhysicalDeviceQueueFamilyProperties2) X(vkEnumerateDeviceExtensionProperties) \
    X(vkGetPhysicalDeviceFormatProperties2) X(vkGetPhysicalDeviceImageFormatProperties2) X(vkCreateDevice) \
    X(vkGetDeviceProcAddr) X(vkGetPhysicalDeviceExternalSemaphoreProperties) \
    Y(vkCreateDebugUtilsMessengerEXT) Y(vkDestroyDebugUtilsMessengerEXT) \
    Y(vkDestroySurfaceKHR) Y(vkGetPhysicalDeviceSurfaceSupportKHR) \
    Y(vkGetPhysicalDeviceSurfaceCapabilitiesKHR) Y(vkGetPhysicalDeviceSurfaceFormatsKHR) \
    Y(vkGetPhysicalDeviceSurfacePresentModesKHR) Y(vkCreateXcbSurfaceKHR) \
    Y(vkGetPhysicalDeviceXcbPresentationSupportKHR) Y(vkCreateHeadlessSurfaceEXT) \
    Y(vkGetPhysicalDeviceVideoCapabilitiesKHR) Y(vkGetPhysicalDeviceVideoFormatPropertiesKHR)

#define VK_DEVICE_FUNCTIONS(X, Y) \
    X(vkDestroyDevice) X(vkGetDeviceQueue2) X(vkDeviceWaitIdle) X(vkQueueWaitIdle) X(vkQueueSubmit2) \
    X(vkCreateCommandPool) X(vkDestroyCommandPool) X(vkResetCommandPool) X(vkAllocateCommandBuffers) \
    X(vkBeginCommandBuffer) X(vkEndCommandBuffer) \
    X(vkCreateSemaphore) X(vkDestroySemaphore) X(vkGetSemaphoreCounterValue) X(vkWaitSemaphores) \
    X(vkCreateBuffer) X(vkDestroyBuffer) X(vkGetBufferMemoryRequirements2) X(vkBindBufferMemory2) \
    X(vkCreateImage) X(vkDestroyImage) X(vkGetImageMemoryRequirements2) X(vkBindImageMemory2) \
    X(vkGetImageSubresourceLayout) X(vkCreateImageView) X(vkDestroyImageView) \
    X(vkAllocateMemory) X(vkFreeMemory) X(vkMapMemory) X(vkFlushMappedMemoryRanges) \
    X(vkInvalidateMappedMemoryRanges) \
    X(vkCreateSampler) X(vkDestroySampler) X(vkCreateSamplerYcbcrConversion) X(vkDestroySamplerYcbcrConversion) \
    X(vkCreateDescriptorSetLayout) X(vkDestroyDescriptorSetLayout) X(vkCreateDescriptorPool) \
    X(vkDestroyDescriptorPool) X(vkAllocateDescriptorSets) X(vkUpdateDescriptorSets) \
    X(vkCreatePipelineLayout) X(vkDestroyPipelineLayout) X(vkCreatePipelineCache) X(vkDestroyPipelineCache) \
    X(vkGetPipelineCacheData) X(vkCreateGraphicsPipelines) X(vkCreateComputePipelines) X(vkDestroyPipeline) \
    X(vkCreateShaderModule) X(vkDestroyShaderModule) X(vkCreateQueryPool) X(vkDestroyQueryPool) \
    X(vkGetQueryPoolResults) \
    X(vkCmdPipelineBarrier2) X(vkCmdBeginRendering) X(vkCmdEndRendering) X(vkCmdSetViewport) X(vkCmdSetScissor) \
    X(vkCmdBindPipeline) X(vkCmdPushConstants) X(vkCmdBindDescriptorSets) X(vkCmdBindVertexBuffers) \
    X(vkCmdBindIndexBuffer) X(vkCmdDraw) X(vkCmdDrawIndexed) X(vkCmdDispatch) X(vkCmdCopyBuffer) \
    X(vkCmdCopyBufferToImage) X(vkCmdCopyImageToBuffer) X(vkCmdCopyImage) X(vkCmdClearColorImage) \
    X(vkCmdResetQueryPool) X(vkCmdWriteTimestamp2) \
    Y(vkCmdPushDescriptorSet) Y(vkCmdPushDescriptorSetKHR) \
    Y(vkCopyMemoryToImage) Y(vkCopyMemoryToImageEXT) Y(vkTransitionImageLayout) Y(vkTransitionImageLayoutEXT) \
    Y(vkGetDeviceFaultInfoEXT) \
    Y(vkCreateSwapchainKHR) Y(vkDestroySwapchainKHR) Y(vkGetSwapchainImagesKHR) Y(vkAcquireNextImageKHR) \
    Y(vkQueuePresentKHR) \
    Y(vkGetMemoryFdKHR) Y(vkGetSemaphoreFdKHR) Y(vkImportSemaphoreFdKHR) \
    Y(vkGetImageDrmFormatModifierPropertiesEXT) \
    Y(vkCreateVideoSessionKHR) Y(vkDestroyVideoSessionKHR) Y(vkGetVideoSessionMemoryRequirementsKHR) \
    Y(vkBindVideoSessionMemoryKHR) Y(vkCreateVideoSessionParametersKHR) Y(vkUpdateVideoSessionParametersKHR) \
    Y(vkDestroyVideoSessionParametersKHR) Y(vkCmdBeginVideoCodingKHR) Y(vkCmdEndVideoCodingKHR) \
    Y(vkCmdControlVideoCodingKHR) Y(vkCmdDecodeVideoKHR)

struct vk_functions {
    void *library;
    PFN_vkGetInstanceProcAddr vkGetInstanceProcAddr;
#define VK_ONE(name) PFN_##name name;
    VK_GLOBAL_FUNCTIONS(VK_ONE, VK_ONE)
    VK_INSTANCE_FUNCTIONS(VK_ONE, VK_ONE)
    VK_DEVICE_FUNCTIONS(VK_ONE, VK_ONE)
#undef VK_ONE
};

/* The functions of all of the driver. */
extern struct vk_functions vk;

/* Each gives the name of a function that has to be there and isn't, or NULL. ISO C knows no way from an object to a
 * function, which is what dlsym() is for: hence the copy. */
static inline const char *vk_load_library(const char *path) {
    vk.library = dlopen(path, RTLD_NOW | RTLD_LOCAL);
    if (!vk.library) return dlerror();
    void *entry = dlsym(vk.library, "vkGetInstanceProcAddr");
    if (!entry) return "vkGetInstanceProcAddr";
    _Static_assert(sizeof entry == sizeof vk.vkGetInstanceProcAddr, "pointers to functions are like others");
    __builtin_memcpy(&vk.vkGetInstanceProcAddr, &entry, sizeof entry);
#define VK_NEEDED(name) \
    if (!(vk.name = (PFN_##name)vk.vkGetInstanceProcAddr(NULL, #name))) return #name;
#define VK_MAYBE(name) vk.name = (PFN_##name)vk.vkGetInstanceProcAddr(NULL, #name);
    VK_GLOBAL_FUNCTIONS(VK_NEEDED, VK_MAYBE)
#undef VK_NEEDED
#undef VK_MAYBE
    return NULL;
}
static inline const char *vk_load_instance(VkInstance instance) {
#define VK_NEEDED(name) \
    if (!(vk.name = (PFN_##name)vk.vkGetInstanceProcAddr(instance, #name))) return #name;
#define VK_MAYBE(name) vk.name = (PFN_##name)vk.vkGetInstanceProcAddr(instance, #name);
    VK_INSTANCE_FUNCTIONS(VK_NEEDED, VK_MAYBE)
#undef VK_NEEDED
#undef VK_MAYBE
    return NULL;
}
static inline const char *vk_load_device(VkDevice device) {
#define VK_NEEDED(name) \
    if (!(vk.name = (PFN_##name)vk.vkGetDeviceProcAddr(device, #name))) return #name;
#define VK_MAYBE(name) vk.name = (PFN_##name)vk.vkGetDeviceProcAddr(device, #name);
    VK_DEVICE_FUNCTIONS(VK_NEEDED, VK_MAYBE)
#undef VK_NEEDED
#undef VK_MAYBE
    return NULL;
}

#endif
