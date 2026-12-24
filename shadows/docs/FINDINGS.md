# Shadow & native capture findings

## Invariants

- Measure bound `srvs` and GPU pass timings; shader names mislead. Replay timings ≠ live FPS. User supplies in-game checks; never control the game.
- Dynamic shadows 1–16: 4×4 taps, up to 2 smoothsteps (`SHARPEN_PASSES`), atlas-border clamped, 15% near blend (0.25–8 m, `cb0[29]`). Trees unchanged.
- `asm_soft.hlsl`: widens scenery filter by blocker distance + coarse atlas mips; clamp reads per 256-texel tile.
- Front-cull proxy targets rigid tank casters by **VS** hash: `ef2602f8925f7f77` (`PBS_tank_colourised`), `48313a3d3d8f49a6` (`PBS_tank`). Never select by shared PS; exclude cut-outs. WARP tested; in-game check open.
- Wrecks (`PBS_tank_crash*` #515 `3d4371138cc67c42`, `5a81341b44ca3ed4`) cast front faces: 0.5 cm cap stripes lit armour (frame 44399). `ZoomFrontCullCasterVS` front-culls them only zoomed; fill push fades 0→10 cm in 0.35 s (16 steps, 0 = stock, no pop). WARP tested; in-game open.
- Receiver-bias cap: 0.5 cm (`8.5e-6`) with front-cull; 2 cm (`3.5e-5`) <2500 atlas texels (avoids 1× bands; never apply 0.5 cm to 1×).
- Offsets: preset table `0x3B99310` (RVA `0x3B9A910`), split focus `0x2AC5B3B`, alt `0x2AC5DD2`, focus data `0x4639F30`, caster hook/cave `0x2AC8678`/`0x38389D0`. Validate manifest per patch; keep split weights aligned.
- Client 2.4.3 recompiled every effect to SM5 (one `.1` file for the `.10`/`.11` pair): same code, other texture slots. Hashes here are 2.4.3; frames and offsets measured on 2.4.2 are not.
- FSR replay copy is stock/hash-pinned (1×, no D32/front-cull). Cinema hooks `wg_color_grading.1` PS #10–#24 on 8/10-bit targets while `cinema_filter.bin` exists; UI draws after.
- D3D11 proxy fast paths: 16-slot `ProxyContext` RS cache, 32-slot `ProxyDevice` PerView CB pointer cache, lock-free shadow DSV tag cache, 32 KB `StagingUpload` partial-write redirect.
- CPU opt (`win64\version.dll` V18, built from V16 RC + garage/queue/scheduling fixes, shipped in 1.3.0; V16 RC replay-only lows 130.58/95.64 vs V13 control 129.19/95.12; V18 performance and garage untested in game): forwards 17/17 System32 exports; skips hooks in `-safe` or non-manifest builds. `CustomAllocator=0` (`ucrtbase` free mismatch); `RenderSyncOpt=0` (`fn_2a24880` regressed 0.1% lows). Includes Render Command Thread boost (`_Cnd_broadcast`/`_Cnd_signal`), Wwise async preload (`0x3b45d90`/`0x25e03a0`), GFx `O(N)` playlist + AS3 `MarkPlayList` read-only guard (`0x17e9d70`/`0x19deaf0`), GFx spike pacer (CPU-012, not live-tested), Py2.7 FIFO HUD/ribbon/message/postmortem/marker pacing, P-core Main/Render pin (no E-core background pinning), TBB 4 + 2048 spin, GC/AoI/TabView.

## Active Architecture & Limits

| Area | Evidence / rule | Open check |
|---|---|---|
| Dynamic filtering | 4×4 taps, ≤2× contrast, border reads, 15% near blend. Replay: 0.12–0.18 ms vs 0.21–0.37 ms; error -30–86%. | In-game look, ground shape, cascades. |
| Scenery filtering | Blocker-distance widening; coarse mips avoid extra reads. | Dotted grid, motion/tile edges. |
| Tank casters | Back-face draw lowers bias; 2 rigid VS hashes only. | Skinned/track/destructible casters. |
| Cost (SHD-007) | `shadow_resolve.hlsl`: #7 -18%, #18/vol #1 ~-33%. Tank probe -68%. All: -22% zoomed, -6% not. Keep #7 strict. | Live. |
| Cascades | Cupola target query collapses near split. Patch: `max(calc, target+3 m)` before cascade 2; `0x2AC5DD2` skips query. | Wide FOV near-split; 22 B left in cave. |
| Cascades (stable fit) | Preset +0x1D stable mask: proxy `0xFF` (stock `0xFE` crawled). Fit `0x2af7100` depth = radius + arg7 (500 m) + 15 m; `sniper_focus.cpp` hooks corner calls (`(arg9-arg6+0xA38)/36`), extends arg7 to camera, GPU 160×90 tank band (G-buf0 α 5/255) when zoomed. | Untested in game. |
| Own-tank SSS | `OwnTankSSS` (default 0): `own_tank_sss.cpp` MAX-blends R of #2512 once per dynamic-shadow run (flushed before RT change/ClearState/non-atlas draw). OBBs from `Local\WotGimOwnTank_<pid>`; stale/absent = 18 m fallback, fresh+inactive = skip. Seqlock copy must memcpy (aliasing read 0 timestamps). WARP tested. | In-game look, cost, OBB fit. |
| Atlas / AO / SSR | 2×–4× WARP tested. Stock AO; SSR/water bind R32F; AO #9–#10 use low-prec depth (no Hi-Z). | Visuals/VRAM/perf; depth halos. |
| Terrain | Displacement fades 120 m, tess ≤17 by 70 m, track-gated. | Ground relief unshipped. |
| CPU / Frame-Time | Redshire V13 FS (165 Hz): 164.71 avg, 128.08 1% / 92.10 0.1% Flip (296/30), p99 6.56 ms, max 17.05 ms (V8: 121.62/82.58, max 30.51 ms). | Re-verify `fn_2372cd0`, `0x17e9d70`, `0x19deaf0`, `0x25e03a0`, `0x3b45d90`, `tbb.dll!0x18e3a` per patch. |

## Rejected / Do-Not-Retry

| Proposal | Decision |
|---|---|
| Custom contact shadows / AO | Removed: doubled error; keep stock AO. |
| Slope bias 0.6/1.0 | No gain; hurt thin shadows. Keep 0.20. |
| Map texture upscaling | Blackened rocks; removed. |
| Front-face caster draw | Worse; keep targeted back-face rule. |
| FSR as prod proxy | Stock copy; needs lab rebuild + new hashes. |
| Tank/building parallax | No height maps; terrain relief unverified. |
| `0x32cef20` query early abort | Early `S_FALSE` forces `0xffff` overdraw. `DONOTFLUSH` retries are safe (2 s loop). |

## Traps & Verification

- Rerun `trace_analyze.py index` per client. `0x2AC479F` writes 0, skips target query. Grading #10 `bfd4967ff82a6766`.
- Shader code: `effect.extract_stages` + `D3DDisassemble`. BGRA8 `o0.x` = byte 2. Mask x: `dynamic_shadows#7/#18`, `volumetric_shadows#1`; y,z: `asm#35`. `ssr.1#8` uses signed water depth.
- Exclude VS `5a527ae32f546d53` (shared), `f70c92547a9fad77` (destructibles), `5eeb460ed85b83b4` (tracks), `e5b96c3e05b117b4` (skinned).
- 1× + 0.5 cm bias had diagonal banding; 2 cm cap changed 1–4% masks (3× identical).
- PS shared across casters; cut-outs excluded. Cinema ~11 reads/px + 14 MB copy at 1440p.
- **Verify offline:** `shadows/build.py`, `shadows/proxy/build_proxy.py`, `shadows/cpu_opt/build_cpu_opt.py`, Frame Inspector. Update `EFFECT_SPECS`, `SHADOW_RECIPE_SOURCES`, `_core_config_signature()` for shader edits.
