/* The wire between npkvulkan and its driver. scripts/wire_header.py makes this file from
 * src/contracts/wire_opcodes.npk: change that one. */
#ifndef NPKVK_WIRE_ABI_H
#define NPKVK_WIRE_ABI_H

/* What goes over the wire to the driver: commands of whole words of 8 bytes, a row of them for each call. The first word of a command has its number in the lowest 16 bits, and how many words of 4 */
/* bytes it has, this one included, in the upper 32. Then come its fields, a word for each. Handles are what handles.npk packs; nothing is ever an address. scripts/wire_header.py makes the C side */
/* (driver/npkvk_wire_abi.h) of this file. */

/* The shared memory, as this side counts it: from behind the ring of the bridge. First the region of a call, then that of long answers, and the rest for pictures and numbers */

#define NPKVK_SHM_BYTES            33554432
#define NPKVK_CMD_AREA_BYTES       1048576
#define NPKVK_RESP_AREA_BYTES      65536
#define NPKVK_STAGING_AT           1114112  /* both together */
#define NPKVK_MOST_BATCH_BYTES     1048320  /* a call has some words of its own */

/* Things, outside of frames. `reply` is a place in the region for answers. */

#define NPKVK_OP_CREATE_BUFFER     0x0101  /* handle, size, usage, reply: size, alignment, types, whether it wants memory of its own */
#define NPKVK_OP_CREATE_IMAGE      0x0102  /* handle, format, width, height, levels, usage, a second format for views or 0, reply: the same */
#define NPKVK_OP_ALLOC_MEMORY      0x0103  /* handle, size, type, the buffer or image that it is for or 0, whether it is mapped */
#define NPKVK_OP_BIND_BUFFER       0x0104  /* buffer, memory, offset */
#define NPKVK_OP_BIND_IMAGE        0x0105  /* image, memory, offset */
#define NPKVK_OP_CREATE_SAMPLER    0x0106  /* handle, whether it is linear, how it goes on beyond the edges (0 repeats, 1 mirrored, 2 the edge, 3 nothing), whether levels are linear */
#define NPKVK_OP_CREATE_LAYOUT     0x0107  /* handle, bytes of push constants, their stages, whether it has the table of images, how many bindings are pushed, a sampler that all */
/* bindings of images with samplers have for good, or 0; for each binding its type, 0, its */
/* number and its stages in one word (8, 8, 16 and 32 bits) */
#define NPKVK_OP_CREATE_GRAPHICS   0x0108  /* handle, layout, place and bytes of the vertex and of the fragment shader in the region for pictures, flags, blending, depth comparison, depth */
/* format, how many colours, their formats (four words), how many buffers of vertices and attributes, reply: nanoseconds; then for each */
/* buffer its stride and whether it is for instances, and for each attribute location, buffer, format and offset */
#define NPKVK_OP_CREATE_COMPUTE    0x0109  /* handle, layout, place and bytes of the shader, reply: nanoseconds */
#define NPKVK_OP_DESTROY           0x010a  /* handle of anything */
#define NPKVK_OP_TABLE_IMAGE       0x010b  /* place in the table of images, image, how many places from there on: none is ever empty, because a shader that reads an empty one */
/* may do anything */
#define NPKVK_OP_TABLE_SAMPLER     0x010c  /* place, sampler, how many */
#define NPKVK_OP_FRAME_BUFFER      0x010d  /* binding of the set for all of a frame (0 the numbers of a frame, 1 to 3 tables), buffer, offset, bytes */
#define NPKVK_OP_CACHE_SEED        0x010e  /* place and bytes of a pipeline cache in the region for pictures */
#define NPKVK_OP_CACHE_GET         0x010f  /* place and room there, reply: bytes, or as many as there would be when the room is too small */
#define NPKVK_OP_UPLOAD_HOST       0x0110  /* image, x, y, width, height, place in the region for pictures, pixels from one row to the next, layout before, layout after */
#define NPKVK_OP_COUNTERS          0x0111  /* reply: errors and warnings of the validation layer, pipelines made, descriptor sets made, nanoseconds of the last batch, pieces of memory, */
/* things that are alive */
#define NPKVK_OP_READ_MEMORY       0x0112  /* buffer, offset, bytes, place in the region for pictures: from a buffer that is mapped, and that the GPU is done with */
#define NPKVK_OP_CREATE_YCBCR      0x0114  /* handle of a sampler, format, which matrix (YCBCR_*), whether all numbers are used, whether chroma lies between pixels in x, and in y, whether it is */
/* linear: a sampler that gives the colours of such images */

/* Frames */

