/* Windows, and images that other programs show. A window is one of the X server, which the driver knows by a connection
 * of its own; the program that started the driver has another, and never this one. With Wayland, and for a screen without
 * either, the driver makes a pool of images and hands them out as files (DMA-BUF): who shows them has to know when they
 * are finished, which the kernel can say for each of them. */
#include <errno.h>
#include <poll.h>
#include <stdio.h>
#include <sys/ioctl.h>
#include <unistd.h>
#include "npkvk_drv.h"

/* --- The X server, without a header or a library of its own to build with */

struct xcb_reply_head { /* xcb_query_extension_reply_t */
    uint8_t type, unused;
    uint16_t sequence;
    uint32_t length;
    uint8_t present, rest[3];
};
struct xcb_cookie {
    unsigned int sequence;
};
static struct {
    void *library;
    xcb_connection_t *connection;
    xcb_connection_t *(*connect)(const char *, int *);
    int (*connection_has_error)(xcb_connection_t *);
    void (*disconnect)(xcb_connection_t *);
    void *(*poll_for_event)(xcb_connection_t *);
    struct xcb_cookie (*query_extension)(xcb_connection_t *, uint16_t, const char *);
    struct xcb_reply_head *(*query_extension_reply)(xcb_connection_t *, struct xcb_cookie, void **);
} x;

static bool find_function(const char *name, void *to, size_t size) {
    void *f = dlsym(x.library, name);
    memcpy(to, &f, size);
    return f != NULL;
}
#define X_FUNCTION(name) find_function("xcb_" #name, &x.name, sizeof x.name)

/* X11 is meant when the host says which visual its windows have. */
void open_windows(void) {
    if (!drv.x11_visual || !drv.can_present_x11) {
        drv.can_present_x11 = false;
        return;
    }
    drv.can_present_x11 = false;
    x.library = dlopen("libxcb.so.1", RTLD_NOW | RTLD_LOCAL);
    if (!x.library || !X_FUNCTION(connect) || !X_FUNCTION(connection_has_error) || !X_FUNCTION(disconnect) ||
        !X_FUNCTION(poll_for_event) || !X_FUNCTION(query_extension) || !X_FUNCTION(query_extension_reply)) {
        fprintf(stderr, "npkvk: no libxcb.so.1\n");
        return;
    }
    x.connection = x.connect(NULL, NULL);
    if (x.connection_has_error(x.connection)) {
        fprintf(stderr, "npkvk: no X server at %s\n", getenv("DISPLAY") ? getenv("DISPLAY") : "(no DISPLAY)");
        x.disconnect(x.connection);
        x.connection = NULL;
        return;
    }
    /* Without DRI3 every frame goes through the connection to the X server, pixel by pixel */
    struct xcb_reply_head *r = x.query_extension_reply(x.connection, x.query_extension(x.connection, 4, "DRI3"), NULL);
    drv.present_is_copy = !r || !r->present;
    free(r);
    drv.can_present_x11 = true;
}
void close_windows(void) {
    if (x.connection) x.disconnect(x.connection);
    x.connection = NULL;
}
bool can_show(VkPhysicalDevice physical, uint32_t family) {
    return !x.connection || (vk.vkGetPhysicalDeviceXcbPresentationSupportKHR &&
                             vk.vkGetPhysicalDeviceXcbPresentationSupportKHR(physical, family, x.connection,
                                                                             drv.x11_visual));
}
/* Nobody listens to what the X server says on this connection, but it has to be taken away. */
static void hear_the_server(void) {
    for (void *e; x.connection && (e = x.poll_for_event(x.connection));) free(e);
}

/* --- Surfaces: a window or a pool, with its images */

#define NO_IMAGE UINT32_MAX

struct pool_image {
    bool used;
    int file; /* the DMA-BUF */
    VkDeviceMemory memory;
    VkSemaphore reader;  /* until whoever shows it is done with it */
    VkSemaphore painted; /* once the frame is finished */
    uint64_t value;      /* of the last frame that these were used with */
    bool given_away, waits;
};
struct surface {
    int64_t kind;
    uint32_t place, images[NPKVK_MOST_SURFACE_IMAGES], count;
    /* of a window */
    VkSurfaceKHR surface;
    VkSwapchainKHR chain;
    VkSemaphore presented[NPKVK_MOST_SURFACE_IMAGES];    /* one for each image, or it could still be waited for */
    VkSemaphore acquired[NPKVK_MOST_SURFACE_IMAGES + 1]; /* and one more than there are images for these */
    uint64_t acquired_value[NPKVK_MOST_SURFACE_IMAGES + 1];
    uint32_t acquired_index, semaphore; /* the image that is the device's now, or NO_IMAGE, and its semaphore */
    /* of a pool */
    uint64_t modifiers[64];
    uint32_t modifier_count;
    struct pool_image pool[NPKVK_MOST_POOL_IMAGES];
};
static struct {
    uint32_t count;
    VkRectLayerKHR all[NPKVK_MOST_DAMAGE];
} damage;

