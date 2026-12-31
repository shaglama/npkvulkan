/* The driver's requests. See npkvk_drv.h for the parts of it. */
#include <npkdrv.h>
#include <signal.h>
#include <stdarg.h>
#include <sys/resource.h>
#include <time.h>
#include "npkvk_drv.h"

struct driver drv;
struct vk_functions vk;

static npkdrv bridge;

/* As Nitpick's compiler spells them in the interface, which both sides must have the same of (D-179). */
static const char *const INTERFACE[] = {
    "vkdrv_handshake_caps=int64(int64,uint8[],int64)",
    "vkdrv_submit_batch=int64(uint8[],int64)",
    "vkdrv_poll_timeline=int64(int64)",
    "vkdrv_present_frame=int64(int64,int64,uint8[],int64)",
    NULL,
};

uint64_t now_ns(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (uint64_t)t.tv_sec * 1000000000u + (uint64_t)t.tv_nsec;
}

bool refuse(const char *format, ...) {
    if (!drv.refused) {
        va_list rest;
        va_start(rest, format);
        fprintf(stderr, "npkvk: command %lld (0x%04x) is refused: ", (long long)drv.at, drv.op);
        vfprintf(stderr, format, rest);
        fputc('\n', stderr);
        va_end(rest);
    }
    drv.refused = true;
    return false;
}

int code_of(VkResult r) {
    switch (r) {
    case VK_SUCCESS: return 0;
    case VK_TIMEOUT:
    case VK_NOT_READY: return NPKVK_R_TIMEOUT;
    case VK_SUBOPTIMAL_KHR: return NPKVK_R_SUBOPTIMAL;
    case VK_ERROR_OUT_OF_DATE_KHR: return NPKVK_R_OUT_OF_DATE;
    case VK_ERROR_SURFACE_LOST_KHR: return NPKVK_R_SURFACE_LOST;
    case VK_ERROR_DEVICE_LOST:
        if (!drv.lost) tell_of_fault();
        drv.lost = 1;
        return NPKVK_R_DEVICE_LOST;
    case VK_ERROR_OUT_OF_HOST_MEMORY:
    case VK_ERROR_OUT_OF_DEVICE_MEMORY:
    case VK_ERROR_OUT_OF_POOL_MEMORY:
    case VK_ERROR_FRAGMENTED_POOL:
    case VK_ERROR_FRAGMENTATION:
    case VK_ERROR_TOO_MANY_OBJECTS: return NPKVK_R_OUT_OF_MEMORY;
    case VK_ERROR_FORMAT_NOT_SUPPORTED:
    case VK_ERROR_FEATURE_NOT_PRESENT:
    case VK_ERROR_EXTENSION_NOT_PRESENT:
    case VK_ERROR_INCOMPATIBLE_DRIVER: return NPKVK_R_UNSUPPORTED;
    default: break;
    }
    fprintf(stderr, "npkvk: command %lld (0x%04x) failed: VkResult %d\n", (long long)drv.at, drv.op, (int)r);
    return NPKVK_R_OTHER;
}

/* --- The table of things */

uint32_t place_of(const struct thing *t) { return (uint32_t)(t - drv.things); }

struct thing *find_any(int64_t handle) {
    uint64_t h = (uint64_t)handle;
    uint32_t place = (uint32_t)h, gen = (uint32_t)(h >> 32);
    if (place < MOST_THINGS && gen) {
        struct thing *t = &drv.things[place];
        if (t->gen == gen && t->state != FREE && !t->leaving) return t;
    }
    refuse("bad handle %u/%u", place, gen);
    return NULL;
}
struct thing *find(int64_t handle, enum kind kind) {
    struct thing *t = find_any(handle);
    if (!t || t->kind == kind) return t;
    refuse("bad handle %u/%u: it is of kind %u, not %u", place_of(t), t->gen, t->kind, kind);
    return NULL;
}

/* What the commands of this call have been planned to do, so that it can be taken back. */
enum change { MADE, OWNED, GONE };
struct planned {
    int64_t at;
    enum change change;
    uint32_t place, old_gen;
};
static struct planned *plan;
static size_t planned_count, plan_room;

