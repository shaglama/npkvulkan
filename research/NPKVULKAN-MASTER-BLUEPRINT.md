Model: Neon
Date: 2026-12-27
Project: `npkvulkan` (Vulkan 1.4 & 1.3 Graphics/Compute Library & `D-149` Supervised GPU Bridge for Nitpick)
Target Repository: `https://github.com/shaglama/npkvulkan` (initial commit `8c9b51593f14b2ca63fe440019fe382d2bb04d33`, `Apache-2.0`)
Companion Repositories: `npkrender-gpu` (the GPU renderer built on this binding), `npkrender-fb` (`c6fadab`), `npkrender-scene` (`c3dab1e`), `npkgui` (`80aed38`), `npkcompress` (`e934f11`), `npkimg` (`91ed846`)
Mandate: `safety > correctness > performance > all else` (`100% --extra-picky=no-wildx`, strict `D-149` / `D-055` out-of-process `NPKDRV03` driver supervision, zero C++ `glslang`/`shaderc`, pure-Nitpick SPIR-V 1.6 emitter/validator, integer TLSF sub-allocator, Z3/`npkprove` + NIKOS `SAFE`)

# `npkvulkan` Master Architecture & Parallel Implementation Blueprint

## 1. Executive Mandate & Why `npkvulkan` Exists

**`shaglama/npkvulkan`** (`NPKVulkan -- Vulkan Library in Nitpick`, initial commit `8c9b51593f14b2ca63fe440019fe382d2bb04d33`, `Apache-2.0`) is Nitpick's foundational GPU graphics and compute library: a binding, with no shader and no notion of a user interface in it. **`npkrender-gpu`** draws the UI through it (and is in turn the GPU renderer under **`npkrender-scene`**, **`npkgui`** and **`npkforge` / Anvil**), while the same type-safe Vulkan 1.4 (with Vulkan 1.3 fallback) graphics, transfer, and compute API serves future 3D and scientific compute workloads, and its Vulkan Video decode and YCbCr sampler commands are what `npkvideo` is built on (`WP-VK-31`, `WP-VK-32`). The built-in UI shaders, the closed pipeline set and the LCD text blend that earlier revisions of this plan held (`PORT-VK-06`, `WP-VK-13`, `WP-VK-27`) moved to `npkrender-gpu` when that repository was created; their rows below are marked moved.

Unlike Rust (`ash`, `vulkano`, `wgpu-hal`), Zig, or Go Vulkan bindings that link `libvulkan.so.1` and vendor Installable Client Drivers (`libvulkan_radeon.so`, `libvulkan_intel.so`, `libGLX_nvidia.so.0`, `libMali.so`) **directly into the application's address space**, Nitpick enforces **Decision `D-149` over `D-055`** (`nitpick/meta/specs/MODULE_REFERENCE.md` §5 and `lib/nbridge.npk`):

1. **Zero In-Process C FFI (`D-149` Invariant)**: In Nitpick, foreign C/C++ vendor blobs **never** share an address space with the verified Nitpick Trusted Computing Base (TCB). Past an in-process FFI call, a GPU driver segfault, heap scribble, unbounded shader compiler `alloca`, or kernel-driver deadlock destroys the process before Nitpick's `failsafe` handler can execute.
2. **Faults Arrive as Values (`NPKDRV03` Wire Bridge)**: `npkvulkan` splits cleanly into:
   - **95% Pure Verified Nitpick (`src/*.npk`, `--extra-picky=no-wildx`)**: Owns generation-counted handle registries, pure-Nitpick **SPIR-V 1.6** bytecode construction and §2.4 structural validation (zero C++ `glslang`/`shaderc`!), `O(1)` integer **Two-Level Segregated Fit (TLSF)** memory sub-allocation, **Render-Graph `Synchronization2`** automatic hazard and image-layout barrier synthesis, push-descriptor / descriptor-buffer state validation, and high-throughput command-stream batching, copied once per submit into a sealed `memfd_create` shared-memory arena (`Shm`).
   - **5% Disposable Supervised Companion Driver (C11 over `sdk/npkdrv.h`: `driver/npkvk_drv.c`, `driver/npkvk_wsi.c` and the `driver/npkvk_video*.c` files; line budgets are in §6)**: Spawned and supervised via `nbridge::spawn_driver` (`CLONE_PIDFD`, `NPKDRV03` magic `0x4E504B4452563033`, `D-179` FNV-1a interface hash `0xCBF5DAE484222325`), dynamically loading `libvulkan.so.1` via `dlopen`/`vkGetInstanceProcAddr` in an unprivileged child process. If the vendor Vulkan ICD segfaults, leaks, violates wire bounds, or hangs in `vkAcquireNextImageKHR` / `vkQueueSubmit2` past `Duration:within`, `nbridge` kills the child via `pidfd` and returns a typed Nitpick error (`EDriverFault`, `EDriverDeadline`, `EDriverProtocol`, `EDriverError`) so `npkrender-scene` fails over to **`npkrender-fb`**. A crash is reported at once (the `pidfd` fires), so the same frame is redrawn by the other backend; a hang is reported only when the call's `within` expires (§4.1).