static VkResult make_semaphore(VkSemaphore *out, bool as_file) {
    const VkExportSemaphoreCreateInfo file = {.sType = VK_STRUCTURE_TYPE_EXPORT_SEMAPHORE_CREATE_INFO,
                                              .handleTypes = VK_EXTERNAL_SEMAPHORE_HANDLE_TYPE_SYNC_FD_BIT};
    const VkSemaphoreCreateInfo how = {.sType = VK_STRUCTURE_TYPE_SEMAPHORE_CREATE_INFO,
                                       .pNext = as_file ? &file : NULL};
    return vk.vkCreateSemaphore(drv.device, &how, NULL, out);
}

static int create_surface(const int64_t *f) {
    struct thing *t = the(f[0]);
    struct surface *s = calloc(1, sizeof *s);
    if (!s) return NPKVK_R_OUT_OF_MEMORY;
    s->kind = f[1];
    s->place = place_of(t);
    s->acquired_index = NO_IMAGE;
    VkResult r;
    if (s->kind == NPKVK_SURFACE_X11) {
        const VkXcbSurfaceCreateInfoKHR how = {.sType = VK_STRUCTURE_TYPE_XCB_SURFACE_CREATE_INFO_KHR,
                                               .connection = x.connection,
                                               .window = (xcb_window_t)f[2]};
        r = vk.vkCreateXcbSurfaceKHR(drv.instance, &how, NULL, &s->surface);
    } else {
        const VkHeadlessSurfaceCreateInfoEXT how = {.sType = VK_STRUCTURE_TYPE_HEADLESS_SURFACE_CREATE_INFO_EXT};
        r = vk.vkCreateHeadlessSurfaceEXT(drv.instance, &how, NULL, &s->surface);
    }
    VkBool32 can = VK_FALSE;
    VkSurfaceCapabilitiesKHR c = {0};
    if (!r) r = vk.vkGetPhysicalDeviceSurfaceSupportKHR(drv.physical, drv.family, s->surface, &can);
    if (!r) r = vk.vkGetPhysicalDeviceSurfaceCapabilitiesKHR(drv.physical, s->surface, &c);
    if (r || !can) {
        vk.vkDestroySurfaceKHR(drv.instance, s->surface, NULL);
        free(s);
        return r ? code_of(r) : NPKVK_R_UNSUPPORTED;
    }
    t->surface = s;
    const int64_t answer[] = {(c.supportedCompositeAlpha & VK_COMPOSITE_ALPHA_PRE_MULTIPLIED_BIT_KHR) != 0,
                              s->kind == NPKVK_SURFACE_X11 && drv.present_is_copy};
    reply(f[3], answer, 2);
    return 0;
}

/* The images of a swapchain are things like others, but go with it. */
static void forget_image(struct thing *t) {
    destroy_thing(t);
    if (t->state == LIVE) drv.live--;
    t->state = FREE;
}
static void forget_images(struct surface *s) {
    for (uint32_t i = 0; i < s->count; i++) {
        forget_image(&drv.things[s->images[i]]);
        vk.vkDestroySemaphore(drv.device, s->presented[i], NULL);
        s->presented[i] = VK_NULL_HANDLE;
    }
    for (uint32_t i = 0; s->count && i <= s->count; i++) {
        vk.vkDestroySemaphore(drv.device, s->acquired[i], NULL);
        s->acquired[i] = VK_NULL_HANDLE;
        s->acquired_value[i] = 0;
    }
    s->count = 0;
    s->acquired_index = NO_IMAGE;
}

void plan_surface_gone(const struct surface *s) {
    for (uint32_t i = 0; i < NPKVK_MOST_SURFACE_IMAGES; i++)
        if (s->kind == NPKVK_SURFACE_POOL ? i < NPKVK_MOST_POOL_IMAGES && s->pool[i].used : i < s->count)
            if (!drv.things[s->images[i]].leaving) plan_gone(&drv.things[s->images[i]]);
}

