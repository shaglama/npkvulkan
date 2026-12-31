/* The instance and the device: which one is taken, what it can do, and what it says when it is lost. */
#include <stdio.h>
#include "npkvk_drv.h"

#define LAYER "VK_LAYER_KHRONOS_validation"
#define COUNT(a) (sizeof(a) / sizeof *(a))
#define MOST_NAMES 32

static bool has_name(const VkExtensionProperties *all, uint32_t count, const char *name) {
    for (uint32_t i = 0; i < count; i++)
        if (!strcmp(all[i].extensionName, name)) return true;
    return false;
}

/* What the validation layer says is counted: a test that wants none asks for the numbers, not for the text. */
static VKAPI_ATTR VkBool32 VKAPI_CALL heard(VkDebugUtilsMessageSeverityFlagBitsEXT severity,
                                            VkDebugUtilsMessageTypeFlagsEXT types,
                                            const VkDebugUtilsMessengerCallbackDataEXT *data, void *user) {
    (void)types, (void)user;
    bool error = (severity & VK_DEBUG_UTILS_MESSAGE_SEVERITY_ERROR_BIT_EXT) != 0;
    if (error) drv.errors++;
    else drv.warnings++;
    fprintf(stderr, "npkvk: %s of the validation layer at command %lld (0x%04x): %.1500s\n",
            error ? "error" : "warning", (long long)drv.at, drv.op, data->pMessage ? data->pMessage : "");
    return VK_FALSE;
}

/* --- The instance */

static VkExtensionProperties *extensions_of_instance(const char *layer, uint32_t *count) {
    *count = 0;
    if (vk.vkEnumerateInstanceExtensionProperties(layer, count, NULL) != VK_SUCCESS) return NULL;
    VkExtensionProperties *all = calloc(*count + 1, sizeof *all);
    if (all && vk.vkEnumerateInstanceExtensionProperties(layer, count, all) < 0) *count = 0;
    return all;
}

static bool layer_is_there(void) {
    const char *asked = getenv("VK_INSTANCE_LAYERS");
    if (!asked || !strstr(asked, LAYER)) return false;
    uint32_t count = 0;
    if (vk.vkEnumerateInstanceLayerProperties(&count, NULL) != VK_SUCCESS) return false;
    VkLayerProperties *all = calloc(count + 1, sizeof *all);
    bool found = false;
    if (all && vk.vkEnumerateInstanceLayerProperties(&count, all) >= 0)
        for (uint32_t i = 0; i < count; i++) found |= !strcmp(all[i].layerName, LAYER);
    free(all);
    return found;
}