static void plan_push(enum change change, const struct thing *t, uint32_t old_gen) {
    if (planned_count == plan_room) {
        plan_room = plan_room ? 2 * plan_room : 64;
        plan = realloc(plan, plan_room * sizeof *plan);
        if (!plan) abort();
    }
    plan[planned_count++] = (struct planned){drv.at, change, place_of(t), old_gen};
}
struct thing *plan_new(int64_t handle, enum kind kind) {
    uint64_t h = (uint64_t)handle;
    uint32_t place = (uint32_t)h, gen = (uint32_t)(h >> 32);
    if (place >= MOST_THINGS || !gen || gen < drv.seed) {
        refuse("bad handle %u/%u for something new", place, gen);
        return NULL;
    }
    struct thing *t = &drv.things[place];
    if (t->state != FREE || gen <= t->gen) {
        refuse("bad handle %u/%u for something new: the place is %s, and had %u last", place, gen,
               t->state == FREE ? "free" : "taken", t->gen);
        return NULL;
    }
    uint32_t old = t->gen;
    memset(t, 0, sizeof *t);
    t->gen = gen;
    t->kind = (uint8_t)kind;
    t->state = PLANNED;
    plan_push(MADE, t, old);
    return t;
}
void plan_owner(struct thing *t, struct thing *owner) {
    t->owner = place_of(owner) + 1;
    owner->users++;
    plan_push(OWNED, t, 0);
}
void plan_gone(struct thing *t) {
    t->leaving = true;
    if (t->owner) drv.things[t->owner - 1].users--;
    plan_push(GONE, t, 0);
}
/* The commands before `done` have been done, those from there on never will be. */
static void settle(int64_t done) {
    for (size_t i = planned_count; i-- > 0;) {
        struct thing *t = &drv.things[plan[i].place];
        if (plan[i].at < done) continue;
        switch (plan[i].change) {
        case MADE:
            t->state = FREE;
            t->gen = plan[i].old_gen;
            break;
        case OWNED:
            drv.things[t->owner - 1].users--;
            t->owner = 0;
            t->offset = 0;
            break;
        case GONE:
            t->leaving = false;
            if (t->state != FREE && t->owner) drv.things[t->owner - 1].users++;
            break;
        }
    }
    for (size_t i = 0; i < planned_count; i++) {
        struct thing *t = &drv.things[plan[i].place];
        if (plan[i].at >= done) continue;
        /* Those that are free already were not needed, or went with something else */
        if (plan[i].change == MADE && t->state == PLANNED) {
            t->state = LIVE;
            drv.live++;
        } else if (plan[i].change == GONE) {
            if (t->state != FREE) drv.live--;
            t->state = FREE;
            t->leaving = false;
            t->owner = 0;
        }
    }
    planned_count = 0;
}

/* --- What the host gets back */

bool is_reply(int64_t at, int64_t words) {
    if (IN(at, NPKVK_CMD_AREA_BYTES, NPKVK_STAGING_AT) && at % 8 == 0 && IN(words, 0, (NPKVK_STAGING_AT - at) / 8))
        return true;
    return refuse("no place for an answer of %lld words at %lld", (long long)words, (long long)at);
}
bool is_staged(int64_t at, int64_t bytes) {
    if (IN(at, NPKVK_STAGING_AT, NPKVK_SHM_BYTES) && IN(bytes, 0, NPKVK_SHM_BYTES - at)) return true;
    return refuse("no %lld bytes at %lld in the shared memory", (long long)bytes, (long long)at);
}
void reply(int64_t at, const int64_t *words, int64_t count) {
    memcpy(drv.shared + at, words, (size_t)count * 8);
#ifdef NPKVK_FAULT_INJECT
    if (drv.spoil_word >= 0) {
        if (drv.spoil_word < count) memcpy(drv.shared + at + 8 * drv.spoil_word, &drv.spoil_with, 8);
        drv.spoil_word = -1;
    }
#endif
}

int send_descriptor(int file) {
    char nothing = 0;
    struct iovec part = {&nothing, 1};
    union {
        struct cmsghdr head;
        char room[CMSG_SPACE(sizeof(int))];
    } control;
    memset(&control, 0, sizeof control);
    struct msghdr message = {.msg_iov = &part, .msg_iovlen = 1, .msg_control = control.room,
                             .msg_controllen = sizeof control.room};
    struct cmsghdr *c = CMSG_FIRSTHDR(&message);
    c->cmsg_level = SOL_SOCKET;
    c->cmsg_type = SCM_RIGHTS;
    c->cmsg_len = CMSG_LEN(sizeof(int));
    memcpy(CMSG_DATA(c), &file, sizeof file);
    return sendmsg(NPKDRV_CTRL_FD, &message, MSG_NOSIGNAL) == 1 ? 0 : -1;
}