/* surface, width, height, whether the newest frame is shown, how many handles there are, reply; these */
static bool check_swapchain(const int64_t *f, int64_t n) {
    if (n < 6 || !IN(f[4], 1, NPKVK_MOST_SURFACE_IMAGES) || n != 6 + f[4]) return refuse("a swapchain with %lld fields", (long long)n);
    const struct thing *t = find(f[0], SWAPCHAIN);
    if (!t || !is_reply(f[5], 4)) return false;
    if (t->state != LIVE || t->surface->kind == NPKVK_SURFACE_POOL) return refuse("that is no window");
    if (!IN(f[1], 1, 65535) || !IN(f[2], 1, 65535) || !IN(f[3], 0, 1)) return refuse("no such window");
    plan_surface_gone(t->surface);
    for (int64_t i = 0; i < f[4]; i++) {
        struct thing *image = plan_new(f[6 + i], IMAGE);
        if (!image) return false;
        image->i.foreign = true;
    }
    return true;
}
/* The largest that is allowed, and at least one more image than the window system may keep. */
static int make_swapchain(const int64_t *f) {
    struct surface *s = the(f[0])->surface;
    VkSurfaceCapabilitiesKHR c;
    VkResult r = vk.vkGetPhysicalDeviceSurfaceCapabilitiesKHR(drv.physical, s->surface, &c);
    if (r) return code_of(r);
    VkSurfaceFormatKHR formats[64];
    uint32_t count = 64;
    r = vk.vkGetPhysicalDeviceSurfaceFormatsKHR(drv.physical, s->surface, &count, formats);
    if (r < 0) return code_of(r);
    bool found = false;
    for (uint32_t i = 0; i < count; i++)
        found |= formats[i].format == VK_FORMAT_B8G8R8A8_UNORM && formats[i].colorSpace == VK_COLOR_SPACE_SRGB_NONLINEAR_KHR;
    VkPresentModeKHR modes[16], mode = VK_PRESENT_MODE_FIFO_KHR;
    count = 16;
    r = vk.vkGetPhysicalDeviceSurfacePresentModesKHR(drv.physical, s->surface, &count, modes);
    if (r < 0) return code_of(r);
    for (uint32_t i = 0; f[3] && i < count; i++)
        if (modes[i] == VK_PRESENT_MODE_MAILBOX_KHR) mode = modes[i];
    const VkImageUsageFlags wanted =
        VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT | VK_IMAGE_USAGE_TRANSFER_DST_BIT | VK_IMAGE_USAGE_TRANSFER_SRC_BIT;
    const VkImageUsageFlags needed = VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT | VK_IMAGE_USAGE_TRANSFER_DST_BIT;
    if (!found || (c.supportedUsageFlags & needed) != needed) return NPKVK_R_UNSUPPORTED;

    VkExtent2D size = c.currentExtent;
    if (size.width == UINT32_MAX) size = (VkExtent2D){(uint32_t)f[1], (uint32_t)f[2]};
#define CLAMP(v, least, most) ((v) < (least) ? (least) : (v) > (most) ? (most) : (v))
    size.width = CLAMP(size.width, c.minImageExtent.width, c.maxImageExtent.width);
    size.height = CLAMP(size.height, c.minImageExtent.height, c.maxImageExtent.height);
    if (!size.width || !size.height) return NPKVK_R_OUT_OF_DATE; /* a window that nobody can see */
    uint32_t images = c.minImageCount + 1;
    if (c.maxImageCount && images > c.maxImageCount) images = c.maxImageCount;

    const VkFormat both[] = {VK_FORMAT_B8G8R8A8_UNORM, VK_FORMAT_B8G8R8A8_SRGB};
    const VkImageFormatListCreateInfo list = {.sType = VK_STRUCTURE_TYPE_IMAGE_FORMAT_LIST_CREATE_INFO,
                                              .viewFormatCount = 2,
                                              .pViewFormats = both};
    const VkCompositeAlphaFlagBitsKHR alpha =
        c.supportedCompositeAlpha & VK_COMPOSITE_ALPHA_PRE_MULTIPLIED_BIT_KHR ? VK_COMPOSITE_ALPHA_PRE_MULTIPLIED_BIT_KHR
        : c.supportedCompositeAlpha & VK_COMPOSITE_ALPHA_OPAQUE_BIT_KHR       ? VK_COMPOSITE_ALPHA_OPAQUE_BIT_KHR
                                                                              : VK_COMPOSITE_ALPHA_INHERIT_BIT_KHR;
    /* What was there before is not needed any more once nothing of it is on its way: neither with the GPU nor with who
     * shows it, which only an idle queue can say */
    int code = wait_for(drv.signalled);
    if (code) return code;
    r = vk.vkQueueWaitIdle(drv.queue);
    if (r) return code_of(r);
    forget_images(s);
    const VkSwapchainKHR old = s->chain;
    const VkSwapchainCreateInfoKHR how = {
        .sType = VK_STRUCTURE_TYPE_SWAPCHAIN_CREATE_INFO_KHR,
        .pNext = drv.two_format_swapchains ? &list : NULL,
        .flags = drv.two_format_swapchains ? VK_SWAPCHAIN_CREATE_MUTABLE_FORMAT_BIT_KHR : 0,
        .surface = s->surface,
        .minImageCount = images,
        .imageFormat = both[0],
        .imageColorSpace = VK_COLOR_SPACE_SRGB_NONLINEAR_KHR,
        .imageExtent = size,
        .imageArrayLayers = 1,
        .imageUsage = wanted & c.supportedUsageFlags,
        .preTransform = c.currentTransform,
        .compositeAlpha = alpha,
        .presentMode = mode,
        .clipped = VK_TRUE,
        .oldSwapchain = old};
    s->chain = VK_NULL_HANDLE;
    r = vk.vkCreateSwapchainKHR(drv.device, &how, NULL, &s->chain);
    vk.vkDestroySwapchainKHR(drv.device, old, NULL);
    if (r) return code_of(r);
    VkImage all[NPKVK_MOST_SURFACE_IMAGES];
    count = (uint32_t)f[4];
    r = vk.vkGetSwapchainImagesKHR(drv.device, s->chain, &count, all);
    if (r == VK_INCOMPLETE) {
        fprintf(stderr, "npkvk: more than %lld images for a window\n", (long long)f[4]);
        return NPKVK_R_UNSUPPORTED;
    }
    s->count = r ? 0 : count;
    for (uint32_t i = 0; i < s->count; i++) s->images[i] = place_of(the(f[6 + i]));
    for (uint32_t i = 0; !r && i <= count; i++) r = make_semaphore(&s->acquired[i], false);
    for (uint32_t i = 0; !r && i < count; i++) {
        struct thing *t = the(f[6 + i]);
        t->i.image = all[i];
        t->i.format = both[0];
        t->i.second_format = drv.two_format_swapchains ? both[1] : 0;
        t->i.width = size.width;
        t->i.height = size.height;
        t->i.levels = 1;
        t->i.usage = how.imageUsage;
        r = make_views(t);
        if (!r) r = make_semaphore(&s->presented[i], false);
    }
    if (r) {
        forget_images(s);
        return code_of(r);
    }
    /* Handles that weren't needed are nobody's again */
    for (int64_t i = count; i < f[4]; i++) the(f[6 + i])->state = FREE;
    const int64_t answer[] = {count, size.width, size.height, drv.two_format_swapchains ? both[1] : 0};
    reply(f[5], answer, 4);
    return 0;
}

