# Native Metal resolution architecture

`HEARTGOLD_RENDER_SCALE` selects an integer 1–16 (default 4), read once at
renderer initialization. Invalid values fail initialization. `resolution.h`
owns the logical dimensions and physical scale. Device buffer length, the
Apple Silicon texture dimension limit, and recommended working set constrain
allocation; individual allocation failures also fail rendering. No silent
fallback changes image quality. Scale 8 rasterizes 2048 × 1536 per display;
scale 16 rasterizes 4096 × 3072. Two screens are stacked vertically.

## Pipeline and resolution audit

| Resource / operation | Coordinate space / scaling rule |
| --- | --- |
| GX matrices, vertices, clipping, polygon state | Original fixed point DS units; unchanged SDK algorithms |
| Texture / palette / clear-image VRAM, bank mapping | Original byte addresses, dimensions and formats |
| Geometry arenas / draw buffers | Original fixed capacities; no scale-dependent geometry duplication |
| Register snapshots, 192 HBlank callbacks | Logical scanlines; retain ordering and GPU borrow fences |
| Native scene RGBA8 color, RG32Uint attributes, RGBA8 resolved target | 256 × 192 in each of three cached slots |
| Enhanced scene color, attributes and resolved target | 256s × 192s shared across slots on the single GPU queue; allocated once |
| Depth / polygon IDs / shadow / translucency state | Packed in RG32Uint attachment; original depth precision and raster order groups, independently rasterized at each resolution |
| Viewport | Original inclusive packed GX bounds decoded first, then origin and extent multiplied by s |
| Scissor | Full physical attachment; viewport clipping remains Metal's coverage operation |
| Clear-image transfer | Physical pixels read their logical VRAM texel |
| Wire polygons | Logical one-pixel width expanded into geometry before physical viewport transform |
| Edge marking | Physical one-pixel neighbor test; cached threadgroup halo |
| Fog / alpha test / polygon blending | Original register values; evaluated at physical fragments |
| BG, OBJ, OBJ window layers | Eighteen unchanged 256 × 384 RGBA decoded CPU layers |
| Composition register rows / windows / scroll / priorities | Physical output pixel divided by s before logical register/layer lookup |
| 3D in compositor | Enhanced texture sampled directly at physical subpixel; no native-size intermediate |
| Native composite / readback | Separate native raster, never downsampled enhanced coverage |
| Enhanced composite | Optional 256s × 384s output for magnification / diagnostic reference; otherwise fused with presentation |
| Window drawable / offscreen destination | Independent dimensions; aspect-preserving letterbox and nearest sampling |
| Touchscreen / input | Existing desktop logical coordinate mapping; unaffected by render scale |
| Generic metal_raster test helper | Explicit caller dimensions; independent of production scale |

Enhanced submissions encode a native pass plus an enhanced pass on one queue.
The native pass preserves scale-1 readback coverage and quantized depth. Raw
compatibility submissions keep their native-only contract. The final enhanced
compositor retains fine geometry while repeating original UI texels; screen
routing, OBJ tie order, semitransparency, windows and brightness remain logical.

## Work reduction

The physical 3D scene always rasterizes at the configured resolution. The final
blend evaluates only samples that can reach the presentation target: a fragment
compositor quantizes its UV to the same physical sample a fully materialized
composite and nearest sampler would select. When a window magnifies a smaller
internal image, the renderer instead materializes the smaller composite once.
The native UI result can be reused for screens without a 3D contribution.

Depth and attributes retain exact DS values in two 32-bit lanes: 24-bit depth
in X; opaque ID (6 bits), translucent ID plus sentinel (7 bits), and four flags
in Y. Integer packing saves half the attribute attachment traffic and storage.
When neither fog nor edge marking is enabled, enhanced resolve is an identity:
fragment output already quantizes RGB to six bits and alpha to five. The
renderer samples color directly and discards the final tile-local attributes.
Native readback still follows the original resolve path.

All enhanced attachments are shared by the three CPU snapshot slots. A single
queue plus tracked texture hazards serializes raster writes, resolves and
composition reads; duplicating that storage cannot add overlap to the present
synchronous frame contract. No additional CPU wait is introduced. Offscreen
encode callers must complete borrowed commands before another graphics frame.
The diagnostic full-composite encoder remains available as a differential
oracle, with lazy allocation outside the ordinary direct-presentation path.

## Ownership, synchronization and measurements

Three native snapshot slots, one enhanced attachment set, fixed geometry arenas,
shared VRAM views, cached decoded layer views, pipeline states and output
storage persist across frames. There
are no per-polygon allocations or waits. Existing fences protect borrowed VRAM
before CPU writes/HBlank callbacks and decoded layers at frame completion.
Readback remains synchronous because its API promises completed CPU pixels.
The native pass adds raster work but no extra CPU–GPU handoff.

`HG_GraphicsGetMemoryStats` reports allocated Metal resource bytes (excluding
borrowed views and driver/private overhead), raster dimensions and timing.
GPU timing exposes scene and composition command intervals separately. The
frame metric measures the earliest participating GPU start to the latest end,
rather than summing overlapping intervals; reused scenes are not counted again.
This elapsed span can include scheduling gaps and is not a hardware busy-time
counter. CPU EndFrame includes
encoding and completion wait, not gameplay or CPU tile decoding. Presentation
regression additionally averages 20 synthetic triangle frames, measuring CPU
submit-through-completion. These are renderer microbenchmarks, not game FPS.

