# Scenery shadow (ASM) detail by distance: decode

Step 1 of the plan to replace *Sharper building shadows* (2× scenery atlas) with detail that falls off more slowly with distance. Offline only: static disassembly of `WorldOfTanks.exe` EU `2.4.2.1 #1011` and one saved frame (`wot_20261210_210923_frame1474`, event 6095). No game run, no change to the mod. Scripts: `scratch/asm-decode/` (not in git).

## Result

The distance curve isn't a setting. It is two constant tables in `.rdata`, plus the near area's half-width in the quality preset. Changing it means patching those, not resizing the atlas.

| Quadtree | Tile | Texel (240 of 256 used) | Used within (from focus) | Measured in frame 1474 |
|---|---:|---:|---:|---:|
| Near L0 | 20 m | 8.3 cm | ±70 m box | ≤104 m (box corner) |
| Near L1 | 10 m | 4.2 cm | 32 m | ≤31.1 m |
| Near L2 | 5 m | 2.1 cm | 24 m | ≤23.9 m |
| Near L3 | 2.5 m | 1.0 cm | 8 m | ≤8.1 m |
| Distant L0 | 400 m | 1.67 m | ±1600 m box | ≤2414 m (box corner) |
| Distant L1 | 200 m | 0.83 m | 800 m | ≤792 m |
| Distant L2 | 100 m | 0.42 m | 300 m | ≤297 m |

Past about 70 m, detail drops from 8.3 cm to 42 cm texels, a 5× step. That is the visible loss on distant buildings. Today's 2× atlas halves every texel, including the 1 cm ones nobody can see.

## Engine facts (RVAs, EU 2.4.2.1 #1011)

- **Quality presets** `0x463b750` (`.data`): 3 × 36 bytes, stock and unpatched on disk. Preset 0 = `20, 70, 8, 0x2FF, 400, 1600, 9, 0xFF02, 0x01010102`. Layout:
  - `+0x00` near root tile (m). `+0x04` near half-width (m). `+0x08` near grid (tiles across).
  - `+0x0c` byte: near extra levels, clamped ≤3. `+0x0d` byte: a second level count, kept only in mode 3/4.
  - `+0x10` distant root tile (m). `+0x14` distant half-width (m). `+0x18` distant grid.
  - `+0x1c` byte: distant extra levels, clamped ≤3.
  - `+0x20` byte: mode, clamped ≤4. 3/4 = DEM path. `+0x21..+0x23`: flags.
- **Preset apply** `0x2a595b4` → `0x2ab6110`: copies the preset into the `BW::ASM` object (`+0x40..+0x63`) and calls virtual `+0x58`, which rebuilds resources when something changed.
- **Rebuild** `~0x2ab1933`: three quadtrees via ctor `0x2aadb00`. `+0x20` and `+0x28` are near (`20, 70, 8`). `+0x30` is distant (`400, 1600, 9`).
  - The index texture is `grid << levels` wide. That gives near 64×64 and distant 36×36, matching the frame's `g_asmIndexSampler` and `g_asmDistantIndexSampler`.
- **Atlas size** `0x2ab1a6f..0x2ab1a8d`: width `0x1800` (6144) when near levels > 1, `0x1400` otherwise, `0x2000` in mode 4. Height `0x1000`. 6144×4096 / 256² = 384 tiles. Our proxy's `SceneryAtlasScale` only multiplies the texture, so the engine still lays out 384 tiles.
- **Per-frame update** `0x2ab0f80`:
  - Region = view clipped to ±(half-width × lerp(`+0x230`, 1, factor)).
  - Walks root cells, then recursive split `0x2aaa210`. A child is made if dist² < `table[level+1]` and the child passes the frustum test.
  - Callers `0x2aafd44`/`0x2aafd5e` pass the near table, and `0x2ab0b19` passes the distant table.
- **Distance tables** (`.rdata`, float metres²):
  - near `0x3ba10e0` = `FLT_MAX, 1024, 576, 64, 16`
  - distant `0x3ba10f8` = `FLT_MAX, 640000, 90000`
- **Index alpha** = tile scale: near 1920/3840/7680/15360, distant 2160/4320/8640. It doubles per level.

## Limits found

- The near index covers grid × root = 160 m (±80 m), so the near half-width can't usefully exceed 80 m without a bigger grid. That also means a bigger index texture, and `asm_soft.hlsl` assumes `NEAR_SIZE 160`.
- Frame 1474 has 136 near and 144 distant tiles in use against 384 atlas slots. If the second near quadtree also allocates, that is close to full. Pushing the rings out costs roughly (new/old radius)² more tiles at that level.