static int open_instance(uint32_t most_api) {
    uint32_t version = VK_API_VERSION_1_0, count, layer_count = 0;
    vk.vkEnumerateInstanceVersion(&version);
    if (version < VK_API_VERSION_1_3) {
        fprintf(stderr, "npkvk: the loader is of Vulkan %u.%u\n", VK_API_VERSION_MAJOR(version),
                VK_API_VERSION_MINOR(version));
        return NPKVK_R_UNSUPPORTED;
    }
    drv.validation = layer_is_there();
    VkExtensionProperties *all = extensions_of_instance(NULL, &count);
    VkExtensionProperties *of_layer = drv.validation ? extensions_of_instance(LAYER, &layer_count) : NULL;
    static const char *const WANTED[] = {
        VK_KHR_SURFACE_EXTENSION_NAME, VK_KHR_XCB_SURFACE_EXTENSION_NAME, VK_EXT_HEADLESS_SURFACE_EXTENSION_NAME,
        VK_EXT_DEBUG_UTILS_EXTENSION_NAME, VK_EXT_LAYER_SETTINGS_EXTENSION_NAME,
    };
    const char *names[COUNT(WANTED)];
    uint32_t used = 0;
    bool settings = false;
    for (size_t i = 0; i < COUNT(WANTED); i++) {
        bool in_layer = of_layer && has_name(of_layer, layer_count, WANTED[i]);
        bool of_layers = i >= 3; /* of use only with the layer */
        if (of_layers ? !in_layer : !(all && has_name(all, count, WANTED[i]))) continue;
        names[used++] = WANTED[i];
        settings |= i == 4;
    }
    drv.headless_surface = all && has_name(all, count, VK_EXT_HEADLESS_SURFACE_EXTENSION_NAME);
    drv.can_present_x11 = all && has_name(all, count, VK_KHR_XCB_SURFACE_EXTENSION_NAME);
    free(all);
    free(of_layer);

    VkDebugUtilsMessengerCreateInfoEXT listen = {
        .sType = VK_STRUCTURE_TYPE_DEBUG_UTILS_MESSENGER_CREATE_INFO_EXT,
        .messageSeverity =
            VK_DEBUG_UTILS_MESSAGE_SEVERITY_WARNING_BIT_EXT | VK_DEBUG_UTILS_MESSAGE_SEVERITY_ERROR_BIT_EXT,
        .messageType =
            VK_DEBUG_UTILS_MESSAGE_TYPE_VALIDATION_BIT_EXT | VK_DEBUG_UTILS_MESSAGE_TYPE_PERFORMANCE_BIT_EXT,
        .pfnUserCallback = heard,
    };
    const VkBool32 yes = VK_TRUE;
    const VkLayerSettingEXT setting = {LAYER, "validate_sync", VK_LAYER_SETTING_TYPE_BOOL32_EXT, 1, &yes};
    const VkLayerSettingsCreateInfoEXT also = {
        .sType = VK_STRUCTURE_TYPE_LAYER_SETTINGS_CREATE_INFO_EXT, .settingCount = 1, .pSettings = &setting};
    if (settings) listen.pNext = &also;
    const VkApplicationInfo self = {.sType = VK_STRUCTURE_TYPE_APPLICATION_INFO,
                                    .pApplicationName = "npkvulkan",
                                    .pEngineName = "npkvulkan",
                                    .apiVersion = most_api};
    const VkInstanceCreateInfo how = {.sType = VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO,
                                      .pNext = drv.validation ? &listen : NULL,
                                      .pApplicationInfo = &self,
                                      .enabledExtensionCount = used,
                                      .ppEnabledExtensionNames = names};
    int code = code_of(vk.vkCreateInstance(&how, NULL, &drv.instance));
    if (code) {
        drv.instance = VK_NULL_HANDLE;
        return code;
    }
    const char *missing = vk_load_instance(drv.instance);
    if (missing) {
        fprintf(stderr, "npkvk: the loader has no %s\n", missing);
        return NPKVK_R_UNSUPPORTED;
    }
    listen.pNext = NULL;
    if (drv.validation && vk.vkCreateDebugUtilsMessengerEXT)
        return code_of(vk.vkCreateDebugUtilsMessengerEXT(drv.instance, &listen, NULL, &drv.messenger));
    return 0;
}

/* --- What a device can do */

/* All that is asked of a device, in one chain. The features of an extension that became a part of 1.4 are in the
 * structure of that version, and Vulkan allows only one of both. */
struct features {
    VkPhysicalDeviceFeatures2 all;
    VkPhysicalDeviceVulkan11Features v11;
    VkPhysicalDeviceVulkan12Features v12;
    VkPhysicalDeviceVulkan13Features v13;
    VkPhysicalDeviceVulkan14Features v14;
    VkPhysicalDeviceMaintenance5FeaturesKHR maintenance5;
    VkPhysicalDeviceHostImageCopyFeaturesEXT host_copy;
    VkPhysicalDevicePipelineRobustnessFeaturesEXT robustness;
    VkPhysicalDeviceFaultFeaturesEXT fault;
};

struct candidate {
    VkPhysicalDevice physical;
    VkPhysicalDeviceProperties2 properties;
    VkPhysicalDeviceVulkan11Properties v11;
    VkPhysicalDeviceVulkan12Properties v12;
    VkPhysicalDeviceVulkan13Properties v13;
    VkPhysicalDeviceVulkan14Properties v14;
    VkPhysicalDevicePushDescriptorPropertiesKHR push;
    VkPhysicalDeviceDrmPropertiesEXT drm;
    VkImageLayout copy_layouts[64];
    uint32_t copy_layout_count;
    struct features features;
    uint32_t api, family, timestamp_bits, most_pushed, extension_count;
    VkExtensionProperties *extensions;
    bool on_display;
};

static void link_in(void *what, void *after) {
    VkBaseOutStructure *w = what, *a = after;
    w->pNext = a->pNext;
    a->pNext = w;
}

static bool has(const struct candidate *c, const char *name) {
    return has_name(c->extensions, c->extension_count, name);
}

