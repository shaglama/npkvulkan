/* Buffers, images, memory, samplers, layouts and pipelines: how they are made, and what a command about them has to be
 * like. The host gives memory to buffers and images itself; the driver makes sure that they lie in it. */
#include <stdio.h>
#include "npkvk_drv.h"

/* --- Formats: those that npkvulkan's types_limits.npk names, and what 1.3 has every device sample or fetch */

uint32_t pixel_bytes(uint32_t format) {
    switch (format) {
    case VK_FORMAT_R8_UNORM:
    case VK_FORMAT_R8_UINT: return 1;
    case VK_FORMAT_R8G8_UNORM:
    case VK_FORMAT_R16_UNORM:
    case VK_FORMAT_R16_SFLOAT:
    case VK_FORMAT_R16_UINT: return 2;
    case VK_FORMAT_R8G8B8A8_UNORM:
    case VK_FORMAT_R8G8B8A8_SRGB:
    case VK_FORMAT_R8G8B8A8_UINT:
    case VK_FORMAT_B8G8R8A8_UNORM:
    case VK_FORMAT_B8G8R8A8_SRGB:
    case VK_FORMAT_A2B10G10R10_UNORM_PACK32:
    case VK_FORMAT_R16G16_UNORM:
    case VK_FORMAT_R16G16_UINT:
    case VK_FORMAT_R16G16_SINT:
    case VK_FORMAT_R16G16_SFLOAT:
    case VK_FORMAT_R32_UINT:
    case VK_FORMAT_R32_SINT:
    case VK_FORMAT_R32_SFLOAT:
    case VK_FORMAT_X8_D24_UNORM_PACK32:
    case VK_FORMAT_D32_SFLOAT: return 4;
    case VK_FORMAT_R16G16B16A16_UNORM:
    case VK_FORMAT_R16G16B16A16_UINT:
    case VK_FORMAT_R16G16B16A16_SINT:
    case VK_FORMAT_R16G16B16A16_SFLOAT:
    case VK_FORMAT_R32G32_UINT:
    case VK_FORMAT_R32G32_SFLOAT: return 8;
    case VK_FORMAT_R32G32B32_SFLOAT: return 12;
    case VK_FORMAT_R32G32B32A32_UINT:
    case VK_FORMAT_R32G32B32A32_SFLOAT: return 16;
    default: return 0;
    }
}
static bool is_depth(uint32_t format) {
    return format == VK_FORMAT_D32_SFLOAT || format == VK_FORMAT_X8_D24_UNORM_PACK32;
}
VkImageAspectFlags aspect_of(uint32_t format) {
    return is_depth(format) ? VK_IMAGE_ASPECT_DEPTH_BIT : VK_IMAGE_ASPECT_COLOR_BIT;
}

/* Pictures of video: a plane of brightness, and one of two colour differences with half as many pixels each way. */
uint32_t plane_format(uint32_t format, int64_t plane) {
    if (format == VK_FORMAT_G8_B8R8_2PLANE_420_UNORM)
        return plane == 1 ? VK_FORMAT_R8_UNORM : plane == 2 ? VK_FORMAT_R8G8_UNORM : 0;
    if (format == VK_FORMAT_G10X6_B10X6R10X6_2PLANE_420_UNORM_3PACK16)
        return plane == 1 ? VK_FORMAT_R16_UNORM : plane == 2 ? VK_FORMAT_R16G16_UNORM : 0;
    return 0;
}

/* --- What the driver has of its own */

static VkResult make_layout(VkDescriptorSetLayout *out, const VkDescriptorSetLayoutBinding *all, uint32_t count,
                            const VkDescriptorBindingFlags *flags, VkDescriptorSetLayoutCreateFlags of_all) {
    const VkDescriptorSetLayoutBindingFlagsCreateInfo each = {
        .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_BINDING_FLAGS_CREATE_INFO,
        .bindingCount = count,
        .pBindingFlags = flags};
    const VkDescriptorSetLayoutCreateInfo how = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO,
                                                 .pNext = flags ? &each : NULL,
                                                 .flags = of_all,
                                                 .bindingCount = count,
                                                 .pBindings = all};
    return vk.vkCreateDescriptorSetLayout(drv.device, &how, NULL, out);
}

/* The timeline, the command slots, the two sets that there ever are, and an empty pipeline cache. */
bool make_common_things(void) {
    const VkSemaphoreTypeCreateInfo kind = {.sType = VK_STRUCTURE_TYPE_SEMAPHORE_TYPE_CREATE_INFO,
                                            .semaphoreType = VK_SEMAPHORE_TYPE_TIMELINE};
    const VkSemaphoreCreateInfo how = {.sType = VK_STRUCTURE_TYPE_SEMAPHORE_CREATE_INFO, .pNext = &kind};
    if (vk.vkCreateSemaphore(drv.device, &how, NULL, &drv.timeline)) return false;
    for (int i = 0; i < COMMAND_SLOTS; i++) {
        struct command_slot *s = &drv.slots[i];
        const VkCommandPoolCreateInfo pool = {.sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO,
                                              .flags = VK_COMMAND_POOL_CREATE_TRANSIENT_BIT,
                                              .queueFamilyIndex = drv.family};
        if (vk.vkCreateCommandPool(drv.device, &pool, NULL, &s->pool)) return false;
        const VkCommandBufferAllocateInfo one = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO,
                                                 .commandPool = s->pool,
                                                 .level = VK_COMMAND_BUFFER_LEVEL_PRIMARY,
                                                 .commandBufferCount = 1};
        if (vk.vkAllocateCommandBuffers(drv.device, &one, &s->buffer)) return false;
        const VkQueryPoolCreateInfo times = {.sType = VK_STRUCTURE_TYPE_QUERY_POOL_CREATE_INFO,
                                             .queryType = VK_QUERY_TYPE_TIMESTAMP,
                                             .queryCount = NPKVK_MOST_TIMES};
        if (drv.timestamp_bits && vk.vkCreateQueryPool(drv.device, &times, NULL, &s->times)) return false;
    }

    const VkShaderStageFlags all = VK_SHADER_STAGE_VERTEX_BIT | VK_SHADER_STAGE_FRAGMENT_BIT |
                                   VK_SHADER_STAGE_COMPUTE_BIT;
    const VkDescriptorSetLayoutBinding frame[] = {
        {0, VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER_DYNAMIC, 1, all, NULL},
        {1, VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, 1, all, NULL},
        {2, VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, 1, all, NULL},
        {3, VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, 1, all, NULL},
    };
    const VkDescriptorBindingFlags sparse = VK_DESCRIPTOR_BINDING_PARTIALLY_BOUND_BIT;
    const VkDescriptorBindingFlags of_frame[] = {0, sparse, sparse, sparse};
    const VkDescriptorSetLayoutBinding table[] = {
        {0, VK_DESCRIPTOR_TYPE_SAMPLED_IMAGE, drv.table_room, all, NULL},
        {1, VK_DESCRIPTOR_TYPE_SAMPLER, NPKVK_TABLE_SAMPLERS, all, NULL},
    };
    const VkDescriptorBindingFlags later = VK_DESCRIPTOR_BINDING_UPDATE_AFTER_BIND_BIT |
                                           VK_DESCRIPTOR_BINDING_UPDATE_UNUSED_WHILE_PENDING_BIT;
    const VkDescriptorBindingFlags of_table[] = {sparse | later, sparse | later};
    if (make_layout(&drv.frame_layout, frame, 4, of_frame, 0) ||
        make_layout(&drv.table_layout, table, 2, of_table,
                    VK_DESCRIPTOR_SET_LAYOUT_CREATE_UPDATE_AFTER_BIND_POOL_BIT) ||
        make_layout(&drv.empty_layout, NULL, 0, NULL, 0))
        return false;
    const VkDescriptorPoolSize sizes[] = {
        {VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER_DYNAMIC, 1},
        {VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, 3},
        {VK_DESCRIPTOR_TYPE_SAMPLED_IMAGE, drv.table_room},
        {VK_DESCRIPTOR_TYPE_SAMPLER, NPKVK_TABLE_SAMPLERS},
    };
    const VkDescriptorPoolCreateInfo pool = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO,
                                             .flags = VK_DESCRIPTOR_POOL_CREATE_UPDATE_AFTER_BIND_BIT,
                                             .maxSets = 2,
                                             .poolSizeCount = 4,
                                             .pPoolSizes = sizes};
    if (vk.vkCreateDescriptorPool(drv.device, &pool, NULL, &drv.descriptors)) return false;
    const VkDescriptorSetLayout layouts[] = {drv.frame_layout, drv.table_layout};
    VkDescriptorSet sets[2];
    const VkDescriptorSetAllocateInfo two = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO,
                                             .descriptorPool = drv.descriptors,
                                             .descriptorSetCount = 2,
                                             .pSetLayouts = layouts};
    if (vk.vkAllocateDescriptorSets(drv.device, &two, sets)) return false;
    drv.frame_set = sets[0];
    drv.table_set = sets[1];
    drv.sets_made = 2;
    const VkPipelineCacheCreateInfo empty = {.sType = VK_STRUCTURE_TYPE_PIPELINE_CACHE_CREATE_INFO};
    return !vk.vkCreatePipelineCache(drv.device, &empty, NULL, &drv.cache);
}