## Correctness limits

Metal triangle coverage and interpolation are not the DS integer scanline
rasterizer. Edge marking remains one physical pixel at enhanced scale. Native
readback is invariant across scales but inherits scale-1 renderer limitations.
The pinned simulator exposes DISPCAPCNT storage but has no display-capture
transfer implementation: this change does not implement that missing hardware
feature. Native-sized readback/composite outputs are available for future
capture transfers without leaking enhanced dimensions into VRAM. Exact hardware
display capture, including feedback and scanline timing, remains unverified.
No claim of full DS hardware equivalence or full-game sanitizer coverage is made.

Run `./build.sh` for the canonical build/tests. CTest presentation cases cover
1, 2, 3, 4, 8 and 16, geometry detail within native pixels, point colors,
UI texels, routing, letterboxing, stable allocations and native readback parity.

Presentation regression also compares every output byte with the materialized
reference at 256×384, 777×999, 1024×1536 and 1920×2160 destinations, tests
routing/windows/blending changes, and checks bypassed versus executed identity
resolve. Packed edge resolution is checked against the independent integer
oracle in test_g3_resolve.mm; native raster rules cover depth, shadow and alpha.

## Optional tinygrad runtime and tile residency

The default `HEARTGOLD_GRAPHICS_BACKEND=metal` remains a native-only runtime.
`HEARTGOLD_GRAPHICS_BACKEND=tinygrad` explicitly loads the canonical CPython
3.12 runtime and tinygrad 0.11.0 for **enhanced edge/fog resolve**. Geometry,
clipping, ordered depth/ID behavior, native readback and final composition remain
Metal. No guest ABI changes or upstream edits are involved.

Install the optional dependency after a normal build:

```sh
hardware_drivers/metal/setup_tinygrad.sh
./build.sh
hardware_drivers/metal/run_tinygrad.sh
```

The launcher includes the story save, cartridge and firmware settings and uses
scale 16 by default. `HEARTGOLD_RENDER_SCALE=8` overrides it. The renderer logs
backend, GPU, unified-memory support, configured raster dimensions, first GX
submission and drawable dimensions. Small windows and original 2D sprites/text
can still look similar at high render scales; rasterization does not invent
higher-resolution texture assets.

The adapter extends tinygrad's MetalProgram for texture kernels, disabling its
buffer-kernel indirect-command mode. Tinygrad compiles the same 16×8 tiled
resolve source, then Python binds the existing native textures/register buffer
into the **caller-owned Metal command buffer**. There is no tensor upload,
texture-to-buffer conversion, cross-process communication, separate frame
queue, CPU pixel access or extra GPU completion wait. The Python closure owns
its compiled pipeline for process lifetime; the native renderer retains all
borrowed resources through completion. Tinygrad optimization/search is not
applied to Nintendo geometry or the handwritten shader. This is a compute
runtime alternative, and its CPU overhead must be measured rather than assumed
to improve performance. The underlying framework's Metal support is described
in the [tinygrad runtime documentation](https://docs.tinygrad.org/runtime/).

The resolve shares 180 packed attribute samples across each 128-pixel threadgroup
(including a halo), rather than loading each center and four neighbors
independently. Raster depth/ID attachments use Apple's hardware tile memory.
For enhanced frames without fog/edges or bitmap clear-image loading, an explicit
memoryless attachment removes the persistent depth/ID allocation. Enhanced
stored attributes and resolved color are allocated on demand for effects or
bitmap clears, then cached. Once allocated, those effect resources remain
cached across subsequent frames to avoid allocation churn. Native hardware-visible
readback resources remain unchanged. See Apple's
[memoryless resource documentation](https://developer.apple.com/documentation/metal/mtlresourceoptions/storagemodememoryless).

GPU-only targets retain private tiled layouts in unified physical memory; CPU
geometry/VRAM/layer inputs use shared no-copy views. Forcing every resource into
linear CPU-visible storage would sacrifice these layout options. No measured
DRAM bandwidth/cache-hit rate is claimed: resource counters and wall/GPU timings
are reported separately from actual memory-controller measurements.

The optional Python environment and tinygrad compiler cache live under
`build/game`; cleanup
requires repeating the optional setup. `HEARTGOLD_TINYGRAD_PYTHON_LIBRARY` and
`HEARTGOLD_TINYGRAD_SITE_PACKAGES` can override the default paths. Tinygrad's
numeric debug option is `HEARTGOLD_TINYGRAD_DEBUG`; the game launcher's existing
`DEBUG=release` is preserved. Selecting tinygrad without its dependencies fails
explicitly rather than falling back to a different backend.

When the optional package exists at configure time, CTest adds scale-8/16
presentation tests and an independent integer edge/fog oracle for tinygrad.
The oracle checks 786432 samples, including alpha-only fog, zero fog step,
neighbor boundaries and packed metadata. No-effect frames skip identity resolve
for both backends; effect benchmarks confirm actual tinygrad dispatches occur.

## Startup

The canonical build compiles `ds_graphics.metal` with Metal 3.1 and fast math
disabled, links a `.metallib`, and embeds its bytes in the renderer archive.
Metal loads those bytes directly at initialization; pipeline creation still
occurs on the device. The shader source remains embedded for the optional
tinygrad backend, whose compilation path is independent. No runtime shader
library path or persistent application shader cache is required.