static int wait_for_reader(struct pool_image *p);

/* surface, which image of a pool, reply */
static int acquire(const int64_t *f) {
    struct surface *s = the(f[0])->surface;
    if (s->kind == NPKVK_SURFACE_POOL) {
        int code = wait_for_reader(&s->pool[f[1]]);
        if (code) return code;
        s->acquired_index = (uint32_t)f[1];
        const int64_t answer[] = {f[1], 0};
        reply(f[2], answer, 2);
        return 0;
    }
    hear_the_server();
    /* A semaphore is free again once the frame that waited for it is over */
    uint32_t best = 0;
    for (uint32_t i = 1; i <= s->count; i++)
        if (s->acquired_value[i] < s->acquired_value[best]) best = i;
    int code = wait_for(s->acquired_value[best]);
    if (code) return code;
    uint32_t index = 0;
    VkResult r = vk.vkAcquireNextImageKHR(drv.device, s->chain, drv.gpu_wait_ns, s->acquired[best], VK_NULL_HANDLE,
                                          &index);
    if (r && r != VK_SUBOPTIMAL_KHR) return code_of(r);
    s->acquired_index = index;
    s->semaphore = best;
    const int64_t answer[] = {index, r == VK_SUBOPTIMAL_KHR};
    reply(f[2], answer, 2);
    return 0;
}

/* --- Pools */

/* include/uapi/linux/dma-buf.h, which old systems don't have as a whole */
struct sync_file {
    uint32_t flags;
    int32_t file;
};
#define DMA_BUF_WRITES 2u
#define DMA_BUF_EXPORT_SYNC_FILE _IOWR('b', 2, struct sync_file)
#define DMA_BUF_IMPORT_SYNC_FILE _IOW('b', 3, struct sync_file)

#define POOL_FORMAT VK_FORMAT_B8G8R8A8_UNORM
#define POOL_USAGE                                                                                                     \
    (VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT | VK_IMAGE_USAGE_TRANSFER_SRC_BIT | VK_IMAGE_USAGE_TRANSFER_DST_BIT |          \
     VK_IMAGE_USAGE_SAMPLED_BIT)

/* How many planes an image with this modifier has, or 0 when none can be made that is drawn to, copied and sampled. */
static uint32_t planes_of(uint64_t modifier) {
    VkDrmFormatModifierPropertiesEXT modifiers[256];
    VkDrmFormatModifierPropertiesListEXT all = {.sType = VK_STRUCTURE_TYPE_DRM_FORMAT_MODIFIER_PROPERTIES_LIST_EXT,
                                                .drmFormatModifierCount = 256,
                                                .pDrmFormatModifierProperties = modifiers};
    VkFormatProperties2 of_format = {.sType = VK_STRUCTURE_TYPE_FORMAT_PROPERTIES_2, .pNext = &all};
    vk.vkGetPhysicalDeviceFormatProperties2(drv.physical, POOL_FORMAT, &of_format);
    const VkFormatFeatureFlags needed = VK_FORMAT_FEATURE_COLOR_ATTACHMENT_BLEND_BIT | VK_FORMAT_FEATURE_SAMPLED_IMAGE_BIT |
                                        VK_FORMAT_FEATURE_TRANSFER_SRC_BIT | VK_FORMAT_FEATURE_TRANSFER_DST_BIT;
    for (uint32_t i = 0; i < all.drmFormatModifierCount; i++)
        if (modifiers[i].drmFormatModifier == modifier &&
            (modifiers[i].drmFormatModifierTilingFeatures & needed) == needed && modifiers[i].drmFormatModifierPlaneCount <= 4)
            return modifiers[i].drmFormatModifierPlaneCount;
    return 0;
}

/* Whether images with this modifier can be made, drawn to, and handed out. Not every device looks at the modifier when
 * it is asked for images with it. */