## Step 2: tile budget and design

### Atlas tile pool (answered)

- **Pool:** `0x2ab909f` builds `(atlas W / 256) × (atlas H / 256)` tile objects (`0x2ab4aa0`, 0xF8 bytes each) from `BW::ASM +0xc4/+0xc8`. Stock 6144×4096 = **384 tiles**, shared by all three quadtrees. The tile renderers (`0x2aa7692`, `0x2aa7fa1`) read the same two values. The texture follows them too: old Patch E mode 4 produced 8192×4096. `SceneryAtlasScale` only enlarges each tile; the count stays 384.
- **Every node holds a tile**, not only leaves (`0x2aafb80`, post-order). The second request (`r9b=1`, DEM layer) only happens in mode 3/4.
- **Request** `0x2aaf7a0` on `BW::ASM +0x18`:
  1. A free tile that last held the same rect is reused without redraw (hit counter `+0xa8`).
  2. Otherwise it takes the finest-level, oldest free tile and queues a redraw (`+0xac`).
  3. With no free tile, it **steals** the finest-level tile that is at the same or a finer level **and** farther from its focus than the requester.
  4. If none qualifies, the request fails: that spot shows its coarser parent and retries next frame. Graceful, but it churns when over budget.

### Measured use (19 saved frames, one per session, `scratch/asm-decode/rd_multi.py` + `nodes3.py`)