/* The structures for the features of this device, linked, so that they can be read and used to make it. */
static void link_features(struct features *f, const struct candidate *c) {
    memset(f, 0, sizeof *f);
    f->all.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FEATURES_2;
    f->v11.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_1_1_FEATURES;
    f->v12.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_1_2_FEATURES;
    f->v13.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_1_3_FEATURES;
    f->v14.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_1_4_FEATURES;
    f->maintenance5.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_MAINTENANCE_5_FEATURES_KHR;
    f->host_copy.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_HOST_IMAGE_COPY_FEATURES_EXT;
    f->robustness.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PIPELINE_ROBUSTNESS_FEATURES_EXT;
    f->fault.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FAULT_FEATURES_EXT;
    link_in(&f->v11, &f->all);
    link_in(&f->v12, &f->all);
    link_in(&f->v13, &f->all);
    if (c->api >= VK_API_VERSION_1_4) {
        link_in(&f->v14, &f->all);
    } else {
        if (has(c, VK_KHR_MAINTENANCE_5_EXTENSION_NAME)) link_in(&f->maintenance5, &f->all);
        if (has(c, VK_EXT_HOST_IMAGE_COPY_EXTENSION_NAME)) link_in(&f->host_copy, &f->all);
        if (has(c, VK_EXT_PIPELINE_ROBUSTNESS_EXTENSION_NAME)) link_in(&f->robustness, &f->all);
    }
    if (has(c, VK_EXT_DEVICE_FAULT_EXTENSION_NAME)) link_in(&f->fault, &f->all);
}

/* What it lacks of what every device has to have, or NULL. */
static const char *lacks(const struct candidate *c) {
    const struct features *f = &c->features;
#define NEEDS(of, name) \
    if (!f->of.name) return #name
    NEEDS(v12, timelineSemaphore);
    NEEDS(v12, scalarBlockLayout);
    NEEDS(v12, descriptorIndexing);
    NEEDS(v12, runtimeDescriptorArray);
    NEEDS(v12, descriptorBindingPartiallyBound);
    NEEDS(v12, descriptorBindingSampledImageUpdateAfterBind);
    NEEDS(v12, descriptorBindingUpdateUnusedWhilePending);
    NEEDS(v12, shaderSampledImageArrayNonUniformIndexing);
    NEEDS(v13, dynamicRendering);
    NEEDS(v13, synchronization2);
    NEEDS(v13, maintenance4);
    NEEDS(v13, shaderZeroInitializeWorkgroupMemory);
#undef NEEDS
    if (c->api >= VK_API_VERSION_1_4 ? !f->v14.pushDescriptor : !has(c, VK_KHR_PUSH_DESCRIPTOR_EXTENSION_NAME))
        return "push descriptors";
    if (c->most_pushed < NPKVK_MOST_PUSHED) return "32 push descriptors";
    if (c->properties.properties.limits.maxBoundDescriptorSets < 4) return "four sets of descriptors";
    return NULL;
}

static bool host_copy_is_good(const struct candidate *c) {
    if (c->api >= VK_API_VERSION_1_4 ? !c->features.v14.hostImageCopy : !c->features.host_copy.hostImageCopy)
        return false;
    for (uint32_t i = 0; i < c->copy_layout_count; i++)
        if (c->copy_layouts[i] == VK_IMAGE_LAYOUT_READ_ONLY_OPTIMAL) return true;
    return false;
}

/* The family of queues that does everything. */
static bool find_family(struct candidate *c) {
    VkQueueFamilyProperties2 all[16];
    uint32_t count = COUNT(all);
    for (uint32_t i = 0; i < count; i++)
        all[i] = (VkQueueFamilyProperties2){.sType = VK_STRUCTURE_TYPE_QUEUE_FAMILY_PROPERTIES_2};
    vk.vkGetPhysicalDeviceQueueFamilyProperties2(c->physical, &count, all);
    for (uint32_t i = 0; i < count; i++) {
        const VkQueueFlags both = VK_QUEUE_GRAPHICS_BIT | VK_QUEUE_COMPUTE_BIT;
        if ((all[i].queueFamilyProperties.queueFlags & both) != both) continue;
        c->family = i;
        c->timestamp_bits = all[i].queueFamilyProperties.timestampValidBits;
        return true;
    }
    return false;
}

static bool is_node(uint64_t node, int64_t major, int64_t minor) {
    /* as makedev() of the C library does it */
    uint64_t a = (uint64_t)major, b = (uint64_t)minor;
    return node == (((a & 0xfffff000u) << 32) | ((a & 0xfffu) << 8) | ((b & 0xffffff00u) << 12) | (b & 0xffu));
}

