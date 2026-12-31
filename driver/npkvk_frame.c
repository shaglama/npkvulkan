/* What a frame is made of: barriers, renderings, what is drawn in them, copies and computations. All commands of a call
 * go into one command buffer, and one value of the timeline says when the GPU is done with it. */
#include <stdio.h>
#include "npkvk_drv.h"

/* --- Looking at them. What an earlier command of the call has set is remembered here. */

static struct {
    bool rendering, has_index, has_viewport;
    uint32_t width, height, color_count, color_formats[NPKVK_MOST_COLORS], depth_format;
    const struct thing *pipeline, *layout; /* that is bound */
    uint32_t pushed, vertices;             /* bits of bindings */
    uint64_t indices;                      /* how many there are from where the index buffer begins */
    uint64_t times;                        /* a bit for each that is taken */
} seen;

void begin_check(void) { memset(&seen, 0, sizeof seen); }
bool end_check(void) { return !seen.rendering || refuse("a rendering is still open"); }

static bool outside(void) { return !seen.rendering || refuse("not in a rendering"); }
static bool inside(void) { return seen.rendering || refuse("only in a rendering"); }

/* A buffer that has its memory, this usage, and so many bytes at this offset. */
static const struct thing *part_of_buffer(int64_t handle, uint32_t usage, int64_t offset, int64_t bytes) {
    const struct thing *t = find(handle, BUFFER);
    if (!t) return NULL;
    if (t->owner && (t->b.usage & usage) && IN(offset, 0, (int64_t)t->size) && IN(bytes, 1, (int64_t)t->size - offset))
        return t;
    refuse("no %lld bytes at %lld of a buffer of %llu, for 0x%x", (long long)bytes, (long long)offset,
           (unsigned long long)t->size, usage);
    return NULL;
}
static const struct thing *image_for(int64_t handle, uint32_t usage) {
    const struct thing *t = find(handle, IMAGE);
    if (!t || ((t->owner || t->i.foreign) && (t->i.usage & usage))) return t;
    refuse("this image is not one for 0x%x", usage);
    return NULL;
}
static bool in_level(const struct thing *t, int64_t level, int64_t x, int64_t y, int64_t width, int64_t height) {
    if (IN(level, 0, (int64_t)t->i.levels - 1)) {
        int64_t w = t->i.width >> level, h = t->i.height >> level;
        w = w ? w : 1;
        h = h ? h : 1;
        if (IN(x, 0, w) && IN(y, 0, h) && IN(width, 1, w - x) && IN(height, 1, h - y)) return true;
    }
    return refuse("%lld by %lld at %lld, %lld of level %lld is not in the image", (long long)width, (long long)height,
                  (long long)x, (long long)y, (long long)level);
}

/* Stages and accesses before and after, as types_limits.npk names them. */
static bool are_scopes(const int64_t *f) {
    const int64_t stages = 2 | 8 | 0x780 | 0x800 | 0x4000 | 0x10000 | 0x100000000 | 0x400000000 | 0x3800000000;
    const int64_t accesses = 0x700007f8f;
    return !((f[0] & ~stages) || (f[1] & ~accesses) || (f[2] & ~stages) || (f[3] & ~accesses)) ||
           refuse("no such stages or accesses");
}

/* A part of one of the two planes of an image, of which the second has half as many pixels each way. */
static bool in_plane(const struct thing *t, int64_t plane, int64_t x, int64_t y, int64_t width, int64_t height) {
    if (IN(plane, 1, 2) && plane_format(t->i.format, plane)) {
        const int64_t w = t->i.width / plane, h = t->i.height / plane;
        if (IN(x, 0, w) && IN(y, 0, h) && IN(width, 1, w - x) && IN(height, 1, h - y)) return true;
    }
    return refuse("%lld by %lld at %lld, %lld is not in plane %lld", (long long)width, (long long)height, (long long)x,
                  (long long)y, (long long)plane);
}

/* how many images and buffers; then for each what barriers are of */
static bool check_barriers(const int64_t *f, int64_t n) {
    if (n < 2 || !IN(f[0], 0, NPKVK_MOST_BARRIERS) || !IN(f[1], 0, NPKVK_MOST_BARRIERS) || n != 2 + 9 * f[0] + 5 * f[1])
        return refuse("barriers with %lld fields", (long long)n);
    const int64_t *b = f + 2;
    for (int64_t i = 0; i < f[0] + f[1]; i++) {
        bool image = i < f[0];
        const struct thing *t = find(b[0], image ? IMAGE : BUFFER);
        if (!t) return false;
        if (!t->owner && !(image && t->i.foreign)) return refuse("a barrier for something without memory");
        if (!are_scopes(b + 1)) return false;
        if (image) {
            for (int k = 5; k < 7; k++)
                switch (b[k]) {
                case VK_IMAGE_LAYOUT_UNDEFINED:
                    if (k == 6) return refuse("a layout that says nothing");
                    break;
                case VK_IMAGE_LAYOUT_GENERAL:
                case VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL:
                case VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL:
                case VK_IMAGE_LAYOUT_READ_ONLY_OPTIMAL:
                case VK_IMAGE_LAYOUT_ATTACHMENT_OPTIMAL: break;
                case VK_IMAGE_LAYOUT_PRESENT_SRC_KHR:
                    if (t->i.foreign) break;
                    /* fall through */
                default: return refuse("no such layout %lld", (long long)b[k]);
                }
            if (!IN(b[7], 0, (int64_t)t->i.levels - 1) || !IN(b[8], 1, (int64_t)t->i.levels - b[7]))
                return refuse("no levels %lld and %lld on", (long long)b[7], (long long)b[8]);
        }
        b += image ? 9 : 5;
    }
    return true;
}

