# Shadow capture findings and working rules

## Invariants

- Measure the bound resources (`srvs`) and GPU pass timings; shader names alone can mislead. Replay timings are not live FPS. The user supplies in-game checks; do not control the game.
- Dynamic shadow stages 1–16 use 4×4 taps, ease magnified edges by up to 2 smoothsteps (`SHARPEN_PASSES`), read to the atlas border, and blend the near cascade over 15% of its box (2–8 m, cb0[29]). Trees are unchanged.
- `asm_soft.hlsl` widens scenery filtering with blocker distance and coarse atlas levels; clamp reads to each 256-texel tile.
- Front-cull proxy targets rigid tank casters by **vertex** shader hash: `b3a74bec86f9cb71` (`PBS_tank_colourised`) and `be04eb514ea30424` (`PBS_tank`). Never select by their shared pixel shader. One-sided cut-out parts stay excluded. WARP coverage exists; in-game check remains open.
- Receiver-bias cap: 0.5 cm (`8.5e-6`) with proxy front-culling; 2 cm (`3.5e-5`) below 2500 atlas texels to avoid 1× self-shadow bands. Do not apply 0.5 cm to stock 1×.
- Client-specific file offsets: preset table `0x3B99310` (RVA `0x3B9A910`); split focus code `0x2AC5B3B`; alternate path `0x2AC5DD2`; focus data `0x4639F30`; caster hook/cave `0x2AC8678`/`0x38389D0`. Validate stock signatures and manifest on every client update. Keep split weights consistent with the patched distance path.
- FSR replay copy is stock/hash-pinned: atlas scale 1, no D32 or front-cull list; it does not represent the production 3× proxy.
- Cinema filter follows `wg_color_grading.10` pixel shaders #10–#24 on 8/10-bit targets only while Camera Studio has `cinema_filter.bin` for that game process. UI draws afterward.

## Active Architecture & Limits

| Area | Evidence / rule | Open check |
|---|---|---|
| Dynamic filtering | 4×4 taps, up to 2× edge contrast, atlas-border reads, 1 m blend. Saved replay pass: 0.12–0.18 ms vs 0.21–0.37 ms; tank-shadow error down 30–86%. | In-game appearance; preserve ground shape and cascade transitions. Replay GPU timings are not FPS. |
| Scenery filtering | Blocker-distance widening; coarse mips avoid extra reads. | Dashes/dotted grid in some saved frames; check motion and tile edges. |
| Tank casters | Back-face draw permits lower bias; only two rigid VS hashes are targeted. | Skinned, track and destructible casters are not covered. Confirm affected parts. |
| Cascades | Stock target query can collapse the nearest cascade in Cupola. Patch uses `max(calculated, target distance + 3 m)` only before cascade 2; alternate path at `0x2AC5DD2` skips query. | Very wide FOV makes the normal 19.4 m split cover a wide view. FOV rewrite needs ~24 bytes; only 22 bytes remained after caster-bias cave. No change made. |
| Cascades (stable fit) | Preset +0x1D is the stable-fit mask; the proxy sets `0xFF` (stock `0xFE` sized the near cascade by camera offset, unsnapped: it crawled). Fit 0x2af7100 puts the near plane radius + arg7 (500 m) + 15 m before the sphere centre, so far cascades reached less sunward and the airship shadow flipped with distance (32334-33585). `sniper_focus.cpp` hooks both corner calls (cascade = (arg9 - arg6 + 0xA38) / 36; engine jobs use several threads), extends arg7 so every near plane reaches the camera, and while zoomed puts the sharp tile on a band: any tank in view (GPU 160×90 grid, G-buffer 0 alpha 5/255) at once, else central depths. A crosshair-point window popped (19888-22637). | Confirmed in game 2026-12-15. |
| Atlas modes | Dynamic atlas scale 2–4 tested with WARP; tree scale independent. | User review of visuals, memory and performance. |
| AO / SSR | Stock AO restored. SSR/water draws examined bind R32F; AO stages 9–10 use low-precision depth without Hi-Z. | Capture active draw and bindings before any depth-halo replacement. |
| Terrain | Captures show displacement fade to 120 m, tessellation up to 17 near camera fading by 70 m, gated by track marks. | Detailed Ground Relief is an unshipped experiment; look, track contact, shadows and cost unverified. |

## Rejected / Do-Not-Retry

| Proposal | Decision |
|---|---|
| Custom contact shadows | Removed: screen-space thickness up to 1.5 m doubled error on several frames; thinner variants matched none. Keep game's contact shadows. |
| Custom AO | Removed; stock AO is current. Do not revive without a newly captured cause and user request. |
| Slope bias 0.6/1.0 or more filtering for “teeth” | No visible gain; teeth were self-shadowing and changes cost thin shadows. Keep 0.20 absent new evidence. |
| Map texture upscaling / blue workaround | Old normal-map upscaler blackened close rocks; preserving blue fixed it, then map textures were removed. Don't restore them. |
| Front-face caster draw | Saved-frame comparison was much worse; retain targeted back-face rule. |
| Treat FSR frames as production proxy | Stock copy; mixing AMD routing, proxy and patched EXE needs a lab rebuild and new pinned hashes. |
| Tank/building parallax or default terrain relief expansion | Height maps are unavailable for those assets; terrain relief has not been visually or performance checked. |

## Traps & Verification

- Rerun `trace_analyze.py index` per client. Constructor 0x2AC479F writes 0, skips target query. Grading #10 a08e2541a2268f79.
- Shader code: `effect.extract_stages`, then `D3DDisassemble`. BGRA8 `o0.x` is byte 2. Mask x: `dynamic_shadows#7/#18`, `volumetric_shadows#1`; y, z: `asm#35`. `ssr.10#8` needs signed water depth, not scene depth.
- Exclude VS 5a527ae32f546d53 (shared), f70c92547a9fad77 (destructibles), 5eeb460ed85b83b4 (tracks), e5b96c3e05b117b4 (skinned).
- FSR 1× with 0.5 cm bias showed diagonal self-shadowing. Raising the cap to 2 cm changed 1–4% of some masks, mostly lit tank parts; 3× output stayed identical. Do not generalize across atlas modes.
- A shader pair does not identify a caster class: pixel shaders are shared. The two VS hashes cover rigid hull/turret; cut-out associations are guesses and remain excluded.
- Do not infer speed from appearance or one replay. Compare same draw/scene in `pass_timings.csv`, naming device, frame and GPU time. Cinema cost (~11 reads/pixel plus 14 MB copy at 1440p) is unmeasured.
- **Open:** depth halos/AO bindings; static and distant shadow sharpness in sniper zoom; scenery artifacts in motion; in-game validation of filtering/casters; atlas visual quality/memory/performance.
- **Verify offline:** shader bytecode with `shadows/build.py`; proxy with `shadows/proxy/build_proxy.py` WARP suite; captures with Frame Inspector. New shader patches must update `EFFECT_SPECS`, `SHADOW_RECIPE_SOURCES`, and `_core_config_signature()` as appropriate. Do not install or change production game files during capture analysis.