/* Reads all of a device, and gives what it lacks, or NULL. */
static const char *look_at(struct candidate *c, uint32_t most_api) {
    c->properties.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PROPERTIES_2;
    vk.vkGetPhysicalDeviceProperties2(c->physical, &c->properties);
    c->api = c->properties.properties.apiVersion;
    if (c->api > most_api) c->api = most_api;
    if (c->api < VK_API_VERSION_1_3) return "Vulkan 1.3";
    if (!find_family(c)) return "a queue for all";
    if (!can_show(c->physical, c->family)) return "way into these windows";
    if (vk.vkEnumerateDeviceExtensionProperties(c->physical, NULL, &c->extension_count, NULL) != VK_SUCCESS)
        return "extensions";
    c->extensions = calloc(c->extension_count + 1, sizeof *c->extensions);
    if (!c->extensions ||
        vk.vkEnumerateDeviceExtensionProperties(c->physical, NULL, &c->extension_count, c->extensions) < 0)
        return "extensions";

    VkPhysicalDeviceHostImageCopyPropertiesEXT copies = {
        .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_HOST_IMAGE_COPY_PROPERTIES_EXT,
        .copyDstLayoutCount = COUNT(c->copy_layouts),
        .pCopyDstLayouts = c->copy_layouts};
    VkImageLayout from[64];
    copies.pCopySrcLayouts = from;
    copies.copySrcLayoutCount = COUNT(from);
    c->v11.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_1_1_PROPERTIES;
    c->v12.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_1_2_PROPERTIES;
    c->v13.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_1_3_PROPERTIES;
    c->v14.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_1_4_PROPERTIES;
    c->v14.pCopyDstLayouts = c->copy_layouts;
    c->v14.copyDstLayoutCount = COUNT(c->copy_layouts);
    c->v14.pCopySrcLayouts = from;
    c->v14.copySrcLayoutCount = COUNT(from);
    c->push.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PUSH_DESCRIPTOR_PROPERTIES_KHR;
    c->drm.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_DRM_PROPERTIES_EXT;
    link_in(&c->v11, &c->properties);
    link_in(&c->v12, &c->properties);
    link_in(&c->v13, &c->properties);
    bool modern = c->api >= VK_API_VERSION_1_4, copy = has(c, VK_EXT_HOST_IMAGE_COPY_EXTENSION_NAME);
    if (modern) link_in(&c->v14, &c->properties);
    else {
        if (has(c, VK_KHR_PUSH_DESCRIPTOR_EXTENSION_NAME)) link_in(&c->push, &c->properties);
        if (copy) link_in(&copies, &c->properties);
    }
    if (has(c, VK_EXT_PHYSICAL_DEVICE_DRM_EXTENSION_NAME)) link_in(&c->drm, &c->properties);
    vk.vkGetPhysicalDeviceProperties2(c->physical, &c->properties);
    c->most_pushed = modern ? c->v14.maxPushDescriptors : c->push.maxPushDescriptors;
    c->copy_layout_count = modern ? c->v14.copyDstLayoutCount : copy ? copies.copyDstLayoutCount : 0;
    c->on_display = drv.display_dev && ((c->drm.hasPrimary && is_node(drv.display_dev, c->drm.primaryMajor,
                                                                      c->drm.primaryMinor)) ||
                                        (c->drm.hasRender && is_node(drv.display_dev, c->drm.renderMajor,
                                                                     c->drm.renderMinor)));
    link_features(&c->features, c);
    vk.vkGetPhysicalDeviceFeatures2(c->physical, &c->features.all);
    return lacks(c);
}

/* That which shows the pictures, else the first that is no CPU, else the first: they come in the order of the loader,
 * which already is that of the user's choice. */
static int choose(struct candidate *best, uint32_t most_api) {
    VkPhysicalDevice all[32];
    uint32_t count = COUNT(all);
    VkResult r = vk.vkEnumeratePhysicalDevices(drv.instance, &count, all);
    if (r != VK_SUCCESS && r != VK_INCOMPLETE) return code_of(r);
    int best_points = 0;
    for (uint32_t i = 0; i < count; i++) {
        struct candidate *c = calloc(1, sizeof *c);
        if (!c) return NPKVK_R_OUT_OF_MEMORY;
        c->physical = all[i];
        const char *lack = look_at(c, most_api);
        bool cpu = c->properties.properties.deviceType == VK_PHYSICAL_DEVICE_TYPE_CPU;
        int points = lack ? 0 : c->on_display ? 3 : cpu ? 1 : 2;
        if (lack) fprintf(stderr, "npkvk: %s has no %s\n", c->properties.properties.deviceName, lack);
        if (points > best_points) {
            free(best->extensions);
            *best = *c;
            best_points = points;
        } else {
            free(c->extensions);
        }
        free(c);
    }
    if (best_points) return 0;
    fprintf(stderr, "npkvk: none of %u devices is good enough\n", count);
    return NPKVK_R_UNSUPPORTED;
}

/* --- The device */