/* x, y, width, height, how many colours, depth image or 0, what to do with it, what it is cleared to; for each colour:
 * image, what to do with it, four numbers */
static bool check_begin(const int64_t *f, int64_t n) {
    if (n < 8 || !IN(f[4], 0, NPKVK_MOST_COLORS) || n != 8 + 4 * f[4] || (!f[4] && !f[5]))
        return refuse("a rendering with %lld fields", (long long)n);
    if (!IN(f[0], 0, 65535) || !IN(f[1], 0, 65535) || !IN(f[2], 1, 65535) || !IN(f[3], 1, 65535))
        return refuse("no such area");
    seen.color_count = (uint32_t)f[4];
    seen.depth_format = 0;
    for (int64_t i = -1; i < f[4]; i++) {
        const int64_t handle = i < 0 ? f[5] : f[8 + 4 * i], what = i < 0 ? f[6] : f[9 + 4 * i];
        if (i < 0 && !handle) continue;
        const struct thing *t = image_for(handle, i < 0 ? VK_IMAGE_USAGE_DEPTH_STENCIL_ATTACHMENT_BIT
                                                        : VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT);
        if (!t) return false;
        const bool second = what & NPKVK_RENDER_SECOND;
        if (!IN(what, 0, 15) || (what & 3) > NPKVK_RENDER_ANYTHING || (second && (i < 0 || !t->i.second_format)))
            return refuse("nothing to do with an image is %lld", (long long)what);
        if (!in_level(t, 0, f[0], f[1], f[2], f[3])) return false;
        if (i < 0) seen.depth_format = t->i.format;
        else seen.color_formats[i] = second ? t->i.second_format : t->i.format;
    }
    seen.rendering = true;
    return true;
}

static bool check_pipeline(const int64_t *f) {
    const struct thing *t = find(f[0], PIPELINE);
    if (!t) return false;
    seen.pipeline = t;
    const struct thing *l = &drv.things[t->owner - 1];
    if (l != seen.layout) seen.pushed = 0;
    seen.layout = l;
    return true;
}
static bool has_pipeline(void) { return seen.pipeline || refuse("no pipeline is bound"); }

/* offset, bytes; these, in whole words */
static bool check_push(const int64_t *f, int64_t n) {
    if (!has_pipeline()) return false;
    if (n < 2 || !IN(f[1], 4, NPKVK_MOST_PUSH_BYTES) || f[1] % 4 || f[0] % 4 || n != 2 + (f[1] + 7) / 8 ||
        !IN(f[0], 0, (int64_t)seen.layout->l.push_bytes - f[1]))
        return refuse("no %lld bytes at %lld of push constants", (long long)(n > 1 ? f[1] : 0),
                      (long long)(n ? f[0] : 0));
    return true;
}

/* how many; for each binding and type, buffer, image or sampler, offset, bytes, sampler of an image */
static bool check_descriptors(const int64_t *f, int64_t n) {
    if (!has_pipeline()) return false;
    if (n < 1 || !IN(f[0], 1, NPKVK_MOST_PUSHED) || n != 1 + 5 * f[0])
        return refuse("descriptors with %lld fields", (long long)n);
    uint32_t here = 0;
    for (const int64_t *d = f + 1; d < f + n; d += 5) {
        const uint32_t binding = (uint32_t)d[0], type = (uint32_t)((uint64_t)d[0] >> 32);
        if (binding >= NPKVK_MOST_PUSHED || !(seen.layout->l.bindings >> binding & 1) || (here >> binding & 1) ||
            seen.layout->l.types[binding] != type)
            return refuse("binding %u of type %u is not pushed here", binding, type);
        here |= 1u << binding;
        if (type == NPKVK_TYPE_UNIFORM || type == NPKVK_TYPE_STORAGE) {
            const bool uniform = type == NPKVK_TYPE_UNIFORM;
            const VkPhysicalDeviceLimits *l = &drv.limits;
            if (!part_of_buffer(d[1], uniform ? VK_BUFFER_USAGE_UNIFORM_BUFFER_BIT : VK_BUFFER_USAGE_STORAGE_BUFFER_BIT,
                                d[2], d[3]))
                return false;
            if ((uint64_t)d[2] % (uniform ? l->minUniformBufferOffsetAlignment : l->minStorageBufferOffsetAlignment) ||
                (uint64_t)d[3] > (uniform ? l->maxUniformBufferRange : l->maxStorageBufferRange))
                return refuse("a buffer at %lld", (long long)d[2]);
        } else if (type == NPKVK_TYPE_SAMPLER) {
            const struct thing *s = find(d[1], SAMPLER);
            if (!s) return false;
            if (s->s.format) return refuse("a sampler of video has to come with its image");
        } else {
            const struct thing *t = image_for(d[1], type == NPKVK_TYPE_STORAGE_IMAGE ? VK_IMAGE_USAGE_STORAGE_BIT
                                                                                     : VK_IMAGE_USAGE_SAMPLED_BIT);
            if (!t) return false;
            const struct thing *s = type == NPKVK_TYPE_IMAGE_AND_SAMPLER ? find(d[4], SAMPLER) : NULL;
            if (type == NPKVK_TYPE_IMAGE_AND_SAMPLER && !s) return false;
            /* An image with planes is looked at a plane at a time, or as a whole by a sampler with a matrix, which the
             * layout has to have for good */
            const bool planar = plane_format(t->i.format, 1), with_matrix = s && s->s.format;
            if (planar ? !(IN(d[2], 1, 2) && !with_matrix) &&
                             !(d[2] == 0 && with_matrix && s->s.format == t->i.format &&
                               seen.layout->owner == place_of(s) + 1)
                       : d[2] != 0 || with_matrix)
                return refuse("binding %u is no way to look at this image", binding);
        }
    }
    seen.pushed |= here;
    return true;
}

