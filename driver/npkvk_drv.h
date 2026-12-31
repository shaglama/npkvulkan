/* What the parts of the driver share. The driver is a process of its own that has no secrets and may die at any time:
 * Nitpick's bridge starts it, watches it and kills it. It still looks at everything it is told before it does any of
 * it, because a mistake is easier to find in a refusal than in a crash.
 *
 *   npkvk_drv.c     the requests, the environment, and calls of many commands: first all are looked at, then done
 *   npkvk_device.c  the instance and the device, and what they can do
 *   npkvk_things.c  buffers, images, memory, samplers, layouts, pipelines
 *   npkvk_frame.c   what is drawn, copied and computed
 *   npkvk_wsi.c     windows, and images that other programs show
 */
#ifndef NPKVK_DRV_H
#define NPKVK_DRV_H

#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include "vk_dispatch_min.h"
#include "npkvk_wire_abi.h"

#define MOST_THINGS 65536
#define COMMAND_SLOTS 8 /* calls whose commands the GPU may still be busy with */

enum kind { NOTHING, BUFFER, IMAGE, SAMPLER, LAYOUT, PIPELINE, SWAPCHAIN, MEMORY, SESSION }; /* as in handles.npk */
enum state { FREE, PLANNED, LIVE };

/* A place in the table of things. While a call is looked at, things that it makes are PLANNED and those that it
 * destroys are `leaving`, so that each command sees what those before it will have done. */
struct thing {
    uint32_t gen;
    uint8_t kind, state;
    bool leaving;
    uint32_t users; /* of memory and layouts: what needs them */
    uint32_t owner; /* the memory or layout that this needs, plus 1, or 0 */
    uint64_t offset, size;
    union {
        struct {
            VkBuffer buffer;
            uint32_t usage;
        } b;
        struct {
            VkImage image;
            VkImageView whole, target, second; /* all levels; the first one; that in the second format */
            VkImageView planes[2];             /* of an image that has two instead */
            struct {
                uint32_t sampler; /* its place, plus 1 */
                VkImageView view;
            } converted[4]; /* as the samplers with a matrix see it */
            uint32_t format, second_format, width, height, levels, usage;
            bool foreign; /* of a swapchain, which destroys it */
            uint32_t pool; /* the pool that it is of, plus 1, or 0 */
        } i;
        struct {
            VkDeviceMemory memory;
            uint8_t *at; /* where it is mapped, or NULL */
            uint32_t type;
        } m;
        struct {
            VkSampler sampler;
            VkSamplerYcbcrConversion conversion;
            uint32_t format; /* of the images that it is for, when it has one */
        } s;
        struct {
            VkPipelineLayout layout;
            VkDescriptorSetLayout pushed;
            uint32_t push_bytes, push_stages, bindings; /* a bit for each binding that has to be pushed */
            bool table;
            uint8_t types[NPKVK_MOST_PUSHED];
        } l;
        struct {
            VkPipeline pipeline;
            bool compute;
            uint32_t vertex_buffers; /* a bit for each that it reads */
            uint32_t depth_format, color_count, color_formats[NPKVK_MOST_COLORS];
        } p;
        struct surface *surface;
    };
};

/* The commands of one call, until the GPU is done with them. */
struct command_slot {
    VkCommandPool pool;
    VkCommandBuffer buffer;
    VkQueryPool times;
    uint64_t value;         /* of the timeline, once these are over */
    uint64_t times_written; /* a bit for each */
};

struct driver {
    uint8_t *shared; /* behind the ring: NPKVK_SHM_BYTES */

    VkInstance instance;
    VkDebugUtilsMessengerEXT messenger;
    VkPhysicalDevice physical;
    VkDevice device;
    uint32_t api; /* of the device, and not more than the host asked for */
    uint32_t family;
    VkQueue queue;

    VkPhysicalDeviceMemoryProperties memory;
    VkPhysicalDeviceLimits limits;
    uint64_t most_buffer_bytes;
    uint32_t table_room, timestamp_bits;
    bool robust_alone; /* a pipeline can be robust without all others being it */
    bool cpu_device, host_image_copy, maintenance5, dual_source, device_fault, demote, pipeline_robustness, ycbcr,
        can_present_x11, can_export_dmabuf, same_device, implicit_sync, present_is_copy, headless_surface,
        validation, two_format_swapchains, incremental_present, foreign_queues;

    VkSemaphore timeline;
    uint64_t signalled; /* the last value that a call has said it will reach */
    struct command_slot slots[COMMAND_SLOTS];

    VkDescriptorPool descriptors;
    VkDescriptorSetLayout frame_layout, table_layout, empty_layout;
    VkDescriptorSet frame_set, table_set;
    bool has_frame_numbers;
    uint64_t frame_room; /* how far on they can begin */
    VkPipelineCache cache;
    struct thing *things;

    uint64_t gpu_wait_ns, display_dev;
    uint32_t x11_visual, seed;

