# WOT G.I.M texture experiments for the RX 9070 XT

## Implementation brief for Claude Opus

Work in `D:\World of Tanks MOD\wot-unified-v1`. Read AGENTS.md first. The research baseline was main at `7326c65` with concurrent uncommitted changes. Inspect the current diff and preserve other work. Implement the smallest offline experiments below and their regression tests. Keep production defaults unchanged until the results justify changing them. Do not start the game, deploy, touch personal settings or driver settings, regenerate the upscaled PNG cache, commit or push. Use isolated scratch paths. Leave AA, TAA, post-processing, shadow filtering and screen sharpening untouched.

The priority is smoother frame delivery during battles while retaining fine texture detail. Longer loading is acceptable. Treat each experiment independently. No performance gains have been measured yet.

## Evidence from EU 2.4.2.1

Read-only inspection of installed packages and three saved RenderDoc frames. The frame indexes reported zero screen mismatch. Sampler descriptors describe the captured application state. They cannot establish driver overrides or which exact mip was displayed live.

| Frame | Draws to revisit | Observation |
|---|---|---|
| 4975 | 3565, 3651, 3736 | Tank material samplers at 8x. The colour and normal lookups share a sampler with other material inputs. |
| 27845 | 695, 730, 742 | Tracks and tank materials at 8x. |
| 4975, 27845, 24375 | 3438, 595, 1291 respectively | Terrain has six 8x anisotropic samplers alongside point sampling. Explicit gradients sample the atlas. Frame 4975 shows a minimum LOD of 1 on the original atlas inputs and two mip levels on the inspected atlas resources. |
| 4975, 27845, 24375 | 2687, 455, 1234 respectively | Leaf textures use 4x on the sampled anisotropic slots. |

The inspected anisotropic sampler states had zero mip bias. Some shader instructions apply an additional bias. In 4975 draw 3651 and 27845 draw 742 a +2 bias applies to a mask lookup. Preserve those distinctions. See `frame_inspector/AGENT_GUIDE.md`. Use the live MIP badges for residency checks and clean textures for visual comparisons.

The eight installed vehicle archives contain 55 AM and 55 ANM chains. DDS payloads including headers total 1541.7 MiB, of which 1156.3 MiB is in the HD files. The 23 top colour levels with an 8192-pixel side account for 560 MiB of compressed payload. These are storage figures. Residency depends on scene and camera. Each of the 110 smaller SD tails matched the stock bytes. The level corresponding to the original HD resolution differed in all 110. These are expected results of the builder, not evidence that the builder causes shimmer.

## 1. Texture quality at mip transitions

Start with `textures/scripts/build_mod.py`, especially `plan_vanilla_sd_reuse`, `_read_vanilla_sd`, `_texconv_encode`, `_normalize_dxt5nm` and `build_texture_wotmod`. Use existing cached upscales. Build scratch DDS comparisons for one plain tank and one 3D style, with separate AM and ANM variants.

- A is the current chain. B keeps the upscaled levels, substitutes the exact original HD payload at its native resolution, and retains the original SD tail. For 4x colour the native level is mip 2. For 2x normals it is mip 1. Derive indices from dimensions and validate format, length and mip counts. If the original is incompatible, retain the current path.
- Compare both sides of the splice. B could move the visible change one level closer. Measure colour drift, fine-detail contrast and decoded normal angular error at matched resolutions. Preserve the cutout mask in red and X/Y in alpha/green for WoT DXT5nm. Never sharpen masks or normals. Confirm colour-space interpretation before trying linear-light downsampling on colour only.
- Confirm byte-identical upscaled levels, valid HD/SD split, identical dimensions, correct block sizes and stored archives. Test badges separately. If a new recipe ships, update the package fingerprint without invalidating unchanged AI output.
- Only if the comparison warrants it, try a third variant that blends the last generated colour level toward the source. Keep experimental switches out of the shipping UI.

## 2. Selective anisotropic filtering

Extend the offline Frame Inspector sampler report in `frame_inspector/replay_side.py` to include maximum anisotropy, mip bias, LOD limits, filter modes and sampler names. Join the shader resource and sampler registers using the saved bytecode. Identify shared bindings before implementing any runtime change.

Compare existing 8x with 16x first on identifiable oblique hard surfaces. Leave foliage at 4x initially. Keep terrain separate because the virtual texture system controls atlas selection. Preserve point, linear, comparison and special-purpose samplers and existing LOD clamps. Do not change global mip bias. The current `shadows/proxy/proxy_d3d11.cpp` forwards sampler creation. A creation descriptor alone cannot distinguish materials. If clean targeting is impossible, document the affected passes and stop short of shipping a global override. Avoid new per-draw allocations, locking or resource queries.

## 3. Streaming and frame pacing

Inspect `textures/scripts/wot_common.py`, `unified/unified_core.py`, `unified/verify_unified.py` and `textures/docs/ENGINE_NOTES.md`. The deployed enthusiast preset uses loadrate 120, precache OFF, flatteningFactor 4, nolimits 8192, tank/content pool settings 4096/4096. Stock loadrate was 5. Treat loadrate as an engine setting with unverified units. The project's engine notes describe nolimits as a threshold. Check which limits apply before increasing pools.

Prepare isolated comparisons in this order. Change one variable per test.

1. Compare loadrate 120, 90 and 60 with precache OFF. Keep pool sizes and visuals fixed. Use 120 as the baseline.
2. Compare OFF and AUTO at the best rate. Check live MIP0 access on multiple vehicles, first appearance and repeated zoom. The project has a conflicting historical observation at AUTO/60. Keep OFF as the default until this is resolved.
3. If memory pressure correlates with spikes, test a 4096 ceiling on selected colour maps. Keep the existing 2x normal setting. Preserve 8K where it produces visible close-up detail.

Use the same resolution, driver settings, FPS cap, replay interval and camera path. Include a low-angle road pan, a close-up, a new group of vehicles and repeated zoom. Separate first run from at least three warm repetitions. Record load duration, time to full detail, p99 and p99.9 frame times, frames over twice the target frame budget, and game-process local memory usage versus DXGI budget. Report run-to-run spread. Use normal playback for timing. RenderDoc replay timings alone cannot establish live streaming behavior. No persistent monitoring in normal play.

## Delivery

Return the experiment files, focused tests and exact measurements available. Clearly identify any remaining live validation. Keep only changes whose benefits exceed run-to-run variation without new visible popping, shimmer, texture starvation or frame-time regressions. Perform a YAGNI pass and run affected tests plus git diff --check.

## Technical references

- [AMD Radeon RX 9070 XT specifications](https://www.amd.com/en/products/graphics/desktops/radeon/9000-series/amd-radeon-rx-9070xt.html)
- [D3D11 sampler descriptor and LOD controls](https://learn.microsoft.com/en-us/windows/win32/api/d3d11/ns-d3d11-d3d11_sampler_desc)
- [HLSL SampleGrad](https://learn.microsoft.com/en-us/windows/win32/direct3dhlsl/dx-graphics-hlsl-to-samplegrad)
- [DirectXTex filtering options](https://github.com/microsoft/DirectXTex/wiki/Filter-Flags)
- [DXGI process memory budget](https://learn.microsoft.com/en-us/windows/win32/api/dxgi1_4/ns-dxgi1_4-dxgi_query_video_memory_info)
- [AMD GPU Performance API](https://gpuopen.com/manuals/gpu_performance_api_manual/) and [counter definitions](https://gpuopen.com/manuals/gpu_performance_api_manual/counters/)