/* --- Memory */

uint8_t *mapped(const struct thing *buffer) {
    if (!buffer->owner) return NULL;
    const struct thing *memory = &drv.things[buffer->owner - 1];
    return memory->m.at ? memory->m.at + buffer->offset : NULL;
}

/* What the CPU wrote is made visible to the GPU, or the other way, where memory doesn't do that by itself. The range
 * goes out to whole atoms, but not beyond the memory. */
int flush_part(const struct thing *buffer, uint64_t offset, uint64_t bytes, bool from_gpu) {
    const struct thing *memory = &drv.things[buffer->owner - 1];
    if (drv.memory.memoryTypes[memory->m.type].propertyFlags & VK_MEMORY_PROPERTY_HOST_COHERENT_BIT) return 0;
    uint64_t atom = drv.limits.nonCoherentAtomSize, first = buffer->offset + offset, last = first + bytes;
    first -= first % atom;
    last += (atom - last % atom) % atom;
    if (last > memory->size) last = memory->size;
    const VkMappedMemoryRange range = {.sType = VK_STRUCTURE_TYPE_MAPPED_MEMORY_RANGE,
                                       .memory = memory->m.memory,
                                       .offset = first,
                                       .size = last == memory->size ? VK_WHOLE_SIZE : last - first};
    return code_of(from_gpu ? vk.vkInvalidateMappedMemoryRanges(drv.device, 1, &range)
                            : vk.vkFlushMappedMemoryRanges(drv.device, 1, &range));
}

static void answer_needs(int64_t at, const VkMemoryRequirements *r, const VkMemoryDedicatedRequirements *own) {
    const int64_t w[] = {(int64_t)r->size, (int64_t)r->alignment, r->memoryTypeBits,
                         own->requiresDedicatedAllocation ? 2 : own->prefersDedicatedAllocation ? 1 : 0};
    reply(at, w, 4);
}

/* handle, size, type, the buffer or image that it is for or 0, whether it is mapped */
static bool check_memory(const int64_t *f) {
    if (!IN(f[1], 1, INT64_MAX) || !IN(f[2], 0, (int64_t)drv.memory.memoryTypeCount - 1) || !IN(f[4], 0, 1))
        return refuse("no %lld bytes of memory of type %lld", (long long)f[1], (long long)f[2]);
    if (f[4] && !(drv.memory.memoryTypes[f[2]].propertyFlags & VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT))
        return refuse("memory of type %lld can't be mapped", (long long)f[2]);
    if (f[3]) {
        struct thing *t = find_any(f[3]);
        if (!t) return false;
        if (t->kind != BUFFER && t->kind != IMAGE) return refuse("memory for something that needs none");
    }
    struct thing *m = plan_new(f[0], MEMORY);
    if (!m) return false;
    m->size = (uint64_t)f[1];
    m->m.type = (uint32_t)f[2];
    return true;
}
static int do_memory(const int64_t *f) {
    struct thing *m = the(f[0]);
    /* More than there can be is not for Vulkan to be asked: lavapipe says yes to it */
    if (m->size > drv.memory.memoryHeaps[drv.memory.memoryTypes[m->m.type].heapIndex].size) return NPKVK_R_OUT_OF_MEMORY;
    VkMemoryDedicatedAllocateInfo own = {.sType = VK_STRUCTURE_TYPE_MEMORY_DEDICATED_ALLOCATE_INFO};
    if (f[3]) {
        const struct thing *t = the(f[3]);
        if (t->kind == BUFFER) own.buffer = t->b.buffer;
        else own.image = t->i.image;
    }
    const VkMemoryAllocateInfo how = {.sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO,
                                      .pNext = f[3] ? &own : NULL,
                                      .allocationSize = m->size,
                                      .memoryTypeIndex = m->m.type};
    VkResult r = vk.vkAllocateMemory(drv.device, &how, NULL, &m->m.memory);
    void *at = NULL;
    if (!r && f[4]) {
        r = vk.vkMapMemory(drv.device, m->m.memory, 0, VK_WHOLE_SIZE, 0, &at);
        if (r) vk.vkFreeMemory(drv.device, m->m.memory, NULL);
    }
    m->m.at = at;
    if (!r) drv.memories++;
    return code_of(r);
}

static bool check_bind(const int64_t *f, enum kind kind) {
    struct thing *t = find(f[0], kind), *m = t ? find(f[1], MEMORY) : NULL;
    if (!t || !m) return false;
    if (t->owner || (kind == IMAGE && t->i.foreign)) return refuse("it has its memory already");
    if (!IN(f[2], 0, (int64_t)m->size - 1)) return refuse("its memory ends before %lld", (long long)f[2]);
    /* What it needs can only be asked of things that are there; for a new one that is done when it is bound */
    plan_owner(t, m);
    t->offset = (uint64_t)f[2];
    return true;
}

/* Whether something fits where it is to be: Vulkan has the driver not look, and it would be drawn into something else. */
static int fits(const struct thing *t, const VkMemoryRequirements *r) {
    const struct thing *m = &drv.things[t->owner - 1];
    if (t->offset % r->alignment == 0 && r->size <= m->size - t->offset && (r->memoryTypeBits >> m->m.type & 1))
        return 0;
    fprintf(stderr, "npkvk: command %lld: %llu bytes at %llu (aligned to %llu) are not in memory of %llu of type %u\n",
            (long long)drv.at, (unsigned long long)r->size, (unsigned long long)t->offset,
            (unsigned long long)r->alignment, (unsigned long long)m->size, m->m.type);
    return NPKVK_R_OTHER;
}

/* --- Buffers */

static VkMemoryRequirements needs_of_buffer(VkBuffer buffer, VkMemoryDedicatedRequirements *own) {
    *own = (VkMemoryDedicatedRequirements){.sType = VK_STRUCTURE_TYPE_MEMORY_DEDICATED_REQUIREMENTS};
    VkMemoryRequirements2 all = {.sType = VK_STRUCTURE_TYPE_MEMORY_REQUIREMENTS_2, .pNext = own};
    const VkBufferMemoryRequirementsInfo2 which = {.sType = VK_STRUCTURE_TYPE_BUFFER_MEMORY_REQUIREMENTS_INFO_2,
                                                   .buffer = buffer};
    vk.vkGetBufferMemoryRequirements2(drv.device, &which, &all);
    return all.memoryRequirements;
}

/* handle, size, usage, reply */
static bool check_buffer(const int64_t *f) {
    const int64_t usage = VK_BUFFER_USAGE_TRANSFER_SRC_BIT | VK_BUFFER_USAGE_TRANSFER_DST_BIT |
                          VK_BUFFER_USAGE_UNIFORM_BUFFER_BIT | VK_BUFFER_USAGE_STORAGE_BUFFER_BIT |
                          VK_BUFFER_USAGE_INDEX_BUFFER_BIT | VK_BUFFER_USAGE_VERTEX_BUFFER_BIT |
                          VK_BUFFER_USAGE_INDIRECT_BUFFER_BIT;
    if (f[1] < 1 || !f[2] || (f[2] & ~usage))
        return refuse("no buffer of %lld bytes for 0x%llx", (long long)f[1], (unsigned long long)f[2]);
    if (!is_reply(f[3], 4)) return false;
    struct thing *t = plan_new(f[0], BUFFER);
    if (!t) return false;
    t->size = (uint64_t)f[1];
    t->b.usage = (uint32_t)f[2];
    return true;
}
static int do_buffer(const int64_t *f) {
    struct thing *t = the(f[0]);
    if (t->size > drv.most_buffer_bytes) return NPKVK_R_OUT_OF_MEMORY;
    const VkBufferCreateInfo how = {.sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO,
                                    .size = t->size,
                                    .usage = t->b.usage};
    VkResult r = vk.vkCreateBuffer(drv.device, &how, NULL, &t->b.buffer);
    if (r) return code_of(r);
    VkMemoryDedicatedRequirements own;
    const VkMemoryRequirements needs = needs_of_buffer(t->b.buffer, &own);
    answer_needs(f[3], &needs, &own);
    return 0;
}
static int do_bind_buffer(const int64_t *f) {
    struct thing *t = the(f[0]);
    VkMemoryDedicatedRequirements own;
    const VkMemoryRequirements needs = needs_of_buffer(t->b.buffer, &own);
    int code = fits(t, &needs);
    if (code) return code;
    const VkBindBufferMemoryInfo how = {.sType = VK_STRUCTURE_TYPE_BIND_BUFFER_MEMORY_INFO,
                                        .buffer = t->b.buffer,
                                        .memory = drv.things[t->owner - 1].m.memory,
                                        .memoryOffset = t->offset};
    return code_of(vk.vkBindBufferMemory2(drv.device, 1, &how));
}