static bool can_draw(void) {
    const struct thing *p = seen.pipeline;
    if (!inside() || !has_pipeline()) return false;
    if (p->p.compute) return refuse("that pipeline computes");
    if (!seen.has_viewport) return refuse("no viewport is set");
    if (p->p.color_count != seen.color_count || p->p.depth_format != seen.depth_format ||
        memcmp(p->p.color_formats, seen.color_formats, seen.color_count * sizeof *seen.color_formats))
        return refuse("that pipeline is for other images");
    if (seen.layout->l.bindings & ~seen.pushed) return refuse("not all of its descriptors are there");
    if (p->p.vertex_buffers & ~seen.vertices) return refuse("not all of its vertices are there");
    return true;
}

static bool are_words(const int64_t *f, int n) {
    for (int i = 0; i < n; i++)
        if (!IN(f[i], 0, UINT32_MAX)) return refuse("%lld is no such number", (long long)f[i]);
    return true;
}

/* A part of a buffer that has the pixels of a part of an image, `row` from one row to the next. */
static bool check_pixels(uint32_t format, int64_t buffer, uint32_t usage, int64_t offset, int64_t row, int64_t width,
                         int64_t height) {
    const int64_t bytes = pixel_bytes(format);
    if (!bytes) return refuse("this image is copied a plane at a time");
    const int64_t step = bytes % 4 ? 4 : bytes;
    if (!IN(row, width, 65535) || offset % step || (bytes % 4 == 0 ? 0 : offset % bytes))
        return refuse("pixels at %lld, in rows of %lld", (long long)offset, (long long)row);
    return part_of_buffer(buffer, usage, offset, (row * (height - 1) + width) * bytes) != NULL;
}