/* Keeps of the features that it has those which something here can make use of. */
static void choose_features(struct features *to, const struct candidate *c) {
    const struct features *from = &c->features;
    link_features(to, c);
#define KEEP(of, name) to->of.name = from->of.name
#define KEEP1(name) to->all.features.name = from->all.features.name
    KEEP1(dualSrcBlend);
    KEEP1(independentBlend);
    KEEP1(shaderInt16);
    KEEP1(shaderInt64);
    KEEP1(shaderFloat64);
    KEEP1(fragmentStoresAndAtomics);
    KEEP1(shaderStorageImageReadWithoutFormat);
    KEEP1(shaderStorageImageWriteWithoutFormat);
    KEEP(v11, samplerYcbcrConversion);
    KEEP(v11, storageBuffer16BitAccess);
    KEEP(v11, uniformAndStorageBuffer16BitAccess);
    KEEP(v11, storagePushConstant16);
    KEEP(v12, timelineSemaphore);
    KEEP(v12, scalarBlockLayout);
    KEEP(v12, descriptorIndexing);
    KEEP(v12, runtimeDescriptorArray);
    KEEP(v12, descriptorBindingPartiallyBound);
    KEEP(v12, descriptorBindingSampledImageUpdateAfterBind);
    KEEP(v12, descriptorBindingUpdateUnusedWhilePending);
    KEEP(v12, shaderSampledImageArrayNonUniformIndexing);
    KEEP(v12, shaderFloat16);
    KEEP(v12, shaderInt8);
    KEEP(v12, storageBuffer8BitAccess);
    KEEP(v12, uniformAndStorageBuffer8BitAccess);
    KEEP(v12, storagePushConstant8);
    KEEP(v12, vulkanMemoryModel);
    KEEP(v12, vulkanMemoryModelDeviceScope);
    KEEP(v13, dynamicRendering);
    KEEP(v13, synchronization2);
    KEEP(v13, maintenance4);
    KEEP(v13, shaderZeroInitializeWorkgroupMemory);
    KEEP(v13, shaderDemoteToHelperInvocation);
    KEEP(v13, shaderIntegerDotProduct);
    KEEP(v13, subgroupSizeControl);
    KEEP(v13, computeFullSubgroups);
    KEEP(v14, pushDescriptor);
    KEEP(v14, maintenance5);
    KEEP(v14, pipelineRobustness);
    KEEP(maintenance5, maintenance5);
    KEEP(robustness, pipelineRobustness);
    KEEP(fault, deviceFault);
    /* Where a pipeline can't be made robust by itself all of them are: shaders that come from elsewhere need it */
    if (!(c->api >= VK_API_VERSION_1_4 ? from->v14.pipelineRobustness : from->robustness.pipelineRobustness))
        KEEP1(robustBufferAccess);
    to->v14.hostImageCopy = to->host_copy.hostImageCopy = host_copy_is_good(c);
#undef KEEP
#undef KEEP1
}

/* Whether the end of a frame can be made a file that the kernel understands, and the other way round. */
static bool sync_files_work(void) {
    const VkPhysicalDeviceExternalSemaphoreInfo asked = {
        .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_EXTERNAL_SEMAPHORE_INFO,
        .handleType = VK_EXTERNAL_SEMAPHORE_HANDLE_TYPE_SYNC_FD_BIT};
    VkExternalSemaphoreProperties can = {.sType = VK_STRUCTURE_TYPE_EXTERNAL_SEMAPHORE_PROPERTIES};
    vk.vkGetPhysicalDeviceExternalSemaphoreProperties(drv.physical, &asked, &can);
    const VkExternalSemaphoreFeatureFlags both =
        VK_EXTERNAL_SEMAPHORE_FEATURE_EXPORTABLE_BIT | VK_EXTERNAL_SEMAPHORE_FEATURE_IMPORTABLE_BIT;
    return (can.externalSemaphoreFeatures & both) == both;
}