/* --- Images */

static VkMemoryRequirements needs_of_image(VkImage image, VkMemoryDedicatedRequirements *own) {
    *own = (VkMemoryDedicatedRequirements){.sType = VK_STRUCTURE_TYPE_MEMORY_DEDICATED_REQUIREMENTS};
    VkMemoryRequirements2 all = {.sType = VK_STRUCTURE_TYPE_MEMORY_REQUIREMENTS_2, .pNext = own};
    const VkImageMemoryRequirementsInfo2 which = {.sType = VK_STRUCTURE_TYPE_IMAGE_MEMORY_REQUIREMENTS_INFO_2,
                                                  .image = image};
    vk.vkGetImageMemoryRequirements2(drv.device, &which, &all);
    return all.memoryRequirements;
}

/* handle, format, width, height, levels, usage, a second format for views or 0, reply */
static bool check_image(const int64_t *f) {
    const int64_t usage = VK_IMAGE_USAGE_TRANSFER_SRC_BIT | VK_IMAGE_USAGE_TRANSFER_DST_BIT |
                          VK_IMAGE_USAGE_SAMPLED_BIT | VK_IMAGE_USAGE_STORAGE_BIT |
                          VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT | VK_IMAGE_USAGE_DEPTH_STENCIL_ATTACHMENT_BIT |
                          VK_IMAGE_USAGE_HOST_TRANSFER_BIT;
    const int64_t most = drv.limits.maxImageDimension2D;
    uint32_t bytes = IN(f[1], 1, INT32_MAX) ? pixel_bytes((uint32_t)f[1]) : 0;
    const bool planar = !bytes && IN(f[1], 1, INT32_MAX) && plane_format((uint32_t)f[1], 1);
    if (planar && (f[2] % 2 || f[3] % 2 || f[4] != 1 || f[6] ||
                   (f[5] & ~(VK_IMAGE_USAGE_SAMPLED_BIT | VK_IMAGE_USAGE_TRANSFER_SRC_BIT |
                             VK_IMAGE_USAGE_TRANSFER_DST_BIT))))
        return refuse("no such image with planes");
    if ((!bytes && !planar) || !IN(f[2], 1, most) || !IN(f[3], 1, most))
        return refuse("no image of %lld by %lld of format %lld", (long long)f[2], (long long)f[3], (long long)f[1]);
    int64_t longer = f[2] > f[3] ? f[2] : f[3];
    if (!IN(f[4], 1, NPKVK_MOST_LEVELS) || (longer >> (f[4] - 1)) < 1) return refuse("%lld levels", (long long)f[4]);
    bool depth = is_depth((uint32_t)f[1]);
    if (!f[5] || (f[5] & ~usage) || (f[5] & (depth ? VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT | VK_IMAGE_USAGE_STORAGE_BIT
                                                    : VK_IMAGE_USAGE_DEPTH_STENCIL_ATTACHMENT_BIT)))
        return refuse("no image for 0x%llx", (unsigned long long)f[5]);
    if ((f[5] & VK_IMAGE_USAGE_HOST_TRANSFER_BIT) && !drv.host_image_copy) return refuse("no copies by the CPU here");
    if (f[6] && (!IN(f[6], 1, INT32_MAX) || depth || pixel_bytes((uint32_t)f[6]) != bytes))
        return refuse("%lld is no second format", (long long)f[6]);
    if (!is_reply(f[7], 4)) return false;
    struct thing *t = plan_new(f[0], IMAGE);
    if (!t) return false;
    t->i.format = (uint32_t)f[1];
    t->i.width = (uint32_t)f[2];
    t->i.height = (uint32_t)f[3];
    t->i.levels = (uint32_t)f[4];
    t->i.usage = (uint32_t)f[5];
    t->i.second_format = (uint32_t)f[6];
    return true;
}
static int do_image(const int64_t *f) {
    struct thing *t = the(f[0]);
    const uint32_t plane = plane_format(t->i.format, 1);
    const VkFormat formats[] = {(VkFormat)t->i.format, (VkFormat)(plane ? plane : t->i.second_format),
                                (VkFormat)plane_format(t->i.format, 2)};
    const bool several = plane || t->i.second_format;
    const VkImageFormatListCreateInfo both = {.sType = VK_STRUCTURE_TYPE_IMAGE_FORMAT_LIST_CREATE_INFO,
                                              .viewFormatCount = plane ? 3 : 2,
                                              .pViewFormats = formats};
    const VkImageCreateFlags flags = several ? VK_IMAGE_CREATE_MUTABLE_FORMAT_BIT : 0;
    const VkPhysicalDeviceImageFormatInfo2 asked = {
        .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_IMAGE_FORMAT_INFO_2,
        .pNext = several ? &both : NULL,
        .format = formats[0],
        .type = VK_IMAGE_TYPE_2D,
        .tiling = VK_IMAGE_TILING_OPTIMAL,
        .usage = t->i.usage,
        .flags = flags};
    VkImageFormatProperties2 can = {.sType = VK_STRUCTURE_TYPE_IMAGE_FORMAT_PROPERTIES_2};
    VkResult r = vk.vkGetPhysicalDeviceImageFormatProperties2(drv.physical, &asked, &can);
    if (r) return code_of(r);
    const VkImageFormatProperties *p = &can.imageFormatProperties;
    if (p->maxExtent.width < t->i.width || p->maxExtent.height < t->i.height || p->maxMipLevels < t->i.levels)
        return NPKVK_R_UNSUPPORTED;
    const VkImageCreateInfo how = {.sType = VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO,
                                   .pNext = asked.pNext,
                                   .flags = flags,
                                   .imageType = VK_IMAGE_TYPE_2D,
                                   .format = formats[0],
                                   .extent = {t->i.width, t->i.height, 1},
                                   .mipLevels = t->i.levels,
                                   .arrayLayers = 1,
                                   .samples = VK_SAMPLE_COUNT_1_BIT,
                                   .tiling = VK_IMAGE_TILING_OPTIMAL,
                                   .usage = t->i.usage};
    r = vk.vkCreateImage(drv.device, &how, NULL, &t->i.image);
    if (r) return code_of(r);
    VkMemoryDedicatedRequirements own;
    const VkMemoryRequirements needs = needs_of_image(t->i.image, &own);
    answer_needs(f[7], &needs, &own);
    return 0;
}

static VkResult make_view(const struct thing *t, uint32_t format, uint32_t levels, VkImageUsageFlags usage,
                          VkImageAspectFlags aspect, const void *more, VkImageView *out) {
    const VkImageViewUsageCreateInfo only = {.sType = VK_STRUCTURE_TYPE_IMAGE_VIEW_USAGE_CREATE_INFO,
                                             .pNext = more,
                                             .usage = usage};
    const VkImageViewCreateInfo how = {.sType = VK_STRUCTURE_TYPE_IMAGE_VIEW_CREATE_INFO,
                                       .pNext = &only,
                                       .image = t->i.image,
                                       .viewType = VK_IMAGE_VIEW_TYPE_2D,
                                       .format = (VkFormat)format,
                                       .subresourceRange = {aspect, 0, levels, 0, 1}};
    return vk.vkCreateImageView(drv.device, &how, NULL, out);
}
/* The ways to look at an image that its uses ask for. */
VkResult make_views(struct thing *t) {
    const VkImageUsageFlags drawn = VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT | VK_IMAGE_USAGE_DEPTH_STENCIL_ATTACHMENT_BIT;
    const VkImageUsageFlags read = t->i.usage & VK_IMAGE_USAGE_SAMPLED_BIT;
    const VkImageUsageFlags one = t->i.usage & (drawn | VK_IMAGE_USAGE_STORAGE_BIT);
    const VkImageAspectFlags aspect = aspect_of(t->i.format);
    VkResult r = VK_SUCCESS;
    if (plane_format(t->i.format, 1)) {
        for (int k = 0; !r && read && k < 2; k++)
            r = make_view(t, plane_format(t->i.format, k + 1), 1, read,
                          k ? VK_IMAGE_ASPECT_PLANE_1_BIT : VK_IMAGE_ASPECT_PLANE_0_BIT, NULL, &t->i.planes[k]);
        return r;
    }
    if (read) r = make_view(t, t->i.format, t->i.levels, read, aspect, NULL, &t->i.whole);
    if (!r && one) r = make_view(t, t->i.format, 1, one, aspect, NULL, &t->i.target);
    if (!r && t->i.second_format && (one & drawn))
        r = make_view(t, t->i.second_format, 1, one & drawn, aspect, NULL, &t->i.second);
    return r;
}
/* An image with planes as one with colours: a view belongs to the matrix of its sampler. NULL when there are no more. */
VkImageView converted_view(struct thing *t, const struct thing *sampler) {
    const uint32_t place = place_of(sampler) + 1;
    int i = 0;
    while (i < 4 && t->i.converted[i].sampler && t->i.converted[i].sampler != place) i++;
    if (i == 4) return VK_NULL_HANDLE;
    if (!t->i.converted[i].sampler) {
        const VkSamplerYcbcrConversionInfo with = {.sType = VK_STRUCTURE_TYPE_SAMPLER_YCBCR_CONVERSION_INFO,
                                                   .conversion = sampler->s.conversion};
        if (make_view(t, t->i.format, 1, VK_IMAGE_USAGE_SAMPLED_BIT, VK_IMAGE_ASPECT_COLOR_BIT, &with,
                      &t->i.converted[i].view))
            return VK_NULL_HANDLE;
        t->i.converted[i].sampler = place;
    }
    return t->i.converted[i].view;
}
static int do_bind_image(const int64_t *f) {
    struct thing *t = the(f[0]);
    VkMemoryDedicatedRequirements own;
    const VkMemoryRequirements needs = needs_of_image(t->i.image, &own);
    int code = fits(t, &needs);
    if (code) return code;
    const VkBindImageMemoryInfo how = {.sType = VK_STRUCTURE_TYPE_BIND_IMAGE_MEMORY_INFO,
                                       .image = t->i.image,
                                       .memory = drv.things[t->owner - 1].m.memory,
                                       .memoryOffset = t->offset};
    VkResult r = vk.vkBindImageMemory2(drv.device, 1, &how);
    if (!r) r = make_views(t);
    return code_of(r);
}