static bool modifier_is_good(uint64_t modifier, bool two_formats) {
    if (!planes_of(modifier)) return false;
    const VkFormat both[] = {POOL_FORMAT, VK_FORMAT_B8G8R8A8_SRGB};
    const VkImageFormatListCreateInfo list = {.sType = VK_STRUCTURE_TYPE_IMAGE_FORMAT_LIST_CREATE_INFO,
                                              .viewFormatCount = 2,
                                              .pViewFormats = both};
    const VkPhysicalDeviceExternalImageFormatInfo outside = {
        .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_EXTERNAL_IMAGE_FORMAT_INFO,
        .pNext = two_formats ? &list : NULL,
        .handleType = VK_EXTERNAL_MEMORY_HANDLE_TYPE_DMA_BUF_BIT_EXT};
    const VkPhysicalDeviceImageDrmFormatModifierInfoEXT which = {
        .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_IMAGE_DRM_FORMAT_MODIFIER_INFO_EXT,
        .pNext = &outside,
        .drmFormatModifier = modifier};
    const VkPhysicalDeviceImageFormatInfo2 asked = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_IMAGE_FORMAT_INFO_2,
                                                    .pNext = &which,
                                                    .format = POOL_FORMAT,
                                                    .type = VK_IMAGE_TYPE_2D,
                                                    .tiling = VK_IMAGE_TILING_DRM_FORMAT_MODIFIER_EXT,
                                                    .usage = POOL_USAGE,
                                                    .flags = two_formats ? VK_IMAGE_CREATE_MUTABLE_FORMAT_BIT : 0};
    VkExternalImageFormatProperties file = {.sType = VK_STRUCTURE_TYPE_EXTERNAL_IMAGE_FORMAT_PROPERTIES};
    VkImageFormatProperties2 can = {.sType = VK_STRUCTURE_TYPE_IMAGE_FORMAT_PROPERTIES_2, .pNext = &file};
    return !vk.vkGetPhysicalDeviceImageFormatProperties2(drv.physical, &asked, &can) &&
           (file.externalMemoryProperties.externalMemoryFeatures & VK_EXTERNAL_MEMORY_FEATURE_EXPORTABLE_BIT);
}

/* handle, how many modifiers, reply; these */
static bool check_pool(const int64_t *f, int64_t n) {
    if (n < 3 || !IN(f[1], 1, 64) || n != 3 + f[1]) return refuse("a pool with %lld fields", (long long)n);
    if (!drv.can_export_dmabuf) return refuse("no images for others here");
    return is_reply(f[2], 1) && plan_new(f[0], SWAPCHAIN);
}
static int create_pool(const int64_t *f) {
    struct surface *s = calloc(1, sizeof *s);
    if (!s) return NPKVK_R_OUT_OF_MEMORY;
    s->kind = NPKVK_SURFACE_POOL;
    s->place = place_of(the(f[0]));
    s->acquired_index = NO_IMAGE;
    for (int64_t i = 0; i < f[1]; i++) {
        const uint64_t modifier = (uint64_t)f[3 + i];
        /* Two devices can only be trusted to agree on rows of pixels one behind the other */
        if (drv.display_dev && !drv.same_device && modifier) continue;
        if (modifier_is_good(modifier, true)) s->modifiers[s->modifier_count++] = modifier;
    }
    const int64_t answer = s->modifier_count;
    if (!answer) {
        free(s);
        return NPKVK_R_UNSUPPORTED;
    }
    the(f[0])->surface = s;
    reply(f[2], &answer, 1);
    return 0;
}