bool check_frame_command(const int64_t *f, int64_t n) {
    const struct thing *t, *u;
    switch (drv.op) {
    case NPKVK_OP_BARRIERS: return outside() && check_barriers(f, n);
    case NPKVK_OP_MEMORY_BARRIER: return outside() && has_fields(n, 4) && are_scopes(f);
    case NPKVK_OP_BEGIN_RENDERING: return outside() && check_begin(f, n);
    case NPKVK_OP_END_RENDERING:
        if (!inside() || !has_fields(n, 0)) return false;
        seen.rendering = false;
        return true;
    case NPKVK_OP_VIEWPORT:
        if (!inside() || !has_fields(n, 8)) return false;
        if (!IN(f[0], -32768, 32767) || !IN(f[1], -32768, 32767) || !IN(f[2], 1, 16384) || !IN(f[3], 1, 16384) ||
            f[2] > drv.limits.maxViewportDimensions[0] || f[3] > drv.limits.maxViewportDimensions[1] ||
            !IN(f[4], 0, 65535) || !IN(f[5], 0, 65535) || !IN(f[6], 0, 65535) || !IN(f[7], 0, 65535))
            return refuse("no such viewport");
        seen.has_viewport = true;
        return true;
    case NPKVK_OP_BIND_PIPELINE: return has_fields(n, 1) && check_pipeline(f);
    case NPKVK_OP_PUSH_CONSTANTS: return check_push(f, n);
    case NPKVK_OP_PUSH_DESCRIPTORS: return check_descriptors(f, n);
    case NPKVK_OP_BIND_FRAME:
        if (!has_pipeline() || !has_fields(n, 1) || !are_words(f, 1)) return false;
        if (!drv.has_frame_numbers || (uint64_t)f[0] > drv.frame_room ||
            (uint64_t)f[0] % drv.limits.minUniformBufferOffsetAlignment)
            return refuse("no numbers of a frame at %lld", (long long)f[0]);
        return true;
    case NPKVK_OP_BIND_VERTICES:
        if (!has_fields(n, 3)) return false;
        if (!IN(f[0], 0, NPKVK_MOST_VERTEX_BUFFERS - 1)) return refuse("no buffer %lld of vertices", (long long)f[0]);
        if (!part_of_buffer(f[1], VK_BUFFER_USAGE_VERTEX_BUFFER_BIT, f[2], 1)) return false;
        seen.vertices |= 1u << f[0];
        return true;
    case NPKVK_OP_BIND_INDEX:
        if (!has_fields(n, 3)) return false;
        if ((f[2] != 2 && f[2] != 4) || f[1] % f[2]) return refuse("indices of %lld bytes", (long long)f[2]);
        if (!(t = part_of_buffer(f[0], VK_BUFFER_USAGE_INDEX_BUFFER_BIT, f[1], f[2]))) return false;
        seen.indices = (t->size - (uint64_t)f[1]) / (uint64_t)f[2];
        seen.has_index = true;
        return true;
    case NPKVK_OP_DRAW: return can_draw() && has_fields(n, 4) && are_words(f, 4);
    case NPKVK_OP_DRAW_INDEXED:
        if (!can_draw() || !has_fields(n, 5) || !are_words(f, 3) || !are_words(f + 4, 1)) return false;
        if (!seen.has_index || (uint64_t)f[0] + (uint64_t)f[2] > seen.indices || !IN(f[3], INT32_MIN, INT32_MAX))
            return refuse("%lld indices from %lld on are not there", (long long)f[0], (long long)f[2]);
        return true;
    case NPKVK_OP_DISPATCH:
        if (!outside() || !has_pipeline() || !has_fields(n, 3)) return false;
        if (!seen.pipeline->p.compute) return refuse("that pipeline draws");
        if (seen.layout->l.bindings & ~seen.pushed) return refuse("not all of its descriptors are there");
        for (int i = 0; i < 3; i++)
            if (!IN(f[i], 0, drv.limits.maxComputeWorkGroupCount[i]))
                return refuse("%lld groups", (long long)f[i]);
        return true;
    case NPKVK_OP_COPY_BUFFER:
        if (!outside() || !has_fields(n, 5)) return false;
        if (!part_of_buffer(f[0], VK_BUFFER_USAGE_TRANSFER_SRC_BIT, f[1], f[4]) ||
            !part_of_buffer(f[2], VK_BUFFER_USAGE_TRANSFER_DST_BIT, f[3], f[4]))
            return false;
        if (f[0] == f[2] && f[1] < f[3] + f[4] && f[3] < f[1] + f[4]) return refuse("onto what is copied");
        return true;
    case NPKVK_OP_COPY_TO_IMAGE:
        return outside() && has_fields(n, 9) && (t = image_for(f[3], VK_IMAGE_USAGE_TRANSFER_DST_BIT)) &&
               in_level(t, f[4], f[5], f[6], f[7], f[8]) &&
               check_pixels(t->i.format, f[0], VK_BUFFER_USAGE_TRANSFER_SRC_BIT, f[1], f[2], f[7], f[8]);
    case NPKVK_OP_COPY_FROM_IMAGE:
        return outside() && has_fields(n, 9) && (t = image_for(f[0], VK_IMAGE_USAGE_TRANSFER_SRC_BIT)) &&
               in_level(t, f[1], f[2], f[3], f[4], f[5]) &&
               check_pixels(t->i.format, f[6], VK_BUFFER_USAGE_TRANSFER_DST_BIT, f[7], f[8], f[4], f[5]);
    case NPKVK_OP_COPY_TO_PLANE:
        return outside() && has_fields(n, 9) && (t = image_for(f[3], VK_IMAGE_USAGE_TRANSFER_DST_BIT)) &&
               in_plane(t, f[4], f[5], f[6], f[7], f[8]) &&
               check_pixels(plane_format(t->i.format, f[4]), f[0], VK_BUFFER_USAGE_TRANSFER_SRC_BIT, f[1], f[2], f[7],
                            f[8]);
    case NPKVK_OP_COPY_FROM_PLANE:
        return outside() && has_fields(n, 9) && (t = image_for(f[0], VK_IMAGE_USAGE_TRANSFER_SRC_BIT)) &&
               in_plane(t, f[1], f[2], f[3], f[4], f[5]) &&
               check_pixels(plane_format(t->i.format, f[1]), f[6], VK_BUFFER_USAGE_TRANSFER_DST_BIT, f[7], f[8], f[4],
                            f[5]);
    case NPKVK_OP_COPY_IMAGE:
        if (!outside() || !has_fields(n, 8) || !(t = image_for(f[0], VK_IMAGE_USAGE_TRANSFER_SRC_BIT)) ||
            !(u = image_for(f[3], VK_IMAGE_USAGE_TRANSFER_DST_BIT)) || !in_level(t, 0, f[1], f[2], f[6], f[7]) ||
            !in_level(u, 0, f[4], f[5], f[6], f[7]))
            return false;
        if (t == u || !pixel_bytes(t->i.format) || pixel_bytes(t->i.format) != pixel_bytes(u->i.format) ||
            aspect_of(t->i.format) != aspect_of(u->i.format))
            return refuse("these pixels don't go there");
        return true;
    case NPKVK_OP_CLEAR_IMAGE:
        if (!outside() || !has_fields(n, 3) || !(t = image_for(f[0], VK_IMAGE_USAGE_TRANSFER_DST_BIT))) return false;
        return (pixel_bytes(t->i.format) && aspect_of(t->i.format) == VK_IMAGE_ASPECT_COLOR_BIT) ||
               refuse("this image is not cleared like that");
    case NPKVK_OP_STAGE:
        return has_fields(n, 4) && is_staged(f[0], f[1]) && part_of_buffer(f[2], ~0u, f[3], f[1]);
    case NPKVK_OP_TIMESTAMP:
        if (!has_fields(n, 1)) return false;
        if (!IN(f[0], 0, NPKVK_MOST_TIMES - 1) || (seen.times >> f[0] & 1))
            return refuse("no time %lld, or a second one", (long long)f[0]);
        seen.times |= (uint64_t)1 << f[0];
        return true;
    case NPKVK_OP_READ_TIMES:
        if (!has_fields(n, 2)) return false;
        if (!IN(f[0], 1, NPKVK_MOST_TIMES)) return refuse("%lld times", (long long)f[0]);
        return is_reply(f[1], f[0] + 1);
    default: return refuse("no such command");
    }
}

