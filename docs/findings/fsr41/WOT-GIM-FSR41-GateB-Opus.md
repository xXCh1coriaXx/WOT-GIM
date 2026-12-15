# WOT G.I.M | FSR 4.1 Native AA — new capture evidence and Gate B brief

12 December 2026 · WoT EU · RX 9070 XT · 2560×1440 · 100% render scale

**Decision — go for a standalone prototype. Hold in-game changes.** Five new captures show the engine's full-scene TSSAA resolve, jitter, motion vectors and HDR ordering. They establish the resources to test. They do not measure FSR quality or performance. Read the implementation prompt below and use the evidence section as its input.

## Prompt for Claude Opus 5.5 Medium

Work from `D:\World of Tanks MOD`. Read `wot-unified-v1\AGENTS.md`, `WOT-GIM-FSR41-plan.md` and this document. The five new TSSAA frames supersede the earlier AA-off assumptions. Implement **Gate B only** in a separate `fsr41-lab` directory outside the mod repo. Keep the existing checkout and concurrent work untouched. No launches of WoT, proxy changes, live game access, driver changes, settings edits, deployment, commits or pushes. Use only a standalone local executable and offline data. Record exact commands and provide source, focused tests and a short results report. Do not redistribute SDK binaries.

### B1. Establish the provider

