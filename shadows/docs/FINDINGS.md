# Shadow & native capture findings

## Invariants

- Measure bound `srvs` and GPU pass timings; shader names mislead. Replay timings ≠ live FPS. User supplies in-game checks; never control the game.
- Dynamic shadows 1–16: 4×4 taps, up to 2 smoothsteps (`SHARPEN_PASSES`), atlas-border clamped, 15% near blend (0.25–8 m, `cb0[29]`). Trees unchanged.
- `asm_soft.hlsl`: widens scenery filter by blocker distance + coarse atlas mips; clamp reads per 256-texel tile.
- Front-cull proxy targets rigid tank casters by **VS** hash: `b3a74bec86f9cb71` (`PBS_tank_colourised`), `be04eb514ea30424` (`PBS_tank`). Never select by shared PS; exclude cut-outs.
- Wrecks (`PBS_tank_crash*` #515 `fd9597e734c15dae`, `bf57233d44d36595`) cast front faces: 0.5 cm cap stripes lit armour (frame 44399). `ZoomFrontCullCasterVS` front-culls them only zoomed; fill push fades 0→10 cm in 0.35 s (0 = stock).
- Receiver-bias cap: 0.5 cm (`8.5e-6`) with front-cull, #7 grows to 4 texels ≤8 cm (stripes on coarse maps); 2 cm (`3.5e-5`) <2500 atlas texels (avoids 1× bands; never apply 0.5 cm to 1×).
- Offsets: preset table `0x3B99310` (RVA `0x3B9A910`), split focus `0x2AC5B3B`, alt `0x2AC5DD2`, focus data `0x4639F30`, caster hook/cave `0x2AC8678`/`0x38389D0`. Validate manifest per patch; keep split weights aligned.
- Cinema hooks `wg_color_grading.10` PS #10–#24 on 8/10-bit targets while `cinema_filter.bin` exists; UI draws after.
- D3D11 proxy fast paths: 16-slot `ProxyContext` RS cache, 32-slot `ProxyDevice` PerView CB pointer cache, lock-free shadow DSV tag cache, 32 KB `StagingUpload` partial-write redirect.
- CPU opt (`version.dll` V18, V16 RC + garage/queue/sched fixes, shipped 1.3.0; V18 garage untested live): 17/17 exports; skips `-safe`/non-manifest. Never re-add `CustomAllocator` (`ucrtbase` mismatch) or `RenderSyncOpt` (0.1% lows). Keeps Render boost, Wwise preload, GFx `O(N)`/`MarkPlayList`/replay pacer, Py2.7 FIFO HUD, P-core pin, TBB 4+2048, GC/AoI/TabView. CPU-013: >12 ms 24→19, 13→10.

## Active Architecture & Limits

| Area | Evidence / rule | Open check |
|---|---|---|
| Dynamic filtering | 4×4 taps, ≤2× contrast, border reads, 15% near blend. Replay: 0.12–0.18 ms vs 0.21–0.37 ms; error -30–86%. | In-game look, ground shape, cascades. |
| Scenery filtering | Blocker-distance widening; coarse mips avoid extra reads. | Dotted grid, motion/tile edges. |
| Tank casters | Back-face draw lowers bias; 2 rigid VS hashes only. | Skinned/track/destructible casters. |
| Cost (SHD-007/013) | `shadow_resolve.hlsl`: #7 -18% (+C2 fade, 97–100% end), #18/vol #1 ~-33% (vol early-out -3.7%). AMD `scenery_shadow_amd.hlsl` -13.1% (0 diff), `kTankProbeAmdCs` 0.045→0.023 ms (≤1440p); non-caster -11.0% (-6.0% w/ casters). CPU: `PickBand` 61.1→14.5 µs (0 diff/120k), wrapper 43.5→38.5 µs. Keep #7 strict. | Live. |
| Cascades | Cupola target query collapses near split. Patch: `max(calc, target+3 m)` before cascade 2; `0x2AC5DD2` skips query. | 22 B left in cave. |
| Cascades (stable fit) | Preset +0x1D mask `0xFF` (stock `0xFE` crawled). Fit `0x2af7100` depth = radius + arg7 (500 m) + 15 m; `sniper_focus.cpp` extends arg7 to camera, 160×90 tank band (G-buf0 α 5/255, depth × `g_farPlane`). `SteadyRange` holds fit; `WideEnd` ends near tile past close tank. | Untested live. |
| Own-tank SSS | `own_tank_sss.cpp` MAX-blends R of #2512. OBBs via `Local\WotGimOwnTank_<pid>`; absent=18 m fallback, inactive=skip. Seqlock copy. Replay: `cs_replay_tiles`+`cs_dilate_2x2`+chunked `replay_main` 0.469→0.125–0.130 ms (-72%, lossless cull); monotonic `endFade` tail cap. | Look, OBB. |
| Track mud | `track_mud.cpp` adds a clump mesh after each link (270 instances, slot 9) and wheel draw in the G-buffer pass. The pass is known by render target slot 2: slot 3 (velocity) can be empty. Meshes are built once per tank type on a worker (`track_mud_mesh.cpp`). Amounts via `Local\WotGimTrackMud_<pid>`; stale or absent = stock. `g_dirtWetParams.xy` scaled by amount, so wheel constants stay mapped until the bones give the position. No clump shadows. | Live look, CPU cost, seek. |
| Atlas / AO / SSR | 2×–4× WARP tested. Stock AO; SSR/water bind R32F; AO #9–#10 use low-prec depth (no Hi-Z). | Visuals/VRAM/perf; depth halos. |
| Terrain | Displacement fades 120 m, tess ≤17 by 70 m, track-gated. | Ground relief unshipped. |
| CPU / Frame-Time | Redshire V13 FS (165 Hz): 164.71 avg, 128.08 1% / 92.10 0.1% Flip p99 6.56 ms, max 17.05 ms (V8: 121.62/82.58, max 30.51 ms). | Re-verify `fn_2372cd0`, `0x17e9d70`, `0x19deaf0`, `0x25e03a0`, `0x3b45d90`, `tbb.dll!0x18e3a` per patch. |

## Rejected / Do-Not-Retry

| Proposal | Decision |
|---|---|
| Custom contact shadows / AO | Removed: doubled error. |
| Slope bias 0.6/1.0 | No gain; hurt thin shadows. Keep 0.20. |
| Map texture upscaling | Blackened rocks; removed. |
| Front-face caster draw | Worse; keep targeted back-face rule. |
| Tank/building parallax | No height maps; terrain relief unverified. |
| `0x32cef20` query early abort | Early `S_FALSE` forces `0xffff` overdraw. `DONOTFLUSH` retries are safe (2 s). |
| Foliage occlusion culling | Removed: 0 ms saved, holes in leaves (`docs/PERFORMANCE.md`). |
| Render-thread wake-up | 0.005 ms; wait = GFx work. |
| SHD-013 rejected | AMD: `nvidia` `HIGHEST_DEPTH` (slower), atlas bounds (+1.7–6.2%), `kFastTankShadow` MAD (+0%), #7 branches/qBlend, `float3` quintic `Fade` (+14.3%), null caster PS (+1%), OBB near-clip/pow LUT (0 ms), replay `DrawInstancedIndirect` (+35–58%), 8×8 tile jump (+41–126%), non-`pow` `linearStep` (5 px diff). |

## Traps & Verification

- `0x2AC479F` writes 0, skips target query. Grading #10 `a08e2541a2268f79`.
- Shader code: `effect.extract_stages` + `D3DDisassemble`. BGRA8 `o0.x` = byte 2. Mask x: `dynamic_shadows#7/#18`, `volumetric_shadows#1`; y,z: `asm#35`. `ssr.10#8` uses signed water depth.
- Exclude VS `5a527ae32f546d53` (shared), `f70c92547a9fad77` (destructibles), `5eeb460ed85b83b4` (tracks), `e5b96c3e05b117b4` (skinned).
- 1× + 0.5 cm bias had diagonal banding; 2 cm cap changed 1–4% masks (3× identical).
- PS shared across casters; cut-outs excluded. Cinema ~11 reads/px + 14 MB copy at 1440p.
- **Verify offline:** `shadows/build.py`, `shadows/proxy/build_proxy.py`, `shadows/cpu_opt/build_cpu_opt.py`, Frame Inspector. Update `EFFECT_SPECS`, `SHADOW_RECIPE_SOURCES`, `_core_config_signature()` for shader edits.