/* A dump of all memory of a driver that crashes can take a second or more, and only then does the other side hear of the
 * end and can go on without it. So there is none, unless NPKVK_CORE=1 asks for it. A limit of 1 byte is what also keeps
 * the kernel from giving dumps to a program (core(5)). */
static void allow_core(bool yes) {
    struct rlimit l;
    if (getrlimit(RLIMIT_CORE, &l)) return;
    l.rlim_cur = yes || l.rlim_max < 1 ? l.rlim_max : 1;
    if (setrlimit(RLIMIT_CORE, &l)) fprintf(stderr, "npkvk: core dumps stay as they are\n");
}

/* --- The environment, which the bridge starts a driver without */

static const char *const FROM_HOST[] = {
    "XDG_RUNTIME_DIR", "DISPLAY", "XAUTHORITY", "HOME", "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME",
    "XDG_CONFIG_DIRS", "XDG_DATA_DIRS", "VK_DRIVER_FILES", "VK_ICD_FILENAMES", "VK_ADD_DRIVER_FILES",
    "VK_LOADER_DRIVERS_SELECT", "VK_INSTANCE_LAYERS", "VK_LAYER_PATH", "VK_LOADER_LAYERS_DISABLE",
    "MESA_VK_DEVICE_SELECT", "LP_NUM_THREADS", "MESA_SHADER_CACHE_DIR", "DRI_PRIME", "__NV_PRIME_RENDER_OFFLOAD",
    "__VK_LAYER_NV_optimus",
};
static char library[1024] = "libvulkan.so.1";

static bool number(const char *text, uint64_t *out) {
    char *end;
    errno = 0;
    unsigned long long v = strtoull(text, &end, 10);
    if (errno || end == text || *end) return false;
    *out = v;
    return true;
}

/* `block` is of NAME=value, each with a 0 at its end. A name that isn't known is refused, so that nobody wonders why it
 * has no effect. */
static bool take_environment(const char *block, size_t bytes) {
    size_t at = 0;
    while (at < bytes) {
        const char *one = block + at, *equals = memchr(one, '=', bytes - at);
        size_t length = strnlen(one, bytes - at);
        if (length == bytes - at || !equals || equals > one + length) return refuse("no NAME=value at %zu", at);
        size_t name = (size_t)(equals - one);
        const char *value = equals + 1;
        uint64_t v = 0;
#define IS(text) (name == strlen(text) && !memcmp(one, text, name))
        if (IS("NPKVK_LIBVULKAN")) {
            if (strlen(value) >= sizeof library) return refuse("a path that is too long");
            strcpy(library, value);
        } else if (IS("NPKVK_GEN_SEED") || IS("NPKVK_DISPLAY_DEV") || IS("NPKVK_X11_VISUAL") ||
                   IS("NPKVK_GPU_WAIT_MS") || IS("NPKVK_CORE")) {
            if (!number(value, &v)) return refuse("%.*s is no number", (int)name, one);
            if (IS("NPKVK_CORE")) allow_core(v);
            if (IS("NPKVK_GEN_SEED")) drv.seed = (uint32_t)v;
            if (IS("NPKVK_DISPLAY_DEV")) drv.display_dev = v;
            if (IS("NPKVK_X11_VISUAL")) drv.x11_visual = (uint32_t)v;
            if (IS("NPKVK_GPU_WAIT_MS")) drv.gpu_wait_ns = (v < 60000 ? v : 60000) * 1000000u;
        } else {
            size_t i = 0, count = sizeof FROM_HOST / sizeof *FROM_HOST;
            while (i < count && !IS(FROM_HOST[i])) i++;
            if (i == count) return refuse("%.*s is not for the driver", (int)name, one);
            if (setenv(FROM_HOST[i], value, 1)) return refuse("no room for %s", FROM_HOST[i]);
        }
#undef IS
        at += length + 1;
    }
    return true;
}

/* --- Calls */

#ifdef NPKVK_FAULT_INJECT
static int do_fault(const int64_t *f) {
    switch (f[0]) {
    case 1: raise(SIGSEGV); break;
    case 2: nanosleep(&(struct timespec){f[1] / 1000, (f[1] % 1000) * 1000000}, NULL); break;
    case 3: atomic_store(bridge.tail, f[1]); break;
    case 4:
        drv.spoil_word = f[1];
        drv.spoil_with = f[2];
        break;
    case 5: return code_of(VK_ERROR_DEVICE_LOST);
    case 6: drv.return_instead = f[1]; break;
    }
    return 0;
}
#endif