- Start from the official [AMD SDK 2.4.0 release](https://github.com/GPUOpen-LibrariesAndSDKs/FidelityFX-SDK/releases/tag/v2.4.0) and its [sample](https://github.com/GPUOpen-LibrariesAndSDKs/FidelityFX-SDK/blob/v2.4.0/docs/samples/super-resolution.md). Use signed DX12 loader and upscaler libraries, check their signatures and use explicit project-local paths. Query supported versions and the active provider after context creation. Record adapter LUID, GPU, driver, runtime, shader model, provider name/version and GPU memory. Require FSR Upscaling 4.1.x for this experiment, targeting 4.1.2. Reject silent substitutions. No driver override, frame generation or additional sharpening.
- Start at native 2560×1440 with linear HDR. Use a deterministic moving textured foreground against a stationary detailed background, a pan, disocclusion, translucent detail and a camera cut. Include known depth, motion and projection jitter. A reference image sequence and a DX12-only run must work before adding cross-API transport. Check orientation, finite output, reset, stale frames and ghost trails.
- Compare the observed WoT four offsets against AMD's recommended sequence on the **synthetic** scene with matching projection and dispatch offsets. Never change just the metadata on recorded inputs. The real game must use the offset that actually rendered the frame. Refer to [AMD's integration guide](https://gpuopen.com/manuals/fsr_sdk/techniques/super-resolution-ml/) and [dispatch header](https://github.com/GPUOpen-LibrariesAndSDKs/FidelityFX-SDK/blob/v2.4.0/Kits/FidelityFX/upscalers/include/ffx_upscale.h).

### B2. Measure the D3D11 to D3D12 round trip

- Use two native devices on the same adapter. Check actual cross-API format, view and fence support. Use reusable shared GPU resources and independent, monotonic ready/done fences. Test D3D11 scene production → DX12 identity → D3D11 same-frame consumption with a changing frame ID. Validate the returned ID asynchronously outside the measured path. Test frame slot reuse and failure before submission. Never wait on an unsignalled value after a failed submit.
- Then replace identity with one FSR dispatch. Test the real conversion cost from R11G11B10_FLOAT colour, R24 depth and RG16F motion, including output back to R11G11B10_FLOAT. Keep copies, synchronization, conversions and any required submission overhead in the total. No recurring CPU readback, waits, object creation or allocations in the timed path. Validate lifecycle, resize, reset and teardown under the debug layer before measuring without it.
- Benchmark D3D11 control, DX12-only FSR, identity bridge and full bridge with FSR. Use a common workload and calibrated queue timing or end-to-end measurements. Separate cold initialization, warm-up and steady state. Use three or more alternating warm runs per configuration and report sample counts, median, p95/p99, run spread, CPU submission, VRAM and any stalls. Report p99.9 only with enough samples. Avoid performance claims while the game or another heavy GPU workload is running. Keep native frame pacing as the acceptance criterion.
- If an SDK or hardware requirement fails, document the exact blocker. The identity test can run independently. Keep the result experimental until live headroom is known. Report measured cost and failure cases, do a YAGNI pass and stop before game integration.

## Gate A evidence for implementation

Frame Inspector folder from `config.paths.storage_root\frame_captures`. Capture prefix `wot_20261212_195138_745a00b5_frame`. Indexes and shader bytecode are in each sibling `_files` folder. Verified through RenderDoc event state, texture readbacks and the screen comparison. Each row gives the camera and sky velocity draws, TSSAA pre-pass, resolve and return to HDR, then samples of downstream work. IDs are local to the capture.

| Frame | Camera / sky | TAA #9 / #1 / #10 | SSR copy / bloom / HDR resolve | Jitter index & XY in pixels | Stock TAA sum (ms) | Screen mismatch |
|---|---|---|---|---|---:|---:|
| 2109 | 7036 / 7041 | 8687 / 8700 / 8710 | 8723 / 8745 / 8873 | 3 (−0.375, +0.125) | 0.2544 | 0% |
| 2988 | 4061 / 4066 | 5935 / 5948 / 5958 | 5971 / 5993 / 6121 | 2 (+0.125, +0.375) | 0.2454 | 0% |
| 5682 | 3548 / 3553 | 5515 / 5528 / 5538 | 5551 / 5573 / 5701 | 0 (−0.125, −0.375) | 0.2553 | 0.3% |
| 8557 | 5848 / 5853 | 8150 / 8163 / 8173 | 8186 / 8208 / 8336 | 0 (−0.125, −0.375) | 0.2461 | 0% |
| 9814 | 6128 / 6133 | 8390 / 8403 / 8413 | 8426 / 8448 / 8576 | 1 (+0.375, −0.125) | 0.2436 | 1.9% |

Use 2109, 2988 and 8557 for pixel checks. Treat 5682 and 9814 as structural and constant evidence only where replay differs. The stock three-draw median is **0.2461 ms** from one indexed GPU timing per capture. This is a rough comparison point, not live frame time, available headroom or guaranteed savings.

### Full-scene boundary

- In 2109, OIT particle composition writes HDR at 8649. TAA #9 (`a1cfb365bb9340a0`) reads raw #2912 R11G11B10_FLOAT and #2915 1×1 R32F average luminance. It writes #43185 RGBA16F in a nonlinear working space. **Use the raw input to #9 for FSR.** The transform includes exposure, square root and luma compression. Avoid applying this transform or its inverse to FSR's linear HDR output.
- TAA #1 (`679ce6b27a38f6ea`) reads #43185, previous history #43191, motion #43194, hierarchical depth #2939 and stencil #2519. It writes #43188 RGBA16F. TAA #10 (`aff87deb7d5af14d`) converts that back into the original HDR target #2912. Frame 2988 swaps the two history roles. This means the raw scene and destination can alias. Preserve the raw scene before stock writes back. Never feed stock resolved colour to FSR.
- In the first three frames the HDR resource is #2912. It changes to #46663 in the last two. Match semantics and compatible dimensions. Other TAA variants remain unsupported until captured. Static #3/#4 write zero to o1. The #2/#4 particle samples affect a brightness-dependent blend. Do not infer a second history or general particle compositing from those bindings.
- Preserve #6 for ambient/contact effects and **full-resolution #5 for outlines**. In 2109, edgeDetect/transfer#11 at 8900 feeds #5 at 8918, then edgeDetect/transfer#22 at 8934. Keep velocity downsampling, SSR, bloom, grading, UI and other consumers. The eventual replacement would deliver linear HDR after particles and before the post-TAA SSR copy. For a first authorized replay comparison retain stock history updates for rollback and count the duplicate cost.

### Dispatch candidates and limits

- Motion is full-size R16G16_FLOAT G-buffer channel 3. Tank geometry writes it, followed by stencil-tested camera and sky passes and a half-size derivative for other effects. In frame 2988 a point on the moving player's vehicle at (1300,1000) retained (−0.0201,+0.0524) pixels from event 3114 through 4033, 4066 and 5948. A road sample at (650,1212) changed from (+5.8447,+1.9775) to (+7.7539,+2.6175). The complete motion surface at 4066 matched the resolve's motion input byte for byte. Camera-only reprojection is unnecessary.
- The tank and camera shaders produce current UV minus previous UV. Start with `motionVectorScale = (−renderWidth, −renderHeight)`. Test this sign and any jitter cancellation with known motion. In stationary frame 2109 the 99th percentile motion magnitude on a six-pixel sampling grid was about 0.006 px despite nonzero projection jitter. Start with cancellation disabled. Confirm on consecutive frames before committing to that choice.
- For all five frames the measured pixel offsets from `g_TAAParams.xy * (width,height)` agree with the projection shift `(Δm20 × width/2, −Δm21 × height/2)` using zero-based row-major matrix indices. The offsets also agree across the sampled tank, velocity and TAA events. All four phase values were observed. Frame counters 2134, 3013, 5707, 8599 and 9856 are consistent with phase `(counter+1) mod 4`. Never derive jitter from the filename or hardcode the phase rule. Consecutive cycle behaviour remains unverified.
- Depth is full-size D24S8 typeless, reversed and finite in this view. The observed near/far values are 0.25 and 20000. Read per view. Use the depth plane via an R24_UNORM_X8_TYPELESS-compatible view where supported, convert to R32F on the GPU and preserve device Z. The #1 binding is the stencil plane. Trace the hardware depth SRV from hierarchical_z#7 (2109 event 7008). Do not pass the transformed hierarchy or stencil to FSR.
- Observed #9 exposure numerator 0.08 and average luminance about 3.6993 in 2109, 2988 and 8557 give a stock transform factor near 0.02163. Keep that separate from the pre-exposure already baked into raw HDR, which remains unverified. Test AMD auto exposure first. Validate vertical FOV, world units, frame delta, camera resets, foliage, thin tracks and translucent effects before any in-game decision.

**Remaining limit** — five separate captures establish the integration point and meaningful inputs. They cannot establish temporal stability across uninterrupted movement. Do not feed these captures as adjacent frames into an upscaler. A later replay test requires explicit authorization, engine-correct state restoration, validated synchronization and a working stock fallback.