#define NPKVK_OP_BARRIERS          0x0201  /* how many images and buffers; for each image: handle, stages and accesses before, those after, layouts before and after, first level and */
/* how many; for each buffer: handle, stages and accesses before and after */
#define NPKVK_OP_BEGIN_RENDERING   0x0202  /* x, y, width, height, how many colours, depth image or 0, what to do with it, what it is cleared to; for each colour: image, what to do with it, */
/* four numbers in two words that it is cleared to */
#define NPKVK_OP_END_RENDERING     0x0203
#define NPKVK_OP_VIEWPORT          0x0204  /* x, y, width and height of the viewport and of what may be drawn to */
#define NPKVK_OP_BIND_PIPELINE     0x0205  /* pipeline */
#define NPKVK_OP_PUSH_CONSTANTS    0x0206  /* offset, bytes; these, in whole words */
#define NPKVK_OP_PUSH_DESCRIPTORS  0x0207  /* how many; for each binding and type, buffer or image, offset, bytes, sampler; `offset` is 1 or 2 for a plane of an image that has them */
#define NPKVK_OP_BIND_FRAME        0x0208  /* where the numbers of this frame begin */
#define NPKVK_OP_BIND_VERTICES     0x0209  /* binding, buffer, offset */
#define NPKVK_OP_BIND_INDEX        0x020a  /* buffer, offset, bytes of an index */
#define NPKVK_OP_DRAW              0x020b  /* vertices, instances, first vertex, first instance */
#define NPKVK_OP_DRAW_INDEXED      0x020c  /* indices, instances, first index, what is added to each, first instance */
#define NPKVK_OP_DISPATCH          0x020d  /* groups in x, y and z */
#define NPKVK_OP_COPY_BUFFER       0x020e  /* from, offset, to, offset, bytes */
#define NPKVK_OP_COPY_TO_IMAGE     0x020f  /* buffer, offset, pixels from one row to the next, image, level, x, y, width, height */
#define NPKVK_OP_COPY_FROM_IMAGE   0x0210  /* image, level, x, y, width, height, buffer, offset, pixels from one row to the next */
#define NPKVK_OP_COPY_IMAGE        0x0211  /* from, x, y, to, x, y, width, height */
#define NPKVK_OP_CLEAR_IMAGE       0x0212  /* image, four numbers in two words */
#define NPKVK_OP_STAGE             0x0213  /* place in the region for pictures, bytes, buffer, offset: copied at once, before the GPU begins */
#define NPKVK_OP_TIMESTAMP         0x0214  /* number of the time */
#define NPKVK_OP_READ_TIMES        0x0215  /* how many, reply: the last frame with times that is over, or 0, and these times in ticks */
#define NPKVK_OP_MEMORY_BARRIER    0x0216  /* stages and accesses before, and after, for all of the memory: for images that were made in the place of others */
#define NPKVK_OP_COPY_TO_PLANE     0x0217  /* buffer, offset, pixels from one row to the next, image, plane, x, y, width, height: in pixels of the plane */
#define NPKVK_OP_COPY_FROM_PLANE   0x0218  /* image, plane, x, y, width, height, buffer, offset, pixels from one row to the next */

/* Windows, and images that others show */

#define NPKVK_OP_CREATE_SURFACE    0x0301  /* handle, what kind (SURFACE_*), the number of the window, reply: whether it can be transparent, whether frames are copied by way of the X server */
#define NPKVK_OP_MAKE_SWAPCHAIN    0x0302  /* surface, width, height, whether the newest frame is shown rather than each of them, how many handles for images there are; these; reply (before */
/* them): how many are used, width and height as they came to be, and the second format for views, or 0 */
#define NPKVK_OP_ACQUIRE           0x0303  /* surface, which image of a pool, or -1 for a window, reply: number of the image, whether the surface wants to be made again */
#define NPKVK_OP_DAMAGE            0x0304  /* how many rectangles; x, y, width and height of each: what has changed in the frame that is shown with this call */
#define NPKVK_OP_CREATE_POOL       0x0305  /* handle, how many modifiers, reply; these, the best ones first; reply: how many of them the device can draw to */
#define NPKVK_OP_POOL_IMAGE        0x0306  /* pool, number, handle of the image, width, height, a second format for views or 0, reply: modifier, bytes, planes, offsets and pitches of four; */
/* a descriptor comes behind the answer */

/* For tests, in a driver that is built for it */
#define NPKVK_OP_FAULT             0x04f0  /* what, two numbers: 1 crashes, 2 hangs for so many milliseconds, 3 spoils the ring, 4 puts the second number in the place of word `first` of */
/* the next reply, 5 has lost its device, 6 gives back the first number */

/* Words of commands */

