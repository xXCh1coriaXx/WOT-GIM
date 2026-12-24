# Texture loading notes (EU 2.4.2.x)

## Invariants

- Tank pair: `<name>_hd.dds` = largest mip only; `<name>.dds` = rest from half W/H. HD must be 2× SD or silently ignored (`0x02a99fa5..fb7`). `verify_mod.py` checks format/bytes.
- `.wotmod`: memory-mapped `ZIP_STORED` via `wot_common.write_wotmod_stored`, <2 GiB. Never resize terrain atlas layers.
- Tank longest side ≤8192; scale both axes together. Upscale `_AM`/`_ANM` (not usually `_GMM`/`_AO`). `_ANM`: X=alpha, Y=green; preserve red cutout mask, normalize vectors. Preserve meaningful `_AM` alpha.

## Active Architecture & Limits

Upscaling: Full AI uses ONNX Runtime DirectML or its CPU provider. Light uses SPAN only. Fast uses Pillow and NumPy. Keep FP32 models under `tools/onnx_models/` and verify DirectML within 1/255 of CPU. Tiles ≤1024² (bigger single passes corrupt); RRDB 512 (1024 hit TDR), shrunk when a batch nears TDR; sessions 3/2/1 at 14/7.5 GiB/less, evicted only when idle (else copies fill 8 GB, reset). Each model is CPU-checked once per card+driver (`directml_check.json`); a device reset turns DML off until restart. New `_ANM` SD levels: per-level Lanczos X/Y + clamp, box red (seam −5–7% vs texconv).

Ships `loadrate` 120, precache OFF.

| Setting | Enthusiast | Midrange | Meaning |
|---|---:|---:|---|
| `nolimits` / `loadrate` | 8192 / 120 | 4100 / 60 | VRAM threshold / requests/frame |
| tank/content pools | 4096 / 4096 | 2000 / 1024 | Pool ceilings |
| tank geometry | 512 | 256 | Pool ceiling |
| `flatteningFactor` | 4 | 4 | Leave `minScale` unset |

Stock EU: 4100/5, pools 700/500, geometry 170. Set all streaming tiers to 1; add `vehicles/italy`; rules include styles. `<streamable>` unused (`0x02AD4A10`); pools govern (`0x014b60e0`). Keep `allowSplit=False` for `_HangarShadowMap.dds`, `_ID.dds`, `_T2DA.dds`; core loads after `zz_eu_visual_optimizations.wotmod`.

**Precache (static; RVAs change per build):** enabled load (`0x142a63d60`) requests thumbnail (`0x142a20260`→`0x02a3b450`, gate `[0x144b83080]`). `loadFromMemory` (`0x142a985b0/8fb`) sets 2048; `initLoad` (`0x142a9a3a0/46c`) skips HD read (`0x02a99ef0`); node `0x014bf310` copies; worker `0x014c06b0` can skip top 2 mips. OFF clears `[TextureManager+0x1B0]` (`0x14037b7e8`) and bypasses lookup (`0x02a3b477`). Log: `Streamed Textures Precache enable = 0`.

**Request cap (static, unmeasured):** parser `0x14c3cb0..dd5`; cap `0x4b999ec` vs `[streamer+0x31c]` (`0x14c5337..34e`), inc `0x14c5986`, reset `0x14c6900/6936` (`0x2a1ee3b`). 0=uncapped; first pass only. 165 FPS: 120/90/60 = 19,800/14,850/9,900 req/s. `4194303kb` is 4 GiB clamp, not DXGI budget.

**RenderDoc samplers (frames 4975/27845/24375; no engine anisotropy option):**

| Object | State | Shared users / limit |
|---|---|---|
| 95 | 8× Wrap, LOD 0+ | Tanks, buildings, props (2176 binds, 1630 `PBS_tiled`) |
| 70 | 8× ClampEdge, LOD 0+ | Atlas buildings, SmlShift, particles |
| 493 / 494 | 8× / 16× ClampEdge, LOD 1+ | SmlOrig terrain / height map `sample_l` (aniso ineffective) |
| 96 | 4× Wrap | Foliage, water, decals |
| 71 / 98 | 4× ClampEdge / 1× Wrap | Water ramps / speedtree |

Object 95 is shared; global 16× changes hard surfaces with tanks (per-draw swaps out of scope).

## Rejected / Do-Not-Retry

- Keep A (upscale-derived mips + stock SD tail): 22/22 samples matched deployed. B (replace native mip) worsens close ANM seam on 11/11 maps (1.145°→2.823°) and alters red cutouts on 4 E 50 styles; C (recompress blended) loses detail.
- Do not enable AUTO or loadrate 60/90 without warm runs (2026-12-09 badge showed 8K MIP0 under AUTO/60).
- Do not raise pools or set `nolimits` ≥16191 (limit gate `0x014bd9a6/0x014be7aa`; engine ignores DXGI budget). AMD RMV/RGP/RDP don't support this D3D11 game.
- Map upscaling removed (`PBS_tiled_atlas_global` uses `2×blue`; rocks need `_AM`, `_GBMT`, half `_MAO`).
- Linear-light `_AM` mips: stock SD is gamma-made (4/4 MBT-B); linear raised splice colour shift 12–26%. DML FP16 is ≤3/255 off.

## Traps & Verification

- `--mark` badges mark above-native mips only: MIP0 green, 1 yellow, 2 red, 3 purple (`verify_mod.py --check-marks`; `PBS_tank` `t8`=_AM, `t9`=_ANM).
- Old 165 FPS baseline (12 runs): p99 7.81–8.09 ms, p99.9 13.11–13.88 (±2%/±3%). First map load median 5.38 s. ~215 s CPU hitch = vehicle entry.
- Use `streaming_variant.py` + `frametime_report.py` (≥3 warm runs, ≥1000 frames/run for p99). Recheck RVAs per game build.

## 1.6 offline checks

- Bench: `python scripts/dev/texture_bench.py --mode ai|light|fast` on `scratch/upscale_bench` (MBT B, 4x AM/2x ANM, ~1 GB/run); compare DDS digests before accepting optimizations. `--tank` reads the game, reports VRAM.
- Mip previews (`mip=1..4`) read built DDS (split SD top for level 1), never full-res PNG fallbacks.
- Attachment recipe 2 / camo recipe 3 include model ID; attachment NM preserves source blue per level; ANM blue = 0.
- Normal clamping uses tabulated float32 rules; see `tests.test_texture_overhaul`.