/* image, x, y, width, height, place, pixels from one row to the next, layout before, layout after */
static bool check_host_upload(const int64_t *f) {
    const struct thing *t = find(f[0], IMAGE);
    if (!t) return false;
    if (!(t->i.usage & VK_IMAGE_USAGE_HOST_TRANSFER_BIT) || !t->owner)
        return refuse("the CPU can't copy to this image");
    if (!IN(f[1], 0, t->i.width) || !IN(f[2], 0, t->i.height) || !IN(f[3], 1, t->i.width - f[1]) ||
        !IN(f[4], 1, t->i.height - f[2]) || !IN(f[6], f[3], 65535))
        return refuse("%lld by %lld at %lld, %lld is not in the image", (long long)f[3], (long long)f[4],
                      (long long)f[1], (long long)f[2]);
    if (f[8] != VK_IMAGE_LAYOUT_READ_ONLY_OPTIMAL || (f[7] != VK_IMAGE_LAYOUT_UNDEFINED && f[7] != f[8]))
        return refuse("no copies by the CPU from layout %lld to %lld", (long long)f[7], (long long)f[8]);
    uint32_t bytes = pixel_bytes(t->i.format);
    if (f[5] % bytes) return refuse("pixels that begin at %lld", (long long)f[5]);
    return is_staged(f[5], (f[6] * (f[4] - 1) + f[3]) * bytes);
}
static int do_host_upload(const int64_t *f) {
    const struct thing *t = the(f[0]);
    const VkImageAspectFlags aspect = aspect_of(t->i.format);
    VkResult r = VK_SUCCESS;
    if (f[7] != f[8]) {
        const VkHostImageLayoutTransitionInfo turn = {
            .sType = VK_STRUCTURE_TYPE_HOST_IMAGE_LAYOUT_TRANSITION_INFO,
            .image = t->i.image,
            .oldLayout = (VkImageLayout)f[7],
            .newLayout = (VkImageLayout)f[8],
            .subresourceRange = {aspect, 0, t->i.levels, 0, 1}};
        r = vk.vkTransitionImageLayout(drv.device, 1, &turn);
    }
    const VkMemoryToImageCopy part = {.sType = VK_STRUCTURE_TYPE_MEMORY_TO_IMAGE_COPY,
                                      .pHostPointer = drv.shared + f[5],
                                      .memoryRowLength = (uint32_t)f[6],
                                      .imageSubresource = {aspect, 0, 0, 1},
                                      .imageOffset = {(int32_t)f[1], (int32_t)f[2], 0},
                                      .imageExtent = {(uint32_t)f[3], (uint32_t)f[4], 1}};
    const VkCopyMemoryToImageInfo how = {.sType = VK_STRUCTURE_TYPE_COPY_MEMORY_TO_IMAGE_INFO,
                                         .dstImage = t->i.image,
                                         .dstImageLayout = (VkImageLayout)f[8],
                                         .regionCount = 1,
                                         .pRegions = &part};
    return code_of(r ? r : vk.vkCopyMemoryToImage(drv.device, &how));
}

/* --- Samplers: handle, whether it is linear, how it goes on beyond the edges, whether levels are linear */

static bool check_sampler(const int64_t *f) {
    if (!IN(f[1], 0, 1) || !IN(f[2], 0, 3) || !IN(f[3], 0, 1)) return refuse("no such sampler");
    return plan_new(f[0], SAMPLER) != NULL;
}
static int do_sampler(const int64_t *f) {
    static const VkSamplerAddressMode BEYOND[] = {
        VK_SAMPLER_ADDRESS_MODE_REPEAT, VK_SAMPLER_ADDRESS_MODE_MIRRORED_REPEAT, VK_SAMPLER_ADDRESS_MODE_CLAMP_TO_EDGE,
        VK_SAMPLER_ADDRESS_MODE_CLAMP_TO_BORDER};
    const VkFilter filter = f[1] ? VK_FILTER_LINEAR : VK_FILTER_NEAREST;
    const VkSamplerCreateInfo how = {
        .sType = VK_STRUCTURE_TYPE_SAMPLER_CREATE_INFO,
        .magFilter = filter,
        .minFilter = filter,
        .mipmapMode = f[3] ? VK_SAMPLER_MIPMAP_MODE_LINEAR : VK_SAMPLER_MIPMAP_MODE_NEAREST,
        .addressModeU = BEYOND[f[2]],
        .addressModeV = BEYOND[f[2]],
        .addressModeW = BEYOND[f[2]],
        .maxLod = VK_LOD_CLAMP_NONE,
        .borderColor = VK_BORDER_COLOR_FLOAT_TRANSPARENT_BLACK};
    return code_of(vk.vkCreateSampler(drv.device, &how, NULL, &the(f[0])->s.sampler));
}

/* handle, format, matrix, whether all numbers are used, whether chroma lies between pixels in x and in y, whether it is
 * linear */
static bool check_ycbcr(const int64_t *f) {
    if (!IN(f[1], 1, INT32_MAX) || !plane_format((uint32_t)f[1], 1) || !IN(f[2], NPKVK_YCBCR_709, NPKVK_YCBCR_2020) ||
        !IN(f[3], 0, 1) || !IN(f[4], 0, 1) || !IN(f[5], 0, 1) || !IN(f[6], 0, 1))
        return refuse("no such matrix");
    if (!drv.ycbcr) return refuse("no samplers with a matrix here");
    struct thing *t = plan_new(f[0], SAMPLER);
    if (t) t->s.format = (uint32_t)f[1];
    return t != NULL;
}
static int do_ycbcr(const int64_t *f) {
    struct thing *t = the(f[0]);
    VkFormatProperties2 can = {.sType = VK_STRUCTURE_TYPE_FORMAT_PROPERTIES_2};
    vk.vkGetPhysicalDeviceFormatProperties2(drv.physical, (VkFormat)t->s.format, &can);
    const VkFormatFeatureFlags have = can.formatProperties.optimalTilingFeatures;
    VkFormatFeatureFlags needed = 0;
    if (f[4] || f[5]) needed |= VK_FORMAT_FEATURE_MIDPOINT_CHROMA_SAMPLES_BIT;
    if (!f[4] || !f[5]) needed |= VK_FORMAT_FEATURE_COSITED_CHROMA_SAMPLES_BIT;
    if (f[6]) needed |= VK_FORMAT_FEATURE_SAMPLED_IMAGE_YCBCR_CONVERSION_LINEAR_FILTER_BIT;
    if ((have & needed) != needed) return NPKVK_R_UNSUPPORTED;
    const VkFilter chroma = f[6] ? VK_FILTER_LINEAR : VK_FILTER_NEAREST;
    /* The filter for brightness has to be the same where the device can't have two */
    const VkFilter filter = have & VK_FORMAT_FEATURE_SAMPLED_IMAGE_YCBCR_CONVERSION_SEPARATE_RECONSTRUCTION_FILTER_BIT
                                ? VK_FILTER_LINEAR
                                : chroma;
    const VkSamplerYcbcrConversionCreateInfo how = {
        .sType = VK_STRUCTURE_TYPE_SAMPLER_YCBCR_CONVERSION_CREATE_INFO,
        .format = (VkFormat)t->s.format,
        .ycbcrModel = (VkSamplerYcbcrModelConversion)f[2],
        .ycbcrRange = f[3] ? VK_SAMPLER_YCBCR_RANGE_ITU_FULL : VK_SAMPLER_YCBCR_RANGE_ITU_NARROW,
        .xChromaOffset = f[4] ? VK_CHROMA_LOCATION_MIDPOINT : VK_CHROMA_LOCATION_COSITED_EVEN,
        .yChromaOffset = f[5] ? VK_CHROMA_LOCATION_MIDPOINT : VK_CHROMA_LOCATION_COSITED_EVEN,
        .chromaFilter = chroma};
    VkResult r = vk.vkCreateSamplerYcbcrConversion(drv.device, &how, NULL, &t->s.conversion);
    if (r) return code_of(r);
    const VkSamplerYcbcrConversionInfo with = {.sType = VK_STRUCTURE_TYPE_SAMPLER_YCBCR_CONVERSION_INFO,
                                               .conversion = t->s.conversion};
    const VkSamplerCreateInfo sampler = {.sType = VK_STRUCTURE_TYPE_SAMPLER_CREATE_INFO,
                                         .pNext = &with,
                                         .magFilter = filter,
                                         .minFilter = filter,
                                         .mipmapMode = VK_SAMPLER_MIPMAP_MODE_NEAREST,
                                         .addressModeU = VK_SAMPLER_ADDRESS_MODE_CLAMP_TO_EDGE,
                                         .addressModeV = VK_SAMPLER_ADDRESS_MODE_CLAMP_TO_EDGE,
                                         .addressModeW = VK_SAMPLER_ADDRESS_MODE_CLAMP_TO_EDGE};
    r = vk.vkCreateSampler(drv.device, &sampler, NULL, &t->s.sampler);
    if (r) vk.vkDestroySamplerYcbcrConversion(drv.device, t->s.conversion, NULL);
    return code_of(r);
}