/* pool, number, handle of the image, width, height, a second format or 0, reply */
static bool check_pool_image(const int64_t *f) {
    const struct thing *t = find(f[0], SWAPCHAIN);
    if (!t || !is_reply(f[6], 11)) return false;
    if (t->state != LIVE || t->surface->kind != NPKVK_SURFACE_POOL) return refuse("that is no pool");
    if (!IN(f[1], 0, NPKVK_MOST_POOL_IMAGES - 1) || t->surface->pool[f[1]].used)
        return refuse("no place %lld in the pool", (long long)f[1]);
    if (!IN(f[3], 1, drv.limits.maxImageDimension2D) || !IN(f[4], 1, drv.limits.maxImageDimension2D) ||
        (f[5] && f[5] != VK_FORMAT_B8G8R8A8_SRGB))
        return refuse("no image of %lld by %lld", (long long)f[3], (long long)f[4]);
    struct thing *image = plan_new(f[2], IMAGE);
    if (!image) return false;
    image->i.pool = place_of(t) + 1;
    image->i.foreign = true;
    image->i.format = POOL_FORMAT;
    image->i.second_format = (uint32_t)f[5];
    image->i.width = (uint32_t)f[3];
    image->i.height = (uint32_t)f[4];
    image->i.levels = 1;
    image->i.usage = POOL_USAGE;
    return true;
}
static int make_pool_image(const int64_t *f) {
    struct surface *s = the(f[0])->surface;
    struct pool_image *p = &s->pool[f[1]];
    struct thing *t = the(f[2]);
    *p = (struct pool_image){.used = true, .file = -1};
    s->images[f[1]] = place_of(t);
    const VkFormat both[] = {POOL_FORMAT, (VkFormat)t->i.second_format};
    const VkImageFormatListCreateInfo list = {.sType = VK_STRUCTURE_TYPE_IMAGE_FORMAT_LIST_CREATE_INFO,
                                              .viewFormatCount = 2,
                                              .pViewFormats = both};
    const VkExternalMemoryImageCreateInfo outside = {.sType = VK_STRUCTURE_TYPE_EXTERNAL_MEMORY_IMAGE_CREATE_INFO,
                                                     .pNext = t->i.second_format ? &list : NULL,
                                                     .handleTypes = VK_EXTERNAL_MEMORY_HANDLE_TYPE_DMA_BUF_BIT_EXT};
    const VkImageDrmFormatModifierListCreateInfoEXT which = {
        .sType = VK_STRUCTURE_TYPE_IMAGE_DRM_FORMAT_MODIFIER_LIST_CREATE_INFO_EXT,
        .pNext = &outside,
        .drmFormatModifierCount = s->modifier_count,
        .pDrmFormatModifiers = s->modifiers};
    const VkImageCreateInfo how = {.sType = VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO,
                                   .pNext = &which,
                                   .flags = t->i.second_format ? VK_IMAGE_CREATE_MUTABLE_FORMAT_BIT : 0,
                                   .imageType = VK_IMAGE_TYPE_2D,
                                   .format = POOL_FORMAT,
                                   .extent = {t->i.width, t->i.height, 1},
                                   .mipLevels = 1,
                                   .arrayLayers = 1,
                                   .samples = VK_SAMPLE_COUNT_1_BIT,
                                   .tiling = VK_IMAGE_TILING_DRM_FORMAT_MODIFIER_EXT,
                                   .usage = POOL_USAGE};
    VkResult r = vk.vkCreateImage(drv.device, &how, NULL, &t->i.image);
    if (r) {
        p->used = false;
        return code_of(r);
    }
    VkMemoryRequirements2 needs = {.sType = VK_STRUCTURE_TYPE_MEMORY_REQUIREMENTS_2};
    const VkImageMemoryRequirementsInfo2 of = {.sType = VK_STRUCTURE_TYPE_IMAGE_MEMORY_REQUIREMENTS_INFO_2,
                                               .image = t->i.image};
    vk.vkGetImageMemoryRequirements2(drv.device, &of, &needs);
    const VkMemoryRequirements *m = &needs.memoryRequirements;
    uint32_t type = UINT32_MAX;
    for (uint32_t i = drv.memory.memoryTypeCount; i-- > 0;)
        if ((m->memoryTypeBits >> i & 1) &&
            (type == UINT32_MAX || (drv.memory.memoryTypes[i].propertyFlags & VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT)))
            type = i;
    const VkMemoryDedicatedAllocateInfo own = {.sType = VK_STRUCTURE_TYPE_MEMORY_DEDICATED_ALLOCATE_INFO,
                                               .image = t->i.image};
    const VkExportMemoryAllocateInfo file = {.sType = VK_STRUCTURE_TYPE_EXPORT_MEMORY_ALLOCATE_INFO,
                                             .pNext = &own,
                                             .handleTypes = VK_EXTERNAL_MEMORY_HANDLE_TYPE_DMA_BUF_BIT_EXT};
    const VkMemoryAllocateInfo memory = {.sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO,
                                         .pNext = &file,
                                         .allocationSize = m->size,
                                         .memoryTypeIndex = type};
    r = type == UINT32_MAX ? VK_ERROR_FEATURE_NOT_PRESENT : vk.vkAllocateMemory(drv.device, &memory, NULL, &p->memory);
    const VkBindImageMemoryInfo bind = {.sType = VK_STRUCTURE_TYPE_BIND_IMAGE_MEMORY_INFO,
                                        .image = t->i.image,
                                        .memory = p->memory};
    if (!r) r = vk.vkBindImageMemory2(drv.device, 1, &bind);
    if (!r) r = make_views(t);
    const VkMemoryGetFdInfoKHR get = {.sType = VK_STRUCTURE_TYPE_MEMORY_GET_FD_INFO_KHR,
                                      .memory = p->memory,
                                      .handleType = VK_EXTERNAL_MEMORY_HANDLE_TYPE_DMA_BUF_BIT_EXT};
    if (!r) r = vk.vkGetMemoryFdKHR(drv.device, &get, &p->file);
    VkImageDrmFormatModifierPropertiesEXT chosen = {
        .sType = VK_STRUCTURE_TYPE_IMAGE_DRM_FORMAT_MODIFIER_PROPERTIES_EXT};
    if (!r) r = vk.vkGetImageDrmFormatModifierPropertiesEXT(drv.device, t->i.image, &chosen);
    if (!r) r = make_semaphore(&p->reader, false);
    if (!r && drv.implicit_sync) r = make_semaphore(&p->painted, true);
    if (r) {
        destroy_thing(t);
        return code_of(r);
    }
    const uint32_t planes = planes_of(chosen.drmFormatModifier);
    int64_t answer[11] = {(int64_t)chosen.drmFormatModifier, (int64_t)m->size, planes};
    static const VkImageAspectFlagBits PLANE[] = {
        VK_IMAGE_ASPECT_MEMORY_PLANE_0_BIT_EXT, VK_IMAGE_ASPECT_MEMORY_PLANE_1_BIT_EXT,
        VK_IMAGE_ASPECT_MEMORY_PLANE_2_BIT_EXT, VK_IMAGE_ASPECT_MEMORY_PLANE_3_BIT_EXT};
    for (uint32_t i = 0; i < planes; i++) {
        const VkImageSubresource which_one = {PLANE[i], 0, 0};
        VkSubresourceLayout l;
        vk.vkGetImageSubresourceLayout(drv.device, t->i.image, &which_one, &l);
        answer[3 + i] = (int64_t)l.offset;
        answer[7 + i] = (int64_t)l.rowPitch;
    }
    reply(f[6], answer, 11);
    drv.files_after[drv.file_count++] = p->file;
    return 0;
}
void forget_pool_image(struct thing *t) {
    struct surface *s = drv.things[t->i.pool - 1].surface;
    for (int i = 0; i < NPKVK_MOST_POOL_IMAGES; i++) {
        struct pool_image *p = &s->pool[i];
        if (!p->used || s->images[i] != place_of(t)) continue;
        if (s->acquired_index == (uint32_t)i) s->acquired_index = NO_IMAGE;
        wait_for(p->value); /* shown, but maybe never looked at by anybody who would have waited */
        vk.vkDestroySemaphore(drv.device, p->reader, NULL);
        vk.vkDestroySemaphore(drv.device, p->painted, NULL);
        vk.vkDestroyImage(drv.device, t->i.image, NULL);
        vk.vkFreeMemory(drv.device, p->memory, NULL);
        if (p->file >= 0) close(p->file);
        *p = (struct pool_image){.file = -1};
        return;
    }
}