int open_device(uint32_t most_api) {
    int code = open_instance(most_api);
    if (code) return code;
    struct candidate *c = calloc(1, sizeof *c);
    if (!c) return NPKVK_R_OUT_OF_MEMORY;
    open_windows();
    code = choose(c, most_api);
    if (code) {
        free(c->extensions);
        free(c);
        return code;
    }
    struct features features;
    choose_features(&features, c);
    bool modern = c->api >= VK_API_VERSION_1_4;

    static const char *const WANTED[] = {
        VK_KHR_SWAPCHAIN_EXTENSION_NAME,
        VK_KHR_INCREMENTAL_PRESENT_EXTENSION_NAME,
        VK_EXT_DEVICE_FAULT_EXTENSION_NAME,
        VK_KHR_EXTERNAL_MEMORY_FD_EXTENSION_NAME,
        VK_EXT_EXTERNAL_MEMORY_DMA_BUF_EXTENSION_NAME,
        VK_EXT_IMAGE_DRM_FORMAT_MODIFIER_EXTENSION_NAME,
        VK_KHR_EXTERNAL_SEMAPHORE_FD_EXTENSION_NAME,
        VK_EXT_QUEUE_FAMILY_FOREIGN_EXTENSION_NAME,
        VK_KHR_SWAPCHAIN_MUTABLE_FORMAT_EXTENSION_NAME,
        /* parts of 1.4 */
        VK_KHR_PUSH_DESCRIPTOR_EXTENSION_NAME,
        VK_KHR_MAINTENANCE_5_EXTENSION_NAME,
        VK_EXT_HOST_IMAGE_COPY_EXTENSION_NAME,
        VK_EXT_PIPELINE_ROBUSTNESS_EXTENSION_NAME,
    };
    const char *names[MOST_NAMES];
    uint32_t used = 0;
    for (size_t i = 0; i < COUNT(WANTED) - (modern ? 4 : 0); i++) {
        bool of_windows = i == 0 || i == 1 || i == 8;
        if (of_windows && !drv.can_present_x11 && !drv.headless_surface) continue;
        if (i == 11 && !features.host_copy.hostImageCopy) continue;
        if (has(c, WANTED[i])) names[used++] = WANTED[i];
    }

    const float first = 1.0f;
    const VkDeviceQueueCreateInfo queue = {.sType = VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO,
                                           .queueFamilyIndex = c->family,
                                           .queueCount = 1,
                                           .pQueuePriorities = &first};
    const VkDeviceCreateInfo how = {.sType = VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO,
                                    .pNext = &features.all,
                                    .queueCreateInfoCount = 1,
                                    .pQueueCreateInfos = &queue,
                                    .enabledExtensionCount = used,
                                    .ppEnabledExtensionNames = names};
    drv.physical = c->physical;
    drv.api = c->api;
    drv.family = c->family;
    code = code_of(vk.vkCreateDevice(c->physical, &how, NULL, &drv.device));
    const char *missing = code ? NULL : vk_load_device(drv.device);
    if (missing) {
        fprintf(stderr, "npkvk: the device has no %s\n", missing);
        code = NPKVK_R_UNSUPPORTED;
    }
    if (!vk.vkCmdPushDescriptorSet) vk.vkCmdPushDescriptorSet = vk.vkCmdPushDescriptorSetKHR;
    if (!vk.vkCopyMemoryToImage) vk.vkCopyMemoryToImage = vk.vkCopyMemoryToImageEXT;
    if (!vk.vkTransitionImageLayout) vk.vkTransitionImageLayout = vk.vkTransitionImageLayoutEXT;

    if (!code) {
        const VkPhysicalDeviceProperties *p = &c->properties.properties;
        const VkDeviceQueueInfo2 which = {.sType = VK_STRUCTURE_TYPE_DEVICE_QUEUE_INFO_2,
                                          .queueFamilyIndex = c->family};
        vk.vkGetDeviceQueue2(drv.device, &which, &drv.queue);
        vk.vkGetPhysicalDeviceMemoryProperties(c->physical, &drv.memory);
        drv.limits = p->limits;
        drv.timestamp_bits = c->timestamp_bits;
        drv.most_buffer_bytes = c->v13.maxBufferSize;
        uint32_t room = c->v12.maxDescriptorSetUpdateAfterBindSampledImages, one_stage;
        one_stage = c->v12.maxPerStageDescriptorUpdateAfterBindSampledImages;
        /* those that are pushed count, too */
        one_stage = one_stage > NPKVK_MOST_PUSHED ? one_stage - NPKVK_MOST_PUSHED : 1;
        room = room < one_stage ? room : one_stage;
        drv.table_room = room < 4096 ? room : 4096;
        drv.cpu_device = p->deviceType == VK_PHYSICAL_DEVICE_TYPE_CPU;
        drv.host_image_copy = modern ? features.v14.hostImageCopy : features.host_copy.hostImageCopy;
        drv.maintenance5 = modern ? features.v14.maintenance5 : features.maintenance5.maintenance5;
        drv.dual_source = features.all.features.dualSrcBlend && p->limits.maxFragmentDualSrcAttachments >= 1;
        drv.device_fault = features.fault.deviceFault && vk.vkGetDeviceFaultInfoEXT;
        drv.demote = features.v13.shaderDemoteToHelperInvocation;
        drv.robust_alone = modern ? features.v14.pipelineRobustness : features.robustness.pipelineRobustness;
        drv.pipeline_robustness = drv.robust_alone || features.all.features.robustBufferAccess;
        drv.ycbcr = features.v11.samplerYcbcrConversion;
        drv.can_present_x11 = drv.can_present_x11 && has(c, VK_KHR_SWAPCHAIN_EXTENSION_NAME);
        drv.headless_surface = drv.headless_surface && has(c, VK_KHR_SWAPCHAIN_EXTENSION_NAME);
        drv.can_export_dmabuf = has(c, VK_KHR_EXTERNAL_MEMORY_FD_EXTENSION_NAME) &&
                                has(c, VK_EXT_EXTERNAL_MEMORY_DMA_BUF_EXTENSION_NAME) &&
                                has(c, VK_EXT_IMAGE_DRM_FORMAT_MODIFIER_EXTENSION_NAME);
        drv.same_device = c->on_display;
        drv.implicit_sync = has(c, VK_KHR_EXTERNAL_SEMAPHORE_FD_EXTENSION_NAME) &&
                            c->v12.driverID != VK_DRIVER_ID_NVIDIA_PROPRIETARY && sync_files_work();
        drv.two_format_swapchains = has(c, VK_KHR_SWAPCHAIN_MUTABLE_FORMAT_EXTENSION_NAME);
        drv.incremental_present = has(c, VK_KHR_INCREMENTAL_PRESENT_EXTENSION_NAME);
        drv.foreign_queues = has(c, VK_EXT_QUEUE_FAMILY_FOREIGN_EXTENSION_NAME);
        if (!make_common_things()) code = NPKVK_R_OUT_OF_MEMORY;
    }
    free(c->extensions);
    free(c);
    return code;
}