/* --- Layouts of pipelines: set 0 is that of the frame, 1 the table of images, 2 what is pushed */

static const VkDescriptorType TYPES[] = {
    [NPKVK_TYPE_UNIFORM] = VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER,
    [NPKVK_TYPE_STORAGE] = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER,
    [NPKVK_TYPE_SAMPLED_IMAGE] = VK_DESCRIPTOR_TYPE_SAMPLED_IMAGE,
    [NPKVK_TYPE_STORAGE_IMAGE] = VK_DESCRIPTOR_TYPE_STORAGE_IMAGE,
    [NPKVK_TYPE_IMAGE_AND_SAMPLER] = VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER,
    [NPKVK_TYPE_SAMPLER] = VK_DESCRIPTOR_TYPE_SAMPLER,
};
#define ALL_STAGES (NPKVK_IN_VERTEX | NPKVK_IN_FRAGMENT | NPKVK_IN_COMPUTE)

/* handle, bytes of push constants, their stages, whether it has the table, how many are pushed, a sampler that is
 * always the same or 0; then for each its type, 0, number and stages in 8, 8, 16 and 32 bits */
static bool check_layout(const int64_t *f, int64_t n) {
    if (n < 6 || !IN(f[4], 0, NPKVK_MOST_PUSHED) || n != 6 + f[4]) return refuse("a layout with %lld fields", (long long)n);
    if (!IN(f[1], 0, NPKVK_MOST_PUSH_BYTES) || f[1] % 4 || f[1] > drv.limits.maxPushConstantsSize ||
        (f[2] & ~ALL_STAGES) || (f[1] && !f[2]) || !IN(f[3], 0, 1))
        return refuse("no %lld bytes of push constants", (long long)f[1]);
    struct thing *always = f[5] ? find(f[5], SAMPLER) : NULL;
    if (f[5] && !always) return false;
    uint32_t taken = 0;
    for (int64_t i = 0; i < f[4]; i++) {
        uint64_t w = (uint64_t)f[6 + i];
        uint32_t type = w & 0xff, number = w >> 16 & 0xffff, stages = (uint32_t)(w >> 32);
        if (!IN(type, 1, 6) || (w >> 8 & 0xff) || number >= NPKVK_MOST_PUSHED || !stages || (stages & ~ALL_STAGES) ||
            (taken >> number & 1))
            return refuse("no such binding %u of type %u", number, type);
        taken |= 1u << number;
    }
    struct thing *t = plan_new(f[0], LAYOUT);
    if (!t) return false;
    if (always) plan_owner(t, always);
    t->l.push_bytes = (uint32_t)f[1];
    t->l.push_stages = (uint32_t)f[2];
    t->l.table = f[3];
    t->l.bindings = taken;
    for (int64_t i = 0; i < f[4]; i++) t->l.types[f[6 + i] >> 16 & 0xffff] = f[6 + i] & 0xff;
    return true;
}
static int do_layout(const int64_t *f) {
    struct thing *t = the(f[0]);
    VkDescriptorSetLayoutBinding all[NPKVK_MOST_PUSHED];
    for (int64_t i = 0; i < f[4]; i++) {
        uint64_t w = (uint64_t)f[6 + i];
        all[i] = (VkDescriptorSetLayoutBinding){.binding = w >> 16 & 0xffff,
                                                .descriptorType = TYPES[w & 0xff],
                                                .descriptorCount = 1,
                                                .stageFlags = (uint32_t)(w >> 32)};
        if (f[5] && (w & 0xff) == NPKVK_TYPE_IMAGE_AND_SAMPLER) all[i].pImmutableSamplers = &the(f[5])->s.sampler;
    }
    VkResult r = make_layout(&t->l.pushed, all, (uint32_t)f[4], NULL,
                             VK_DESCRIPTOR_SET_LAYOUT_CREATE_PUSH_DESCRIPTOR_BIT);
    if (r) return code_of(r);
    const VkDescriptorSetLayout sets[] = {drv.frame_layout, t->l.table ? drv.table_layout : drv.empty_layout,
                                          t->l.pushed};
    const VkPushConstantRange range = {t->l.push_stages, 0, t->l.push_bytes};
    const VkPipelineLayoutCreateInfo how = {.sType = VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO,
                                            .setLayoutCount = 3,
                                            .pSetLayouts = sets,
                                            .pushConstantRangeCount = t->l.push_bytes ? 1 : 0,
                                            .pPushConstantRanges = &range};
    r = vk.vkCreatePipelineLayout(drv.device, &how, NULL, &t->l.layout);
    if (r) vk.vkDestroyDescriptorSetLayout(drv.device, t->l.pushed, NULL);
    return code_of(r);
}

/* --- Pipelines */

/* The host has looked at the shader itself (spirv_validator.npk); this is no more than that there is one. */
static bool is_shader(int64_t at, int64_t bytes) {
    if (!is_staged(at, bytes)) return false;
    uint32_t magic;
    memcpy(&magic, drv.shared + at, sizeof magic * (bytes >= 20));
    if (at % 4 || bytes % 4 || bytes < 20 || magic != 0x07230203) return refuse("no shader at %lld", (long long)at);
    return true;
}
static VkResult shader_stage(VkPipelineShaderStageCreateInfo *s, VkShaderModuleCreateInfo *m, VkShaderStageFlagBits in,
                             int64_t at, int64_t bytes) {
    *m = (VkShaderModuleCreateInfo){.sType = VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO,
                                    .codeSize = (size_t)bytes,
                                    .pCode = (const uint32_t *)(const void *)(drv.shared + at)};
    *s = (VkPipelineShaderStageCreateInfo){.sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO,
                                           .stage = in,
                                           .pName = "main"};
    if (drv.maintenance5) {
        s->pNext = m;
        return VK_SUCCESS;
    }
    return vk.vkCreateShaderModule(drv.device, m, NULL, &s->module);
}

/* handle, layout, place and bytes of the shader, reply */
static bool check_compute(const int64_t *f) {
    struct thing *l = find(f[1], LAYOUT);
    if (!l || !is_shader(f[2], f[3]) || !is_reply(f[4], 1)) return false;
    struct thing *t = plan_new(f[0], PIPELINE);
    if (!t) return false;
    plan_owner(t, l);
    t->p.compute = true;
    return true;
}
static int made(VkResult r, struct thing *t, uint64_t began, int64_t at) {
    (void)t;
    if (r) return code_of(r);
    const int64_t took = (int64_t)(now_ns() - began);
    drv.pipelines_made++;
    reply(at, &took, 1);
    return 0;
}
static int do_compute(const int64_t *f) {
    struct thing *t = the(f[0]);
    uint64_t began = now_ns();
    VkShaderModuleCreateInfo module;
    VkComputePipelineCreateInfo how = {.sType = VK_STRUCTURE_TYPE_COMPUTE_PIPELINE_CREATE_INFO,
                                       .layout = the(f[1])->l.layout};
    VkResult r = shader_stage(&how.stage, &module, VK_SHADER_STAGE_COMPUTE_BIT, f[2], f[3]);
    if (!r) r = vk.vkCreateComputePipelines(drv.device, drv.cache, 1, &how, NULL, &t->p.pipeline);
    if (how.stage.module) vk.vkDestroyShaderModule(drv.device, how.stage.module, NULL);
    return made(r, t, began, f[4]);
}