static int64_t returned(int64_t at, int code) { return -(((at + 1) << 8) | code); }

/* A command's number and fields: false when it has not even that. */
static bool next_command(const int64_t *words, int64_t count, int64_t *begins, const int64_t **f, int64_t *n) {
    uint64_t head = (uint64_t)words[*begins];
    drv.op = (uint32_t)(head & 0xffff);
    uint64_t size = head >> 32;
    if ((head >> 16 & 0xffff) || size < 2 || size % 2 || size / 2 > (uint64_t)(count - *begins))
        return refuse("its size is %llu of %lld words", (unsigned long long)size, (long long)(2 * (count - *begins)));
    *f = words + *begins + 1;
    *n = (int64_t)(size / 2) - 1;
    *begins += (int64_t)(size / 2);
    return true;
}

/* All commands of a call, looked at first: a call that is refused has changed nothing. `to`, if it isn't NULL, is what
 * the frame is shown on when they are done. `result` is what the call gives back. False for a refusal. */
static bool run_batch(const int64_t *words, int64_t count, uint64_t value, struct surface *to, uint32_t index,
                      int64_t *result) {
    uint64_t began = now_ns();
    int64_t commands = 0;
    bool frame = value != 0;
    drv.at = 0;
    drv.op = 0;
    if (value && value <= drv.signalled)
        return refuse("the timeline is at %llu already, not %llu", (unsigned long long)drv.signalled,
                      (unsigned long long)value);
    begin_check();
    const int64_t *f;
    int64_t n;
    for (int64_t begins = 0; begins < count; commands++) {
        drv.at = commands;
        bool good = next_command(words, count, &begins, &f, &n);
        if (good) switch (drv.op >> 8) {
        case 1: good = check_thing_command(f, n); break;
        case 2:
            good = check_frame_command(f, n);
            if (good && !frame && drv.op != NPKVK_OP_STAGE && drv.op != NPKVK_OP_READ_TIMES)
                good = refuse("a frame needs a value of the timeline");
            break;
        case 3: good = check_surface_command(f, n); break;
#ifdef NPKVK_FAULT_INJECT
        case 4: good = n == 3 || refuse("no fault"); break;
#endif
        default: good = refuse("no such command");
        }
        if (!good) {
            settle(0);
            return false;
        }
    }
    drv.at = commands;
    drv.op = 0;
    if (!end_check()) {
        settle(0);
        return false;
    }

    drv.at = 0;
    int code = frame ? begin_frame_commands() : 0;
    if (!code && to) take_image(to, index);
    int64_t done = 0;
    for (int64_t begins = 0; !code && begins < count; done += !code) {
        drv.at = done;
        if (!next_command(words, count, &begins, &f, &n)) {
            code = NPKVK_R_OTHER; /* the host has changed it meanwhile */
            break;
        }
        switch (drv.op >> 8) {
        case 1: code = do_thing_command(f, n); break;
        case 2: code = do_frame_command(f, n); break;
        case 3: code = do_surface_command(f, n); break;
#ifdef NPKVK_FAULT_INJECT
        case 4: code = do_fault(f); break;
#endif
        }
    }
    settle(done);
    if (!code && frame) {
        drv.at = commands;
        drv.op = 0;
        VkSemaphore none[2] = {VK_NULL_HANDLE, VK_NULL_HANDLE}, *two = none;
        if (to) {
            give_image(to, index);
            two = frame_semaphores(to, index);
        }
        code = submit_frame_commands(value, two[0], two[1]);
        if (!code && to) code = show(to, index, value);
    }
    *result = code ? returned(drv.at, code) : (int64_t)completed();
    drv.batch_ns = now_ns() - began;
    return true;
}

/* A slice in the arguments: its place from the beginning of what is shared, and its length. */
static bool slice(const int64_t *slot, uint64_t least, uint64_t end, const uint8_t **at, size_t *bytes) {
    uint64_t from = (uint64_t)slot[0], length = (uint64_t)slot[1];
    if (from < least || from > end || length > end - from) return refuse("arguments that lie outside of them");
    *at = drv.shared + from;
    *bytes = (size_t)length;
    return true;
}