void close_device(void) {
    if (drv.device) {
        /* The host has asked for all that it wants to have done; it kills this process if it takes too long */
        vk.vkDeviceWaitIdle(drv.device);
        for (uint32_t i = 0; i < MOST_THINGS; i++) /* their images go with them */
            if (drv.things[i].state == LIVE && drv.things[i].kind == SWAPCHAIN) destroy_thing(&drv.things[i]);
        for (uint32_t i = 0; i < MOST_THINGS; i++)
            if (drv.things[i].state == LIVE && drv.things[i].kind != MEMORY && drv.things[i].kind != SWAPCHAIN)
                destroy_thing(&drv.things[i]);
        for (uint32_t i = 0; i < MOST_THINGS; i++)
            if (drv.things[i].state == LIVE && drv.things[i].kind == MEMORY) destroy_thing(&drv.things[i]);
        for (int i = 0; i < COMMAND_SLOTS; i++) {
            vk.vkDestroyCommandPool(drv.device, drv.slots[i].pool, NULL);
            vk.vkDestroyQueryPool(drv.device, drv.slots[i].times, NULL);
        }
        vk.vkDestroyDescriptorPool(drv.device, drv.descriptors, NULL);
        vk.vkDestroyDescriptorSetLayout(drv.device, drv.frame_layout, NULL);
        vk.vkDestroyDescriptorSetLayout(drv.device, drv.table_layout, NULL);
        vk.vkDestroyDescriptorSetLayout(drv.device, drv.empty_layout, NULL);
        vk.vkDestroyPipelineCache(drv.device, drv.cache, NULL);
        vk.vkDestroySemaphore(drv.device, drv.timeline, NULL);
        vk.vkDestroyDevice(drv.device, NULL);
    }
    if (drv.messenger) vk.vkDestroyDebugUtilsMessengerEXT(drv.instance, drv.messenger, NULL);
    if (drv.instance) vk.vkDestroyInstance(drv.instance, NULL);
    close_windows();
    if (drv.errors || drv.warnings)
        fprintf(stderr, "npkvk: %llu errors and %llu warnings of the validation layer\n",
                (unsigned long long)drv.errors, (unsigned long long)drv.warnings);
}

/* --- What is said about it */