/* handle, layout, place and bytes of the vertex and of the fragment shader, flags, blending, depth comparison, depth
 * format, how many colours, their formats (four words), how many buffers of vertices and attributes, reply */
enum { G_LAYOUT = 1, G_VERTEX = 2, G_FRAGMENT = 4, G_FLAGS = 6, G_BLEND, G_COMPARE, G_DEPTH, G_COLORS, G_FORMATS,
       G_BUFFERS = G_FORMATS + 4, G_ATTRIBUTES, G_REPLY, G_FIXED };

static bool check_graphics(const int64_t *f, int64_t n) {
    if (n < G_FIXED || !IN(f[G_BUFFERS], 0, NPKVK_MOST_VERTEX_BUFFERS) ||
        !IN(f[G_ATTRIBUTES], 0, NPKVK_MOST_ATTRIBUTES) || n != G_FIXED + 2 * f[G_BUFFERS] + 4 * f[G_ATTRIBUTES])
        return refuse("a pipeline with %lld fields", (long long)n);
    struct thing *l = find(f[G_LAYOUT], LAYOUT);
    if (!l || !is_shader(f[G_VERTEX], f[G_VERTEX + 1]) || !is_shader(f[G_FRAGMENT], f[G_FRAGMENT + 1]) ||
        !is_reply(f[G_REPLY], 1))
        return false;
    if (!IN(f[G_FLAGS], 0, 15) || !IN(f[G_BLEND], 0, 4) || !IN(f[G_COMPARE], 0, 2) ||
        !IN(f[G_COLORS], 0, NPKVK_MOST_COLORS))
        return refuse("no such state");
    if (f[G_BLEND] == NPKVK_BLEND_TWO_COLORS && (!drv.dual_source || f[G_COLORS] > 1))
        return refuse("no blending with two colours here");
    if ((f[G_FLAGS] & NPKVK_PIPE_ROBUST) && !drv.pipeline_robustness) return refuse("no robust pipelines here");
    if (f[G_DEPTH] && !(IN(f[G_DEPTH], 1, INT32_MAX) && is_depth((uint32_t)f[G_DEPTH])))
        return refuse("%lld is no format of depth", (long long)f[G_DEPTH]);
    if (!f[G_DEPTH] && (f[G_COMPARE] || (f[G_FLAGS] & NPKVK_PIPE_DEPTH_WRITE))) return refuse("depth without an image");
    if (!f[G_DEPTH] && !f[G_COLORS]) return refuse("a pipeline that draws to nothing");
    for (int i = 0; i < NPKVK_MOST_COLORS; i++) {
        int64_t format = f[G_FORMATS + i];
        if (i < f[G_COLORS] ? !IN(format, 1, INT32_MAX) || !pixel_bytes((uint32_t)format) || is_depth((uint32_t)format)
                            : format != 0)
            return refuse("%lld is no format of colours", (long long)format);
    }
    const int64_t *b = f + G_FIXED, *a = b + 2 * f[G_BUFFERS];
    for (int64_t i = 0; i < f[G_BUFFERS]; i++)
        if (!IN(b[2 * i], 0, 2048) || !IN(b[2 * i + 1], 0, 1)) return refuse("no such buffer of vertices");
    uint32_t taken = 0;
    for (int64_t i = 0; i < f[G_ATTRIBUTES]; i++, a += 4) {
        if (!IN(a[0], 0, 15) || (taken >> a[0] & 1) || !IN(a[1], 0, f[G_BUFFERS] - 1) || !IN(a[2], 1, INT32_MAX) ||
            !pixel_bytes((uint32_t)a[2]) || is_depth((uint32_t)a[2]) || !IN(a[3], 0, 2047))
            return refuse("no such attribute");
        taken |= 1u << a[0];
    }
    struct thing *t = plan_new(f[0], PIPELINE);
    if (!t) return false;
    plan_owner(t, l);
    t->p.vertex_buffers = (1u << f[G_BUFFERS]) - 1;
    t->p.depth_format = (uint32_t)f[G_DEPTH];
    t->p.color_count = (uint32_t)f[G_COLORS];
    for (int i = 0; i < NPKVK_MOST_COLORS; i++) t->p.color_formats[i] = (uint32_t)f[G_FORMATS + i];
    return true;
}

static VkPipelineColorBlendAttachmentState blending(int64_t how) {
    static const struct {
        VkBlendFactor from, to_color, to_alpha;
    } FACTORS[] = {
        [NPKVK_BLEND_OVER] = {VK_BLEND_FACTOR_ONE, VK_BLEND_FACTOR_ONE_MINUS_SRC_ALPHA,
                              VK_BLEND_FACTOR_ONE_MINUS_SRC_ALPHA},
        [NPKVK_BLEND_TWO_COLORS] = {VK_BLEND_FACTOR_ONE, VK_BLEND_FACTOR_ONE_MINUS_SRC1_COLOR,
                                    VK_BLEND_FACTOR_ONE_MINUS_SRC1_ALPHA},
        [NPKVK_BLEND_ADD] = {VK_BLEND_FACTOR_ONE, VK_BLEND_FACTOR_ONE, VK_BLEND_FACTOR_ONE},
        [NPKVK_BLEND_CLEAR] = {VK_BLEND_FACTOR_ZERO, VK_BLEND_FACTOR_ONE_MINUS_SRC_ALPHA,
                               VK_BLEND_FACTOR_ONE_MINUS_SRC_ALPHA},
    };
    VkPipelineColorBlendAttachmentState s = {.colorWriteMask = 15};
    if (how == NPKVK_BLEND_NONE) return s;
    s.blendEnable = VK_TRUE;
    s.srcColorBlendFactor = s.srcAlphaBlendFactor = FACTORS[how].from;
    s.dstColorBlendFactor = FACTORS[how].to_color;
    s.dstAlphaBlendFactor = FACTORS[how].to_alpha;
    return s;
}