3. **One IPC Round Trip per Frame via Batched Command Streams**: Like Mesa Virtio-GPU **Venus** ([Mesa Venus Docs](https://docs.mesa3d.org/drivers/venus.html)), and unlike the per-dispatch IPC of browser WebGPU ([arXiv:2610.39761](https://arxiv.org/html/2610.39761v1), unverified id), `npkvulkan` never performs a synchronous IPC round-trip per draw or bind call. Recording encodes packed 8-byte-aligned opcodes into an ordinary Nitpick buffer (`0` syscalls during command recording); the generated `D-179` stub copies that batch into the sealed `Shm` region **once per frame**, when it is submitted, and vertex buffers, Slug 2026 curve/band texel buffers, and glyph/image uploads are staged in the same already-mapped `Shm` bulk region. The cost of the round trip is measured by `AT-VK-16`; mapping driver memory into the host as a `DMA-BUF` to save the staging copy is deferred (§4.1 item 4).

---

## 2. Vulkan 1.4 Core Baseline & 2025–2026 Threat Model

### 2.1 Modern Vulkan 1.4 First (with Graceful Vulkan 1.3 Fallback)

Khronos ratified **Vulkan 1.4** on December 3, 2024 ([Khronos Vulkan-Guide](https://github.com/KhronosGroup/Vulkan-Guide/blob/main/chapters/versions.adoc)), and Mesa 25.0+ (February 2025) advertises Vulkan 1.4 on RADV (AMD GFX8+), ANV (Intel), NVK (NVIDIA Turing+), Turnip (Adreno a7xx), and **Lavapipe** (`llvmpipe` CPU software Vulkan 1.4 ICD for deterministic CI) ([Mesa 25.0.0 Release Notes](https://docs.mesa3d.org/relnotes/25.0.0.html)). `npkvulkan` targets **Vulkan 1.4 as primary** and **Vulkan 1.3 as minimum baseline**, eliminating legacy Vulkan 1.0–1.2 ceremony:

| Capability | Vulkan Status | Legacy Objects Eliminated | Exact `npkvulkan` Engineering Contract |
| :--- | :--- | :--- | :--- |
| **Dynamic Rendering** (`VK_KHR_dynamic_rendering` + `local_read`) | Core in **1.3** (`local_read` core in **1.4**) | `VkRenderPass`, `VkFramebuffer`, subpass boilerplate | **100% Dynamic Rendering**: every pass begins with `CmdBeginRendering` (`VkRenderingInfo` + `VkRenderingAttachmentInfo`) and pipelines bind `VkPipelineRenderingCreateInfo` ([VK_VERSION_1_4](https://docs.vulkan.org/refpages/latest/refpages/source/VK_VERSION_1_4.html)). |
| **`Synchronization2`** (`VK_KHR_synchronization2`) | Core in **1.3** | Legacy 32-bit stage masks, `vkQueueSubmit` v1 | Exclusive use of 64-bit `VkPipelineStageFlags2`, `VkAccessFlags2`, `vkCmdPipelineBarrier2`, `vkQueueSubmit2`, and `VK_IMAGE_LAYOUT_ATTACHMENT_OPTIMAL` / `READ_ONLY_OPTIMAL`. |
| **Timeline Semaphores** (`VK_KHR_timeline_semaphore`) | Core in **1.2** | `VkFence` pools, per-frame fence resets | Monotonic `uint64` frame timeline value per queue; host checks completion via `vkGetSemaphoreCounterValue` / bounded `vkWaitSemaphores` (binary semaphores used strictly at WSI `Acquire`/`Present` edges). |
| **Inline Shader Modules** (`VK_KHR_maintenance5` & `maintenance6`) | Core in **1.4** (ext on 1.3) | `VkShaderModule` create/destroy lifecycle | On 1.4 (or 1.3 + `maintenance5`), chain `VkShaderModuleCreateInfo` directly into `VkPipelineShaderStageCreateInfo.pNext`; on bare 1.3, driver shim creates/destroys temporary `VkShaderModule` inside `create_graphics_pipeline`. |
| **Push Descriptors & 256-B Push Constants** (`VK_KHR_push_descriptor`) | Core in **1.4** (gated by `Vulkan14Features::pushDescriptor`) | `VkDescriptorPool` fragmentation for dynamic draws | Use 256-byte push constants (`128` B fallback on 1.3) for per-batch transforms/clip rects + Push Descriptors (or `VK_EXT_descriptor_indexing` bindless sampled-image array for `npkrender-gpu`'s image and glyph pages). |
| **Host Image Copy** (`VK_EXT_host_image_copy`) | Core in **1.4** (mandatory when no dedicated transfer queue exists) | Staging-buffer allocation + GPU copy cmd for small glyph/icon updates | When `hostImageCopy == VK_TRUE`, `npkvk-driver` uploads dirty glyph-atlas shelves directly from `Shm` via `vkCopyMemoryToImage` + `vkTransitionImageLayout`; otherwise routes through the persistent `Shm`/TLSF staging ring. |
| **Scalar Block Layout & Pipeline Robustness** | Required in **1.4** (`scalarBlockLayout`, `VK_EXT_pipeline_robustness`) | `std140` / `std430` vec3 padding bugs & OOB shader reads | All Nitpick<->SPIR-V structs use explicit natural scalar offsets (`scalarBlockLayout`) and pipelines enable `VK_PIPELINE_ROBUSTNESS_BUFFER_BEHAVIOR_ROBUST_BUFFER_ACCESS_2` where supported. |

#### Guaranteed Vulkan 1.3 vs Vulkan 1.4 Limit Thresholds Enforced by `npkvulkan`

| Limit Constant | Vulkan 1.3 Floor | Vulkan 1.4 Floor | `npkvulkan` Static Validation Rule |
| :--- | :---: | :---: | :--- |
| `maxPushConstantsSize` | `128` B | `256` B | `DeviceCaps.max_push_const_bytes`; SPIR-V validator rejects `PushConstant` blocks exceeding negotiated cap. |
| `bufferImageGranularity` | `<= 131,072` B | `<= 4,096` B | TLSF allocator segregates linear buffers from optimal images or aligns cross-type neighbours to `DeviceCaps.buf_img_granularity`. |
| `maxImageDimension2D` | `4,096` px | `8,192` px | Default `npkrender-gpu` glyph/image page size is `2048 x 2048` (safe on 100% of 1.3 & 1.4 devices), scaling to `4096 x 4096` when advertised. |
| `maxBoundDescriptorSets` | `4` | `7` | A pipeline layout uses `<= 4` sets (`Set 0`: frame globals, `Set 1`: bindless sampled images, `Set 2`: the push set, `Set 3`: a custom pass); §4.5 item 2. |
| `maxComputeWorkGroupInvocations` | `128` | `256` | Compute shaders validate `local_x * local_y * local_z <= DeviceCaps.max_wg_invocations`. |

### 2.2 Real 2025–2026 GPU & Vulkan CVEs and How `npkvulkan` Avoids or Contains Them

| CVE / Incident | Affected Component & Root Cause | Real-World Impact | How `npkvulkan` Avoids or Contains It |
| :--- | :--- | :--- | :--- |
| **`CVE-2026-5281`** | Chromium **Dawn** WebGPU/Vulkan backend — Use-After-Free (`CWE-416`), **CISA KEV actively exploited zero-day (Apr 2026, CVSS 8.8)** ([NVD](https://nvd.nist.gov/vuln/detail/cve-2026-5281)). | Arbitrary code execution inside in-process/privileged GPU host. | Nitpick resources use `(slot: int32, gen: uint32)` generation-counted handles (`PORT-VK-01`) with epoch-deferred retirement (`slot_retire_epoch < completed_timeline_val`), and the C driver runs out-of-process (`D-149`). |
| **`CVE-2026-40393`** | **Mesa NIR** shader compiler (`< 25.3.6` / `< 26.0.1`) — Unbounded stack `alloca` driven by shader struct field count -> OOB stack write ([NVD](https://nvd.nist.gov/vuln/detail/CVE-2026-40393)). | Untrusted/malformed SPIR-V corrupts driver thread stack. | `npkvulkan`'s pure-Nitpick SPIR-V validator (`PORT-VK-05`) enforces hard caps (`max_struct_members <= 128`, `max_id_bound <= 4,194,303`, `max_cfg_depth <= 64`) *before* any word crosses `NPKDRV03` into `libvulkan.so.1`! |
| **`CVE-2026-97620`** | Linux kernel `drm/xe` on Intel Xe2+ (Lunar Lake, Battlemage) — the untyped L1 dataport cache is not flushed before memory is released for reuse; fixed in 6.12.112 and 6.18.53 ([NVD](https://nvd.nist.gov/vuln/detail/CVE-2026-97620)). | Late L1 write-back leaks or corrupts another workload's memory. | Only the kernel update closes it: no user-space barrier or process split can. `npkvulkan` keeps its slabs alive for the life of the context, so it rarely releases memory, and it never treats fresh `VkDeviceMemory` as zeroed or trusted. |
| **`CVE-2026-19096` & `CVE-2026-5729`** | **Arm Mali** Valhall / 5th Gen **kernel** drivers (`r40p0–r56p0` and `r50p0–r54p3`, `r55p0`) — Use-After-Free through GPU memory operations; fixed in `r56p1` and `r56p0` ([NVD](https://nvd.nist.gov/vuln/detail/CVE-2026-19096)). | A local user process gains access to freed kernel-managed memory. | TLSF sub-allocator (`PORT-VK-04`) pools large stable `16–64 MiB` `VkDeviceMemory` slabs instead of calling `vkAllocateMemory`/`vkFreeMemory` per frame, so ordinary use stays off the affected path. A kernel bug is not contained by `D-149`: the driver update is the fix. |
| **`CVE-2026-24187` & `CVE-2026-24192`** | **NVIDIA** Linux Display Driver (`< 595.71.05`) — UAF and integer-conversion heap buffer overflow ([ALAS2023NVIDIA-2026-285](https://alas.aws.amazon.com/AL2023/ALAS2023NVIDIA-2026-285.html)). | Driver segfault / heap corruption taking down linked GUI apps. | `npkvk-driver` crashes outside the Nitpick TCB; `nbridge` reaps `pidfd`, surfaces `EDriverFault`, and `npkrender-scene` switches live to `npkrender-fb` without losing a single byte of application state! |
| **NVIDIA R610 `swapchain_maintenance1` & Unbounded `Acquire` Waits (2026)** | NVIDIA `610.57.04` fails to signal 2nd+ present fences after multiple `OUT_OF_DATE` ([NVIDIA Forum Sep 2026](https://forums.developer.nvidia.com/t/vk-khr-swapchain-maintainance1-present-fences-dont-get-signaled-after-multiple-out-of-date/382630), unverified report); a `vkAcquireNextImageKHR` with `timeout = UINT64_MAX` may block forever while the compositor holds every image. | Permanent UI freeze on window resize or minimize. | `npkvulkan` **forbids `UINT64_MAX` waits**: every `NPKDRV03` `extern` call carries a bounded `Duration:within` (the `VkDeadlines` of §4.1), and every `Acquire` and `WaitSemaphores` inside the driver uses a shorter Vulkan timeout than that, so an ordinary `VK_TIMEOUT` returns as a value before `nbridge` kills the child. The host skips acquire when the surface extent is `0 x 0` or the toolkit reports the window occluded. The rule does not depend on the report cited here. |

Of the identifiers in this table, `CVE-2026-5281` and `CVE-2026-40393` were checked against their public records in the third review; the others are unverified. No design rule or gate depends on an identifier: `AT-VK-12` and `AT-VK-18` name the vulnerability class and use reproducers written in this repository.

---

## 3. Repository Layout & Architecture (`shaglama/npkvulkan`)

Aligning directly with the existing `research/`, `roadmap/`, and `src/` directories in `shaglama/npkvulkan` (`8c9b515`):

```
npkvulkan/
├── LICENSE                                  # Existing Apache-2.0 (commit 8c9b515)
├── README.md                                # Architecture, D-149 supervision model & Lavapipe CI guide
├── nitpick.toml                             # Package manifest (--extra-picky=no-wildx, nbridge stdlib)
├── research/
│   └── NPKVULKAN-MASTER-BLUEPRINT.md        # This master blueprint
├── roadmap/
│   └── MILESTONES.md                        # What each gate has measured
├── scripts/
│   ├── ci.sh                                # Every gate, in parts that several machines can share
│   ├── build.sh                             # npkc --extra-picky=no-wildx static builder, at -O0 and -O2
│   ├── build_driver.sh                      # Builds the C11 driver against Nitpick's sdk/npkdrv.h (-Wall -Wextra -Werror), also with sanitizers and faults for the tests
│   ├── wire_header.py                       # Makes driver/npkvk_wire_abi.h of src/contracts/wire_opcodes.npk
│   ├── spirv_table.py                       # Makes src/spirv/spirv_table.npk of Khronos' grammar
│   ├── verify_seed.sh                       # Runs Phase-0 seed -O0/-O2 ELF parity + SROA -> ikos-pp -> ikos-analyzer SAFE gate
│   ├── verify_nikos.sh                      # Proves one entry of a program with NIKOS
│   └── nikos_gate.py                        # Prepares the IR for it and gives the verdict
├── driver/                                  # Outside Nitpick TCB (D-149 disposable supervised process, C11)
│   ├── third_party/vulkan/                  # WP-VK-04: unmodified Khronos Vulkan-Headers (vulkan_core.h, vulkan_xcb.h, vk_platform.h, vk_video/*.h; Apache-2.0 OR MIT), one pinned 1.4.x tag
│   ├── vk_dispatch_min.h                    # Function-pointer table for the entry points the driver calls, filled via dlopen("libvulkan.so.1"); types come from third_party/vulkan
│   ├── npkvk_wire_abi.h                     # Shared packed command-stream opcodes & result codes, made of src/contracts/wire_opcodes.npk
│   ├── npkvk_drv.h                          # What the driver's files share: the table of things, the state of a call, the functions of each file
│   ├── npkvk_video_abi.h                    # WP-VK-31: C side of video_opcodes.npk
│   ├── npkvk_video.c                        # WP-VK-31: VK_KHR_video_decode_queue caps, sessions, DPB & decode submit shared by all codecs
│   ├── npkvk_video_h264.c                   # WP-VK-31: wire -> StdVideoH264* conversion and bounds checks (likewise _h265.c, _av1.c, _vp9.c)
│   ├── npkvk_wsi.c                          # WP-VK-33: XCB surface & swapchain, headless surface, DMA-BUF image pool export, sync-file attach, SCM_RIGHTS send
│   ├── npkvk_device.c                       # Instance and device: which one is taken, its features and limits, the validation layer's messages, VK_EXT_device_fault
│   ├── npkvk_things.c                       # Buffers, images, memory, samplers, layouts, pipelines, the two descriptor sets: how each command is checked and done
│   ├── npkvk_frame.c                        # Barriers, renderings, draws, copies, dispatches, timestamps and the submit, checked and done the same way
│   └── npkvk_drv.c                          # sdk/npkdrv.h NPKDRV03 loop, environment, handle table (u32 slot+gen -> Vk*), two-pass batch interpreter, bounded timeouts
├── src/                                     # 100% --extra-picky=no-wildx verified Nitpick TCB
│   ├── contracts/
│   │   ├── handles.npk                      # PORT-VK-01: Generation-counted handles (VkAdapterId, VkBufferId, VkImageId, VkSamplerId, VkPipelineId, VkSwapchainId)
│   │   ├── types_limits.npk                 # PORT-VK-01: VkFormat, VkUsageFlags, VkStageFlags2, VkAccessFlags2, VkImageLayout, DeviceCaps, VkLimits
│   │   ├── video_opcodes.npk                # WP-VK-31: Video & YCbCr opcodes 0x0500..0x05FF, VkVideoCaps
│   │   └── wire_opcodes.npk                 # PORT-VK-02: NPKVK01 batched command-stream packet headers, opcodes, & D-179 extern:"npkvk_drv" interface
│   ├── bridge/
│   │   ├── driver_interface.npk             # PORT-VK-02: extern:"npkvk_drv", the four calls (the compiler makes their stubs)
│   │   ├── driver_supervisor.npk            # PORT-VK-02: nbridge::spawn_driver lifecycle, watchdog deadlines, stderr ring capture, clean reap/respawn
│   │   ├── telemetry_fault.npk              # WP-VK-28: VkFaultReport formatter (VK_EXT_device_fault ranges + stderr tail)
│   │   └── shm_arena.npk                    # PORT-VK-03: Sealed NPKDRV03 bulk region partitioner (call area, reply area, staging) + receiver for descriptors the driver sends (CLOEXEC, size check)
│   ├── memory/
│   │   ├── tlsf_allocator.npk               # PORT-VK-04: Pure-integer O(1) Two-Level Segregated Fit sub-allocator (fls/ffs bitmaps, bufferImageGranularity, dedicated fallback)
│   │   └── upload_ring.npk                  # PORT-VK-04: Timeline-fenced per-frame staging/uniform ring + nonCoherentAtomSize aligned flush calculator + hostImageCopy router
│   ├── spirv/
│   │   ├── spirv_builder.npk                # PORT-VK-05: Pure-Nitpick SPIR-V 1.6 word-stream builder (types, constants, scalarBlockLayout structs, GLSL.std.450 ops, CFG blocks)
│   │   ├── spirv_table.npk                  # The operands of every instruction, made of Khronos' grammar
│   │   ├── spirv_validator.npk              # PORT-VK-05: SPIR-V §2.4 11-section monotonicity, definition before use, ID < bound, & CVE-2026-40393 struct/CFG cap validator
│   │   └── compute_helpers.npk              # WP-VK-26: LocalSizeId compute dispatch, prefix-sum & timestamp-query helper builders
│   │                                        # (builtin_shaders.npk, PORT-VK-06, moved to npkrender-gpu: src/vulkan/shaders_*.npk)
│   ├── sync_graph/
│   │   ├── hazard_tracker.npk               # PORT-VK-07: Subresource state table & automatic VkImageMemoryBarrier2 / VkBufferMemoryBarrier2 hazard matrix (RAR/WAR/RAW/WAW)
│   │   └── render_graph.npk                 # PORT-VK-07: Topological pass DAG compiler, transient attachment aliasing, & Dynamic Rendering pass encoder
│   ├── encode/
│   │   ├── cmd_stream.npk                   # PORT-VK-08: Zero-syscall command-batch encoder (BeginRendering, BindPipeline, PushConstants, PushDescriptors, Draw*, Dispatch, Copy*)
│   │   ├── ycbcr_sampler.npk                # WP-VK-32: VkSamplerYcbcrConversion for NV12/P010 & shader-matrix fallback
│   │   ├── pipeline_cache.npk               # PORT-VK-09: Graphics & Compute pipeline state builders, inline ShaderModuleCreateInfo, & disk pipeline-cache persistence (XXH64/Zstd hook)
│   │   │                                    # (dual_source_lcd.npk, WP-VK-27, moved to npkrender-gpu: src/vulkan/lcd_blend.npk; the dualSrcBlend probe is in DeviceCaps)
│   │   └── descriptor_table.npk             # PORT-VK-09: Push-descriptor encoder + generation-checked bindless sampled-image / storage-buffer table
│   ├── wsi/
│   │   ├── swapchain_wsi.npk                # PORT-VK-10: XCB/Headless WSI surface & swapchain manager, 0x0 occlusion guard, resize recreate (the per-image present semaphores are the driver's)
│   │   └── dmabuf_export.npk                # PORT-VK-11: DmaBufSwapPool of VK_EXT_image_drm_format_modifier images (the Wayland & KMS present path: busy state, buffer age, resize) & headless linear readback for golden-frame CI
│   ├── api/
│   │   ├── npkvulkan_api.npk                # The one file that a program imports
│   │   ├── driver_link.npk                  # What the parts of a context share: the supervisor, the handles, who uses what, commands that wait for the next call
│   │   └── vulkan_ctx.npk                   # PORT-VK-12: Unified top-level VulkanContext facade consumed by npkrender-gpu & standalone Nitpick compute/3D apps
│   └── seed/
│       └── npkvulkan_seed.npk               # Phase-0 executable contract & NIKOS proof harness (Section 8)
├── tools/
│   └── files.npk                            # Files and arguments for the test programs
└── tests/                                   # wpNN_*.py runs wpNN_*.npk and compares; what each checks is written at its top
    ├── fixtures_spv.npk                     # WP-VK-14: the fixture shaders this repository's own tests draw with (it ships no shader)
    ├── data/                                # Modules of npkshader's compiler and of others, pictures
    └── suite.py                             # Building and running, the proof gate
```

---

## 4. Deep Technical Specifications & Exact Mathematical Contracts

### 4.1 `NPKDRV03` Supervised Vulkan Wire Protocol (`PORT-VK-02` & `PORT-VK-03`)

`npkvulkan` layers its batched GPU protocol directly over Nitpick's standard `nbridge.npk` (`NPKDRV03`, magic `0x4E504B4452563033`, ABI v3):

```nitpick
extern:"npkvk_drv" = {
    func:vkdrv_handshake_caps = int64(Bridge->:b, int64:req_api_ver, uint8[]:env_block, int64:resp_bulk_off, Duration:within);
    func:vkdrv_submit_batch   = int64(Bridge->:b, uint8[]:cmd_batch, int64:timeline_signal, Duration:within);
    func:vkdrv_poll_timeline  = int64(Bridge->:b, int64:min_timeline_val, Duration:within);
    func:vkdrv_present_frame  = int64(Bridge->:b, int64:swapchain, int64:img_idx, uint8[]:cmd_batch, int64:timeline_signal, Duration:within);
};
```

1. **`D-179` Interface Hash Verification**: `npkc` auto-generates `raw npkvk_drv_iface_hash()` using Nitpick's `D-179` FNV-1a seed **`0xCBF5DAE484222325`** and prime **`0x100000001B3`** over the canonical declaration strings (`vkdrv_handshake_caps=int64(int64,uint8[],int64);vkdrv_submit_batch=int64(uint8[],int64);...`). `driver/npkvk_drv.c` passes its `canon[]` table to `npkdrv_iface_hash(canon)` inside `npkdrv_init(&drv, expect_hash)`: any version skew fails at spawn (`EDriverSpawn`) before a single Vulkan command executes.
2. **What the Generated Stub and `nbridge` Fix (every design below follows from these)**:
   - **Bulk region ownership**: the stub marshals each call at bulk offset `0` (one 8-byte slot per scalar, two per slice, then the slice bytes, then the 8-aligned return word) and overwrites whatever was there. `shm_arena.npk` therefore reserves the front of the region for call marshalling (`CMD_AREA_BYTES`), starts the staging partition and `resp_bulk_off` after it, and `cmd_stream.npk` caps a batch so that slots + batch + return word fit inside it.
   - **Results are values, faults are errors**: a nonzero `WORK_COMPLETE` status becomes a bare `EDriverError` and the number is lost (only the stderr tail survives). `npkvk_drv` therefore keeps nonzero status for refused input and answers every Vulkan run-time result with status `0` and a return word. A word `>= 0` is the method's own value (the completed timeline value, an image index). A negative word is `-(((cmd_index + 1) << 8) | code)`, where `cmd_index` is the command the batch stopped at and `code` is `NPKVK_R_TIMEOUT = 1`, `SUBOPTIMAL = 2`, `OUT_OF_DATE = 3`, `SURFACE_LOST = 4`, `DEVICE_LOST = 5`, `OUT_OF_MEMORY = 6` or `OTHER = 7`. `vulkan_ctx.npk` turns codes `1..4` into a `PresentOutcome` value and codes `5..7` into the errors `EVkDeviceLost`, `EVkOutOfMemory` and `EVkFailed`. None of these is an `nbridge` error, and `EDriverError` never means device loss.
   - **Refusal is all-or-nothing, run-time failure is not**: the driver walks the whole batch once (opcode known, `word_len` inside the batch, every handle live, every offset and count inside its slab or partition) before it executes the first command, so a refused batch has changed nothing. A run-time failure stops at the failing command: the commands before it took effect, the ones after it did not. The host's allocator, hazard tracker and handle registry have by then recorded the whole batch, so `vulkan_ctx.npk` treats codes `5..7` from a frame batch as loss of the context (item 5), and it sends each object creation in a batch of its own so that `OUT_OF_MEMORY` there costs only that object.
   - **Replies wider than the return word** go to a reply partition (`RESP_AREA_BYTES`, directly behind `CMD_AREA_BYTES`): the capability block, the memory requirements of a new buffer or image (`size`, `alignment`, `memoryTypeBits`, the dedicated-allocation preference), the plane layouts of an exported image, pipeline-cache bytes. The host cannot place a TLSF block without the memory requirements, so creating a buffer or image is one round trip of its own, never part of a frame batch.
   - **The host does not trust a reply**: the driver can write the region at any time, so the host copies each reply out of `Shm` once into its own memory and validates the copy; it never reads a reply field from `Shm` twice. Every count, index, offset, size and enum in a reply is range-checked before use: an image index is below the image count, a timeline value is not below the last one seen and not above the last one signalled, `memoryTypeBits` lies inside the reported memory types, a plane count is `<= 4`, a plane's `offset + (height - 1) * pitch + width * 4` is inside the size `lseek` reports for its descriptor, a modifier is one the host offered, and the limits copied into `DeviceCaps` are clamped to the ranges of §2.1. A reply that fails a check is handled like `EDriverProtocol`: the host kills the driver and the context is lost.
   - **Descriptors from the driver** arrive one per packet after `WORK_COMPLETE` (item 4). The reply says how many follow; the host takes exactly that many with `recv_fd` before the next call (an unread packet would be parsed as the next `WORK_COMPLETE`), sets `FD_CLOEXEC` on each at once (`recv_fd` does not ask for `MSG_CMSG_CLOEXEC`), and closes them on every error path. A packet without a descriptor, or a descriptor that was not announced, is a protocol violation.
   - **One call in flight per `Bridge`**, and an expired `within` kills the child with `SIGKILL`: Vulkan timeouts inside the driver are always shorter than `within`. `within` is a watchdog, not a frame budget. Three kills lock the session onto the software backend, so it must not fire on an ordinary scheduling stall, a page-in after idle, or a slow first shader compile. `VkDeadlines` (`PORT-VK-01`, passed in `VkInitDesc`) carries the defaults: handshake and device creation `10 s`, each pipeline-creation call `30 s`, every other call `2 s`. The Vulkan-level waits for an image and for a timeline value default to `100 ms` and come back as `NPKVK_R_TIMEOUT`. A test that needs a fast kill (`AT-VK-24`) passes its own values.
   - **Empty child environment**: `spawn_driver` passes no `argv` and no `envp`. `env_block` carries an allowlisted set of `NAME=value\0` strings that the driver applies with `setenv` before `dlopen("libvulkan.so.1")`: `XDG_RUNTIME_DIR`, `DISPLAY`, `XAUTHORITY`, `HOME`, `XDG_CACHE_HOME`, `XDG_CONFIG_HOME`, `XDG_DATA_HOME`, `XDG_CONFIG_DIRS`, `XDG_DATA_DIRS`, `VK_DRIVER_FILES`, `VK_ICD_FILENAMES`, `VK_ADD_DRIVER_FILES`, `VK_LOADER_DRIVERS_SELECT`, `VK_INSTANCE_LAYERS`, `VK_LAYER_PATH`, `VK_LOADER_LAYERS_DISABLE` (so a test or a user can switch off an implicit layer that crashes), `MESA_VK_DEVICE_SELECT`, `LP_NUM_THREADS` (so CI can pin `lavapipe`'s thread count), `MESA_SHADER_CACHE_DIR`, `DRI_PRIME`, `__NV_PRIME_RENDER_OFFLOAD` and `__VK_LAYER_NV_optimus`. The driver allows no core dump of itself, because its end is only known when that is written; `NPKVK_CORE=1` does. The Vulkan loader finds ICD manifests through `HOME` and the `XDG_*` variables, libxcb finds `~/.Xauthority` through `HOME` when `XAUTHORITY` is unset, and Mesa and the NVIDIA driver keep their shader caches under `XDG_CACHE_HOME` or `HOME`; without those every start recompiles every shader. `LD_LIBRARY_PATH` cannot be applied this way, because the dynamic loader read it before `main`: where `libvulkan.so.1` is outside the default search path the host resolves its absolute path and sends it as `NPKVK_LIBVULKAN=<path>`. ICD libraries that such a system names without a path stay unreachable until `spawn_driver` can pass an `envp` (an open request to the Nitpick maintainers, listed in `roadmap/PHASE0-CHECKLIST.md`). The same block carries the host's own start parameters as `NPKVK_*` strings, which the driver parses and does not export: `NPKVK_GEN_SEED`, `NPKVK_DISPLAY_DEV`, `NPKVK_X11_VISUAL` and `NPKVK_GPU_WAIT_MS`. The wire methods and their `D-179` hash therefore stay as declared above.
   - Object creation, destruction and swapchain acquire are `cmd_batch` opcodes, not separate wire methods.
3. **Packed Command-Stream Batch Format (`cmd_batch`)**:
   - Every command inside `cmd_batch` is 8-byte aligned with a 64-bit header: `u16 opcode | u16 flags | u32 word_len` (in 32-bit words, `word_len >= 2`).
   - **Zero Pointers on Wire**: Every resource reference on the wire is a 64-bit packed handle `(gen: u32 << 32) | (slot: u32)`. `npkvk_drv.c` bounds-checks `slot < MAX_DRIVER_HANDLES` (`65,536`) and verifies `table[slot].gen == gen && table[slot].state == LIVE` before dereferencing the native `VkBuffer` / `VkImage` / `VkPipeline`. Forged or stale handles return status `NPKVK_ERR_BAD_HANDLE`, which reaches Nitpick as `EDriverError` with the code named on the stderr tail, rather than segfaulting.
   - **Single IPC Flush Per Frame**: A typical `npkrender-gpu` frame (`4–12` instanced draw calls, `1–3` atlas shelf uploads, `2–4` `Synchronization2` barriers) encodes `~640–1,400` bytes into `cmd_batch` and crosses `vkdrv_present_frame` in **one** `EXEC_NOTIFY` -> `WORK_COMPLETE` round-trip. That round trip is two context switches plus about ten host-side syscalls in `nbridge`'s `dispatch` (the send, the read, the stderr drain, the `waitid` liveness probe and the reactor registrations): tens of microseconds when both processes are warm, more when a core has to leave an idle state first. It is measured, not assumed (`AT-VK-16`).
4. **Staging Memory and Descriptor Passing (`PORT-VK-03`)**:
   - **Baseline (`NPKDRV03` Sealed `Shm` Bulk Arena)**: `npkvulkan` uses a `32 MiB` sealed `nbridge::Shm` region (`F_SEAL_SHRINK | F_SEAL_GROW | F_SEAL_SEAL` guaranteed by `shm_create_sealed`) already mapped into both processes at `INIT_REQ`: Nitpick writes vertices/glyphs/uniforms into the staging partition behind the call-marshalling and reply areas, and `npkvk_drv` issues `vkCopyMemoryToImage` (`VK_EXT_host_image_copy` in 1.4) or `memcpy` into its mapped `VkDeviceMemory` staging buffer. The driver consumes staged bytes inside the call that names them, so the host may reuse a staging slice as soon as that call returns. What the timeline fences is the driver-side staging buffer the GPU reads later; `FrameUploadRing` hands out its offsets. An upload larger than the staging partition is split into row bands over several calls: a `2048 x 2048` `Bgra8Premul` page is `16 MiB` and fits, a `4096 x 4096` page does not.
   - **Descriptors from the driver**: the driver sends a descriptor in a packet of its own **after** `WORK_COMPLETE` (`nbridge`'s dispatch reads exactly the `16` bytes of `WORK_COMPLETE` with `read()`, and a `read()` that reached the next packet would discard its `SCM_RIGHTS`), and Nitpick waits for the control socket and takes it with `nbridge`'s `recv_fd`. This is how the images of the DMA-BUF pool reach the host (§4.4).
   - **Deferred: host-mapped `DMA-BUF` staging slab (`VK_EXT_external_memory_dma_buf`)**: not part of the first release. It saves one `memcpy` of data that is a few hundred kilobytes per frame, and it works only where the exporter allows `mmap` of a Vulkan allocation, which several drivers refuse. If a profile later shows the copy matters, the design is: when `vkGetPhysicalDeviceExternalBufferProperties` reports `VK_EXTERNAL_MEMORY_FEATURE_EXPORTABLE_BIT` for the buffer usage with `VK_EXTERNAL_MEMORY_HANDLE_TYPE_DMA_BUF_BIT_EXT`, `npkvk_drv` allocates a `16–64 MiB` slab from a `HOST_VISIBLE` memory type with `VkExportMemoryAllocateInfo` and exports its fd via `vkGetMemoryFdKHR` (never `OPAQUE_FD`: outside Vulkan such a handle may only be duplicated, closed or passed on, not `mmap`ed). The host checks `lseek(fd, 0, SEEK_END) >= slab_size`, refuses a descriptor whose first `DMA_BUF_IOCTL_SYNC` (`0x40086200`) fails with `ENOTTY` (it is not a DMA-BUF, and a regular file could be truncated under the mapping), `mmap`s it (`MAP_SHARED`) and brackets CPU access with `DMA_BUF_IOCTL_SYNC` `START`/`END`.
5. **Loss and Recovery (`PORT-VK-12`)**: after any `EDriver*` error, a failed reply check, or codes `5..7` on a frame batch, the `VulkanContext` is lost. Every later call fails `EVkContextLost` without touching the bridge, and the only useful call is `vk_shutdown`, which reaps the driver and frees the host-side state. Nothing on the driver side survives, and there is no in-place device re-creation: recovery is a new `vk_init`, which starts a new driver. Its handle generations start at `VkInitDesc.gen_seed`, which the caller raises on every restart (`npkrender-gpu` passes on the seed that `npkrender-scene` derives from its `backend_epoch`), so a handle of the lost context cannot match a slot of the new one by accident. The caller creates everything again from its own descriptions: buffers, images, samplers, layouts, pipelines, and its swapchain or DMA-BUF pool. What the device had compiled comes back from the pipeline-cache file, so the pipelines cost little the second time; the toolkit destroys the `wl_buffer`s it made from the old pool. `OUT_OF_DATE`, `SUBOPTIMAL`, `SURFACE_LOST` and timeouts lose nothing: they are `PresentOutcome` values, and the caller recreates the surface or retries.

### 4.2 Pure-Nitpick Integer TLSF Memory Sub-Allocator (`PORT-VK-04`)

To eliminate driver `vkAllocateMemory` churn (`maxMemoryAllocationCount` can be as low as `4,096`) and keep per-frame work off the kernel allocation paths:

- **Two-Level Segregated Fit (`FL = 32` power-of-two classes `[2^7 .. 2^38]`, `SL = 16` linear subdivisions per class, `SL_LOG2 = 4`)**:
  - Mapping size `sz >= 128` to bin `(fl, sl)`:
    $$e = 63 - \text{clz64}(sz), \qquad fl = e - 7, \qquad sl = \left(sz \gg (e - 4)\right) \ \& \ 15$$
    Requests under `128` B are first rounded up to `128`, so `fl` runs `0..31`.
  - For allocation, round `sz` up by `(1 << (e - 4)) - 1` and recompute `e` from the rounded size (the addition can carry into the next power of two) before mapping, so every block in the chosen bin is guaranteed `>= sz`. Lookup is **`O(1)`** via `ctz32(sl_bitmap[fl] & (~0u << sl))`, falling back to `fl_next = ctz32(fl_bitmap & (~0u << (fl + 1)))`. Each mask is tested for zero before its `ctz32`, and `fl == 31` has no higher class (shifting a `uint32` by `32` traps `ShiftRange`).
  - Nitpick has no count-leading-zeros or count-trailing-zeros builtin (`BUILTIN_REFERENCE.md` lists none). `clz64` and `ctz32` are functions of `tlsf_allocator.npk`: a fixed ladder of six (five) compare-and-shift steps, `pure never fails`, with a `0` input answered as `64` (`32`). The bound stays constant; it is not a single instruction unless LLVM recognises the idiom.
  - `tlsf_alloc` takes the size and alignment the driver reported for the object (`VkMemoryRequirements`, from the reply partition of §4.1) and aligns inside the chosen block, returning the front padding to the free lists; `memoryTypeBits` selects the pool.
  - Metadata lives entirely inside a Nitpick slab array (`TlsfNode[]` in Verified Nitpick RAM, never inline inside GPU-mapped memory where GPU writes or hostile driver code could corrupt allocator pointers!).
- **Segregated Linear vs Optimal Pools**:
  - Pool Class `LINEAR_HOST` (`VkBuffer` + linear staging) and Pool Class `OPTIMAL_DEVICE` (`VK_IMAGE_TILING_OPTIMAL` textures/attachments) allocate from **separate `VkDeviceMemory` slabs** by default, guaranteeing zero `bufferImageGranularity` page-aliasing conflicts even on Vulkan 1.3 devices with `128 KiB` granularity! When unified memory forces mixed placement, `align_buffer_image_granularity` rounds cross-type boundaries to `DeviceCaps.buf_img_granularity` (`<= 4,096` B in Vulkan 1.4).
- **Non-Coherent Flush Clamping**: On heaps lacking `HOST_COHERENT_BIT`, `align_non_coherent_flush` rounds `[off, off + len]` outward to `nonCoherentAtomSize` and clamps the upper edge to `slab_size_bytes` (formally proven `SAFE` in Section 7!).

### 4.3 Pure-Nitpick SPIR-V 1.6 Builder & Structural Validator (`PORT-VK-05`)

- **Zero C++ Shader Toolchain**: `src/spirv/spirv_builder.npk` emits SPIR-V deterministically at build or init time. `npkrender-gpu` assembles its built-in UI shaders with it (Slug 2026 curve decoder, SDF rounded quad/border, Raph Levien `erf7` analytical box shadow, linear-light glyph/sprite compositor, backdrop blur; `PORT-GPU-05`), and this repository uses it for the fixture shaders of its own tests and for `compute_helpers.npk`. The builder emits 32-bit little-endian SPIR-V 1.6 words (`Magic = 0x07230203`, `Version = 0x00010600`, `Generator = 0`: the high 16 bits of that word are a tool ID assigned by the Khronos registry in `spir-v.xml`, so it stays `0` until Nitpick registers one).
- **Mandatory 11-Section Logical Order Validator (`spirv_validator.npk`)**: Every SPIR-V blob (whether built internally or loaded by a user application / the `npkshader` compiler) MUST pass `validate_spirv_module` before reaching `npkvk_drv`:
  1. `words.len >= 5` and `words.len <= 1,048,576` (`4 MiB` hard cap); `words[0] == 0x07230203`; `0x00010000 <= words[1] <= 0x00010600` with the top and bottom bytes `0`; `2 <= words[3] <= 4,194,303`; `words[4] == 0`.
  2. Linear instruction walk verifies `word_cnt = inst_w0 >> 16 >= 1` and `pc + word_cnt <= words.len`.
  3. Monotonic section state machine (`1: OpCapability` -> `2: OpExtension` -> `3: OpExtInstImport` -> `4: OpMemoryModel` [exactly 1!] -> `5: OpEntryPoint` -> `6: OpExecutionMode*` -> `7: Debug` -> `8: Annotations/Decorations` -> `9: Types/Constants/Globals` -> `10: Function Decls` -> `11: Function Bodies`).
  4. Single-assignment ID bitset/table check (`0 < result_id < id_bound`, defined before use except where SPIR-V allows a forward reference: `OpEntryPoint`, `OpExecutionMode*`, `OpName`/`OpMemberName`, annotation targets, `OpTypeForwardPointer`, block labels in branches and merges, `OpPhi` operands, and forward function calls), CFG structured-merge depth `<= 64`, and struct member count `<= 128` with explicit `Offset` decorations (blocking `CVE-2026-40393` class stack overflows).

The validator is structural. It does not build dominator trees, check types of operands, or replace `spirv-val`: its job is to keep malformed word streams and oversized structures away from the ICD's compiler, and CI runs `spirv-val` over every module this repository builds (`AT-VK-13`); `npkrender-gpu` does the same for its shaders (`AT-GPU-04`). The validator accepts everything `npkshader`'s emitter produces, which includes `OpDemoteToHelperInvocation` under the `DemoteToHelperInvocation` capability and `OpExecutionModeId` with `LocalSizeId`.

### 4.4 Presentation: X11 Swapchain, DMA-BUF Pool and Synchronisation (`PORT-VK-10`, `PORT-VK-11`)

The toolkit speaks Wayland and X11 on the wire itself. The driver therefore never holds a `wl_display`, and on X11 it holds a second connection of its own. The driver-side code of this section is `driver/npkvk_wsi.c` (`WP-VK-33`).

1. **Device selection.** `VkInitDesc` tells the driver what the host knows about the display: on Wayland the `main_device` `dev_t` from `zwp_linux_dmabuf_feedback_v1` (protocol version 4; `0` when the compositor offers only version 3), on KMS the `dev_t` of the card, on X11 the window's visual. The driver enumerates physical devices in loader order (which already honours `MESA_VK_DEVICE_SELECT` and `DRI_PRIME`), drops those below Vulkan 1.3 or without the features of §4.5, and prefers the one whose `VK_EXT_physical_device_drm` primary or render node equals that `dev_t`; on X11 it keeps only devices for which `vkGetPhysicalDeviceXcbPresentationSupportKHR` accepts the visual. Rendering on the compositor's own device avoids a cross-device copy on every frame. Without a match it takes the first remaining device and reports `DeviceCaps.same_device_as_display = false`; a pool on such a device offers only `DRM_FORMAT_MOD_LINEAR`, the one layout two devices can be expected to share, and if the consumer does not accept it `can_export_dmabuf` is `false`.
2. **X11 (`VK_KHR_xcb_surface`).** The driver `dlopen`s `libxcb.so.1`, connects with the forwarded `DISPLAY` and `XAUTHORITY` (or `HOME`), and creates the surface on the toolkit's window `XID`. The swapchain's Present and DRI3 traffic runs on the driver's connection. Rules:
   - The driver selects no events and, in every present call, calls `xcb_poll_for_event` until it returns nothing, freeing what it gets, so that stray errors do not accumulate.
   - The toolkit tells the driver the new size (it sees `ConfigureNotify` on its own connection) and the driver recreates the swapchain with `oldSwapchain`. `OUT_OF_DATE` and `SUBOPTIMAL` are values that lead to the same recreate.
   - The toolkit destroys the swapchain and the surface through the driver, and waits for that call to return, before it destroys the window. A window that vanishes first shows up as `NPKVK_R_SURFACE_LOST`, never as a fault.
   - A transparent window needs a 32-bit visual and `VK_COMPOSITE_ALPHA_PRE_MULTIPLIED_BIT_KHR`. When the surface does not offer it, `vk_surface_nature` says so and the toolkit uses an opaque window.
   - The contents of an acquired swapchain image are undefined, so its age is `0`. A caller that wants partial redraw on X11 renders into a retained offscreen image and copies it to the acquired image, passing the damage rectangles through `VK_KHR_incremental_present` when the device has it (`npkrender-gpu`'s X11 target does this).
   - When the X server offers no `DRI3` (a remote display), Mesa presents by copying through the X server. The driver reports `DeviceCaps.present_is_copy = true` so that `npkrender-scene` can prefer `npkrender-fb` there.
3. **Wayland and KMS (`DmaBufSwapPool`).** The host passes `DmaBufConstraints`: the DRM FourCC it wants (`ARGB8888` for a surface with alpha, `XRGB8888` otherwise; both are `VK_FORMAT_B8G8R8A8_UNORM`) and, for that format, the modifiers the consumer accepts in preference order (from the dmabuf feedback tranches on Wayland, from the plane's `IN_FORMATS` blob on KMS; at most `64`). The driver intersects them with `VkDrmFormatModifierPropertiesListEXT` for the usage `COLOR_ATTACHMENT | TRANSFER_SRC | SAMPLED`, creates each image with `VkImageDrmFormatModifierListCreateInfoEXT` (plus `VkImageFormatListCreateInfo` and `MUTABLE_FORMAT` for the `SRGB` view, which can shrink the usable modifier set), and replies with the modifier the implementation chose (`vkGetImageDrmFormatModifierPropertiesEXT`), the plane count and each plane's `offset` and `rowPitch` (`vkGetImageSubresourceLayout` with the `MEMORY_PLANE_i` aspect), followed by one descriptor per image from `vkGetMemoryFdKHR` (`DMA_BUF` handle type; the planes of a non-disjoint image share it). An empty intersection, or a device without `VK_EXT_image_drm_format_modifier` and `VK_EXT_external_memory_dma_buf`, gives `DeviceCaps.can_export_dmabuf = false`; the Wayland and KMS paths are then unavailable on that device and `npkrender-scene` uses `npkrender-fb`.
   - **Pool size and reuse.** Images are created on demand, at most `4` of one size (the driver has room for `4` more that are still shown in the size before); under a compositor that holds one buffer on screen and one pending, the steady state is `3`. Each image is exported once. The toolkit makes one `wl_buffer` (or one KMS framebuffer) per image and keeps it for the life of the image. The host owns the busy state: `vk_begin_frame` returns an image that is not busy together with its age, the toolkit's commit marks it busy, and `pool_released` clears it on `wl_buffer.release` (or on the page-flip event that replaced it). With every image busy and the pool at its cap, `vk_begin_frame` returns `NoFreeImage` and the frame is skipped, not blocked.
   - **Buffer age.** Nobody else writes a pool image, so its contents persist. `age` is `0` for a new image and otherwise counts as `EGL_EXT_buffer_age` does: `1` if the image holds the previous frame, `n` if it holds the frame presented `n` frames ago. The caller repaints the union of the damage of the last `age - 1` frames and of this one, and reports this frame's damage alone to the compositor (`wl_surface.damage_buffer`, `FB_DAMAGE_CLIPS`).
   - **Resize.** A new size retires the pool: no image is acquired from it again, each image is destroyed once it is not busy (the toolkit destroys its `wl_buffer`, the host closes the descriptor), and images of the new size are created on demand with age `0`. During an interactive resize that is at most one image creation per frame.
   - **Synchronisation.** The compositor must not sample an image before the GPU has finished it, and the driver must not render into an image the compositor is still reading. Completion side, in order of preference: (a) the frame's last submit signals a binary semaphore that the driver exports as a sync file (`VK_KHR_external_semaphore_fd`, `SYNC_FD`) and attaches to the image's DMA-BUF with `DMA_BUF_IOCTL_IMPORT_SYNC_FILE` (`0x40086203`, Linux 6.0), so the compositor's implicit synchronisation waits for it and the present call returns without waiting for the GPU; (b) where the export or the ioctl is missing, or the vendor driver takes no part in implicit synchronisation (`DeviceCaps.implicit_sync = false`, which is the case for `VK_DRIVER_ID_NVIDIA_PROPRIETARY`), the present call ends with a bounded wait on the frame's timeline value and returns `NPKVK_R_TIMEOUT` if it is not reached, and the toolkit does not commit that image. Reuse side: before the first command that writes a reused image the driver takes the DMA-BUF's read fences with `DMA_BUF_IOCTL_EXPORT_SYNC_FILE` (`0xC0086202`) and imports the sync file into a semaphore the submit waits on; without the ioctl it `poll`s the descriptor for `POLLOUT` under the acquire timeout. The `linux-drm-syncobj-v1` protocol is deferred: it needs a DRM syncobj timeline on a render-node descriptor and a transfer of a sync file to a timeline point (`DRM_IOCTL_SYNCOBJ_*`) on both sides of every frame, and paths (a) and (b) are correct without it on every driver, at the cost of the wait in (b).
   - **KMS.** The same pool feeds `npkrender-fb`'s `DrmKmsTarget`, which imports each descriptor once (`PRIME_FD_TO_HANDLE`, then `ADDFB2` with the modifier) and flips between the resulting framebuffers. The completion rules are the same; KMS drivers built on the GEM plane helpers wait for the fence that path (a) attaches.
4. **Headless and readback.** `VK_EXT_headless_surface` and plain offscreen rendering need neither a display nor a DMA-BUF: `readback_headless_rgba8` copies the image into a linear staging buffer and from there into `Shm`. CI uses the offscreen form, which needs no WSI extension at all.

### 4.5 Descriptors, Pipelines and Uploads (`PORT-VK-04`, `PORT-VK-09`)

1. **Required device features.** A device is accepted only with Vulkan 1.3 core (`dynamicRendering`, `synchronization2`, `maintenance4`, `shaderZeroInitializeWorkgroupMemory`, `timelineSemaphore`), `scalarBlockLayout`, push descriptors (core in 1.4, `VK_KHR_push_descriptor` on 1.3) and, for the bindless table, `runtimeDescriptorArray`, `descriptorBindingPartiallyBound`, `descriptorBindingSampledImageUpdateAfterBind` and `shaderSampledImageArrayNonUniformIndexing`. The Mesa desktop drivers, `lavapipe` and the NVIDIA driver have all of them. A device that lacks one is not used, and `vk_init` fails `EVkUnsupported`, which `npkrender-scene` answers by starting on `npkrender-fb`. `hostImageCopy`, `maintenance5`, `dualSrcBlend`, `VK_EXT_device_fault`, and the WSI and DMA-BUF extensions are optional and reported in `DeviceCaps`, as is `is_cpu_device` (the physical device type is `VK_PHYSICAL_DEVICE_TYPE_CPU`, as for `lavapipe`): a renderer that has a CPU path of its own should prefer it to a software Vulkan device outside tests.
2. **Descriptor layout.** A pipeline layout may contain only one push-descriptor set, so the four sets of §2.1 are laid out as follows. Set `0` (frame globals and lookup tables) is an ordinary set written once at start; the per-frame uniform block lives in the upload ring and is selected with a dynamic offset (`UNIFORM_BUFFER_DYNAMIC`), so the set itself never changes. Set `1` is the bindless sampled-image array: one ordinary set, allocated once at start from one `VkDescriptorPool` with `UPDATE_AFTER_BIND` and `PARTIALLY_BOUND`, sized `min(4096, maxDescriptorSetUpdateAfterBindSampledImages)`, whose slots are written with `vkUpdateDescriptorSets` outside any command buffer and recycled only after the timeline has passed their retirement value. Set `2` is the push set, written per batch with `vkCmdPushDescriptorSet`, at most `32` descriptors (the guaranteed `maxPushDescriptors`): whatever buffers and images a batch needs that are not in the bindless array (in `npkrender-gpu`: the instance records, the slot table, and the integer-format Slug curve and band pages). Set `3` belongs to a custom pass and is allocated from the same pool when that pass's pipeline is created. No descriptor set is allocated or freed inside a frame. A YCbCr sampler is an immutable sampler in a push-set layout of its own (`WP-VK-32`).
3. **Pipelines and first-use stalls.** Compiling a pipeline takes from milliseconds to seconds (`lavapipe` generates machine code per shader variant, and a cold vendor cache is not much faster), and with one call in flight nothing else can be drawn meanwhile. Therefore:
   - No pipeline is ever created inside a frame: `vk_create_pipeline` and `vk_warm_pipelines` are refused between `vk_begin_frame` and `vk_submit_and_present`.
   - `vk_warm_pipelines(ctx, descs, first, count)` creates `count` pipelines of a caller's list in one call, under the `30 s` deadline, and reports each one's compile time. The caller chooses the slice. This repository defines no pipeline set of its own: `npkrender-gpu` owns the closed set the UI needs and creates it one pipeline per call, between frames, so that no call holds the caller's thread longer than one compile.
   - A pipeline for a shader that arrives later (a `@gui_fragment` bundle) is created by an explicit `vk_create_pipeline` call outside the frame, and the caller draws a fallback until it returns. A module whose blocks use scalar layout is refused on a device without `scalarBlockLayout`; item 1 accepts no such device today, so this is a guard.
   - The `VkPipelineCache` is seeded from disk at `vk_init` and written back when the caller says its warm-up is complete (`vk_flush_pipeline_cache`), and again at shutdown if it grew. The file is `<cache_dir>/npkvulkan/<vendorID>-<deviceID>-<pipelineCacheUUID>.bin`, where `cache_dir` is `$XDG_CACHE_HOME`, else `$HOME/.cache`, else nothing is cached. It is at most `16 MiB`, and it is written to a temporary name in the same directory and renamed. The host checks the checksum and the header (`headerSize = 32`, `headerVersion = 1`, and `vendorID`, `deviceID` and the UUID equal to the live device) and sends nothing to the driver on a mismatch. The ICD's own shader cache lives under the forwarded `XDG_CACHE_HOME` or `HOME`.
4. **Image uploads.** `vk_upload_image_region` stages the texels in `Shm`. The driver uses `vkCopyMemoryToImage` when `hostImageCopy` is on and the image was created with `HOST_TRANSFER` usage (no command buffer and no barrier, legal while the image is in a layout listed in `pCopyDstLayouts`), else `vkCmdCopyBufferToImage2` from its staging buffer in the frame's command buffer, with the barriers the hazard tracker emits. A caller uploads dirty rectangles, not whole images (`npkrender-gpu`'s page writes). On both paths the render graph orders an upload before any draw of the same frame that samples it.

---

## 5. Frozen Port Contract (`PORT-VK-01..12`; `PORT-VK-06` moved, `11` live)

| Port ID | Module Path | Exported Types & Functions | Consumers |
| :--- | :--- | :--- | :--- |
| **`PORT-VK-01`** | `src/contracts/handles.npk`, `src/contracts/types_limits.npk` | `VkBufferId`, `VkImageId`, `VkSamplerId`, `VkPipelineId`, `VkSwapchainId` (`{ int32:slot; uint32:gen; }`), `HandleTable`, `new_handle`, `retire_handle`, `collect_handle`, Vulkan's numbers as constants, `DeviceCaps`, `VkLimits`, `VkDeadlines`, `PresentOutcome`, `DmaBufConstraints`, `DmaBufImage`, and the error kinds `EVkUnsupported`, `EVkDeviceLost`, `EVkOutOfMemory`, `EVkFailed`, `EVkContextLost` | All `npkvulkan` tracks & `npkrender-gpu` |
| **`PORT-VK-02`** | `src/contracts/wire_opcodes.npk`, `src/bridge/driver_interface.npk`, `src/bridge/driver_supervisor.npk`, `src/bridge/telemetry_fault.npk` | `extern:"npkvk_drv"`, `DriverSupervisor`, `spawn_vk_driver`, `check_driver_health`, `vk_call`, `vk_wait`, `vk_call_present`, `reap_vk_driver`, `VkFaultReport` (captures `VK_EXT_device_fault` + stderr tail), and with `WP-VK-31` (`VkVideoCaps` and the video opcodes in `src/contracts/video_opcodes.npk`) | `PORT-VK-03`, `PORT-VK-08`, `PORT-VK-12` |
| **`PORT-VK-03`** | `src/bridge/shm_arena.npk` | `SharedGpuSlab`, `alloc_ring_batch_slice`, `reply_slice`, `put_shared`, `get_shared`, `recv_driver_fds`, `verify_shm_extent` (the bridge itself seals the region); mapping an exported `DMA-BUF` slab is deferred (§4.1 item 4) | `PORT-VK-04`, `PORT-VK-08`, `PORT-VK-11` |
| **`PORT-VK-04`** | `src/memory/tlsf_allocator.npk`, `src/memory/upload_ring.npk` | `TlsfPool`, `tlsf_alloc`, `tlsf_free`, `GpuMemory`, `find_place`, `free_place`, `FrameUploadRing`, `stage_bytes`, `stage_image_rect`, `align_buffer_image_granularity`, `align_non_coherent_flush` | `PORT-VK-08`, `PORT-VK-12` |
| **`PORT-VK-05`** | `src/spirv/spirv_builder.npk`, `src/spirv/spirv_validator.npk` | `SpirvBuilder`, `spirv_builder`, `op_value`, `op_effect`, `op_glsl`, `op_entry_point`, `spirv_words` and the `op_type_*` family, `validate_spirv_module`, `SpirvReport`, `SpirvValError` | `PORT-VK-09`, `npkrender-gpu` (`PORT-GPU-05`), `npkshader`'s late tests |
| **`PORT-VK-06`** | moved | Moved to `npkrender-gpu` as `PORT-GPU-05` (`src/vulkan/shaders_*.npk`): the built-in UI shaders are that repository's. The id is not reused. | — |
| **`PORT-VK-07`** | `src/sync_graph/hazard_tracker.npk`, `src/sync_graph/render_graph.npk` | `ResourceStateTable`, `synth_sync2_barrier`, `RenderGraph`, `add_graphics_pass`, `add_compute_pass`, `add_transfer_pass`, `compile_render_graph` | `PORT-VK-12` |
| **`PORT-VK-08`** | `src/encode/cmd_stream.npk` | `CmdEncoder`, `cmd_begin_rendering`, `cmd_end_rendering`, `cmd_bind_pipeline`, `cmd_push_constants`, `cmd_push_descriptors`, `cmd_draw_indexed_instanced`, `cmd_dispatch`, `cmd_pipeline_barrier2` | `PORT-VK-07`, `PORT-VK-12` |
| **`PORT-VK-09`** | `src/encode/pipeline_cache.npk`, `src/encode/descriptor_table.npk` | `GraphicsPipelineDesc`, `ComputePipelineDesc`, `PipelineRegistry`, `BindlessTextureTable`, `serialize_pipeline_cache_blob`, `load_pipeline_cache_file`, `store_pipeline_cache_file` | `PORT-VK-12`, `npkrender-gpu` |
| **`PORT-VK-10`** | `src/wsi/swapchain_wsi.npk` | `WsiSurfaceDesc` (XCB, Headless), `create_surface`, `SwapchainState`, `acquire_next_image_bounded`, `present_bounded` (both return a `PresentOutcome`), `recreate_swapchain_on_resize`, `destroy_swapchain_and_surface` | `PORT-VK-12`, `npkrender-gpu` |
| **`PORT-VK-11`** | `src/wsi/dmabuf_export.npk` | `DmaBufSwapPool`, `pool_create`, `pool_choice`, `pool_age`, `pool_acquire`, `pool_present`, `pool_submitted`, `pool_released`, `pool_image`, `pool_resize`, `pool_destroy`, `is_good_file` | `PORT-VK-12`, `npkrender-gpu`, and through it the Wayland and KMS hosts |
| **`PORT-VK-12`** | `src/api/vulkan_ctx.npk`, `src/api/driver_link.npk` | `VulkanContext`, `VkInitDesc`, `FrameTarget`, `vk_init`, `vk_create_buffer`, `vk_create_image`, `vk_create_pipeline`, `vk_warm_pipelines`, `vk_flush_pipeline_cache`, `vk_upload_image_region`, `vk_surface_x11`, `vk_surface_dmabuf`, `vk_surface_resize`, `vk_surface_destroy`, `vk_begin_frame`, `vk_submit_and_present`, `vk_begin_work`, `vk_submit_work`, `vk_stage`, `vk_readback_frame`, `vk_timeline_reached`, `vk_driver_pid`, `vk_next_seed`, `vk_shutdown`, and with `WP-VK-31` (`vk_video_caps`, `vk_video_submit`, `vk_readback_planes`) | `npkrender-gpu` (which relays the video calls for `npkvideo`), standalone apps |

The shapes below fix what the presentation and recovery text of §4.1, §4.4 and §4.5 needs from the facade. Field order and the remaining signatures are settled by `WP-VK-01` and `WP-VK-23`; every function returns a `Result`.

```text
VkDeadlines   { handshake_ms, device_ms, pipeline_ms, call_ms, gpu_wait_ms }        defaults 10000, 10000, 30000, 2000, 100
VkInitDesc    { driver_path, deadlines, limits, most_version, display_dev (dev_t or 0), x11_visual (or 0),
                gen_seed (0 on first start; vk_next_seed of the lost context on a restart), cache_dir, env (allowlisted pairs), frame_block, frame_blocks }
PresentOutcome  Presented | Suboptimal | OutOfDate | SurfaceLost | TimedOut | NoFreeImage | Skipped
DmaBufConstraints { fourcc, modifiers[<= 64], modifier_count }
DmaBufImage   { file (owned by the pool), fourcc, modifier, width, height, plane_count, offset[4], pitch[4] }
FrameTarget   { outcome: PresentOutcome, image, index, age, width, height, second_format }     (all but outcome are valid only for Presented)

vk_init(desc) -> VulkanContext           vk_shutdown(ctx)           vk_is_lost(ctx)           vk_driver_pid(ctx)
vk_create_buffer(ctx, bytes, usage, home)      vk_create_image(ctx, desc)      vk_create_sampler      vk_create_layout      vk_destroy_*
vk_image_place(ctx, image)               -> its number in the table of images
vk_create_pipeline(ctx, desc)            vk_create_compute_pipeline          vk_warm_pipelines(ctx, descs[], first, count)     (outside a frame)
vk_flush_pipeline_cache(ctx)
vk_upload_image_region(ctx, image, level, x, y, width, height, bytes, stride)           vk_upload_buffer(ctx, buffer, offset, bytes)
vk_clear_image(ctx, image)                                                             nothing is in it, before what is uploaded after this
vk_stage(ctx, bytes, align)              -> Staged { buffer, offset, bytes }            bytes that shaders read in place, for one frame
vk_frame_block(ctx, bytes)               -> offset for cmd_bind_frame                   the numbers of set 0, binding 0; frame_blocks of them a frame
vk_surface_x11(ctx, window_xid, width, height, newest)   vk_surface_dmabuf(ctx, constraints, width, height)   vk_surface_offscreen(ctx, width, height)
vk_surface_resize(ctx, surface, width, height)           vk_surface_destroy(ctx, surface)        (returns before the caller destroys its window)
vk_begin_frame(ctx, surface)             -> FrameTarget        passes go into ctx.graph
vk_submit_and_present(ctx, surface, damage[])  -> PresentOutcome          vk_cancel_frame(ctx)
vk_begin_work(ctx)   vk_submit_work(ctx) -> timeline value     the same without a surface
vk_timeline_reached(ctx, value)  -> bool          vk_wait_for(ctx, value)
vk_readback_image(ctx, image, x, y, width, height, out)        vk_readback_frame(ctx, surface, out)       vk_read_buffer(ctx, buffer, offset, out)
vk_pool_image(ctx, surface, index)       -> DmaBufImage        (the toolkit builds its wl_buffer or framebuffer from it once)
vk_pool_submitted(ctx, surface, index)                         (the toolkit committed or flipped to it)
vk_pool_released(ctx, surface, index)                          (wl_buffer.release, or the flip that replaced it)
vk_video_caps(ctx)                       -> VkVideoCaps        (one entry per decode profile)
vk_video_submit(ctx, job)                -> timeline value     (returns once the decode is queued; never inside a frame)
vk_readback_planes(ctx, image, out_planes)                     (a decoded picture's planes, for checksums)
```

`vk_begin_frame` answers `Presented` when it hands out an image. When `vk_submit_and_present` answers `Presented` for a `DmaBufSwapPool`, the image is complete or carries its fence (§4.4), and the toolkit may commit it. `TimedOut`, `OutOfDate`, `SurfaceLost`, `NoFreeImage` and `Skipped` mean nothing is to be committed for this frame.

---

## 6. Parallel Zero-Collision Work-Package Breakdown (`31` WPs Across 6 Tracks; `WP-VK-13` and `WP-VK-27` moved to `npkrender-gpu`)

Once Phase 0 (`WP-VK-01..03`) freezes `src/contracts/*`, **6 parallel worker seats (`Track A..F`)** execute simultaneously with **zero shared writable file paths**:

| WP ID | Track | Exclusive Writable File Path(s) | Exact Deliverable & Technical Invariants | Depends On | Gate(s) |
| :--- | :---: | :--- | :--- | :--- | :--- |
| **`WP-VK-01`** | **Phase 0** | `nitpick.toml`, `src/contracts/handles.npk`, `src/contracts/types_limits.npk` | Generation-counted `(slot, gen)` handles in a table that gives a place away again only when the GPU is done with what was there, Vulkan's numbers for formats, stages, accesses, layouts and memory (`FORMAT_*`, `STAGE_*`, `ACCESS_*`, `LAYOUT_*`, `MEMORY_*`, compared with the vendored headers), `DeviceCaps`, `VkLimits`. | — | `AT-VK-01` |
| **`WP-VK-02`** | **Phase 0** | `src/contracts/wire_opcodes.npk`, `driver/npkvk_wire_abi.h`, `scripts/wire_header.py` | `wire_header.py` makes the C side of the Nitpick one. Matching Nitpick & C11 packed 8-byte-aligned command-stream opcodes (`0x0100..0x04FF`; `0x0500..0x05FF` is reserved for `WP-VK-31`), error status codes, and `extern:"npkvk_drv"` block (`D-179` FNV-1a interface hash). | `WP-VK-01` | `AT-VK-02` |
| **`WP-VK-03`** | **Phase 0** | `scripts/verify_seed.sh`, `scripts/build.sh`, `scripts/ci.sh`, `scripts/verify_nikos.sh`, `scripts/nikos_gate.py`, `tools/files.npk`, `src/seed/npkvulkan_seed.npk` | Automated `--extra-picky=no-wildx` builder + Phase-0 `-O0 == -O2` static ELF & `SROA -> ikos-pp -> ikos-analyzer` `SAFE` gate runner. | `WP-VK-02` | `AT-VK-03` |
| **`WP-VK-04`** | **Track A** *(Driver & Bridge)* | `driver/vk_dispatch_min.h`, `driver/third_party/vulkan/**` | Self-contained C11 Vulkan 1.3/1.4 loader shim (`dlopen("libvulkan.so.1")`, or the path in `NPKVK_LIBVULKAN`, + `vkGetInstanceProcAddr` / `vkGetDeviceProcAddr`) holding the table of function pointers the driver uses. Types, enums and `StdVideo*` structs come from an unmodified, pinned copy of the Khronos `Vulkan-Headers` (`vulkan/*.h`, `vk_video/*.h`; Apache-2.0 or MIT) under `driver/third_party/vulkan/`, with its tag and SHA-256 recorded beside it, so the build needs no system `<vulkan/vulkan.h>` and no hand-copied struct layout. | `WP-VK-02` | `AT-VK-04` |
| **`WP-VK-05`** | **Track A** *(Driver & Bridge)* | `driver/npkvk_drv.c`, `driver/npkvk_drv.h`, `driver/npkvk_device.c`, `driver/npkvk_things.c`, `driver/npkvk_frame.c`, `scripts/build_driver.sh`, `tests/wp05_driver.py` | C11 `sdk/npkdrv.h` `NPKDRV03` daemon in four files (requests, device, things, frames), about `2,000` lines: `npkdrv_init` hash check, environment allowlist applied with `setenv` before the loader is opened, Vulkan 1.4/1.3 instance+device init (`dynamicRendering`, `synchronization2`, `timelineSemaphore`, `scalarBlockLayout`, `maintenance4` for `LocalSizeId`, `maintenance5`, `pushDescriptor`, `hostImageCopy`, `device_fault`), `65,536`-slot generation-checked handle table whose generations start at the host's `gen_seed`, two-pass command-batch interpreter (validate every command, then execute; §4.1), reply partition writer (caps, memory requirements, plane layouts, pipeline-cache bytes), the return-word encoding of §4.1, a `VK_EXT_debug_utils` messenger that counts validation errors and warnings and returns the counts through an opcode, bounded timeouts. Opcodes `0x0500..0x05FF` and the window-system opcodes, with their extra extensions and queues, are in files of their own that `npkvk_drv.h` names; until `WP-VK-31` and `WP-VK-33` write them, they are refused. `build_driver.sh` compiles every `driver/*.c` with `-I driver/third_party`; `build_driver.sh --fault-inject` builds a second binary with `-DNPKVK_FAULT_INJECT`, the only build in which test opcode `0x04F0` (crash, hang, corrupt the ring, write a malformed reply, report device loss) exists. | `WP-VK-04` | `AT-VK-05`, `AT-VK-06` |
| **`WP-VK-06`** | **Track A** *(Driver & Bridge)* | `src/bridge/driver_supervisor.npk`, `src/bridge/driver_interface.npk`, `tests/wp06_bridge.npk`, `tests/wp06_bridge.py` | Nitpick `DriverSupervisor`: `nbridge::spawn_driver`, the `env_block` and `VkInitDesc` handshake, capability handshake unmarshaling into `DeviceCaps` (including `dual_src_blend` and `is_cpu_device`) with every count and size range-checked, the per-call-class `VkDeadlines`, decoding of the return word into `PresentOutcome` or a typed error, stderr diagnostic ring reader, poison/reap state machine. | `WP-VK-02` | `AT-VK-06` |
| **`WP-VK-07`** | **Track A** *(Driver & Bridge)* | `src/bridge/shm_arena.npk` | Slicer of the sealed `NPKDRV03` bulk region (call-marshalling area, reply area and staging partitions) + receiver for the descriptors the driver sends after a call (`nbridge::recv_fd` on `Bridge.ctrl`, exactly the announced count, `FD_CLOEXEC` set on each, closed again on any later error). The host-mapped `DMA-BUF` staging slab is deferred (§4.1 item 4) and is not part of this package. | `WP-VK-06` | `AT-VK-07` |
| **`WP-VK-08`** | **Track B** *(TLSF & Memory)* | `src/memory/tlsf_allocator.npk`, `tests/wp08_memory.npk`, `tests/wp08_memory.py` | Pure-integer `O(1)` TLSF sub-allocator (`FL=32, SL=16`, free bitmaps searched with `clz64`/`ctz32` written here as bounded compare-and-shift ladders, since Nitpick has no such builtin; size and alignment taken from the driver's `VkMemoryRequirements` reply; segregated `LINEAR_HOST` vs `OPTIMAL_DEVICE` pools, `align_buffer_image_granularity`, `VkMemoryDedicatedRequirements` bypass). | `WP-VK-01` | `AT-VK-08`, `AT-VK-09` |
| **`WP-VK-09`** | **Track B** *(TLSF & Memory)* | `src/memory/upload_ring.npk`, `tests/wp09_upload.npk`, `tests/wp09_upload.py` | Timeline-fenced ring allocator for dynamic vertices/uniforms/glyph shelves in a mapped buffer, staging of bytes and of rows of pixels through the shared memory (`align_non_coherent_flush` is in `tlsf_allocator.npk`, and the driver flushes), and `VK_EXT_host_image_copy` vs `vkCmdCopyBufferToImage2` router. | `WP-VK-07`, `WP-VK-08` | `AT-VK-10` |
| **`WP-VK-10`** | **Track B** *(TLSF & Memory)* | `tests/veil.npk`, `tests/words.npk`, `tests/batch.npk` | What the tests of `WP-VK-08` and `WP-VK-09` share, and in them the `100,000`-op deterministic PRNG alloc/free/coalesce torture test + `4,096` B (1.4) and `131,072` B (1.3) granularity & `nonCoherentAtomSize` boundary assertions. | `WP-VK-09` | `AT-VK-08..10` |
| **`WP-VK-11`** | **Track C** *(SPIR-V 1.6)* | `src/spirv/spirv_builder.npk` | Pure-Nitpick SPIR-V 1.6 word emitter: 5-word header, types (`Void`, `Bool`, `Int`, `Float`, `Vector`, `Matrix`, `Image`, `SampledImage`, `Array`, `RuntimeArray`, `Struct`), `scalarBlockLayout` `Offset`/`Block`/`DescriptorSet`/`Binding`/`PushConstant` decorations, `GLSL.std.450` extended instructions, structured `OpSelectionMerge`/`OpLoopMerge`. | `WP-VK-01` | `AT-VK-11` |
| **`WP-VK-12`** | **Track C** *(SPIR-V 1.6)* | `src/spirv/spirv_validator.npk`, `src/spirv/spirv_table.npk`, `scripts/spirv_table.py` | Pure-Nitpick SPIR-V 1.6 structural validator, by a table of all instructions that `spirv_table.py` makes from Khronos' own grammar (`SPIRV-Headers`, pinned): 11-section monotonicity, word-count bounds, single definition of every result id and definition before use in linear order outside `OpPhi` and forward-declarable operands (dominance proper is left to `spirv-val` in CI), `id < bound`, struct member cap (`<= 128`, defeating `CVE-2026-40393`), push-constant size check vs `DeviceCaps`. | `WP-VK-11` | `AT-VK-12` |
| **`WP-VK-13`** | moved | — | Moved to `npkrender-gpu` as `WP-GPU-06..09` (`src/vulkan/shaders_*.npk`). The built-in UI shaders (Slug, SDF rounded rectangle, `erf7` shadow, glyph and sprite quads, dual-Kawase blur) are assembled there with this repository's `SpirvBuilder`. The id is not reused. | — | — |
| **`WP-VK-14`** | **Track C** *(SPIR-V 1.6)* | `tests/wp12_spirv.npk`, `tests/wp12_spirv.py`, `tests/fixtures_spv.npk` | The fixture shaders this repository's tests draw with, built with `SpirvBuilder` (it ships no shader of its own): an instanced quad that reads a scalar-layout storage block in the vertex stage with depth test and write, a sampled-image quad, a dual-source blend pair, and a compute prefix sum. Valid & hostile SPIR-V test suite verifying 100% acceptance of the fixtures (and `spirv-val` parity when installed) + 100% rejection of 24 malformed/CVE-class binaries. | `WP-VK-12` | `AT-VK-11`, `AT-VK-12`, `AT-VK-13` |
| **`WP-VK-15`** | **Track D** *(Sync2 & Graph)* | `src/sync_graph/hazard_tracker.npk`, `tests/wp15_frames.npk`, `tests/wp15_frames.py` | Per-buffer and per-image-subresource state table (last write `stage2`/`access2`, the union of reader stages since that write, the stage/access scopes that write is already visible to, `layout`) + `synth_sync2_barrier` (a read is elided only when the last write is already visible to its stage and access, otherwise it gets a barrier from that write; `WAR` execution-only from every reader stage; `RAW`/`WAW`/layout full `VkImageMemoryBarrier2`/`VkBufferMemoryBarrier2`; a layout transition counts as a write). | `WP-VK-01` | `AT-VK-14` |
| **`WP-VK-16`** | **Track D** *(Sync2 & Graph)* | `src/sync_graph/render_graph.npk` | Acyclic render-graph builder & compiler: dead-pass culling, transient images that share one piece of memory (the lowest place that is free while an image is needed, the largest first), a pool of them that makes nothing new in a frame like the last one, a memory barrier where one takes the place of another, batched `VkDependencyInfo` barrier injection before `CmdBeginRendering` / `CmdDispatch`. | `WP-VK-08`, `WP-VK-15`, `WP-VK-18` | `AT-VK-15` |
| **`WP-VK-17`** | **Track D** *(Sync2 & Graph)* | `tests/wp16_graph.npk`, `tests/wp16_graph.py`, `tests/sync_rules.py` | Random graphs played through by Vulkan's rules for each piece of shared memory (`sync_rules.py`, which `WP-VK-15` uses for the hazard matrix) + multi-pass GUI render graph (`AtlasUpload -> ShadowPass -> MainDynamicRender -> BlurPass -> PresentTransition`) verification. | `WP-VK-16` | `AT-VK-14`, `AT-VK-15` |
| **`WP-VK-18`** | **Track E** *(Encode & Pipe)* | `src/encode/cmd_stream.npk` | Zero-syscall command-stream serializer writing aligned opcodes into a Nitpick-owned batch buffer capped to the wire's call-marshalling area (`BeginRendering`, `EndRendering`, `SetViewportScissor`, `BindPipeline`, `PushConstants`, `PushDescriptors`, `BindIndexVertex`, `Draw*`, `Dispatch`, `Copy*`, `PipelineBarrier2`). | `WP-VK-02` | `AT-VK-16` |
| **`WP-VK-19`** | **Track E** *(Encode & Pipe)* | `src/encode/pipeline_cache.npk`, `tests/wp19_pipelines.npk`, `tests/wp19_pipelines.py` | Graphics & Compute PSO descriptors (premultiplied `SrcOver` & dual-source LCD subpixel blend states, depth-test `GREATER_OR_EQUAL` for front-to-back opaque UI quads), inline `VkShaderModuleCreateInfo` (1.4), and versioned disk `VkPipelineCache` blob serializer with an `XXH64` checksum (written here, so that this repository needs none of the others) and an equality check of `vendorID`, `deviceID` and `pipelineCacheUUID` against the live device (`deviceID` is `0` on `lavapipe`, so zero is a legal value). Also `vk_warm_pipelines` (a caller's list, a caller's slice, a compile time per pipeline; the UI's closed set is `npkrender-gpu`'s `WP-GPU-11`), `vk_flush_pipeline_cache`, the refusal of any pipeline creation inside a frame, the cache file path, `16 MiB` cap and write-then-rename of §4.5, and the scalar-layout guard of `vk_create_pipeline`. | `WP-VK-02`, `WP-VK-12` | `AT-VK-17` |
| **`WP-VK-20`** | **Track E** *(Encode & Pipe)* | `src/encode/descriptor_table.npk` | Vulkan 1.4 Push Descriptor (`vkCmdPushDescriptorSet`) encoder for the push set (set `2`, at most `32` descriptors) + generation-validated bindless texture/sampler array manager (`Set 1`: one set from one pool, allocated once, sized `min(4096, maxDescriptorSetUpdateAfterBindSampledImages)`) with timeline-deferred slot recycling and an image that shows nothing in every place that has none; the set layout of §4.5. | `WP-VK-18` | `AT-VK-18` |
| **`WP-VK-21`** | **Track F** *(WSI & Readback)* | `src/wsi/swapchain_wsi.npk`, `tests/x11.py` | WSI surface & swapchain lifecycle (`VK_KHR_xcb_surface`, `VK_EXT_headless_surface`; an X11 `XID` is server-global, but `VK_KHR_wayland_surface` needs `wl_display*`/`wl_surface*` in the driver's own process, so Wayland windows present through `PORT-VK-11`): `VK_FORMAT_B8G8R8A8_UNORM` images with an additional `VK_FORMAT_B8G8R8A8_SRGB` view (`VK_KHR_swapchain_mutable_format`), `FIFO` / `MAILBOX` pacing, per-swapchain-image present binary semaphores, `0 x 0` extent / occlusion skip, bounded `Acquire`/`Present` timeouts, clean `OUT_OF_DATE` / `SUBOPTIMAL` recreate, all reported as `PresentOutcome`; the X11 ordering rules of §4.4 item 2 (resize from the toolkit, destroy before the window, composite alpha, `present_is_copy`). Host side only; the driver side is `WP-VK-33`. | `WP-VK-02`, `WP-VK-06`, `WP-VK-33` | `AT-VK-19`, `AT-VK-20` |
| **`WP-VK-22`** | **Track F** *(WSI & Readback)* | `src/wsi/dmabuf_export.npk`, `tests/wp22_pool.npk`, `tests/wp22_pool.py` | Offscreen `VK_EXT_image_drm_format_modifier` single-plane/multi-plane `DMA-BUF` fd exporter (`pPlaneLayouts->size = 0` import compliance) and the `DmaBufSwapPool` of §4.4 item 3: modifier negotiation from `DmaBufConstraints`, at most `4` images created on demand, host-owned busy state, buffer age, resize by retiring the pool, and the completion and reuse rules. `npkgui` commits a pool image on its own `wl_surface` via `zwp_linux_dmabuf_v1` when `vk_submit_and_present` answers `Presented`. + deterministic `VK_EXT_headless_surface` / offscreen `Bgra8Premul` readback into `Shm`. Host side only; the driver side is `WP-VK-33`. | `WP-VK-07`, `WP-VK-21`, `WP-VK-33` | `AT-VK-21` |
| **`WP-VK-23`** | **Integration** | `src/api/vulkan_ctx.npk`, `src/api/driver_link.npk` | Unified `VulkanContext` facade wiring `DriverSupervisor`, `SharedGpuSlab`, `TlsfPool`, `FrameUploadRing`, `SpirvValidator`, `RenderGraph`, `PipelineRegistry`, and `SwapchainState` with deterministic drop/reap ordering; the loss and recovery contract of §4.1 item 5 (`EVkContextLost`, a second `vk_init` with `gen_seed`; what was compiled comes back from the cache file); the video entry points `vk_video_caps`, `vk_video_submit`, `vk_timeline_reached` and `vk_readback_planes`, which a renderer calls between frames on behalf of a decoder. | `WP-VK-05`, `WP-VK-07`, `WP-VK-09`, `WP-VK-16`, `WP-VK-19`, `WP-VK-20`, `WP-VK-22` | `AT-VK-22` |
| **`WP-VK-24`** | **Integration** | `tests/wp23_context.npk`, `tests/wp23_context.py`, `tests/vulkan.py` | A program that draws with the library on Mesa `lavapipe`: front-to-back depth-culled instanced quads, translucent ones, a sampled image at four sizes, a dual-source blend through the sRGB view, a transient layer, a compute pass whose result is read back, random uploads by both ways compared with a model, things that come and go, and the measurement of `AT-VK-16`. The picture is compared with one that `wp23_context.py` calculates from the same description, not with a stored one. `vulkan.py` finds the ICD by globbing `lvp_icd*.json` (its name differs between distributions) and the validation layer; the tests fail where `lavapipe`, `VK_LAYER_KHRONOS_validation` or `spirv-val` is absent (packages `mesa-vulkan-drivers`, `vulkan-validationlayers`, `spirv-tools`). | `WP-VK-14`, `WP-VK-23` | `AT-VK-22`, `AT-VK-23` |
| **`WP-VK-25`** | **Integration** | — | In `tests/wp06_bridge.*` and `tests/wp23_context.*`: hostile GPU driver fault injection with the `--fault-inject` driver build, with a test deadline of `50 ms` for the hang: triggers (a) child `SIGSEGV`, (b) `sleep(10)` hang past the deadline, (c) corrupted `NPKDRV03` ring `tail`, (d) simulated `VK_ERROR_DEVICE_LOST`, and (e) malformed replies (counts, sizes, plane offsets and handle values out of range, a wrong number of descriptors) -> verifies the Nitpick process gets `EDriverFault` / `EDriverDeadline` / `EDriverProtocol` / `EVkDeviceLost` / `EDriverProtocol` respectively, that every later call fails `EVkContextLost`, and that a second `vk_init` renders the golden frame again, with `0` memory/fd leaks. | `WP-VK-23` | `AT-VK-24` |
| **`WP-VK-26`** | **Polish & Proof** | `src/spirv/compute_helpers.npk` | Helper builders for 1D/2D compute dispatches (`LocalSizeId` per Vulkan 1.3/1.4 deprecation of `WorkgroupSize`), storage-buffer prefix sums, and GPU timestamp queries (`timestampComputeAndGraphics` guaranteed in 1.4). | `WP-VK-12`, `WP-VK-23` | `AT-VK-13` |
| **`WP-VK-27`** | moved | — | Moved to `npkrender-gpu` as `WP-GPU-12` (`src/vulkan/lcd_blend.npk`): the LCD text blend states and their fallback. The `dualSrcBlend` probe is `DeviceCaps.dual_src_blend`, filled by `WP-VK-06`. The id is not reused. | — | — |
| **`WP-VK-28`** | **Polish & Proof** | `src/bridge/telemetry_fault.npk` | Structured `VkFaultReport` formatter parsing `VK_EXT_device_fault` vendor address ranges + last 4 KiB of `npkvk_drv` `stderr` diagnostic ring for `npkrender-gpu`'s `GpuFaultReport` and `npkrender-scene`'s failover logs. | `WP-VK-06` | `AT-VK-24` |
| **`WP-VK-29`** | **Polish & Proof** | `roadmap/MILESTONES.md` | What each gate has measured, on which versions, and what differs from this plan. `check_npkvulkan_plan.py` compares its gates with section 7. | `WP-VK-24`, `WP-VK-25`, `WP-VK-32`, `WP-VK-33` | `AT-VK-01..26` |
| **`WP-VK-30`** | **Polish & Proof** | `README.md`, `src/api/npkvulkan_api.npk`, `docs/scene.png`, `tests/wp30_readme.py` | Complete API quickstart, `D-149` supervision diagram, Vulkan 1.4/1.3 capability matrix, and `npkrender-gpu` integration examples. | `WP-VK-29` | `AT-VK-24` |
| **`WP-VK-31`** | **Track A** *(Driver & Bridge)* | `src/contracts/video_opcodes.npk`, `driver/npkvk_video_abi.h`, `driver/npkvk_video.c`, `driver/npkvk_video_h264.c`, `driver/npkvk_video_h265.c`, `driver/npkvk_video_av1.c`, `driver/npkvk_video_vp9.c` | Vulkan Video decode behind `NPKDRV03`, in C11 files of its own: a common part (sessions, memory, DPB images, YCbCr conversion; about `1,200` lines) and one file per codec that fills that codec's `StdVideo*` picture and parameter structs (about `700` lines each). The earlier `< 900` lines for all four codecs was not reachable. Order of work: H.264 first, then H.265, AV1 and VP9, each behind its own bit of the codec mask, so a codec that is not finished is reported absent. Opcodes `0x0500..0x05FF` to query `VkVideoCaps`, create and destroy a session with its memory and DPB images, update session parameters, decode one frame, and create a YCbCr conversion. `VkVideoCaps` holds the codec mask (H.264, H.265, AV1, VP9) and, per profile, the limits listed at the end of this row. The driver bounds-checks every offset, count and slot against the bitstream slab and the session's own limits before it fills a `StdVideo*` struct, in a validation function that does not touch the device and that `VKVID_VALIDATE_ONLY` runs alone, so the refusals are tested under ASan/UBSan on a device without a decode queue (`lavapipe`); a device without a decode queue reports codec mask `0`. Decode-to-graphics hand-off uses a queue-family ownership transfer and the timeline semaphore. Three things `npkvideo` needs (its section 3.3): the decode opcode returns once the work is queued and reports completion through the timeline value, so a frame never waits for a decode; `VkVideoCaps` has one entry per decode profile (supported or not, largest coded extent and level, `maxDpbSlots`, `maxActiveReferencePictures`, the two bitstream alignments, whether DPB and output images coincide, and for AV1 whether film grain is supported), because Vulkan reports video capabilities per profile; and a plane-readback opcode copies a decoded picture's planes into `Shm`. | `WP-VK-05`, `WP-VK-07` | `AT-VK-26` |
| **`WP-VK-32`** | **Track E** *(Encode & Pipe)* | `src/encode/ycbcr_sampler.npk`, `tests/wp32_ycbcr.npk`, `tests/wp32_ycbcr.py` | `VkSamplerYcbcrConversion` client for `NV12` (`G8_B8R8_2PLANE_420_UNORM`) and `P010` (`G10X6_B10X6R10X6_2PLANE_420_UNORM_3PACK16`): BT.601/709/2020 matrix, narrow/full range, chroma siting. Such a sampler must be an immutable sampler of its set layout, so it takes its own push-descriptor layout and PSO key, never the bindless table. Where `samplerYcbcrConversion` or the format feature is missing, a shader reads the two planes and multiplies with `ycbcr_rows`, whose numbers are made with integers alone. | `WP-VK-19`, `WP-VK-20`, `WP-VK-23` | `AT-VK-25` |
| **`WP-VK-33`** | **Track F** *(WSI & Readback)* | `driver/npkvk_wsi.c`, `tests/wp33_windows.py` | Driver side of §4.4, in C11, the window-system commands `0x03xx` and the present call: physical-device selection against the display `dev_t` (`VK_EXT_physical_device_drm`) or the X11 visual; `libxcb.so.1` by `dlopen`, with `xcb_connection_t`, `xcb_window_t`, `xcb_visualid_t` and the few libxcb functions it calls declared in this file so that no xcb development package is needed; the driver's own X connection, `VK_KHR_xcb_surface`, swapchain create and recreate with `oldSwapchain`, event draining, composite-alpha choice, `VK_KHR_incremental_present`; modifier intersection, image creation with `VkImageDrmFormatModifierListCreateInfoEXT`, plane-layout replies and `vkGetMemoryFdKHR` export with the descriptors sent over the control socket (`sendmsg` with `SCM_RIGHTS`, written here because `sdk/npkdrv.h` has no such helper); sync-file export, `DMA_BUF_IOCTL_IMPORT_SYNC_FILE` and `DMA_BUF_IOCTL_EXPORT_SYNC_FILE` with the fallbacks of §4.4; `VK_EXT_headless_surface`. | `WP-VK-05` | `AT-VK-19`, `AT-VK-20`, `AT-VK-21` |

*(Note: `WP-VK-04..22`, `WP-VK-31`, `WP-VK-32` and `WP-VK-33` partition across 6 concurrent tracks with strict single-writer file ownership—zero merge collisions. `driver/npkvk_wire_abi.h` is made by a script of `WP-VK-02` and never written by hand.)*

---

## 7. Machine-Checkable Acceptance Gates (`AT-VK-01..26`)

1. **`AT-VK-01` (Zero-Wildx & Keyword Hygiene)**: 100% of `src/**/*.npk` and `tests/**/*.npk` compile under `npkc --extra-picky=no-wildx` with `0` warnings and `0` `DEF-235` reserved-keyword violations.
2. **`AT-VK-02` (`D-179` Wire Hash Lockstep)**: `raw npkvk_drv_iface_hash()` in Nitpick equals `npkdrv_iface_hash(canon)` in `driver/npkvk_drv.c` bit-for-bit; mutating one parameter type triggers immediate `EDriverSpawn` handshake refusal.
3. **`AT-VK-03` (NIKOS Soundness Proof)**: All pure validator, TLSF, and barrier modules pass `SROA -> ikos-pp -> ikos-analyzer -d=var-pack-dbm-congruence -a=boa -a=dbz -a=nullity -a=prover` with `0` errors and `0` warnings (`SAFE`).
4. **`AT-VK-04` (Zero Build-Time Vulkan SDK Hard Dependency)**: `scripts/build_driver.sh` compiles `driver/npkvk_drv.c` cleanly with `-Wall -Wextra -Werror -std=c11` using `driver/vk_dispatch_min.h`, the vendored headers under `driver/third_party/vulkan/` and `sdk/npkdrv.h` alone, on a machine with no Vulkan development package installed; the vendored files match their recorded SHA-256.
5. **`AT-VK-05` (Vulkan 1.4 / 1.3 Negotiation)**: `npkvk_drv` negotiates Vulkan 1.4 on Mesa 25+ (`lavapipe`/RADV/ANV/NVK) and falls back cleanly to Vulkan 1.3 when 1.4 is absent, accurately populating `DeviceCaps`.
6. **`AT-VK-06` (Generation-Checked Driver Handle Table)**: Submitting a forged or retired `(slot, gen)` handle in `cmd_batch` returns `EDriverError` (`NPKVK_ERR_BAD_HANDLE` on the stderr tail) with no command of that batch executed (the first pass of §4.1 refused it) and `0` invalid pointer dereferences in `npkvk_drv` under ASan/UBSan; the bridge stays usable for the next call.
7. **`AT-VK-07` (Sealed `Shm` & Verified External-FD Mapping)**: `shm_seal_holds` confirms `F_SEAL_SHRINK | F_SEAL_GROW | F_SEAL_SEAL` on the `NPKDRV03` bulk region; the call, reply and staging partitions do not overlap and lie inside the mapping; every descriptor received from the driver has `FD_CLOEXEC` set, and a reply announcing more descriptors than the opcode allows is `EDriverProtocol`.
8. **`AT-VK-08` (`O(1)` TLSF Coalescing & Zero Fragmentation Leak)**: `100,000` random allocations/frees coalesce back to a single free root block of exact initial slab size with `0` leaked bytes.
9. **`AT-VK-09` (`bufferImageGranularity` Compliance)**: Linear and optimal allocations either reside in segregated slabs or satisfy `align_buffer_image_granularity` (`4,096` B in 1.4; `131,072` B simulated 1.3) checked by the allocator's own assertion on every bind (granularity aliasing is not a valid-usage error, so the validation layer does not report it).
10. **`AT-VK-10` (`nonCoherentAtomSize` Clamping)**: `align_non_coherent_flush` rounds `[off, len]` to `atom_sz` and clamps strictly `<= slab_size` at tail boundaries (`0` `VUID-VkMappedMemoryRange-size-01390` errors).
11. **`AT-VK-11` (Pure-Nitpick SPIR-V 1.6 Determinism)**: Every module the fixture builders of `tests/fixtures_spv.npk` and `compute_helpers.npk` emit is byte-for-byte identical under `-O0` and `-O2`, with zero external C++ compiler calls. (`npkrender-gpu`'s `AT-GPU-04` holds its shaders to the same rule.)
12. **`AT-VK-12` (SPIR-V Structural & `CVE-2026-40393` Defense)**: `validate_spirv_module` rejects 24/24 malformed binaries (bad magic, truncated instruction words, reversed §2.4 sections, `result_id >= bound`, `> 128` struct fields, `> 64` merge nesting).
13. **`AT-VK-13` (Khronos `spirv-val` / Mesa NIR Acceptance)**: Every SPIR-V 1.6 module produced by `tests/fixtures_spv.npk` and `compute_helpers.npk` passes `spirv-val --target-env vulkan1.3` and compiles into a live Vulkan 1.4 PSO on Mesa `lavapipe` with `0` validation errors.
14. **`AT-VK-14` (`Synchronization2` Hazard Matrix Exactness)**: `synth_sync2_barrier` elides a barrier only for reads whose stage and access the last write is already visible to, covers a second reader in a new stage with a barrier from that write (`W -> R(vertex) -> R(fragment)`), emits `0`-access execution barriers on `WAR` from all reader stages, and emits exact `srcAccessMask`/`dstAccessMask` + layout transitions on `RAW`/`WAW`.
15. **`AT-VK-15` (Render-Graph Dead-Pass Culling & Transient Aliasing)**: Unused render passes are culled and non-overlapping transient color/blur attachments reuse TLSF memory without `VUID-vkCmdPipelineBarrier2-*` hazards.
16. **`AT-VK-16` (Single-IPC-Flush Command Batching)**: Recording `1,000` draw/state commands makes no call to the driver, and a frame of the scene makes at most two: one that takes its image and one that carries all of it (counted by the supervisor). The same program measures cost on `lavapipe`, `-O2`, `10,000` iterations after `1,000` warm-up, timed with `CLOCK_MONOTONIC`, and prints machine, kernel, p50 and p99: (a) the p50 round trip of `vkdrv_submit_batch` with an empty batch is at most `1.5` times the p50 of `vkdrv_poll_timeline` asked for a value already reached (the cheapest call the wire has), measured in the same run; (b) for the reference scene of `AT-VK-22`, the time spent in dispatch calls minus the driver's own reported execution time is at most `2 %` of a `16.67 ms` frame (`333 us`) at p50. No absolute round-trip figure is a gate; it depends on the machine and is recorded, not asserted.
17. **`AT-VK-17` (Inline `Maintenance5` PSO & Pipeline Cache Integrity)**: Corrupted disk pipeline-cache blobs fail the `XXH64` check and rebuild cleanly without forwarding corrupt bytes to `vkCreatePipelineCache`; a blob over `16 MiB` or with a foreign `pipelineCacheUUID` is ignored; a write interrupted before the rename leaves the old file intact. A `vk_create_pipeline` between `vk_begin_frame` and `vk_submit_and_present` is refused, and the driver's own count of pipelines doesn't change across the fixture scene, and `vk_warm_pipelines` reports a compile time for each pipeline of the slice it was given.
18. **`AT-VK-18` (Timeline-Safe Bindless & Push Descriptors)**: Texture slots are never recycled until `completed_timeline_val >= retire_timeline_val` (defeating `CVE-2026-5281` UAF class). Across `1,000` frames the driver makes `0` `vkAllocateDescriptorSets` calls between `vk_begin_frame` and `vk_submit_and_present`, and every pipeline layout has at most one push-descriptor set, of at most `32` descriptors.
19. **`AT-VK-19` (Per-Swapchain-Image Semaphore Isolation)**: `SwapchainState` allocates `image_count` dedicated present binary semaphores (`0` semaphore-reuse validation errors during rapid resize). Run against `VK_EXT_headless_surface` in CI and against `VK_KHR_xcb_surface` under `Xvfb` when it is installed (the test says which it ran); under `Xvfb`, destroying the window before the swapchain yields `SurfaceLost` and no driver fault.
20. **`AT-VK-20` (Zero Infinite WSI Stalls)**: Minimized (`0 x 0`) or occluded windows skip acquire immediately, and all `vkAcquireNextImageKHR` / semaphore waits enforce finite deadlines (`VkDeadlines.gpu_wait_ms`, always shorter than the call's `within`), so an expired wait is the value `TimedOut` and the driver is not killed for it.
21. **`AT-VK-21` (`DMA-BUF` Modifier & Headless Readback)**: Offscreen `Bgra8Premul` readback and `DMA-BUF` export respect row pitch and `pPlaneLayouts->size == 0` import rules. On a device that exports `DMA-BUF` (`lavapipe` does when `/dev/udmabuf` is usable; the test reports a skip otherwise), a `DmaBufSwapPool` frame is checked end to end: the host maps the received descriptor, brackets the read with `DMA_BUF_IOCTL_SYNC`, and finds the same bytes as `vk_readback_frame`, using the replied modifier, offsets and pitches. On every device the pool's host-side rules are checked against a scripted driver: never more than `4` images, a busy image is never handed out, ages follow the `EGL_EXT_buffer_age` meaning over a `3`-image rotation, a resize retires every old image exactly once, and `NoFreeImage` is returned without blocking.
22. **`AT-VK-22` (End-to-End Lavapipe Golden Frame)**: `tests/wp23_context.npk` renders the fixture scene of `WP-VK-24` on CPU Vulkan 1.4 and 1.3 at `1280 x 720` (the UI's own golden scenes are `npkrender-gpu`'s `AT-GPU-07..16`); the readback is byte-identical between the `-O0` and `-O2` host builds in the same run (same `lavapipe`), and every channel is within `2/255` of the picture that the test calculates from the scene's description, with at most `1 %` of pixels more than `1/255` off.
23. **`AT-VK-23` (Zero Vulkan Validation Layer Warnings)**: Running the full `tests/*` suite under `VK_INSTANCE_LAYERS=VK_LAYER_KHRONOS_validation` (forwarded to `npkvk_drv` in the handshake's `env_block`) emits `0` errors and `0` warnings, read from the driver's message counters, not from stderr text. The test first checks that the layer is loaded (`vkEnumerateInstanceLayerProperties` through the driver) and fails if it is not, so a missing layer cannot pass the gate.
24. **`AT-VK-24` (`D-149` Driver Crash & Hang Survival)**: Killing `npkvk_drv` with `SIGSEGV`, hanging it past deadline, or poisoning ring `tail` returns `EDriverFault` / `EDriverDeadline` / `EDriverProtocol` cleanly to Nitpick with `0` leaked fds or `Shm` mappings (the count of `/proc/self/fd` and of `/proc/self/maps` lines is the same before `vk_init` and after `vk_shutdown`). Simulated device loss returns `EVkDeviceLost`; each malformed reply of `WP-VK-25` returns `EDriverProtocol` with no out-of-range host read (the host build runs with its bounds checks on). After each of these, every call but `vk_shutdown` fails `EVkContextLost`, and a second `vk_init` with the next `gen_seed` renders the golden frame of `AT-VK-22` while every handle from the first context is refused.
25. **`AT-VK-25` (YCbCr Sampling Accuracy)**: On `lavapipe`, `NV12` and `P010` test patterns sampled through `VkSamplerYcbcrConversion` and through the shader-matrix fallback both stay within `1/255` per channel of the ITU-R float64 reference, for every matrix and range.
26. **`AT-VK-26` (Vulkan Video Decode & Refusal)**: On a device with a decode queue, recorded decode jobs (the per-picture parameters and bitstream slices of short H.264, H.265 and AV1 conformance streams, captured once from a parser and committed under `tests/data/`, since this repository is built before `npkvideo` and has no parser) decode to planes whose checksums, read through the plane-readback opcode, equal the published frame checksums; decoding whole streams end to end is `npkvideo`'s `AT-VID-26`; on one without, the test says it skipped decode, and `VkVideoCaps` reports codec mask `0`. On every device, out-of-range slots, offsets, sizes and stale session handles are refused with `0` ASan/UBSan reports in `npkvk_drv`; on a device without a decode queue this runs through the `VKVID_VALIDATE_ONLY` opcode, which performs the same checks and stops before any Vulkan call. A codec whose file is not finished is absent from the codec mask and its streams are reported as skipped.

---

## 8. Live-Verified Phase-0 Nitpick Seed (`npkc --extra-picky=no-wildx` + NIKOS `SAFE`)

The following Phase-0 seed (`npkvulkan_seed.npk`) was compiled and formally verified live on **2026-12-27** against:
- **`npkc --extra-picky=no-wildx`** (commits `3f8b455` and `2ab8d2c`) -> static zero-libc ELFs at `-O0` and `-O2` both exited with code **`0`**.
- **NIKOS (`opt SROA` -> `ikos-pp -opt=basic` -> `ikos-analyzer -d=var-pack-dbm-congruence -a=boa -a=dbz -a=nullity -a=prover`)** -> **`63` checks: `34` ok, `29` unreachable, `0` errors, `0` warnings**. This covers the calls the harness makes with fixed arguments, not every input, and NIKOS does not model Nitpick traps such as `IntOverflow`; discharge `npkc --obligations` for those.

```nitpick
// Phase-0 Executable Seed & NIKOS Formal Soundness Harness for npkvulkan (shaglama/npkvulkan).
mod:npkvulkan_seed;

pub fixed uint32:SPIRV_MAGIC_LE      = 119734787u32; // 0x07230203
pub fixed uint32:SPIRV_VER_1_0       = 65536u32;     // 0x00010000
pub fixed uint32:SPIRV_VER_1_6       = 67072u32;     // 0x00010600
pub fixed uint32:SPIRV_MAX_ID_BOUND  = 4194303u32;   // SPIR-V universal limit on the ID bound

#[derive(Copy)] pub struct:VkDeviceHandle   = { int64:slot; uint32:gen; };
#[derive(Copy)] pub struct:VkBufferHandle   = { int64:slot; uint32:gen; };
#[derive(Copy)] pub struct:VkImageHandle    = { int64:slot; uint32:gen; };
#[derive(Copy)] pub struct:VkPipelineHandle = { int64:slot; uint32:gen; };

// 1. Pure-Nitpick SPIR-V 1.6 Header & Instruction Bounds Validator (defeats malformed shader OOB/stack-overflow CVEs like CVE-2026-40393).
pub func:validate_spirv_inst = bool(uint32:magic, uint32:ver, uint32:id_bound, uint32:inst_word0, uint32:rem_words, uint32:res_id, int64:prev_sec, int64:curr_sec) pure never fails {
    if (magic != 119734787u32) { pass false; }
    // Version word is `0x00MMmm00`: the low byte must be zero, and only 1.0 .. 1.6 are accepted.
    if ((ver < 65536u32) || (ver > 67072u32) || ((ver & 255u32) != 0u32)) { pass false; }
    if ((id_bound < 2u32) || (id_bound > 4194303u32)) { pass false; }
    uint32:word_cnt = inst_word0 >> 16u32;
    if ((word_cnt < 1u32) || (word_cnt > rem_words)) { pass false; }
    if (res_id >= id_bound) { pass false; }
    // SPIR-V §2.4 logical layout sections 1..11 must be monotonically non-decreasing.
    if ((prev_sec < 1i64) || (curr_sec < prev_sec) || (curr_sec > 11i64)) { pass false; }
    pass true;
};

// 2. Integer TLSF Sub-Allocator `bufferImageGranularity` & `nonCoherentAtomSize` Alignment Invariants.
pub func:align_buffer_image_granularity = int64(int64:offset_bytes, int64:granularity, bool:crosses_linear_optimal) pure never fails {
    int64:safe_off = is (offset_bytes < 0i64) : 0i64 : (is (offset_bytes > 17179869184i64) : 17179869184i64 : offset_bytes);
    if (!crosses_linear_optimal) { pass safe_off; }
    // Vulkan 1.4 guarantees max bufferImageGranularity <= 4096 (131072 in Vulkan 1.3); must be power of two in [1, 131072].
    int64:g = is (granularity <= 1i64) : 1i64 : (is (granularity > 131072i64) : 131072i64 : granularity);
    int64:rem = safe_off % g;
    if (rem == 0i64) { pass safe_off; }
    pass (safe_off + (g - rem));
};

#[derive(Copy)]
pub struct:FlushSpan = {
    int64:aligned_off;
    int64:aligned_len;
};

pub func:align_non_coherent_flush = FlushSpan(int64:raw_off, int64:raw_len, int64:atom_sz, int64:heap_sz) pure never fails {
    int64:hsz = is (heap_sz < 0i64) : 0i64 : (is (heap_sz > 17179869184i64) : 17179869184i64 : heap_sz);
    int64:asz = is (atom_sz <= 1i64) : 1i64 : (is (atom_sz > 4096i64) : 4096i64 : atom_sz);
    int64:roff = is (raw_off < 0i64) : 0i64 : (is (raw_off > hsz) : hsz : raw_off);
    int64:max_rem = hsz - roff;
    int64:rlen = is (raw_len < 0i64) : 0i64 : (is (raw_len > max_rem) : max_rem : raw_len);
    int64:down_off = roff - (roff % asz);
    int64:hi_raw = roff + rlen;
    int64:hi_rem = hi_raw % asz;
    int64:hi_up = is (hi_rem == 0i64) : hi_raw : (hi_raw + (asz - hi_rem));
    int64:hi_clamped = is (hi_up > hsz) : hsz : hi_up;
    pass FlushSpan{ aligned_off: down_off, aligned_len: hi_clamped - down_off };
};

// 3. Render-Graph `VK_KHR_synchronization2` Automatic Hazard & Image-Layout Barrier Synthesizer.
#[derive(Copy)]
pub struct:Sync2Barrier = {
    bool:needs_barrier;
    int64:src_stage_mask;
    int64:src_access_mask;
    int64:dst_stage_mask;
    int64:dst_access_mask;
    bool:transition_layout;
};

pub func:synth_sync2_barrier = Sync2Barrier(int64:prev_stage, int64:prev_access, bool:prev_write, int64:prev_layout, int64:next_stage, int64:next_access, bool:next_write, int64:next_layout) pure never fails {
    bool:layout_changed = (prev_layout != next_layout);
    // Read-After-Read with identical image layout requires ZERO barrier!
    if ((!prev_write) && (!next_write) && (!layout_changed)) {
        pass Sync2Barrier{
            needs_barrier: false,
            src_stage_mask: 0i64,
            src_access_mask: 0i64,
            dst_stage_mask: 0i64,
            dst_access_mask: 0i64,
            transition_layout: false
        };
    }
    // Write-After-Read without layout transition requires execution dependency ONLY (`srcAccessMask = 0, dstAccessMask = 0`).
    if ((!prev_write) && next_write && (!layout_changed)) {
        pass Sync2Barrier{
            needs_barrier: true,
            src_stage_mask: prev_stage,
            src_access_mask: 0i64,
            dst_stage_mask: next_stage,
            dst_access_mask: 0i64,
            transition_layout: false
        };
    }
    // Read-After-Write, Write-After-Write, or Image Layout Transition requires full memory availability + visibility barrier.
    int64:eff_src_acc = is (prev_write) : prev_access : 0i64;
    pass Sync2Barrier{
        needs_barrier: true,
        src_stage_mask: prev_stage,
        src_access_mask: eff_src_acc,
        dst_stage_mask: next_stage,
        dst_access_mask: next_access,
        transition_layout: layout_changed
    };
};

// 4. Overflow-Free Modulo-2^64 Nitpick `D-179` / `NPKDRV03` Interface Hash Step (`0xCBF5DAE484222325`, prime `2^40 + 435`).
pub func:u64_max_val = uint64() pure never fails {
    pass ((4294967295u64 << 32u64) | 4294967295u64);
};

pub func:add_wrap_u64 = uint64(uint64:a, uint64:b) pure never fails {
    uint64:umax = raw u64_max_val();
    uint64:rem = umax - a;
    if (b > rem) {
        pass ((b - rem) - 1u64);
    }
    pass (a + b);
};

pub func:npkdrv_d179_seed = uint64() pure never fails {
    pass ((3421887204u64 << 32u64) | 2216829733u64);
};

pub func:npkdrv_d179_step = uint64(uint64:acc, uint8:ch) pure never fails {
    uint64:v = acc ^ (ch => uint64);
    uint64:lo32 = v & 4294967295u64;
    uint64:hi32 = v >> 32u64;
    uint64:p_lo = lo32 * 435u64;
    uint64:p_hi = ((hi32 * 435u64) & 4294967295u64) << 32u64;
    uint64:p_40 = (lo32 & 16777215u64) << 40u64;
    uint64:s0 = raw add_wrap_u64(p_lo, p_hi);
    pass (raw add_wrap_u64(s0, p_40));
};

pub func:nikos_proof_harness = int32() never fails {
    // 1. Valid SPIR-V 1.6 instruction (`word_cnt = 4, opcode = OpTypeFloat = 22 -> (4 << 16) | 22 = 262166`; the 4th word is the optional FP Encoding)
    if (!(raw validate_spirv_inst(119734787u32, 67072u32, 128u32, 262166u32, 16u32, 5u32, 8i64, 9i64))) { pass 1i32; }
    // Reject truncated instruction (`word_cnt = 4 > rem_words = 3`) and out-of-order section (`9 -> 7`)
    if (raw validate_spirv_inst(119734787u32, 67072u32, 128u32, 262166u32, 3u32, 5u32, 8i64, 9i64)) { pass 2i32; }
    if (raw validate_spirv_inst(119734787u32, 67072u32, 128u32, 262166u32, 16u32, 5u32, 9i64, 7i64)) { pass 3i32; }

    // 2. Vulkan 1.4 4096-byte `bufferImageGranularity` alignment (`5000 -> 8192` when linear follows optimal)
    if ((raw align_buffer_image_granularity(5000i64, 4096i64, true)) != 8192i64) { pass 4i32; }
    if ((raw align_buffer_image_granularity(5000i64, 4096i64, false)) != 5000i64) { pass 5i32; }

    // 3. `nonCoherentAtomSize = 64` flush clamping at end of 1000-byte heap (`off=950, len=30 -> aligned_off=896, aligned_len=104`)
    FlushSpan:fs = raw align_non_coherent_flush(950i64, 30i64, 64i64, 1000i64);
    if ((fs.aligned_off != 896i64) || (fs.aligned_len != 104i64)) { pass 6i32; }

    // 4. `Synchronization2` RAR elision vs WAR execution-only vs RAW memory barrier
    Sync2Barrier:b_rar = raw synth_sync2_barrier(8i64, 32i64, false, 2i64, 8i64, 32i64, false, 2i64);
    if (b_rar.needs_barrier) { pass 7i32; }
    Sync2Barrier:b_war = raw synth_sync2_barrier(8i64, 32i64, false, 2i64, 16i64, 64i64, true, 2i64);
    if ((!b_war.needs_barrier) || (b_war.src_access_mask != 0i64) || (b_war.dst_access_mask != 0i64)) { pass 8i32; }
    Sync2Barrier:b_raw = raw synth_sync2_barrier(16i64, 64i64, true, 2i64, 8i64, 32i64, false, 5i64);
    if ((!b_raw.needs_barrier) || (b_raw.src_access_mask != 64i64) || (b_raw.dst_access_mask != 32i64) || (!b_raw.transition_layout)) { pass 9i32; }

    // 5. D-179 FNV-1a exact step check (`(0xCBF5DAE484222325 ^ 0x3B) * 0x100000001B3 mod 2^64` = 0xB4E6104C8601ABFA)
    uint64:h0 = raw npkdrv_d179_seed();
    uint64:h1 = raw npkdrv_d179_step(h0, 59u8);
    if (h1 != ((3034976332u64 << 32u64) | 2248256506u64)) { pass 10i32; }

    pass 0i32;
};

func:main = int32(cstring[]:argv) {
    if (argv.len < 0i64) { exit 2i32; }
    exit (raw nikos_proof_harness());
};

// Exit codes: nitpick-libs/PLAYBOOK.md section 3 (DriverLeak = 103 is this stack's own; the PLAYBOOK assigns none).
func:failsafe = int32(Error:e) {
    pick (e) {
        (OutOfBounds)       { exit 94i32; },
        (IntOverflow)       { exit 93i32; },
        (DivByZero)         { exit 97i32; },
        (DivOverflow)       { exit 98i32; },
        (ShiftRange)        { exit 115i32; },
        (LimitViolated)     { exit 109i32; },
        (DecreasesViolated) { exit 108i32; },
        (HeapOom)           { exit 92i32; },
        (HeapBadRequest)    { exit 91i32; },
        (StackExhausted)    { exit 106i32; },
        (MachineFault)      { exit 107i32; },
        (Unreachable)       { exit 95i32; },
        (WildLeak)          { exit 96i32; },
        (DriverLeak)        { exit 103i32; },
        (*)                 { exit 99i32; }
    }
    exit 9i32;
};
```