/* --- A frame that is shown */

struct surface *surface_for(int64_t handle, int64_t index) {
    const struct thing *t = find(handle, SWAPCHAIN);
    if (!t) return NULL;
    struct surface *s = t->surface;
    if (s->acquired_index != NO_IMAGE && index == s->acquired_index) return s;
    refuse("image %lld is not there to be drawn to", (long long)index);
    return NULL;
}

/* An image that another program had comes back: its fences say when that has finished reading it. Where the kernel can't
 * give them, the driver waits itself. */
static int wait_for_reader(struct pool_image *p) {
    p->waits = false;
    int code = wait_for(p->value); /* its semaphores were those of that frame */
    if (code || !p->given_away) return code;
    struct sync_file s = {.flags = DMA_BUF_WRITES, .file = -1};
    if (drv.implicit_sync && !ioctl(p->file, DMA_BUF_EXPORT_SYNC_FILE, &s)) {
        const VkImportSemaphoreFdInfoKHR how = {.sType = VK_STRUCTURE_TYPE_IMPORT_SEMAPHORE_FD_INFO_KHR,
                                                .semaphore = p->reader,
                                                .flags = VK_SEMAPHORE_IMPORT_TEMPORARY_BIT,
                                                .handleType = VK_EXTERNAL_SEMAPHORE_HANDLE_TYPE_SYNC_FD_BIT,
                                                .fd = s.file};
        if (!vk.vkImportSemaphoreFdKHR(drv.device, &how)) {
            p->waits = true;
            return 0;
        }
        close(s.file);
    }
    struct pollfd one = {.fd = p->file, .events = POLLOUT};
    return poll(&one, 1, (int)(drv.gpu_wait_ns / 1000000)) == 0 ? NPKVK_R_TIMEOUT : 0;
}
/* An image goes to another program and comes back: for Vulkan that is another owner. It is in the layout GENERAL then. */
static void change_owner(const struct surface *s, uint32_t index, bool comes_back) {
    if (!drv.foreign_queues) return;
    const VkImageMemoryBarrier2 one = {
        .sType = VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER_2,
        .srcStageMask = comes_back ? VK_PIPELINE_STAGE_2_NONE : VK_PIPELINE_STAGE_2_ALL_COMMANDS_BIT,
        .srcAccessMask = comes_back ? 0 : VK_ACCESS_2_MEMORY_WRITE_BIT,
        .dstStageMask = comes_back ? VK_PIPELINE_STAGE_2_ALL_COMMANDS_BIT : VK_PIPELINE_STAGE_2_NONE,
        .dstAccessMask = comes_back ? VK_ACCESS_2_MEMORY_READ_BIT | VK_ACCESS_2_MEMORY_WRITE_BIT : 0,
        .oldLayout = VK_IMAGE_LAYOUT_GENERAL,
        .newLayout = VK_IMAGE_LAYOUT_GENERAL,
        .srcQueueFamilyIndex = comes_back ? VK_QUEUE_FAMILY_FOREIGN_EXT : drv.family,
        .dstQueueFamilyIndex = comes_back ? drv.family : VK_QUEUE_FAMILY_FOREIGN_EXT,
        .image = drv.things[s->images[index]].i.image,
        .subresourceRange = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1}};
    const VkDependencyInfo all = {
        .sType = VK_STRUCTURE_TYPE_DEPENDENCY_INFO, .imageMemoryBarrierCount = 1, .pImageMemoryBarriers = &one};
    vk.vkCmdPipelineBarrier2(frame_commands(), &all);
}
void take_image(struct surface *s, uint32_t index) {
    damage.count = 0;
    if (s->kind == NPKVK_SURFACE_POOL && s->pool[index].given_away) change_owner(s, index, true);
}
void give_image(struct surface *s, uint32_t index) {
    if (s->kind == NPKVK_SURFACE_POOL) change_owner(s, index, false);
}

/* What the commands wait for, and what says that they are over. */
VkSemaphore *frame_semaphores(struct surface *s, uint32_t index) {
    static VkSemaphore two[2];
    if (s->kind == NPKVK_SURFACE_POOL) {
        two[0] = s->pool[index].waits ? s->pool[index].reader : VK_NULL_HANDLE;
        two[1] = s->pool[index].painted;
    } else {
        two[0] = s->acquired[s->semaphore];
        two[1] = s->presented[index];
    }
    return two;
}