static int do_graphics(const int64_t *f) {
    struct thing *t = the(f[0]);
    uint64_t began = now_ns();
    VkShaderModuleCreateInfo modules[2];
    VkPipelineShaderStageCreateInfo stages[2] = {{0}};
    VkResult r = shader_stage(&stages[0], &modules[0], VK_SHADER_STAGE_VERTEX_BIT, f[G_VERTEX], f[G_VERTEX + 1]);
    if (!r)
        r = shader_stage(&stages[1], &modules[1], VK_SHADER_STAGE_FRAGMENT_BIT, f[G_FRAGMENT], f[G_FRAGMENT + 1]);

    VkVertexInputBindingDescription buffers[NPKVK_MOST_VERTEX_BUFFERS];
    VkVertexInputAttributeDescription attributes[NPKVK_MOST_ATTRIBUTES];
    const int64_t *b = f + G_FIXED, *a = b + 2 * f[G_BUFFERS];
    for (int64_t i = 0; i < f[G_BUFFERS]; i++)
        buffers[i] = (VkVertexInputBindingDescription){
            (uint32_t)i, (uint32_t)b[2 * i], b[2 * i + 1] ? VK_VERTEX_INPUT_RATE_INSTANCE : VK_VERTEX_INPUT_RATE_VERTEX};
    for (int64_t i = 0; i < f[G_ATTRIBUTES]; i++, a += 4)
        attributes[i] =
            (VkVertexInputAttributeDescription){(uint32_t)a[0], (uint32_t)a[1], (VkFormat)a[2], (uint32_t)a[3]};
    const VkPipelineVertexInputStateCreateInfo input = {
        .sType = VK_STRUCTURE_TYPE_PIPELINE_VERTEX_INPUT_STATE_CREATE_INFO,
        .vertexBindingDescriptionCount = (uint32_t)f[G_BUFFERS],
        .pVertexBindingDescriptions = buffers,
        .vertexAttributeDescriptionCount = (uint32_t)f[G_ATTRIBUTES],
        .pVertexAttributeDescriptions = attributes};
    const VkPipelineInputAssemblyStateCreateInfo assembly = {
        .sType = VK_STRUCTURE_TYPE_PIPELINE_INPUT_ASSEMBLY_STATE_CREATE_INFO,
        .topology = f[G_FLAGS] & NPKVK_PIPE_STRIP ? VK_PRIMITIVE_TOPOLOGY_TRIANGLE_STRIP
                                                  : VK_PRIMITIVE_TOPOLOGY_TRIANGLE_LIST};
    const VkPipelineViewportStateCreateInfo view = {
        .sType = VK_STRUCTURE_TYPE_PIPELINE_VIEWPORT_STATE_CREATE_INFO, .viewportCount = 1, .scissorCount = 1};
    const VkPipelineRasterizationStateCreateInfo raster = {
        .sType = VK_STRUCTURE_TYPE_PIPELINE_RASTERIZATION_STATE_CREATE_INFO,
        .cullMode = f[G_FLAGS] & NPKVK_PIPE_CULL_BACK ? VK_CULL_MODE_BACK_BIT : VK_CULL_MODE_NONE,
        .frontFace = VK_FRONT_FACE_COUNTER_CLOCKWISE,
        .lineWidth = 1.0f};
    const VkPipelineMultisampleStateCreateInfo samples = {
        .sType = VK_STRUCTURE_TYPE_PIPELINE_MULTISAMPLE_STATE_CREATE_INFO,
        .rasterizationSamples = VK_SAMPLE_COUNT_1_BIT};
    static const VkCompareOp COMPARE[] = {
        [NPKVK_COMPARE_ALWAYS] = VK_COMPARE_OP_ALWAYS, [NPKVK_COMPARE_LESS] = VK_COMPARE_OP_LESS,
        [NPKVK_COMPARE_GREATER_EQUAL] = VK_COMPARE_OP_GREATER_OR_EQUAL};
    const bool writes = f[G_FLAGS] & NPKVK_PIPE_DEPTH_WRITE;
    const VkPipelineDepthStencilStateCreateInfo depth = {
        .sType = VK_STRUCTURE_TYPE_PIPELINE_DEPTH_STENCIL_STATE_CREATE_INFO,
        .depthTestEnable = f[G_COMPARE] || writes,
        .depthWriteEnable = writes,
        .depthCompareOp = COMPARE[f[G_COMPARE]]};
    VkPipelineColorBlendAttachmentState blend[NPKVK_MOST_COLORS];
    VkFormat formats[NPKVK_MOST_COLORS];
    for (int i = 0; i < NPKVK_MOST_COLORS; i++) {
        blend[i] = blending(f[G_BLEND]);
        formats[i] = (VkFormat)f[G_FORMATS + i];
    }
    const VkPipelineColorBlendStateCreateInfo colors = {
        .sType = VK_STRUCTURE_TYPE_PIPELINE_COLOR_BLEND_STATE_CREATE_INFO,
        .attachmentCount = (uint32_t)f[G_COLORS],
        .pAttachments = blend};
    const VkDynamicState moves[] = {VK_DYNAMIC_STATE_VIEWPORT, VK_DYNAMIC_STATE_SCISSOR};
    const VkPipelineDynamicStateCreateInfo dynamic = {.sType = VK_STRUCTURE_TYPE_PIPELINE_DYNAMIC_STATE_CREATE_INFO,
                                                      .dynamicStateCount = 2,
                                                      .pDynamicStates = moves};
    VkPipelineRenderingCreateInfo target = {.sType = VK_STRUCTURE_TYPE_PIPELINE_RENDERING_CREATE_INFO,
                                            .colorAttachmentCount = (uint32_t)f[G_COLORS],
                                            .pColorAttachmentFormats = formats,
                                            .depthAttachmentFormat = (VkFormat)f[G_DEPTH]};
    const VkPipelineRobustnessCreateInfo robust = {
        .sType = VK_STRUCTURE_TYPE_PIPELINE_ROBUSTNESS_CREATE_INFO,
        .storageBuffers = VK_PIPELINE_ROBUSTNESS_BUFFER_BEHAVIOR_ROBUST_BUFFER_ACCESS,
        .uniformBuffers = VK_PIPELINE_ROBUSTNESS_BUFFER_BEHAVIOR_ROBUST_BUFFER_ACCESS,
        .vertexInputs = VK_PIPELINE_ROBUSTNESS_BUFFER_BEHAVIOR_ROBUST_BUFFER_ACCESS,
        .images = VK_PIPELINE_ROBUSTNESS_IMAGE_BEHAVIOR_ROBUST_IMAGE_ACCESS};
    if ((f[G_FLAGS] & NPKVK_PIPE_ROBUST) && drv.robust_alone) target.pNext = &robust;
    const VkGraphicsPipelineCreateInfo how = {.sType = VK_STRUCTURE_TYPE_GRAPHICS_PIPELINE_CREATE_INFO,
                                              .pNext = &target,
                                              .stageCount = 2,
                                              .pStages = stages,
                                              .pVertexInputState = &input,
                                              .pInputAssemblyState = &assembly,
                                              .pViewportState = &view,
                                              .pRasterizationState = &raster,
                                              .pMultisampleState = &samples,
                                              .pDepthStencilState = &depth,
                                              .pColorBlendState = &colors,
                                              .pDynamicState = &dynamic,
                                              .layout = the(f[G_LAYOUT])->l.layout};
    if (!r) r = vk.vkCreateGraphicsPipelines(drv.device, drv.cache, 1, &how, NULL, &t->p.pipeline);
    for (int i = 0; i < 2; i++)
        if (stages[i].module) vk.vkDestroyShaderModule(drv.device, stages[i].module, NULL);
    return made(r, t, began, f[G_REPLY]);
}

/* place and bytes: begins with what an earlier driver has compiled */
static int do_cache_seed(const int64_t *f) {
    const VkPipelineCacheCreateInfo how = {.sType = VK_STRUCTURE_TYPE_PIPELINE_CACHE_CREATE_INFO,
                                           .initialDataSize = (size_t)f[1],
                                           .pInitialData = drv.shared + f[0]};
    VkPipelineCache cache;
    VkResult r = vk.vkCreatePipelineCache(drv.device, &how, NULL, &cache);
    if (r) return code_of(r);
    vk.vkDestroyPipelineCache(drv.device, drv.cache, NULL);
    drv.cache = cache;
    return 0;
}
/* place and room, reply */
static int do_cache_get(const int64_t *f) {
    size_t bytes = 0;
    VkResult r = vk.vkGetPipelineCacheData(drv.device, drv.cache, &bytes, NULL);
    if (!r && bytes <= (size_t)f[1]) r = vk.vkGetPipelineCacheData(drv.device, drv.cache, &bytes, drv.shared + f[0]);
    if (r) return code_of(r);
    const int64_t answer = (int64_t)bytes;
    reply(f[2], &answer, 1);
    return 0;
}

/* --- The two sets of descriptors */

/* place in the table of images, image, how many places from there on */
static bool check_table_image(const int64_t *f) {
    const struct thing *t = find(f[1], IMAGE);
    if (!t) return false;
    if (!IN(f[2], 1, drv.table_room) || !IN(f[0], 0, (int64_t)drv.table_room - f[2]))
        return refuse("no place %lld in the table, and %lld on", (long long)f[0], (long long)f[2]);
    if (!(t->i.usage & VK_IMAGE_USAGE_SAMPLED_BIT) || (!t->owner && !t->i.foreign) || plane_format(t->i.format, 1))
        return refuse("this image is not one to be sampled");
    return true;
}
static bool check_table_sampler(const int64_t *f) {
    if (!IN(f[2], 1, NPKVK_TABLE_SAMPLERS) || !IN(f[0], 0, NPKVK_TABLE_SAMPLERS - f[2]))
        return refuse("no place %lld for a sampler, and %lld on", (long long)f[0], (long long)f[2]);
    return find(f[1], SAMPLER) != NULL;
}
static int write_table(const int64_t *f, bool sampler) {
    static VkDescriptorImageInfo what[4096];
    for (int64_t i = 0; i < f[2]; i++)
        what[i] = (VkDescriptorImageInfo){
            .sampler = sampler ? the(f[1])->s.sampler : VK_NULL_HANDLE,
            .imageView = sampler ? VK_NULL_HANDLE : the(f[1])->i.whole,
            .imageLayout = sampler ? VK_IMAGE_LAYOUT_UNDEFINED : VK_IMAGE_LAYOUT_READ_ONLY_OPTIMAL};
    const VkWriteDescriptorSet write = {
        .sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET,
        .dstSet = drv.table_set,
        .dstBinding = sampler,
        .dstArrayElement = (uint32_t)f[0],
        .descriptorCount = (uint32_t)f[2],
        .descriptorType = sampler ? VK_DESCRIPTOR_TYPE_SAMPLER : VK_DESCRIPTOR_TYPE_SAMPLED_IMAGE,
        .pImageInfo = what};
    vk.vkUpdateDescriptorSets(drv.device, 1, &write, 0, NULL);
    return 0;
}
/* binding, buffer, offset, bytes */
static bool check_frame_buffer(const int64_t *f) {
    const struct thing *t = find(f[1], BUFFER);
    if (!t) return false;
    if (!IN(f[0], 0, 3)) return refuse("no binding %lld for all of a frame", (long long)f[0]);
    const uint32_t usage = f[0] ? VK_BUFFER_USAGE_STORAGE_BUFFER_BIT : VK_BUFFER_USAGE_UNIFORM_BUFFER_BIT;
    const uint64_t align = f[0] ? drv.limits.minStorageBufferOffsetAlignment : drv.limits.minUniformBufferOffsetAlignment;
    const uint64_t most = f[0] ? drv.limits.maxStorageBufferRange : drv.limits.maxUniformBufferRange;
    if (!(t->b.usage & usage) || !t->owner || !IN(f[2], 0, (int64_t)t->size - 1) || f[2] % (int64_t)align ||
        !IN(f[3], 1, (int64_t)t->size - f[2]) || (uint64_t)f[3] > most)
        return refuse("no %lld bytes at %lld of this buffer", (long long)f[3], (long long)f[2]);
    return true;
}
static int do_frame_buffer(const int64_t *f) {
    /* This set can't change while the GPU may be reading it: the host sets it when it starts */
    int code = wait_for(drv.signalled);
    if (code) return code;
    const VkDescriptorBufferInfo what = {the(f[1])->b.buffer, (VkDeviceSize)f[2], (VkDeviceSize)f[3]};
    const VkWriteDescriptorSet write = {
        .sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET,
        .dstSet = drv.frame_set,
        .dstBinding = (uint32_t)f[0],
        .descriptorCount = 1,
        .descriptorType = f[0] ? VK_DESCRIPTOR_TYPE_STORAGE_BUFFER : VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER_DYNAMIC,
        .pBufferInfo = &what};
    vk.vkUpdateDescriptorSets(drv.device, 1, &write, 0, NULL);
    if (!f[0]) {
        drv.has_frame_numbers = true;
        drv.frame_room = the(f[1])->size - (uint64_t)f[2] - (uint64_t)f[3];
    }
    return 0;
}

