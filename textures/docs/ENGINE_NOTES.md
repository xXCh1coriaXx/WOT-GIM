# Texture loading notes (EU 2.4.2.x)

## Invariants

- Tank pair: `<name>_hd.dds` holds largest mip only; `<name>.dds` holds rest from half width/height. HD must be 2× SD or silently ignored (`0x02a99fa5..fb7`). Keep format/byte lengths valid; `verify_mod.py` checks.
- `.wotmod` is memory-mapped: `ZIP_STORED`, via `wot_common.write_wotmod_stored`, <2 GiB. Never resize terrain atlas layers.
- Tank texture longest side ≤8192; scale both dimensions together, reducing scale to fit. Upscale `_AM`/`_ANM`, not usually `_GMM`/`_AO`. `_ANM`: X=alpha, Y=green; preserve red cutout mask, normalize vectors. Preserve meaningful `_AM` alpha.

## Active Architecture & Limits

Ships loadrate 120, precache OFF.

| Setting | Enthusiast | Midrange | Meaning |
|---|---:|---:|---|
| `nolimits` / `loadrate` | 8192 / 120 | 4100 / 60 | VRAM threshold / requests per frame |
| tank/content pools | 4096 / 4096 | 2000 / 1024 | Pool ceilings |
| tank geometry | 512 | 256 | Pool ceiling |
| `flatteningFactor` | 4 | 4 | Leave `minScale` unset |

Stock EU: 4100/5, pools 700/500, geometry 170. Set all streaming tiers to 1; add `vehicles/italy`; rules include styles. `<streamable>` unused (`0x02AD4A10`); pools govern (`0x014b60e0`). Keep `allowSplit=False` for `_HangarShadowMap.dds`, `_ID.dds`, `_T2DA.dds`; core loads after `zz_eu_visual_optimizations.wotmod`.

**Precache (static; RVAs change per build):** enabled load (`0x142a63d60`) requests thumbnail (`0x142a20260`→`0x02a3b450`, gate `[0x144b83080]`). `loadFromMemory` (`0x142a985b0/0x142a988fb`) sets 2048; `initLoad` (`0x142a9a3a0/0x142a9a46c`) skips HD read (`0x02a99ef0`); node `0x014bf310` copies it; worker `0x014c06b0` can skip top two mips. OFF clears `[TextureManager+0x1B0]` (`0x14037b7e8`) and bypasses lookup (`0x02a3b477`). Log: `Streamed Textures Precache enable = 0`.

**Request cap (static, unmeasured):** parser `0x14c3cb0..dd5`; cap `0x4b999ec` vs `[streamer+0x31c]` (`0x14c5337..34e`), inc `0x14c5986`, per-frame reset `0x14c6900/6936` (caller `0x2a1ee3b`). Zero=uncapped; first pass only. 165 FPS: 120/90/60 = 19,800/14,850/9,900 requests/s. Card 16,191 MiB; `nolimits=8192` is no-limit. Pool binding unknown; `4194303kb` is 4 GiB clamp, not DXGI budget.

**RenderDoc samplers (frames 4975/27845/24375; no engine anisotropy option):**

| Object | State | Shared users / limit |
|---|---|---|
| 95 | 8× Wrap, LOD 0+ | Tanks, buildings, props; 2176 binds, 1630 `PBS_tiled` |
| 70 | 8× ClampEdge, LOD 0+ | Atlas buildings, SmlShift, particles |
| 493 | 8× ClampEdge, LOD 1+ | SmlOrig terrain, height maps |
| 494 | 16× ClampEdge, LOD 1+ | Height map `sample_l`; anisotropy ineffective |
| 96 | 4× Wrap | Foliage, water, decals |
| 71 / 98 | 4× ClampEdge / 1× Wrap | Water ramps / speedtree |

Object 95 is shared; global 16× changes hard surfaces with tanks. Per-draw swaps are out of scope.

## Rejected / Do-Not-Retry

- Keep A (upscale-derived levels + stock SD tail): 22/22 offline samples matched deployed files. B replaces native mip (4× colour mip 2; 2× normals mip 1); C recompresses blended colour. B worsens close ANM seam on 11/11 maps (median 1.145°→2.823°), modestly improves next transition, and changes red cutout pixels on 4 E 50 styles. C loses detail and adds BC recompression. No live test; seam metrics do not predict shimmer/GPU cost. Raw samples are partial, never install.
- Do not enable AUTO or loadrate 60/90 without evidence: code suggests 2048 cap, but 2026-12-09 badge showed 8K MIP0 under AUTO/60. Keep 120/OFF until warm runs show no MIP0/first-load/frame-time regression.
- Do not raise pools or set `nolimits` ≥16191: limit gate 0x014bd9a6/0x014be7aa. Engine does not read process DXGI budget. AMD RMV/RGP/RDP do not support this D3D11 game.
- Map upscaling was removed. Map normals need original blue (`PBS_tiled_atlas_global` uses `2×blue`); rocks need `_AM`, `_GBMT`, half-size `_MAO` together.

## Traps & Verification

- Close zoom: `--mark` badges mark above-native levels only: MIP0 green, 1 yellow, 2 red, 3 purple; 4× usually 0+1, 2× 0; none means native or smaller. Use `verify_mod.py --check-marks`; `PBS_tank` frame slots `t8`=_AM, `t9`=_ANM.
- Old 165 FPS baseline (12 runs): p99 7.81–8.09 ms, p99.9 13.11–13.88 (noise ±2%/±3%). Display p99.9 ~15.7 ms is separate. First map load median 5.38 s; report apart.
- ~215 s CPU hitch matches vehicle entry; GPU 5.4–6.4 ms; streaming ~0.02% main-thread. Cause unknown; needs synchronized ETW.
- Use `streaming_variant.py` for scratch variants and `frametime_report.py` for separate CPU/display intervals. Hold replay/path/resolution/driver/FPS fixed; compare 120/90/60 OFF, then AUTO. Need ≥3 warm runs, same windows/exclusions, ≥1000 frames/run for p99. Apply reinstalls shipping core.
- Recheck RVAs each game build. Disassembly shows paths, not frequency; offline seams cannot establish visuals, residency or performance.