static int show_pool_image(struct pool_image *p, uint64_t value) {
    p->given_away = true;
    p->value = value;
    if (p->painted) {
        const VkSemaphoreGetFdInfoKHR get = {.sType = VK_STRUCTURE_TYPE_SEMAPHORE_GET_FD_INFO_KHR,
                                             .semaphore = p->painted,
                                             .handleType = VK_EXTERNAL_SEMAPHORE_HANDLE_TYPE_SYNC_FD_BIT};
        struct sync_file s = {.flags = DMA_BUF_WRITES, .file = -1};
        VkResult r = vk.vkGetSemaphoreFdKHR(drv.device, &get, &s.file);
        if (r) return code_of(r);
        if (s.file < 0) return 0; /* it is over already */
        r = ioctl(p->file, DMA_BUF_IMPORT_SYNC_FILE, &s) ? VK_ERROR_UNKNOWN : VK_SUCCESS;
        close(s.file);
        if (!r) return 0;
    }
    /* Nobody could tell when it is finished: so it has to be */
    return wait_for(value);
}

int show(struct surface *s, uint32_t index, uint64_t value) {
    s->acquired_index = NO_IMAGE;
    if (s->kind == NPKVK_SURFACE_POOL) return show_pool_image(&s->pool[index], value);
    hear_the_server();
    s->acquired_value[s->semaphore] = value;
    const VkPresentRegionKHR changed = {.rectangleCount = damage.count, .pRectangles = damage.all};
    const VkPresentRegionsKHR regions = {
        .sType = VK_STRUCTURE_TYPE_PRESENT_REGIONS_KHR, .swapchainCount = 1, .pRegions = &changed};
    const VkPresentInfoKHR how = {.sType = VK_STRUCTURE_TYPE_PRESENT_INFO_KHR,
                                  .pNext = damage.count && drv.incremental_present ? &regions : NULL,
                                  .waitSemaphoreCount = 1,
                                  .pWaitSemaphores = &s->presented[index],
                                  .swapchainCount = 1,
                                  .pSwapchains = &s->chain,
                                  .pImageIndices = &index};
    return code_of(vk.vkQueuePresentKHR(drv.queue, &how));
}

void destroy_surface(struct surface *s) {
    if (!s) return;
    if (s->kind == NPKVK_SURFACE_POOL) {
        for (int i = 0; i < NPKVK_MOST_POOL_IMAGES; i++)
            if (s->pool[i].used) forget_image(&drv.things[s->images[i]]);
    } else {
        vk.vkQueueWaitIdle(drv.queue);
        forget_images(s);
        vk.vkDestroySwapchainKHR(drv.device, s->chain, NULL);
        vk.vkDestroySurfaceKHR(drv.instance, s->surface, NULL);
        hear_the_server();
    }
    free(s);
}

/* --- Commands */

static bool has_fields(int64_t n, int64_t wanted) {
    return n == wanted || refuse("%lld fields instead of %lld", (long long)n, (long long)wanted);
}
bool check_surface_command(const int64_t *f, int64_t n) {
    const struct thing *t;
    switch (drv.op) {
    case NPKVK_OP_CREATE_SURFACE:
        if (!has_fields(n, 4) || !is_reply(f[3], 2)) return false;
        if (!(f[1] == NPKVK_SURFACE_X11 ? drv.can_present_x11 && IN(f[2], 1, UINT32_MAX)
                                        : f[1] == NPKVK_SURFACE_HEADLESS && drv.headless_surface))
            return refuse("no such surface here");
        return plan_new(f[0], SWAPCHAIN) != NULL;
    case NPKVK_OP_MAKE_SWAPCHAIN: return check_swapchain(f, n);
    case NPKVK_OP_ACQUIRE:
        if (!has_fields(n, 3) || !(t = find(f[0], SWAPCHAIN)) || !is_reply(f[2], 2)) return false;
        if (t->state != LIVE ||
            (t->surface->kind == NPKVK_SURFACE_POOL
                 ? !IN(f[1], 0, NPKVK_MOST_POOL_IMAGES - 1) || !t->surface->pool[f[1]].used || drv.things[t->surface->images[f[1]]].leaving
                 : !t->surface->chain || f[1] != -1))
            return refuse("that has no such image");
        return t->surface->acquired_index == NO_IMAGE || refuse("an image of it is taken already");
    case NPKVK_OP_DAMAGE:
        if (n < 1 || !IN(f[0], 0, NPKVK_MOST_DAMAGE) || n != 1 + 4 * f[0])
            return refuse("damage with %lld fields", (long long)n);
        for (int64_t i = 1; i < n; i++)
            if (!IN(f[i], 0, 65535)) return refuse("no such rectangle");
        return true;
    case NPKVK_OP_CREATE_POOL: return check_pool(f, n);
    case NPKVK_OP_POOL_IMAGE: return has_fields(n, 7) && check_pool_image(f);
    default: return refuse("no such command");
    }
}
int do_surface_command(const int64_t *f, int64_t n) {
    (void)n;
    switch (drv.op) {
    case NPKVK_OP_CREATE_SURFACE: return create_surface(f);
    case NPKVK_OP_MAKE_SWAPCHAIN: return make_swapchain(f);
    case NPKVK_OP_ACQUIRE: return acquire(f);
    case NPKVK_OP_DAMAGE:
        damage.count = (uint32_t)f[0];
        for (int64_t i = 0; i < f[0]; i++, f += 4)
            damage.all[i] = (VkRectLayerKHR){{(int32_t)f[1], (int32_t)f[2]}, {(uint32_t)f[3], (uint32_t)f[4]}, 0};
        return 0;
    case NPKVK_OP_CREATE_POOL: return create_pool(f);
    case NPKVK_OP_POOL_IMAGE: return make_pool_image(f);
    }
    return NPKVK_R_OTHER;
}