/* --- All of it */

static int do_counters(const int64_t *f) {
    const int64_t w[] = {(int64_t)drv.errors,    (int64_t)drv.warnings, (int64_t)drv.pipelines_made,
                         (int64_t)drv.sets_made, (int64_t)drv.batch_ns, (int64_t)drv.memories,
                         (int64_t)drv.live};
    reply(f[0], w, 7);
    return 0;
}

/* buffer, offset, bytes, place */
static bool check_read(const int64_t *f) {
    const struct thing *t = find(f[0], BUFFER);
    if (!t || !is_staged(f[3], f[2])) return false;
    if (!t->owner || !IN(f[1], 0, (int64_t)t->size) || f[2] > (int64_t)t->size - f[1])
        return refuse("no %lld bytes at %lld of this buffer", (long long)f[2], (long long)f[1]);
    return true;
}
static int do_read(const int64_t *f) {
    const struct thing *t = the(f[0]);
    const uint8_t *from = mapped(t);
    if (!from) {
        fprintf(stderr, "npkvk: command %lld reads memory that is not mapped\n", (long long)drv.at);
        return NPKVK_R_OTHER;
    }
    int code = f[2] ? flush_part(t, (uint64_t)f[1], (uint64_t)f[2], true) : 0;
    if (!code) memcpy(drv.shared + f[3], from + f[1], (size_t)f[2]);
    return code;
}

void destroy_thing(struct thing *t) {
    VkDevice d = drv.device;
    switch ((enum kind)t->kind) {
    case BUFFER: vk.vkDestroyBuffer(d, t->b.buffer, NULL); break;
    case IMAGE:
        vk.vkDestroyImageView(d, t->i.whole, NULL);
        vk.vkDestroyImageView(d, t->i.target, NULL);
        vk.vkDestroyImageView(d, t->i.second, NULL);
        for (int k = 0; k < 2; k++) vk.vkDestroyImageView(d, t->i.planes[k], NULL);
        for (int k = 0; k < 4; k++) vk.vkDestroyImageView(d, t->i.converted[k].view, NULL);
        memset(t->i.converted, 0, sizeof t->i.converted);
        t->i.whole = t->i.target = t->i.second = t->i.planes[0] = t->i.planes[1] = VK_NULL_HANDLE;
        if (t->i.pool) forget_pool_image(t);
        else if (!t->i.foreign) vk.vkDestroyImage(d, t->i.image, NULL);
        t->i.image = VK_NULL_HANDLE;
        break;
    case MEMORY:
        vk.vkFreeMemory(d, t->m.memory, NULL);
        drv.memories--;
        break;
    case SAMPLER:
        vk.vkDestroySampler(d, t->s.sampler, NULL);
        if (t->s.conversion) vk.vkDestroySamplerYcbcrConversion(d, t->s.conversion, NULL);
        break;
    case LAYOUT:
        vk.vkDestroyPipelineLayout(d, t->l.layout, NULL);
        vk.vkDestroyDescriptorSetLayout(d, t->l.pushed, NULL);
        break;
    case PIPELINE: vk.vkDestroyPipeline(d, t->p.pipeline, NULL); break;
    case SWAPCHAIN: destroy_surface(t->surface); break;
    case NOTHING:
    case SESSION: break;
    }
}
static bool check_destroy(const int64_t *f) {
    struct thing *t = find_any(f[0]);
    if (!t) return false;
    if (t->users) return refuse("%u things still need %u/%u", t->users, place_of(t), t->gen);
    if (t->kind == IMAGE && t->i.foreign && !t->i.pool) return refuse("this image goes with its surface");
    if (t->kind == SWAPCHAIN) {
        if (t->state != LIVE) return refuse("that was only just made");
        plan_surface_gone(t->surface);
    }
    plan_gone(t);
    return true;
}


bool check_thing_command(const int64_t *f, int64_t n) {
    switch (drv.op) {
    case NPKVK_OP_CREATE_BUFFER: return has_fields(n, 4) && check_buffer(f);
    case NPKVK_OP_CREATE_IMAGE: return has_fields(n, 8) && check_image(f);
    case NPKVK_OP_ALLOC_MEMORY: return has_fields(n, 5) && check_memory(f);
    case NPKVK_OP_BIND_BUFFER: return has_fields(n, 3) && check_bind(f, BUFFER);
    case NPKVK_OP_BIND_IMAGE: return has_fields(n, 3) && check_bind(f, IMAGE);
    case NPKVK_OP_CREATE_SAMPLER: return has_fields(n, 4) && check_sampler(f);
    case NPKVK_OP_CREATE_YCBCR: return has_fields(n, 7) && check_ycbcr(f);
    case NPKVK_OP_CREATE_LAYOUT: return check_layout(f, n);
    case NPKVK_OP_CREATE_GRAPHICS: return check_graphics(f, n);
    case NPKVK_OP_CREATE_COMPUTE: return has_fields(n, 5) && check_compute(f);
    case NPKVK_OP_DESTROY: return has_fields(n, 1) && check_destroy(f);
    case NPKVK_OP_TABLE_IMAGE: return has_fields(n, 3) && check_table_image(f);
    case NPKVK_OP_TABLE_SAMPLER: return has_fields(n, 3) && check_table_sampler(f);
    case NPKVK_OP_FRAME_BUFFER: return has_fields(n, 4) && check_frame_buffer(f);
    case NPKVK_OP_CACHE_SEED: return has_fields(n, 2) && is_staged(f[0], f[1]);
    case NPKVK_OP_CACHE_GET: return has_fields(n, 3) && is_staged(f[0], f[1]) && is_reply(f[2], 1);
    case NPKVK_OP_UPLOAD_HOST: return has_fields(n, 9) && check_host_upload(f);
    case NPKVK_OP_COUNTERS: return has_fields(n, 1) && is_reply(f[0], 7);
    case NPKVK_OP_READ_MEMORY: return has_fields(n, 4) && check_read(f);
    default: return refuse("no such command");
    }
}

int do_thing_command(const int64_t *f, int64_t n) {
    (void)n;
    switch (drv.op) {
    case NPKVK_OP_CREATE_BUFFER: return do_buffer(f);
    case NPKVK_OP_CREATE_IMAGE: return do_image(f);
    case NPKVK_OP_ALLOC_MEMORY: return do_memory(f);
    case NPKVK_OP_BIND_BUFFER: return do_bind_buffer(f);
    case NPKVK_OP_BIND_IMAGE: return do_bind_image(f);
    case NPKVK_OP_CREATE_SAMPLER: return do_sampler(f);
    case NPKVK_OP_CREATE_YCBCR: return do_ycbcr(f);
    case NPKVK_OP_CREATE_LAYOUT: return do_layout(f);
    case NPKVK_OP_CREATE_GRAPHICS: return do_graphics(f);
    case NPKVK_OP_CREATE_COMPUTE: return do_compute(f);
    case NPKVK_OP_DESTROY: destroy_thing(the(f[0])); return 0;
    case NPKVK_OP_TABLE_IMAGE: return write_table(f, false);
    case NPKVK_OP_TABLE_SAMPLER: return write_table(f, true);
    case NPKVK_OP_FRAME_BUFFER: return do_frame_buffer(f);
    case NPKVK_OP_CACHE_SEED: return do_cache_seed(f);
    case NPKVK_OP_CACHE_GET: return do_cache_get(f);
    case NPKVK_OP_UPLOAD_HOST: return do_host_upload(f);
    case NPKVK_OP_COUNTERS: return do_counters(f);
    case NPKVK_OP_READ_MEMORY: return do_read(f);
    }
    return NPKVK_R_OTHER;
}