void write_caps(int64_t at) {
    VkPhysicalDeviceDriverProperties driver = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_DRIVER_PROPERTIES};
    VkPhysicalDeviceProperties2 all = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PROPERTIES_2, .pNext = &driver};
    vk.vkGetPhysicalDeviceProperties2(drv.physical, &all);
    const VkPhysicalDeviceProperties *p = &all.properties;
    const VkPhysicalDeviceLimits *l = &p->limits;
    int64_t w[NPKVK_CAPS_WORDS] = {NPKVK_CAPS_MAGIC, drv.api, p->driverVersion, p->vendorID, p->deviceID,
                                   driver.driverID};
    memcpy(w + 6, p->pipelineCacheUUID, 16);
    size_t length = strnlen(p->deviceName, 64);
    w[8] = (int64_t)length;
    memcpy(w + NPKVK_CAPS_NAME, p->deviceName, length);
    uint64_t of_device = 0;
    for (uint32_t i = 0; i < drv.memory.memoryHeapCount; i++)
        if (drv.memory.memoryHeaps[i].flags & VK_MEMORY_HEAP_DEVICE_LOCAL_BIT)
            of_device += drv.memory.memoryHeaps[i].size;
    int64_t *n = w + NPKVK_CAPS_NUMBERS;
    n[0] = l->maxPushConstantsSize < NPKVK_MOST_PUSH_BYTES ? l->maxPushConstantsSize : NPKVK_MOST_PUSH_BYTES;
    n[1] = (int64_t)l->bufferImageGranularity;
    n[2] = (int64_t)l->nonCoherentAtomSize;
    n[3] = l->maxImageDimension2D;
    n[4] = l->maxComputeWorkGroupInvocations;
    n[5] = (int64_t)l->minUniformBufferOffsetAlignment;
    n[6] = (int64_t)l->minStorageBufferOffsetAlignment;
    n[7] = drv.table_room;
    n[8] = (int64_t)of_device;
    n[9] = drv.memory.memoryTypeCount;
    for (uint32_t i = 0; i < drv.memory.memoryTypeCount; i++)
        w[NPKVK_CAPS_TYPES + i] = drv.memory.memoryTypes[i].propertyFlags;
    w[NPKVK_CAPS_TICKS] = drv.timestamp_bits;
    w[NPKVK_CAPS_TICKS + 1] = (int64_t)((double)l->timestampPeriod * 1024.0 + 0.5);
    const bool can[NPKVK_CAPS_FLAG_COUNT] = {
        drv.cpu_device, drv.host_image_copy, drv.maintenance5, drv.dual_source, drv.device_fault, drv.demote,
        drv.pipeline_robustness, drv.ycbcr, drv.can_present_x11, drv.can_export_dmabuf, drv.same_device,
        drv.implicit_sync, drv.present_is_copy, drv.headless_surface, drv.validation,
    };
    for (int i = 0; i < NPKVK_CAPS_FLAG_COUNT; i++) w[NPKVK_CAPS_FLAGS + i] = can[i];
    reply(at, w, NPKVK_CAPS_WORDS);
}

/* When the device is lost, some know why. telemetry_fault.npk reads these lines. */
void tell_of_fault(void) {
    fprintf(stderr, "npkvk fault: the device is lost at command %lld (0x%04x)\n", (long long)drv.at, drv.op);
    if (!drv.device_fault) return;
    VkDeviceFaultCountsEXT counts = {.sType = VK_STRUCTURE_TYPE_DEVICE_FAULT_COUNTS_EXT};
    if (vk.vkGetDeviceFaultInfoEXT(drv.device, &counts, NULL) != VK_SUCCESS) return;
    VkDeviceFaultAddressInfoEXT addresses[16];
    VkDeviceFaultVendorInfoEXT vendors[16];
    if (counts.addressInfoCount > COUNT(addresses)) counts.addressInfoCount = COUNT(addresses);
    if (counts.vendorInfoCount > COUNT(vendors)) counts.vendorInfoCount = COUNT(vendors);
    counts.vendorBinarySize = 0;
    VkDeviceFaultInfoEXT info = {.sType = VK_STRUCTURE_TYPE_DEVICE_FAULT_INFO_EXT,
                                 .pAddressInfos = addresses,
                                 .pVendorInfos = vendors};
    if (vk.vkGetDeviceFaultInfoEXT(drv.device, &counts, &info) < 0) return;
    fprintf(stderr, "npkvk fault: %.200s\n", info.description);
    for (uint32_t i = 0; i < counts.addressInfoCount; i++)
        fprintf(stderr, "npkvk address: type=%d address=0x%llx precision=0x%llx\n", (int)addresses[i].addressType,
                (unsigned long long)addresses[i].reportedAddress, (unsigned long long)addresses[i].addressPrecision);
    for (uint32_t i = 0; i < counts.vendorInfoCount; i++)
        fprintf(stderr, "npkvk vendor: code=0x%llx data=0x%llx %.200s\n",
                (unsigned long long)vendors[i].vendorFaultCode, (unsigned long long)vendors[i].vendorFaultData,
                vendors[i].description);
}