    uint64_t errors, warnings, pipelines_made, sets_made, batch_ns, memories, live;
    int64_t lost; /* the device is gone */
    int files_after[4]; /* for the host, behind the answer of this call */
    int file_count;

    /* the call that is looked at or done */
    const int64_t *words;
    int64_t at;          /* the number of the command */
    uint32_t op;         /* and what it is */
    bool refused;
#ifdef NPKVK_FAULT_INJECT
    int64_t spoil_word, spoil_with; /* -1 for none */
    int64_t return_instead;         /* 0 for none */
#endif
};
extern struct driver drv;

/* --- npkvk_drv.c */

/* Says why a command can't be done, for the end of the driver's stderr that the host can read. Always false. */
bool refuse(const char *format, ...) __attribute__((format(printf, 1, 2)));
/* A result of Vulkan as the wire has it: 0, or one of NPKVK_R_*. */
int code_of(VkResult r);
uint64_t now_ns(void);
/* The handle of something of this kind that is there and isn't about to go; else says so and gives NULL. */
struct thing *find(int64_t handle, enum kind kind);
struct thing *find_any(int64_t handle);
uint32_t place_of(const struct thing *t);
/* The same when a command is done: all has been looked at by then, and what goes later in this call is still there. */
static inline struct thing *the(int64_t handle) { return &drv.things[(uint32_t)handle % MOST_THINGS]; }
/* What a command will do to the table, in the order in which it will do it. */
struct thing *plan_new(int64_t handle, enum kind kind);
void plan_owner(struct thing *t, struct thing *owner);
void plan_gone(struct thing *t);
/* Ranges that the host names. */
bool is_reply(int64_t at, int64_t words);
bool is_staged(int64_t at, int64_t bytes);
void reply(int64_t at, const int64_t *words, int64_t count);
/* A descriptor for the host, behind the answer of this call. */
int send_descriptor(int file);

/* --- npkvk_device.c */

int open_device(uint32_t api);
void close_device(void);
void write_caps(int64_t at);
void tell_of_fault(void);

/* --- npkvk_things.c */

bool make_common_things(void);
VkResult make_views(struct thing *image);
bool check_thing_command(const int64_t *f, int64_t n);
int do_thing_command(const int64_t *f, int64_t n);
void destroy_thing(struct thing *t);
/* The bytes of a pixel, or 0 for a format that the wire has no use for. */
uint32_t pixel_bytes(uint32_t format);
VkImageAspectFlags aspect_of(uint32_t format);
/* The format of one of the two planes of such an image, or 0. */
uint32_t plane_format(uint32_t format, int64_t plane);
VkImageView converted_view(struct thing *image, const struct thing *sampler);
/* Where a part of a buffer is mapped, or NULL. */
uint8_t *mapped(const struct thing *buffer);
int flush_part(const struct thing *buffer, uint64_t offset, uint64_t bytes, bool from_gpu);

/* --- npkvk_frame.c */

void begin_check(void);
bool check_frame_command(const int64_t *f, int64_t n);
bool end_check(void);
/* A command buffer that is free, or a code when the GPU is too far behind. */
int begin_frame_commands(void);
int do_frame_command(const int64_t *f, int64_t n);
int submit_frame_commands(uint64_t value, VkSemaphore wait, VkSemaphore signal);
VkCommandBuffer frame_commands(void);
uint64_t completed(void);
int wait_for(uint64_t value);

/* --- npkvk_wsi.c */

struct surface;
/* The X server, if there is one. A device has to be able to show pictures in a window with the visual of the host. */
void open_windows(void);
void close_windows(void);
bool can_show(VkPhysicalDevice physical, uint32_t family);
bool check_surface_command(const int64_t *f, int64_t n);
int do_surface_command(const int64_t *f, int64_t n);
/* A frame that is shown: whether this image is there to be drawn to; what comes before it, and the commands that make
 * the image the device's own and give it away again; the semaphores that they wait for and that say that they are over;
 * and showing it. */
struct surface *surface_for(int64_t handle, int64_t index);
void take_image(struct surface *s, uint32_t index);
void give_image(struct surface *s, uint32_t index);
VkSemaphore *frame_semaphores(struct surface *s, uint32_t index);
int show(struct surface *s, uint32_t index, uint64_t value);
void destroy_surface(struct surface *s);
void forget_pool_image(struct thing *image);
/* Its images go with it. */
void plan_surface_gone(const struct surface *s);

static inline float float_of(int64_t word) {
    uint32_t bits = (uint32_t)word;
    float f;
    memcpy(&f, &bits, sizeof f);
    return f;
}
#define IN(v, least, most) ((v) >= (least) && (v) <= (most))
static inline bool has_fields(int64_t n, int64_t wanted) {
    return n == wanted || refuse("%lld fields instead of %lld", (long long)n, (long long)wanted);
}

#endif