- Each index exists twice (two identical textures). Real use is **177–324 tiles, mean 250 of 384**.
- Distant L0 is always the full 9×9 = 81 tiles. Near use depends on the view (9–38 roots).
- The simulator (engine split rule over each frame's real roots and focus, no frustum test on children) gives stock 226–331, mean 291. That is about 16% high, a safe margin for budgeting.

### Candidates (simulated tiles, min / max / mean)

| Option | Near half-width, rings (m) | Distant rings (m) | Tiles |
|---|---|---|---|
| Stock | 70; 32 / 24 / 8 | 800 / 300 | 226 / 331 / 291 |
| Rings ×1.5 | 70; 48 / 36 / 12 | 1200 / 450 | 336 / 582 / 481 |
| Rings ×2 + distant L3 | 70; 64 / 48 / 16 | 1600 / 800 / 400 | 747 / 1149 / 1012 |
| N1 wide near | 150; 32 / 24 / 8 | 800 / 300 | 251 / 473 / 375 |
| **N4 wide near + rings + distant L3** | **150; 64 / 32 / 8** | **1200 / 600 / 300** | **529 / 853 / 704** |

Rings alone (rows 2–3) at today's memory only match the 2× option at distance: distant tiles can't get finer than 50 m (21 cm, clamp ≤3 extra levels), and 2× already gives 21 cm at 70–300 m. The real cliff is the near area ending at ±80 m (grid 8 × 20 m).

### Recommended design: N4 on an 8192×8192 atlas

Texel size by distance:

| Distance | Stock | Today 2× | N4 |
|---|---:|---:|---:|
| 0–8 m | 1 cm | 0.5 cm | 1 cm |
| 8–32 m | 2–4 cm | 1–2 cm | 2 cm |
| 32–64 m | 8.3 cm | 4.2 cm | 4.2 cm |
| 64–70 m | 8.3 cm | 4.2 cm | 8.3 cm |
| 70–150 m | 42 cm | 21 cm | **8.3 cm** |
| 150–300 m | 42 cm | 21 cm | 21 cm |
| 300–600 m | 83 cm | 42 cm | 42 cm |
| 600–800 m | 83 cm | 42 cm | 83 cm |
| 800–1200 m | 1.7 m | 83 cm | 83 cm |
| > 1200 m | 1.7 m | 83 cm | 1.7 m |

- Memory: 8192×8192 R16 = 128 MB, **+80 MB over stock** (today's 2× is +144 MB). 1024 tiles against a simulated peak of 853. A 12288×8192 atlas (+144 MB, 1536 tiles) is the fallback if live use runs higher.
- Beyond 600 m, N4 is coarser than 2× in two bands. Rings can be tuned there (distant L1 1600 m) at extra tile cost.

Engine changes (preset 0 only, max Shadow Quality; stock-bytes check, `-safe` skip):
1. `.data` preset `0x463b750`: near half-width 70 → 150 (`+0x04`), near grid 8 → 16 (`+0x08`), distant levels 2 → 3 (`+0x1c`). The near index becomes 128×128 and the distant one 72×72; the engine sizes both itself. This is the same table the removed ASM Static Shadows option patched.
2. `.rdata` near table `0x3ba10e0[1..3]` = 64², 32², 8². The distant table needs a 4th entry, but `0x3ba1104` is 0 and may belong to something else. Redirect the `lea r9` at `0x2ab0b0a` to a proxy-owned table instead of writing past the end.
3. Atlas size immediates: `0x2ab1a7b` `mov ecx, 0x1800` → `0x2000` and `0x2ab1a8d` `mov [rsi+0xc8], 0x1000` → `0x2000`. Keep `SceneryAtlasScale=1`, so the proxy leaves the atlas alone (it only matches the scenery atlas when the scale is > 1).
4. `asm_soft.hlsl`: `NEAR_SIZE 160` → 320. The atlas size adapts on its own (`detail = size × asmTexel`), and tile size stays 256.

## Step 3: checks and shader (2026-12-16)

### Checks

- **Preset 0 = highest Shadow Quality.** In `0x2a593f0` the setting value indexes the table directly, and "shadows off" (`[rcx+0x21]==0`) maps to slot 3, the zero row. The tank shadow presets built next to it follow the same order (4096 first).
- **Stock asm stages don't hard-code the near size.** All 61 stages of `asm.10`/`asm.11` were scanned. The only literals are `8` (material id ÷ 8) and `20·x−10` (G-buffer normal offset); there is no 160, 80 or 1/160. They read the near area from `g_asmIndexTexMat`.
- **The near radius can double.** `R = half-width × lerp(2.0, 1.0, min(x,1))` (`0x2ab103a`). `+0x230` = 2.0 comes from the constant loaded at `0x2ab194c`. `x` is a camera value (`[ctx+0x740]`, writer not found).
  - In all 19 frames, the farthest near root sits at 42–79 m from the focus (wrap-aware). That is consistent with `R = 70` (`x ≈ 1`), but it can't rule out doubling.
  - The near index **wraps** (toroidal over 160 m), so distances must be taken modulo the span. Simulation redone wrap-aware: stock 229–331, real 177–324.
- **Index matrix.** In frame 1474, the x column of `g_asmIndexTexMat` has length 0.00625, so 1/0.00625 = 160 m. The distant matrix gives 0.000278, so 3600 m.

### Design N4, revised

- Near half-width 150 m, grid 16 (index 320 m, ±160 m), rings 64 / 32 / 8 m. Distant rings 1200 / 600 / 300 m (3 levels). Atlas 8192×8192.
- **Lock the radius:** repoint the `movss xmm6, [rip+…]` at `0x2ab194c` from the 2.0 constant to the engine's 1.0 constant (the one `0x2ab104b` loads). `R` then always equals the half-width, so the worst case equals the typical case. Stock frames already ran at `R = half-width`.
- Simulated with synthetic wide roots (an upper bound; stock reads 324 this way vs 292 / 250 real): half 150 = 608–869 tiles, mean 748, against a pool of 1024.

### Shader change (`shadows/asm_soft.hlsl`, uncommitted)

- `NEAR_SIZE` is no longer `160.0`. It is read from the engine: `NEAR_INV = length(x column of g_asmIndexTexMat)`, `NEAR_SIZE = 1/NEAR_INV`. The two divisions use `NEAR_INV` directly. The same shader is therefore right with or without the engine patch (safe mode, patch skipped, game update).
- The atlas size already adapts (`detail = size × asmTexel`). The finest tile (2.5 m) and root mip 3 are unchanged by a grid of 16.
- Cost: +3 to +8 instruction slots per stage (876–893 → 884–901, under 1%) in all 12 variants. `tests/test_asm_kernel.py` 5/5 OK; `quick_check.py --fast` 0 fail.

## Step 4: proxy patch (2026-12-16, uncommitted)

`shadows/proxy/scenery_detail.cpp`, applied from `ApplyWotBinaryPatches` when `SceneryDistanceDetail=1`. It is **not** gated on `BinaryPatch`, because the Universal profile sets that to 0. Safe mode and unsupported builds skip it, like the other patches. The edits are in memory only, so turning the option off and restarting gives stock.

| Site (RVA) | Stock | Patched |
|---|---|---|
| preset 0 `0x463b750` +0x04 / +0x08 | half 70, grid 8 | 150, 16 |
| preset 0 +0x1c | distant levels 2 | 3 |
| near rings `0x3ba10e0` [1], [2] | 1024, 576 (32 / 24 m) | 4096, 1024 (64 / 32 m) |
| distant rings `0x3ba10f8` [1..3] | 640000, 90000, 0 | 1440000, 360000, 90000 (1200 / 600 / 300 m) |
| atlas width `0x2ab1a7b` | `mov ecx, 0x1800` | `0x2000` |
| atlas height `0x2ab1a8d` | `mov [rsi+0xc8], 0x1000` | `0x2000` |
| radius `0x2ab194c` | `movss xmm6, [2.0]` | disp → engine 1.0 at `0x385f208` |

- **Distant slot 3 is padding.** It sits between the 3-float table and the COL pointer of the vtable at `0x3ba1110`, and nothing references it. The split recursion (`0x2aaa210`) returns when `node level ≥ levels` before it reads `table[level+1]`. So writing that slot replaces the planned proxy-owned table and `lea` redirect.
- **All or nothing.** Every site must hold stock or patched bytes, the stock radius target must be 2.0 and the new one 1.0. Otherwise nothing is written ("signature mismatch" in the log).
  - Sites share pages, so the patch writes all sites first, then restores protections in reverse. The first version restored per site, and the real-exe test crashed on it: the in-game code pages would have faulted.
- **Shared by all presets.** The rings and atlas immediates apply to every Shadow Quality. Preset 1 gets 8192×8192 (1024 tiles) and its stock 160 m grid; preset 2 (1 near level) gets 5120×8192 (640 tiles). The +80 MB applies at any quality while the option is on.
- **The old 2× texture path is removed.** That covers `SceneryAtlasScale`, `kSceneryAtlas` and the scenery branch in `shadow_atlas.cpp`. `save_ini` now drops the old key (`RETIRED_INI_KEYS`). The app key `sharp_scenery_shadows` now maps to `scenery_distance_detail`.
- **Manifest:** `OFF_ASM_RADIUS_LOAD`, `OFF_ASM_ONE_CONST`, `OFF_ASM_ATLAS_SIZE`, `OFF_ASM_SPLIT_TABLES`, `data_rva_delta` (.data), and `OFF_PATCH_E_ASM` now in the header.
- **Tests:** `test_proxy --check-scenery-detail` maps the real `WorldOfTanks.exe` with `LOAD_LIBRARY_AS_IMAGE_RESOURCE` (copy-on-write, file untouched). It checks the stock bytes, refusal on one foreign value with nothing written, every patched value, and that a second apply changes nothing. WARP 5f checks that the scenery atlas, stock or 8192², is left alone. Proxy build + WARP OK; `quick_check.py` 746 tests OK.

## Step 6: first game run (2026-12-16, FSR41-Replay-C1 copy, restored afterwards)

The lab copy has **no G.I.M mod files** (stock shaders) and the in-memory proxy patches A/B/C on (`BinaryPatch=1`, 600 m). No run was made with `SceneryDistanceDetail=0` in the same setup, so there is no baseline.

- **The patch took effect from the first ASM build:** near index 128×128, distant 72×72, atlas 8192×8192. Frame `n4_frame12729`: 945 / 1024 tiles in use across the whole atlas, sane index values, `g_asmParams` = 1/8192, near matrix → 320 m. No tile redraws in either saved frame.
- **What the user saw:** tank shadows missing beyond a short radius, and shadows "flickering like crazy". Scenery shadows were present (shot_008).
  - In the frame, the tank mask (`dynamic_shadows.10#7`, R channel) covers only the area next to the own tank.
  - That shader reads only hi-Z, the tank atlas and cascade constants (`g_cameraPosLS.w` = 600²), nothing from ASM. The ASM draw (`asm.10#15`) writes B.
- **Settled in step 6b (lab setup, not N4).** Original note: it was not known whether the tank shadow loss and flicker came from N4 or from the lab setup (stock shaders + 600 m in-memory patches, a combination the app never installs). Next: a baseline with the same setup and `SceneryDistanceDetail=0`, or a run in the user's normal setup. Neither has been run yet; both need the user's go.
- The user doesn't want the FSR lab copy used: "I don't want no fsr".

## Step 6b: test in the user's own install (2026-12-16, restored afterwards)

Setup: the user's install (Universal profile, mods present, exe patched on disk, `BinaryPatch=0`). For the N4 runs I swapped in the new `d3d11.dll`, the ini with `SceneryDistanceDetail=1`, and the installed `zzz_wotgim_core.wotmod` with only `asm.10/11` replaced by the new `asm_soft`. Replay: `20261211_1846_italy-It38_Donnola_18_cliff`.

- Log: patch applied; index 128 / 72, atlas 8192×8192 from the first build.
- Screenshots: baseline `shot_069`–`084`, N4 `shot_085`–`090`, N4 paused `shot_096`–`100`. Tank, tree, rock and building shadows are all present with N4, and they look like the baseline.
- **Flicker:** 5 shots of the paused replay (Space sent with scan code 0x39; without it the game ignores the key). Mean difference vs the first shot 1.0–1.1 grey levels (JPEG noise); 0.02–0.06 % of pixels changed by more than 40, scattered (grass and particles). No shadow flicker.
- **So the step-6 lab failure came from the lab setup** (stock shaders + in-memory A/B/C at 600 m), not from N4.
- Afterwards the user's `d3d11.dll`, ini and core wotmod were restored (hashes match the backups).
- Not measured: GPU cost of tile redraws, and live tile use over a whole battle.

### Still open (next steps)

1. **Timing (in game):** the preset table is read when Shadow Quality is applied (`0x2a595b4`). The proxy patches at device creation. If the game copied the preset before that, N4 takes effect only after a quality change or restart. The log line and a frame capture will show it.
2. **1024 tiles is new to the engine:** stock tops out at 512 (mode 4). Watch for tile-index limits in the lab copy.
3. ~~Step 5: app text~~ done 2026-12-16: GUI description and README updated. The settings were already switched in step 4.
4. Tile redraw cost when driving or turning fast with the ±150 m near area. Measure in the lab copy.
5. Live tile use vs the simulated 869 peak.

## Step 7: wider rings (2026-12-16)

- User feedback: detail still drops too soon. A soft-filter strength experiment (2-3x sun) was reverted by the user ("too soft too fast"); values are back to 0.5 / 1.0 / CERTAIN 1.5.
- Simulated candidates (near rings, then simulated tiles: min / peak / mean-ish columns as measured):

| Option | Rings (m) | Sim values |
|---|---|---|
| A | 64/32/8 | 529 / 853 / 704 |
| B | 96/48/12 | 591 / 1120 / 876 |
| C | 128/64/16 | 643 / 1464 / 1103 |
| D | 128/48/12 | 603 / 1261 / 964 |
| G | 112/48/12 | 599 / 1191 / 918 |

- Live/sim factor 945/853 = 1.11, so C's estimated live peak is about 1625. Chose C on a 16384x8192 atlas (2048 tiles, ~26% headroom). R16 = 256 MB vs stock 6144x4096 = 48 MB, about +210 MB.
- Texel sizes: 0-16 m 1 cm, 16-64 m 2 cm, 64-128 m 4.2 cm, 128-160 m 8.3 cm, then distant as before.
- Patch: near table `0x3ba10e0[1..3]` = 128², 64², 16²; atlas width immediate `0x1800` -> `0x4000`, height stays `0x2000`.

## Step 8: sharper beyond 160 m (2026-12-16)

- User feedback: beyond 160 m is the real problem. Distant levels are clamped to at most 3, so distant texels cannot go below 21 cm. The fix widens the near area (8.3 cm root texels) instead.
- Simulated tiles (min / peak / mean-ish), near rings 128/64/16 m throughout, via `scratchpad\asm\nearwide_r.py`:

| Near half-width \| distant rings (m) | Sim values |
|---|---|
| 150 \| 1200/600/300 | 643 / 1464 / 1103 |
| 150 \| 1600/1000/600 | 1271 / 2094 / 1721 |
| 250 \| 1200/600/300 | 659 / 1730 / 1262 |
| 310 \| 1200/600/300 | 672 / 1947 / 1392 |
| 310 \| 1200/800/400 | 844 / 2117 / 1564 |
| 310 \| 1600/800/400 (chosen) | 932 / 2205 / 1645 |
| 310 \| 1600/800/500 | 1044 / 2323 / 1760 |

- Chosen: preset +0x00 = root 20 m, half-width 310, grid 32 (index span 640 m = 2 x 310 + 20, near index 256x256); distant table {FLT_MAX, 1600², 800², 400²}; atlas 16384x12288 (height immediate 0x2000 -> 0x3000) = 3072 tiles. Live peak estimate 2205 x 1.11 = about 2450 (25% headroom). R16 = 384 MB vs stock 48 MB, about +340 MB.
- Texel sizes: 0-16 m 1 cm, 16-64 m 2 cm, 64-128 m 4.2 cm, 128-320 m 8.3 cm, 320-400 m 21 cm, 400-800 m 42 cm, 800-1600 m 83 cm, beyond 1.7 m.