/* --- Doing them */

static struct {
    struct command_slot *slot;
    const struct thing *layouts[2]; /* whose sets are bound, for drawing and for computing */
    const struct thing *pipeline;
    uint32_t frame_offset;
} now;

uint64_t completed(void) {
    static uint64_t last;
    uint64_t v;
    if (!code_of(vk.vkGetSemaphoreCounterValue(drv.device, drv.timeline, &v))) last = v;
    return last;
}
int wait_for(uint64_t value) {
    if (value <= completed()) return drv.lost ? NPKVK_R_DEVICE_LOST : 0;
    const VkSemaphoreWaitInfo what = {.sType = VK_STRUCTURE_TYPE_SEMAPHORE_WAIT_INFO,
                                      .semaphoreCount = 1,
                                      .pSemaphores = &drv.timeline,
                                      .pValues = &value};
    return code_of(vk.vkWaitSemaphores(drv.device, &what, drv.gpu_wait_ns));
}

int begin_frame_commands(void) {
    struct command_slot *s = &drv.slots[0];
    for (int i = 1; i < COMMAND_SLOTS; i++)
        if (drv.slots[i].value < s->value) s = &drv.slots[i];
    int code = wait_for(s->value);
    if (!code) code = code_of(vk.vkResetCommandPool(drv.device, s->pool, 0));
    if (code) return code;
    const VkCommandBufferBeginInfo how = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO,
                                          .flags = VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT};
    code = code_of(vk.vkBeginCommandBuffer(s->buffer, &how));
    s->times_written = 0;
    if (s->times) vk.vkCmdResetQueryPool(s->buffer, s->times, 0, NPKVK_MOST_TIMES);
    memset(&now, 0, sizeof now);
    now.slot = s;
    return code;
}

VkCommandBuffer frame_commands(void) { return now.slot->buffer; }

int submit_frame_commands(uint64_t value, VkSemaphore wait, VkSemaphore signal) {
    struct command_slot *s = now.slot;
    VkResult r = vk.vkEndCommandBuffer(s->buffer);
    if (r) return code_of(r);
    const VkCommandBufferSubmitInfo buffer = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_SUBMIT_INFO,
                                              .commandBuffer = s->buffer};
    const VkSemaphoreSubmitInfo before = {.sType = VK_STRUCTURE_TYPE_SEMAPHORE_SUBMIT_INFO,
                                          .semaphore = wait,
                                          .stageMask = VK_PIPELINE_STAGE_2_ALL_COMMANDS_BIT};
    const VkSemaphoreSubmitInfo after[] = {{.sType = VK_STRUCTURE_TYPE_SEMAPHORE_SUBMIT_INFO,
                                            .semaphore = drv.timeline,
                                            .value = value,
                                            .stageMask = VK_PIPELINE_STAGE_2_ALL_COMMANDS_BIT},
                                           {.sType = VK_STRUCTURE_TYPE_SEMAPHORE_SUBMIT_INFO,
                                            .semaphore = signal,
                                            .stageMask = VK_PIPELINE_STAGE_2_ALL_COMMANDS_BIT}};
    const VkSubmitInfo2 how = {.sType = VK_STRUCTURE_TYPE_SUBMIT_INFO_2,
                               .waitSemaphoreInfoCount = wait ? 1 : 0,
                               .pWaitSemaphoreInfos = &before,
                               .commandBufferInfoCount = 1,
                               .pCommandBufferInfos = &buffer,
                               .signalSemaphoreInfoCount = signal ? 2 : 1,
                               .pSignalSemaphoreInfos = after};
    r = vk.vkQueueSubmit2(drv.queue, 1, &how, VK_NULL_HANDLE);
    if (r) return code_of(r);
    s->value = value;
    drv.signalled = value;
    return 0;
}

static void do_barriers(VkCommandBuffer c, const int64_t *f) {
    VkImageMemoryBarrier2 images[NPKVK_MOST_BARRIERS];
    VkBufferMemoryBarrier2 buffers[NPKVK_MOST_BARRIERS];
    const int64_t *b = f + 2;
    for (int64_t i = 0; i < f[0]; i++, b += 9) {
        const struct thing *t = the(b[0]);
        images[i] = (VkImageMemoryBarrier2){
            .sType = VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER_2,
            .srcStageMask = (uint64_t)b[1],
            .srcAccessMask = (uint64_t)b[2],
            .dstStageMask = (uint64_t)b[3],
            .dstAccessMask = (uint64_t)b[4],
            .oldLayout = (VkImageLayout)b[5],
            .newLayout = (VkImageLayout)b[6],
            .srcQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
            .dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
            .image = t->i.image,
            .subresourceRange = {aspect_of(t->i.format), (uint32_t)b[7], (uint32_t)b[8], 0, 1}};
    }
    for (int64_t i = 0; i < f[1]; i++, b += 5)
        buffers[i] = (VkBufferMemoryBarrier2){.sType = VK_STRUCTURE_TYPE_BUFFER_MEMORY_BARRIER_2,
                                              .srcStageMask = (uint64_t)b[1],
                                              .srcAccessMask = (uint64_t)b[2],
                                              .dstStageMask = (uint64_t)b[3],
                                              .dstAccessMask = (uint64_t)b[4],
                                              .srcQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
                                              .dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
                                              .buffer = the(b[0])->b.buffer,
                                              .size = VK_WHOLE_SIZE};
    const VkDependencyInfo all = {.sType = VK_STRUCTURE_TYPE_DEPENDENCY_INFO,
                                  .bufferMemoryBarrierCount = (uint32_t)f[1],
                                  .pBufferMemoryBarriers = buffers,
                                  .imageMemoryBarrierCount = (uint32_t)f[0],
                                  .pImageMemoryBarriers = images};
    if (f[0] || f[1]) vk.vkCmdPipelineBarrier2(c, &all);
}

