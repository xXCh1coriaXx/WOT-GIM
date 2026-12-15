# WOT G.I.M | FSR 4.1 Native AA — Gate A findings

12 December 2026 · EU 2.4.2.1 · RX 9070 XT · 2560×1440 · read-only investigation by Claude Opus 5.5. Companion to `WOT-GIM-FSR41-plan.md`.

**Verdict: Gate A is not passed yet, but the outlook has changed.** Codex's pass-structure facts check out. Its working conclusion, that WoT has no full-scene temporal resolve and no object motion, holds only for the AA mode every saved frame used. The engine ships a complete full-resolution HDR temporal AA (the TSSAA shaders `anti_aliasing/taa` #1–#4, with a pre-pass and a post-pass). It has per-object motion vectors, written to G-buffer channel 3 with previous-frame bone matrices, and projection jitter. None of this ran in any of the 40 saved frames. The work is therefore **replacing an existing temporal resolve**, not adding a new temporal path. That is the easier case the plan hoped for. It still needs one small capture set in TSSAA mode before any game-facing work.

Nothing was changed: no game launch, no GPU replay, no proxy or repo edits, no new files beside the frames, no commit. Scratch scripts and disassembly are in `C:\Users\ADMIN\AppData\Local\Temp\claude\s\589835929291\scratchpad\`.

## 1. What the saved frames are

| Check | Result | How |
|---|---|---|
| AA mode in all 40 RenderDoc frames | **No scene AA.** Neither TSSAA (`taa` #1–#4, #9, #10) nor any FXAA pixel shader is bound in any frame | 24 indexed frames: `index.json` events. 16 unindexed frames: scanned the `.rdc` structured data (shader creation bytecode → checksum, then `PSSetShader` calls in the frame). No GPU replay. Control frame 4975 matched its index exactly (velocity #5 ×1, taa #6 ×2) |
| `g_writeGBufferVelocityBranch` | 0 in all 24 indexed frames | PerFrame cbuffer cache |
| `g_TAAParams` | `(0, 0, 1/2560, 1/1440)` in all 24. xy = jitter (zero), zw = texel size | same |
| `g_jitteredProjMat` vs `g_projMat` | identical in all 24 | PerView cache |
| `g_DRRParams` | `(1, 1, 0, 0)`: dynamic resolution off | same |
| User settings now | `CUSTOM_AA_MODE` = 2, `MSAA_QUALITY` = 3, `DRR_AUTOSCALER_ENABLED` = 0, `drrScale` 1.0, 2560×1440 at 180 Hz, `MOTION_BLUR_QUALITY` = 3, D3D11 | `%APPDATA%\Wargaming.net\WorldOfTanks\preferences.xml` (last written 11 Dec 21:12) |
| AA option meaning | Game text: "High = FXAA, Maximum = TSSAA". The Ultra preset uses option 0, High and Medium use 2. Option 2 produced neither FXAA nor TSSAA in any frame, so it is effectively **Off** (inferred). **The menu label still needs confirming** | `res/text/lc_messages/settings.mo`, `misc.pkg:system/data/graphics_settings_presets.xml` |

## 2. Codex's findings, independently checked

| Codex claim | Status |
|---|---|
| `anti_aliasing/taa#6` (`672af038f4d1f9b7`) outputs 1280×720 and feeds AO/contact-shadow upsampling and god rays | **Confirmed** in 4975 (5415 → 5429 `bilateral_upsample#27`; 7092 → `god_rays#2`), 27845 (1326) and 24375 (1942). It is the engine's *ScalarTAA* (exe string `Engine\|Common\|TAA\|RT\|ScalarTAA historyBuffer`). Leave it alone |
| `velocity_buffer#5` (`d737ece445628994`) makes half-size RG16F from hi-Z mip 1, with no object motion | **Confirmed for this mode.** In TSSAA mode the engine uses other variants that read G-buffer channel 3 (see §3) |
| No full-scene TAA appeared | True of the captured mode only. A full-scene TAA exists and simply was not enabled |
| Full-size RG16F reads are particle `g_revealage` | **Confirmed** (#44520, written by `resolve_oit`) |
| Landmarks: 4975 / 27845 / 24375 events | **All confirmed**: hi-Z 5312/1223/1839, velocity 5340/1251/1867, scene HDR #26209/#47645/#46324, bloom 6945/2610/3142, HDR resolve 7206/2812/3344, grading 7216/2822/3354, Gameface 7273/2879/3411. Resolve variants: `443d6f6a…#416` (4975), `160a4548…#408` (27845, 24375) |
| Depth: reversed, finite, near 0.25, far 40000 / 25000 | **Confirmed** from `g_projMat`: m22 ≈ −n/f, m32 = 0.25 → device Z = 1 at near, 0 at far. `g_farNearPlane` = (40000 or 25000, 1/far, 0.25, 4). Vertical FOV 53.44° (zoomed sniper frame 27845: 22.56°). Hardware depth is **D24S8_TYPELESS** 2560×1440 (#26117). `hierarchical_z#7` (R32F) is a converted copy, not device Z |
| `replay_side.py:209–235` caches constants at the first use of each shader | **Confirmed.** Fine for frame-wide PerFrame values. Jitter in PerView needs per-event reads in a TSSAA frame |
| Proxy references (`dllmain.cpp:95,143`, `proxy_d3d11.cpp:628,974,1347,1408,1430–1436,1646,1786`) | Lines exist and match the descriptions. Extra: device and context `QueryInterface` pass Device1–4 and Context1–4 through unwrapped. `win64\eu_shadow_proxy.log` (3850 lines) has **no** such requests, so WoT draws through the base interfaces. `ID3D11Device5` (fences) is not in the logged list. This matters only at Gate C |

**One new oddity (not ours to fix):** in 4975 the god-ray ScalarTAA (7092) binds current and previous velocity the other way round from the AO ScalarTAA (5415): `#26676`/`#26673` against `#26673`/`#26676`. Engine behaviour, outside scope.

## 3. The engine's full-scene TSSAA (static evidence from `shaders.pkg`)

All IDs below use the Frame Inspector's hash (FNV-1a 64 of the DXBC blob). `.10` and `.11` files hold identical bytecode.

| Shader | ID | Role | Bindings (t = texture slot) |
|---|---|---|---|
| `anti_aliasing/taa#9` | `a1cfb365bb9340a0` | **Pre-pass:** pre-exposes linear HDR by `g_toneMapperParams.x / avgLum`, then √, then divides by (1 + luma): a reversible perceptual space | t0 scene HDR, t1 1×1 average luminance |
| `taa#1` | `679ce6b27a38f6ea` | **Full-scene resolve:** 9-tap neighbourhood, nearest-depth 5-tap search on hi-Z, velocity fetched from **G-buffer channel 3** at that pixel, history sample at `uv − velocity`, min/max clamp, stencil class 11 handling, velocity-weighted blend. History alpha stores motion information | t0 `g_srcBuffer`, t1 `g_historyBuffer`, t2 `g_GBufferChannel3`, t3 `g_hierarchicalZMap`, t4 `g_stencilBuffer` (uint2) |
| `taa#2` | `ea418ed7ce236e9e` | As #1, plus compositing of offscreen particles | t0 `g_offscreenParticlesColor`, t1 src, t2 history, t3 G-buffer 3, t4 hi-Z |
| `taa#3` / `#4` | `5981b60437a21061` / `ff298dd9af10d632` | As #1 / #2 with a second output (o1). Likely writes the new history alongside the display output | as #1 / #2 |
| `taa#10` | `aff87deb7d5af14d` | **Post-pass:** exact inverse of #9, back to linear HDR | t0 resolved, t1 average luminance |
| `taa#8` | `17d0c338fab4ae43` | Plain accumulation with `g_accAlpha` (probably screenshot or hangar supersampling) | t0 |
| `taa#5–#7` | `3b24bef5…`, `672af038…`, `5c69d134…` | ScalarTAA (half-resolution AO / god rays). **Do not replace** | src, velocity, history, previous velocity |
| `velocity_buffer#1` | `e235c828a5aa1f9a` | Full-resolution camera velocity from hi-Z mip 0 and `g_reprojectionMat`. Probably fills static pixels | t0 hi-Z |
| `velocity_buffer#2` | `20c5ba18ae8d4b2d` | The same at the far plane (sky) | none |
| `velocity_buffer#3` / `#4` | `87fe34e48ae56240` / `a949878170c7ffca` | Downsamples **G-buffer channel 3** (nearest depth, hi-Z mip 1) to half resolution for ScalarTAA | t0 G-buffer 3, t1 hi-Z |
| `velocity_buffer#5` / `#6` | `d737ece445628994` / `1ef154786ed6b895` | Half-resolution camera-only velocity: the captured AA-off path | t0 hi-Z |

**Object motion is real, not camera-only.** `PBS_tank_skinned#1` (VS) computes, when `g_writeGBufferVelocityBranch` is set, the previous skinned position. It uses the same bone palette offset by `g_prevWorldOffset` (previous-frame bones), multiplied by `g_reprojectionMat`. `SV_Position` uses `g_jitteredViewProjMat`. The PS (`PBS_tank_skinned#460`, used at 4975 event 3565) writes `o3.xy = SV_Position.xy·g_TAAParams.zw − prevPos.xy/prevPos.z`, gated by the same flag. Every tank effect in 4975 (`PBS_tank`, `_colourised`, `_skinned`, `_skinned_colourised`, `_uvtransform_skinned_ao`) uses the flag in both VS and PS. `PBS_ext`, `_dual`, `_skinned`, `PBS_tiled` and `_atlas_global` use it in the VS. In the AA-off variants, static and foliage pixel shaders write `o3 = 0`, and terrain and `position.10` have no o3 output.

**Correction to the agent guide:** in AA-off frames the G-buffer is channels 0, 1, 2 and **4** (`R10G10B10A2`, e.g. #26114 in 4975, read as `g_GBufferChannel4` in 1474). Channel 3, the velocity, is not bound at all. The guide's line "target 3 is movement" mislabels the fourth bound target.

**Velocity convention (from the code, to verify at runtime):** UV units, current minus previous (`prevUV = uv − v`). For FSR, which wants motion from current to previous in pixels, the expected mapping is `motionVectorScale = (−2560, −1440)`. Whether the vectors include jitter is not yet known.

## 4. Proposed FSR boundary (provisional until a TSSAA frame confirms it)

Replace exactly the `taa#9 → taa#1–4 → taa#10` sequence, the full-scene resolve. Inputs:

| FSR input | Source in the engine | Status |
|---|---|---|
| Colour | Scene HDR R11G11B10_FLOAT, linear (the target #9 reads; #26209-class), unaccumulated | Format confirmed. Exact target and position in TSSAA mode unconfirmed |
| Exposure | `g_toneMapperParams.x / avgLum` (avgLum = 1×1 R32F, e.g. #26254), the same scaling #9 applies | From code. Values need a TSSAA frame |
| Depth | Hardware D24S8 (#26117-class) through an R24 typeless SRV, reversed finite, per-map near/far | Confirmed. Needs conversion to R32F before transport |
| Motion | G-buffer channel 3 at full resolution, with camera motion filled in for static and sky pixels by `velocity_buffer#1/#2` | Format, fill order and coverage unconfirmed (foliage wind, decals, terrain) |
| Jitter | `g_TAAParams.xy` and `g_jitteredViewProjMat` / `g_jitteredProjMat`. The exe also has `g_jitterIndex` and `TAAParams2` | Producers known. Sequence, units and cycle length unmeasured |
| Reset / frame data | `g_time.z` = engine frame counter (4975 → 4975, 27845 → 27870), `g_time.x/y` = seconds. FOV, near and far come from `g_projMat` / `g_farNearPlane` | Available every frame |
| Leave stock | ScalarTAA for AO, contact shadows and god rays, `velocity_buffer#3/#4` (they read the same channel 3), bloom, lens flare, SSR colour copy, combined HDR resolve, grading, Gameface | — |

Open question: where TSSAA sits relative to bloom (6945-class), SSR copy (6923-class) and lens flare (7133-class). That decides what still sees the unresolved image. The `taa#2/#4` offscreen-particle variants suggest it runs after the OIT particle resolve.

## 5. Remaining blockers

1. **No TSSAA frame exists.** Unknowns: the real event order, the colour, history and output targets, history format and copy, which #1–#4 variant runs, stencil meaning, and whether bloom, flare and SSR read before or after the resolve.
2. **Motion coverage unproven.** Unknowns: whether static and sky pixels get `velocity_buffer#1/#2` fill, whether foliage wind or terrain have motion, and whether vectors include jitter.
3. **Jitter unmeasured.** Pattern, cycle length, units (`g_TAAParams.xy` in UV or pixels) and per-view consistency are all unknown.
4. **AA option label unconfirmed** for index 2 (and the full option list).
5. Not Gate A, but noted for later: D3D11 fences need `ID3D11Device5` / `ID3D11DeviceContext4` from the real device (the proxy holds `m_real`, so this is possible). Motion blur (`MOTION_BLUR_QUALITY` = 3, probably off) would also consume velocity if a user enabled it.

**Go / no-go:** GO to finish Gate A with the capture set below. NO-GO for any runtime or bridge work until it passes. The camera-only fallback is not needed and must not be used: the engine already has per-object motion.

## 6. Minimum additional capture request (user, via Frame Inspector)

Settings: Anti-aliasing **Maximum (TSSAA)**. Leave everything else as now: 2560×1440, 100 % render scale, Dynamic Adjustment off, motion blur unchanged. Use the same replay (`20261211_1840_france-F147_AMX29_Belier_47_canada_a.wotreplay`), **Open for F10**, and **do not pause**. For each shot, note the menu label shown for the AA option.

1. **Stationary camera, a vehicle crossing the view.** Press F10 once.
2. **Same scene a moment later.** Press F10 once more. This gives a second jitter sample at a different `g_time.z`.
3. **Slow camera pan** over vehicles and foliage. Press F10 once.
4. *(Optional, cheap)* repeat shot 1 at the same moment with AA **Off**, for a direct pass `diff`.

Three frames are enough to locate the resolve, identify every TSSAA binding, and read jitter and exposure per event. Each frame already holds the previous frame's history, previous velocity, `g_reprojectionMat` / `g_lastViewProjMat` and previous bones. So the motion sign, scale and jitter inclusion can be checked inside one frame by warping history with channel 3. The full jitter cycle needs several samples. Two or three frame-counter-stamped frames may reveal it if the sequence is index-based (`g_jitterIndex`). A strictly consecutive multi-frame capture would need `TriggerMultiFrameCapture` in the proxy. Ask for that only if the stamped samples cannot resolve the sequence.