static bool handle_request(const npkdrv *d, const npkdrv_desc *r, int64_t *result) {
    static const uint64_t SLOTS[] = {4, 3, 1, 5};
    drv.refused = false;
    drv.at = 0;
    drv.op = 0;
    drv.file_count = 0;
    if (r->kernel_id >= 4) return refuse("no such call");
    uint64_t slots = SLOTS[r->kernel_id], begins = r->arg_off - d->bulk_offset;
    if (r->arg_off < d->bulk_offset || begins > NPKVK_CMD_AREA_BYTES || r->arg_len > NPKVK_CMD_AREA_BYTES - begins ||
        r->arg_len < 8 * slots || begins % 8)
        return refuse("its arguments are not in their place");
    const int64_t *a = (const int64_t *)(const void *)(drv.shared + begins);
    const uint8_t *bytes;
    size_t length;
    if (r->kernel_id == 0) {
        if (drv.device) return refuse("there is a device already");
        if (!slice(a + 1, 8 * slots, r->arg_len, &bytes, &length) || !is_reply(a[3], NPKVK_CAPS_WORDS)) return false;
        if (!IN(a[0], VK_API_VERSION_1_3, INT32_MAX)) return refuse("no such version of Vulkan");
        if (!take_environment((const char *)bytes, length)) return false;
        const char *missing = vk_load_library(library);
        int code = NPKVK_R_UNSUPPORTED;
        if (missing) fprintf(stderr, "npkvk: no Vulkan: %s\n", missing);
        else code = open_device((uint32_t)a[0]);
        if (!code) write_caps(a[3]);
        *result = code ? returned(0, code) : 0;
        return true;
    }
    if (!drv.device) return refuse("there is no device yet");
    if (drv.lost) {
        *result = returned(0, NPKVK_R_DEVICE_LOST);
        return true;
    }
    if (r->kernel_id == 2) {
        if (a[0] < 0 || (uint64_t)a[0] > drv.signalled) return refuse("nothing will ever reach %lld", (long long)a[0]);
        int code = wait_for((uint64_t)a[0]);
        *result = code ? returned(0, code) : (int64_t)completed();
        return true;
    }
    const bool shown = r->kernel_id == 3;
    if (!slice(shown ? a + 2 : a, 8 * slots, r->arg_len, &bytes, &length)) return false;
    if (length % 8 || (uintptr_t)bytes % 8) return refuse("commands are of whole words");
    const int64_t value = shown ? a[4] : a[2];
    if (value < (shown ? 1 : 0)) return refuse("no such value of the timeline");
    struct surface *to = shown ? surface_for(a[0], a[1]) : NULL;
    if (shown && !to) return false;
    return run_batch((const int64_t *)(const void *)bytes, (int64_t)(length / 8), (uint64_t)value, to,
                     shown ? (uint32_t)a[1] : 0, result);
}

int main(void) {
    npkdrv *d = &bridge;
    allow_core(false);
    if (npkdrv_init(d, npkdrv_iface_hash(INTERFACE))) return 2;
    if (d->bulk_offset > d->shm_size || d->shm_size - d->bulk_offset < NPKVK_SHM_BYTES || d->bulk_offset % 8) {
        fprintf(stderr, "npkvk: the shared memory is too small\n");
        return 2;
    }
    drv.shared = d->shm + d->bulk_offset;
    drv.gpu_wait_ns = 100000000;
    drv.seed = 1;
    drv.things = calloc(MOST_THINGS, sizeof *drv.things);
    if (!drv.things) return 2;
#ifdef NPKVK_FAULT_INJECT
    drv.spoil_word = -1;
#endif
    npkdrv_desc r;
    int state;
    while ((state = npkdrv_next(d, &r)) == 1) {
        int64_t result = 0;
        bool good = handle_request(d, &r, &result);
#ifdef NPKVK_FAULT_INJECT
        if (drv.return_instead) result = drv.return_instead;
        drv.return_instead = 0;
#endif
        if (good) {
            if (r.resp_off > d->shm_size - 8 || r.resp_off % 8) return 3;
            memcpy(d->shm + r.resp_off, &result, 8);
        }
        if (npkdrv_complete(r.seq, good ? 0 : 1)) break;
        for (int i = 0; good && i < drv.file_count; i++)
            if (send_descriptor(drv.files_after[i])) return 3;
    }
    close_device();
    free(plan);
    free(drv.things);
    return state == 0 ? 0 : 3;
}