static VkRenderingAttachmentInfo attachment(const struct thing *t, int64_t what) {
    static const VkAttachmentLoadOp LOAD[] = {
        [NPKVK_RENDER_LOAD] = VK_ATTACHMENT_LOAD_OP_LOAD, [NPKVK_RENDER_CLEAR] = VK_ATTACHMENT_LOAD_OP_CLEAR,
        [NPKVK_RENDER_ANYTHING] = VK_ATTACHMENT_LOAD_OP_DONT_CARE};
    return (VkRenderingAttachmentInfo){
        .sType = VK_STRUCTURE_TYPE_RENDERING_ATTACHMENT_INFO,
        .imageView = what & NPKVK_RENDER_SECOND ? t->i.second : t->i.target,
        .imageLayout = VK_IMAGE_LAYOUT_ATTACHMENT_OPTIMAL,
        .loadOp = LOAD[what & 3],
        .storeOp = what & NPKVK_RENDER_FORGET ? VK_ATTACHMENT_STORE_OP_DONT_CARE : VK_ATTACHMENT_STORE_OP_STORE};
}
static void do_begin(VkCommandBuffer c, const int64_t *f) {
    VkRenderingAttachmentInfo colors[NPKVK_MOST_COLORS], depth;
    for (int64_t i = 0; i < f[4]; i++) {
        const int64_t *one = f + 8 + 4 * i;
        colors[i] = attachment(the(one[0]), one[1]);
        memcpy(colors[i].clearValue.color.uint32, one + 2, 16);
    }
    if (f[5]) {
        depth = attachment(the(f[5]), f[6]);
        depth.clearValue.depthStencil.depth = float_of(f[7]);
    }
    const VkRenderingInfo how = {
        .sType = VK_STRUCTURE_TYPE_RENDERING_INFO,
        .renderArea = {{(int32_t)f[0], (int32_t)f[1]}, {(uint32_t)f[2], (uint32_t)f[3]}},
        .layerCount = 1,
        .colorAttachmentCount = (uint32_t)f[4],
        .pColorAttachments = colors,
        .pDepthAttachment = f[5] ? &depth : NULL};
    vk.vkCmdBeginRendering(c, &how);
}

static VkPipelineBindPoint point(void) {
    return now.pipeline->p.compute ? VK_PIPELINE_BIND_POINT_COMPUTE : VK_PIPELINE_BIND_POINT_GRAPHICS;
}
static const struct thing *layout_of(const struct thing *pipeline) { return &drv.things[pipeline->owner - 1]; }

static void bind_frame_set(VkCommandBuffer c) {
    if (drv.has_frame_numbers)
        vk.vkCmdBindDescriptorSets(c, point(), layout_of(now.pipeline)->l.layout, 0, 1, &drv.frame_set, 1,
                                   &now.frame_offset);
}
static void do_pipeline(VkCommandBuffer c, const struct thing *t) {
    now.pipeline = t;
    vk.vkCmdBindPipeline(c, point(), t->p.pipeline);
    const struct thing *l = layout_of(t);
    if (now.layouts[t->p.compute] == l) return;
    now.layouts[t->p.compute] = l;
    bind_frame_set(c);
    if (l->l.table) vk.vkCmdBindDescriptorSets(c, point(), l->l.layout, 1, 1, &drv.table_set, 0, NULL);
}