#define NPKVK_RENDER_LOAD          0  /* what to do with an image that is drawn into: keep what is there, clear it first, or not care */
#define NPKVK_RENDER_CLEAR         1
#define NPKVK_RENDER_ANYTHING      2
#define NPKVK_RENDER_FORGET        4  /* together with one of these: what comes out of it is of no use to anybody */
#define NPKVK_RENDER_SECOND        8  /* and this: drawn as pixels of the second format of the image */

#define NPKVK_TYPE_UNIFORM         1  /* of descriptors */
#define NPKVK_TYPE_STORAGE         2
#define NPKVK_TYPE_SAMPLED_IMAGE   3
#define NPKVK_TYPE_STORAGE_IMAGE   4
#define NPKVK_TYPE_IMAGE_AND_SAMPLER 5
#define NPKVK_TYPE_SAMPLER         6

#define NPKVK_YCBCR_709            2  /* matrices, by Vulkan's numbers */
#define NPKVK_YCBCR_601            3
#define NPKVK_YCBCR_2020           4

#define NPKVK_IN_VERTEX            1  /* stages of shaders */
#define NPKVK_IN_FRAGMENT          16
#define NPKVK_IN_COMPUTE           32

#define NPKVK_BLEND_NONE           0
#define NPKVK_BLEND_OVER           1  /* colours that are multiplied by alpha */
#define NPKVK_BLEND_TWO_COLORS     2  /* the second output says how much of what is behind goes away, for each colour alone */
#define NPKVK_BLEND_ADD            3
#define NPKVK_BLEND_CLEAR          4  /* what is behind times one minus alpha */

#define NPKVK_COMPARE_ALWAYS       0  /* no test of depth */
#define NPKVK_COMPARE_LESS         1
#define NPKVK_COMPARE_GREATER_EQUAL 2

#define NPKVK_PIPE_STRIP           1  /* flags of a pipeline: four vertices for two triangles */
#define NPKVK_PIPE_DEPTH_WRITE     2
#define NPKVK_PIPE_CULL_BACK       4
#define NPKVK_PIPE_ROBUST          8  /* reading beyond the end of a buffer gives 0 */

#define NPKVK_SURFACE_X11          1
#define NPKVK_SURFACE_HEADLESS     2
#define NPKVK_SURFACE_POOL         3  /* of images that others show */

/* What a call gives back. 0 or more is its own value; less is -(((command + 1) << 8) | code) */

#define NPKVK_R_TIMEOUT            1
#define NPKVK_R_SUBOPTIMAL         2
#define NPKVK_R_OUT_OF_DATE        3
#define NPKVK_R_SURFACE_LOST       4
#define NPKVK_R_DEVICE_LOST        5
#define NPKVK_R_OUT_OF_MEMORY      6
#define NPKVK_R_OTHER              7
#define NPKVK_R_UNSUPPORTED        8  /* no device that is good enough */

/* What the driver says of itself (vkdrv_handshake_caps), in words: the magic, versions of the interface and of the driver, vendor, device, number of the driver, 16 bytes of its pipeline cache, how */
/* long its name is, 64 bytes of that; bytes of push constants, granularity, atom, side of an image, invocations of a workgroup, alignment of uniform and of storage buffers, room of the table of images, */
/* memory of the device, types of memory, 32 words of what these are, bits of a timestamp, nanoseconds of 1,024 ticks, and what it can do, a word for each */

#define NPKVK_CAPS_WORDS           96
#define NPKVK_CAPS_MAGIC           5714246137298153039LL  /* so that nothing else is mistaken for it */
#define NPKVK_CAPS_NAME            9
#define NPKVK_CAPS_NUMBERS         17
#define NPKVK_CAPS_TYPES           27
#define NPKVK_CAPS_TICKS           59
#define NPKVK_CAPS_FLAGS           61
#define NPKVK_CAPS_FLAG_COUNT      15

/* The most of something in one command */
#define NPKVK_MOST_PUSH_BYTES      256
#define NPKVK_MOST_PUSHED          32  /* descriptors */
#define NPKVK_MOST_COLORS          4
#define NPKVK_MOST_BARRIERS        256
#define NPKVK_MOST_VERTEX_BUFFERS  8
#define NPKVK_MOST_ATTRIBUTES      16
#define NPKVK_MOST_LEVELS          15
#define NPKVK_MOST_TIMES           64
#define NPKVK_TABLE_SAMPLERS       4
#define NPKVK_MOST_SURFACE_IMAGES  8
#define NPKVK_MOST_POOL_IMAGES     8  /* four of one size, and as many that somebody still shows in the size before */
#define NPKVK_MOST_DAMAGE          64

#endif
