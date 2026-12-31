# What was measured

The numbers behind the gates of the [blueprint](../research/NPKVULKAN-MASTER-BLUEPRINT.md), section 7, on 2026-12-31, with Mesa 26.2.4 (`lavapipe`), Khronos' headers and validation layer 1.4.341 and Linux 7.0. Each is
asserted by the test that is named; `tests/check_npkvulkan_plan.py` compares the list of gates with the blueprint. No physical GPU has been used yet: what differs from one to the next, like memory
that isn't coherent, tilings of shared images, or `VK_EXT_device_fault`, is written by the specification and checked by the validation layer, but has not been seen.

| Gate | Result | Test |
| :--- | :--- | :--- |
| `AT-VK-01` | Every file compiles with `--extra-picky=no-wildx`; no floating point in the library | `verify_seed.sh`, `check_npkvulkan_plan.py` |
| `AT-VK-02` | Both sides have the same interface and the same 114 numbers; a driver with another parameter type isn't started | `wp05_driver.py`, `wp06_bridge.py`, `wp15_frames.py` |
| `AT-VK-03` | Ten harnesses and the seed are SAFE, without unproven checks | `wp06`, `wp08`, `wp09`, `wp12`, `wp15`, `wp22`, `wp32` |
| `AT-VK-04` | The driver builds with `-Wall -Wextra -Werror` of Khronos' 15 headers and `npkdrv.h` alone | `wp05_driver.py` |
| `AT-VK-05` | Vulkan 1.4, and 1.3 with the extensions that became a part of it, give the same picture; of 2,404 descriptions of a device those are believed that can be true | `wp05_driver.py`, `wp06_bridge.py`, `wp23_context.py` |
| `AT-VK-06` | 110 calls with one wrong command do nothing at all, under the address and undefined behaviour sanitizers; so do 1,200 frames that are changed at random, or they are drawn | `wp05_driver.py` |
| `AT-VK-07` | The shared memory is sealed, its parts don't overlap, files that come are not for other programs | `wp06_bridge.py` |
| `AT-VK-08`, `AT-VK-09` | 256,602 places are given without a common byte, and every piece is whole again; buffers and images are never in one piece | `wp08_memory.py` |
| `AT-VK-10` | 20,009 spans are flushed in whole atoms and never beyond their piece; 29,863 pieces of rings are free when they are given | `wp08_memory.py`, `wp09_upload.py` |
| `AT-VK-11` to `AT-VK-13` | 9 modules that are made here are the same at `-O0` and `-O2`, and right for `spirv-val` and lavapipe; 27 kinds of broken ones are refused, and no module of 7,200 that `spirv-val` refuses for its structure is taken | `wp12_spirv.py`, `wp23_context.py` |
| `AT-VK-14` | 90,000 uses get the 66,404 barriers that they need and no other | `wp15_frames.py` |
| `AT-VK-15` | 28,586 passes of random graphs run by Vulkan's rules for each piece of shared memory; 5,791 that nobody sees are left out; a frame like the last one makes no new image | `wp16_graph.py` |
| `AT-VK-16` | A frame makes at most two calls. An empty call takes 25 us, no more than asking for the timeline; a frame of the scene takes 80 to 210 us more than its driver needs, of 333 that are allowed | `wp23_context.py` |
| `AT-VK-17` | 167 files with something wrong are not taken; none is ever seen half written; no pipeline is made in a frame | `wp19_pipelines.py`, `wp23_context.py` |
| `AT-VK-18` | 54,320 images go into tables, and none takes a place that a frame can still look at; the driver makes two descriptor sets, at its start | `wp09_upload.py`, `wp23_context.py` |
| `AT-VK-19`, `AT-VK-20` | 85 frames of the driver alone and 26 of a program, through sizes that change, in a window under Xvfb and on a surface of nobody; a window that is gone gives `SurfaceLost`, one without a size `Skipped` | `wp33_windows.py`, `wp23_context.py` |
| `AT-VK-21` | Images of a pool have the same pixels in another mapping of their files; 47,662 images of 600 pools without a driver have one user at a time | `wp33_windows.py`, `wp22_pool.py`, `wp23_context.py` |
| `AT-VK-22` | The scene is within 1 of 255 of its formula, the same bytes at `-O0` and `-O2` | `wp23_context.py` |
| `AT-VK-23` | No error and no warning in any of these tests, with the checks of synchronisation | `wp05_driver.py`, `wp33_windows.py`, `wp23_context.py` |
| `AT-VK-24` | A crash, a hang, a spoiled ring, a lost device and 15 answers that can't be true end in the right error, leave no file and no memory, and the next context draws the same picture | `wp06_bridge.py`, `wp23_context.py` |
| `AT-VK-25` | 1,152 numbers of 96 matrices are the nearest that there are; 28 pictures by a sampler and by a shader are within 1 of 255 of ITU's formulas, and within 2 where colours are mixed | `wp32_ycbcr.py`, `wp23_context.py` |
| `AT-VK-26` | Open: `WP-VK-31` comes with `npkvideo`, whose parsers make what a decoder has to be told | |

## What differs from the first plan

- Barriers of an image don't cover what was written to the same memory by way of another one. Images that share memory therefore get a barrier for all memory, in a command of its own, before their own first one.
- An image that a pool hands out is waited for when the frame begins, not when it is shown: a frame that was written down is never thrown away.
- The table of images has an image that shows nothing in every place that has none. A wrong number in a record is a hole in a picture then; without that `lavapipe` crashes, and a GPU may be lost.
- The scene is compared with its formula, not with a stored picture, so that it holds for other devices, too.
- Nothing of an old context is played back into a new one: who made it makes it again, and the compiled code comes from the file.

## Found on the way

- `lavapipe` answers 20 bytes for a pipeline cache of which it has just written 32, says yes to 2^50 bytes of memory, and to modifiers that it doesn't list. The driver asks for none of that.
- `lavapipe` samples video only with colours that lie on the first of two pixels. A shader does all four ways.