static int do_descriptors(VkCommandBuffer c, const int64_t *f) {
    VkWriteDescriptorSet writes[NPKVK_MOST_PUSHED];
    VkDescriptorBufferInfo buffers[NPKVK_MOST_PUSHED];
    VkDescriptorImageInfo images[NPKVK_MOST_PUSHED];
    static const VkDescriptorType TYPES[] = {
        [NPKVK_TYPE_UNIFORM] = VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER,
        [NPKVK_TYPE_STORAGE] = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER,
        [NPKVK_TYPE_SAMPLED_IMAGE] = VK_DESCRIPTOR_TYPE_SAMPLED_IMAGE,
        [NPKVK_TYPE_STORAGE_IMAGE] = VK_DESCRIPTOR_TYPE_STORAGE_IMAGE,
        [NPKVK_TYPE_IMAGE_AND_SAMPLER] = VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER,
        [NPKVK_TYPE_SAMPLER] = VK_DESCRIPTOR_TYPE_SAMPLER,
    };
    for (int64_t i = 0; i < f[0]; i++) {
        const int64_t *d = f + 1 + 5 * i;
        const uint32_t type = (uint32_t)((uint64_t)d[0] >> 32);
        const struct thing *t = the(d[1]);
        writes[i] = (VkWriteDescriptorSet){.sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET,
                                           .dstBinding = (uint32_t)d[0],
                                           .descriptorCount = 1,
                                           .descriptorType = TYPES[type]};
        if (type == NPKVK_TYPE_UNIFORM || type == NPKVK_TYPE_STORAGE) {
            buffers[i] = (VkDescriptorBufferInfo){t->b.buffer, (VkDeviceSize)d[2], (VkDeviceSize)d[3]};
            writes[i].pBufferInfo = &buffers[i];
        } else if (type == NPKVK_TYPE_SAMPLER) {
            images[i] = (VkDescriptorImageInfo){.sampler = t->s.sampler};
            writes[i].pImageInfo = &images[i];
        } else {
            const bool stored = type == NPKVK_TYPE_STORAGE_IMAGE;
            const struct thing *s = type == NPKVK_TYPE_IMAGE_AND_SAMPLER ? the(d[4]) : NULL;
            const VkImageView view = stored                    ? t->i.target
                                     : d[2]                    ? t->i.planes[d[2] - 1]
                                     : s && s->s.conversion ? converted_view(the(d[1]), s)
                                                               : t->i.whole;
            if (!view) return NPKVK_R_OUT_OF_MEMORY;
            images[i] = (VkDescriptorImageInfo){
                .sampler = s ? s->s.sampler : VK_NULL_HANDLE,
                .imageView = view,
                .imageLayout = stored ? VK_IMAGE_LAYOUT_GENERAL : VK_IMAGE_LAYOUT_READ_ONLY_OPTIMAL};
            writes[i].pImageInfo = &images[i];
        }
    }
    vk.vkCmdPushDescriptorSet(c, point(), layout_of(now.pipeline)->l.layout, 2, (uint32_t)f[0], writes);
    return 0;
}

/* `part`: the level, or, with `planar`, the plane; x, y, width and height */
static VkBufferImageCopy pixels(const struct thing *image, bool planar, int64_t offset, int64_t row,
                                const int64_t *part) {
    const VkImageAspectFlags aspect = !planar        ? aspect_of(image->i.format)
                                      : part[0] == 1 ? VK_IMAGE_ASPECT_PLANE_0_BIT
                                                     : VK_IMAGE_ASPECT_PLANE_1_BIT;
    return (VkBufferImageCopy){.bufferOffset = (VkDeviceSize)offset,
                               .bufferRowLength = (uint32_t)row,
                               .imageSubresource = {aspect, planar ? 0 : (uint32_t)part[0], 0, 1},
                               .imageOffset = {(int32_t)part[1], (int32_t)part[2], 0},
                               .imageExtent = {(uint32_t)part[3], (uint32_t)part[4], 1}};
}

static int do_stage(const int64_t *f) {
    const struct thing *t = the(f[2]);
    uint8_t *to = mapped(t);
    if (!to) {
        fprintf(stderr, "npkvk: command %lld writes to memory that is not mapped\n", (long long)drv.at);
        return NPKVK_R_OTHER;
    }
    memcpy(to + f[3], drv.shared + f[0], (size_t)f[1]);
    return flush_part(t, (uint64_t)f[3], (uint64_t)f[1], false);
}

/* The times of the last call with times that the GPU is done with. */
static int do_read_times(const int64_t *f) {
    int64_t answer[NPKVK_MOST_TIMES + 1] = {0};
    const uint64_t over = completed();
    const struct command_slot *last = NULL;
    for (int i = 0; i < COMMAND_SLOTS; i++) {
        const struct command_slot *s = &drv.slots[i];
        if (s->times_written && s->value && s->value <= over && (!last || s->value > last->value)) last = s;
    }
    if (last) answer[0] = (int64_t)last->value;
    for (uint32_t i = 0; last && i < (uint32_t)f[0]; i++)
        if (last->times_written >> i & 1)
            vk.vkGetQueryPoolResults(drv.device, last->times, i, 1, 8, &answer[i + 1], 8, VK_QUERY_RESULT_64_BIT);
    reply(f[1], answer, f[0] + 1);
    return 0;
}

int do_frame_command(const int64_t *f, int64_t n) {
    (void)n;
    if (drv.op == NPKVK_OP_STAGE) return do_stage(f);
    if (drv.op == NPKVK_OP_READ_TIMES) return do_read_times(f);
    VkCommandBuffer c = now.slot->buffer;
    switch (drv.op) {
    case NPKVK_OP_BARRIERS: do_barriers(c, f); break;
    case NPKVK_OP_MEMORY_BARRIER: {
        const VkMemoryBarrier2 one = {.sType = VK_STRUCTURE_TYPE_MEMORY_BARRIER_2,
                                      .srcStageMask = (uint64_t)f[0],
                                      .srcAccessMask = (uint64_t)f[1],
                                      .dstStageMask = (uint64_t)f[2],
                                      .dstAccessMask = (uint64_t)f[3]};
        const VkDependencyInfo all = {
            .sType = VK_STRUCTURE_TYPE_DEPENDENCY_INFO, .memoryBarrierCount = 1, .pMemoryBarriers = &one};
        vk.vkCmdPipelineBarrier2(c, &all);
        break;
    }
    case NPKVK_OP_BEGIN_RENDERING: do_begin(c, f); break;
    case NPKVK_OP_END_RENDERING: vk.vkCmdEndRendering(c); break;
    case NPKVK_OP_VIEWPORT: {
        const VkViewport v = {(float)f[0], (float)f[1], (float)f[2], (float)f[3], 0.0f, 1.0f};
        const VkRect2D s = {{(int32_t)f[4], (int32_t)f[5]}, {(uint32_t)f[6], (uint32_t)f[7]}};
        vk.vkCmdSetViewport(c, 0, 1, &v);
        vk.vkCmdSetScissor(c, 0, 1, &s);
        break;
    }
    case NPKVK_OP_BIND_PIPELINE: do_pipeline(c, the(f[0])); break;
    case NPKVK_OP_PUSH_CONSTANTS: {
        const struct thing *l = layout_of(now.pipeline);
        vk.vkCmdPushConstants(c, l->l.layout, l->l.push_stages, (uint32_t)f[0], (uint32_t)f[1], f + 2);
        break;
    }
    case NPKVK_OP_PUSH_DESCRIPTORS: return do_descriptors(c, f);
    case NPKVK_OP_BIND_FRAME:
        now.frame_offset = (uint32_t)f[0];
        bind_frame_set(c);
        now.layouts[!now.pipeline->p.compute] = NULL; /* the other kind gets it when it is bound next */
        break;
    case NPKVK_OP_BIND_VERTICES: {
        const VkDeviceSize offset = (VkDeviceSize)f[2];
        vk.vkCmdBindVertexBuffers(c, (uint32_t)f[0], 1, &the(f[1])->b.buffer, &offset);
        break;
    }
    case NPKVK_OP_BIND_INDEX:
        vk.vkCmdBindIndexBuffer(c, the(f[0])->b.buffer, (VkDeviceSize)f[1],
                                f[2] == 2 ? VK_INDEX_TYPE_UINT16 : VK_INDEX_TYPE_UINT32);
        break;
    case NPKVK_OP_DRAW: vk.vkCmdDraw(c, (uint32_t)f[0], (uint32_t)f[1], (uint32_t)f[2], (uint32_t)f[3]); break;
    case NPKVK_OP_DRAW_INDEXED:
        vk.vkCmdDrawIndexed(c, (uint32_t)f[0], (uint32_t)f[1], (uint32_t)f[2], (int32_t)f[3], (uint32_t)f[4]);
        break;
    case NPKVK_OP_DISPATCH: vk.vkCmdDispatch(c, (uint32_t)f[0], (uint32_t)f[1], (uint32_t)f[2]); break;
    case NPKVK_OP_COPY_BUFFER: {
        const VkBufferCopy part = {(VkDeviceSize)f[1], (VkDeviceSize)f[3], (VkDeviceSize)f[4]};
        vk.vkCmdCopyBuffer(c, the(f[0])->b.buffer, the(f[2])->b.buffer, 1, &part);
        break;
    }
    case NPKVK_OP_COPY_TO_IMAGE:
    case NPKVK_OP_COPY_TO_PLANE: {
        const struct thing *t = the(f[3]);
        const VkBufferImageCopy part = pixels(t, drv.op == NPKVK_OP_COPY_TO_PLANE, f[1], f[2], f + 4);
        vk.vkCmdCopyBufferToImage(c, the(f[0])->b.buffer, t->i.image, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, 1, &part);
        break;
    }
    case NPKVK_OP_COPY_FROM_IMAGE:
    case NPKVK_OP_COPY_FROM_PLANE: {
        const struct thing *t = the(f[0]);
        const VkBufferImageCopy part = pixels(t, drv.op == NPKVK_OP_COPY_FROM_PLANE, f[7], f[8], f + 1);
        vk.vkCmdCopyImageToBuffer(c, t->i.image, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, the(f[6])->b.buffer, 1, &part);
        break;
    }
    case NPKVK_OP_COPY_IMAGE: {
        const struct thing *from = the(f[0]), *to = the(f[3]);
        const VkImageSubresourceLayers all = {aspect_of(from->i.format), 0, 0, 1};
        const VkImageCopy part = {all,
                                  {(int32_t)f[1], (int32_t)f[2], 0},
                                  all,
                                  {(int32_t)f[4], (int32_t)f[5], 0},
                                  {(uint32_t)f[6], (uint32_t)f[7], 1}};
        vk.vkCmdCopyImage(c, from->i.image, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, to->i.image,
                          VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, 1, &part);
        break;
    }
    case NPKVK_OP_CLEAR_IMAGE: {
        const struct thing *t = the(f[0]);
        VkClearColorValue color;
        memcpy(color.uint32, f + 1, 16);
        const VkImageSubresourceRange all = {VK_IMAGE_ASPECT_COLOR_BIT, 0, t->i.levels, 0, 1};
        vk.vkCmdClearColorImage(c, t->i.image, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, &color, 1, &all);
        break;
    }
    case NPKVK_OP_TIMESTAMP:
        if (now.slot->times) {
            vk.vkCmdWriteTimestamp2(c, VK_PIPELINE_STAGE_2_ALL_COMMANDS_BIT, now.slot->times, (uint32_t)f[0]);
            now.slot->times_written |= (uint64_t)1 << f[0];
        }
        break;
    }
    return 0;
}
