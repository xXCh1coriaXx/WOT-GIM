# Texture experiments for the RX 9070 XT (2026-12-12, corrected after review)

Offline results for the RDNA 4 texture brief and its follow-up. **Production code, defaults, UI, AA, TAA, shaders and the D3D11 proxy are unchanged. A stays the shipping recommendation.** Nothing here was tested in the game; every live check is under "Still to test in the game".

Scratch outputs are in `scratch/rdna4_experiments/` (not in git): `mip_splice/` holds the raw samples from the first pass, and `controlled_anm/` holds the corrected measurements and the controlled packages.

## 1. Texture quality at mip transitions

**Tool:** `textures/scripts/mip_splice_experiment.py`. Tests: `tests/test_mip_splice_experiment.py`. Its inputs are read-only:
- `config.json` is read as it is. A missing file is an error; it is never created.
- Upscales come straight from the verified cached PNG at the current cache name. A missing, legacy-named or wrong-size PNG skips the texture. There's no fallback to overrides, migration or upscaling.

**Variants**
- **A**, the shipping chain: texconv levels from the upscale, then the stock SD tail byte for byte.
- **B**: A with one level replaced by the game's own HD payload, at the level whose size equals the original HD. That is mip 2 for 4x colour and mip 1 for 2x normals. The index comes from sizes; format, size, length and mip count are checked, and an incompatible original keeps A.
- **C**, colour only: A's mip 2 moved halfway to the original, then encoded again as one level. That adds a second round of BC compression.

**Sample checks (22 of 22 textures):**
- A matched the deployed packages byte for byte.
- B differs from A only inside the native level.
- The numpy BC1/BC3 decoder agrees with texconv within ±1.

**Metric:** "seam" compares a 2×2 box average of one level with the next level down.
- Colour: mean absolute error / largest mean channel shift, in 8-bit steps.
- Normals: mean / p99 angle in degrees, with X in alpha, Y in green and the mask in red. Both vectors are normalised before the angle is taken. The first pass didn't normalise box-averaged vectors in the bumpiness figure; that is fixed and tested with a flat field of parallel non-unit normals.
- **A box average can't show shimmer in motion or GPU cost.** These numbers only rank how far adjacent levels disagree.

### Colour (AM): stays A

| Colour | Size | A worst seam | B worst seam | C worst seam | Detail at native, B/A | C/A |
|---|---|---|---|---|---|---|
| Cruiser chassis_01_AM | 4096x2048 | 3.63 / 2.81 | 3.21 / 2.14 | 3.23 / 2.40 | 0.86 | 0.93 |
| Cruiser guns_AM | 4096x4096 | 2.99 / 2.84 | 2.72 / 2.27 | 2.41 / 1.60 | 0.90 | 0.94 |
| Cruiser hull_01_AM | 8192x8192 | 3.19 / 2.95 | 2.81 / 2.23 | 2.76 / 2.41 | 0.87 | 0.93 |
| Cruiser turret_01_AM | 4096x8192 | 3.25 / 2.31 | 2.93 / 1.95 | 2.80 / 1.81 | 0.90 | 0.95 |
| E50 3D chassis_01_AM | 4096x2048 | 3.15 / 1.89 | 2.70 / 1.84 | 2.91 / 1.18 | 0.76 | 0.90 |
| E50 3D equipment_AM | 8192x4096 | 3.50 / 2.22 | 2.92 / 2.37 | 3.19 / 1.44 | 0.83 | 0.93 |
| E50 3D guns_AM | 4096x2048 | 3.26 / 2.26 | 2.95 / 2.39 | 2.97 / 1.73 | 0.83 | 0.93 |
| E50 3D hull_01_AM | 8192x8192 | 3.26 / 2.10 | 2.91 / 2.18 | 3.00 / 1.56 | 0.77 | 0.90 |
| E50 3D leafs_AM | 1024x1024 | 3.73 / 2.62 | 3.80 / 2.79 | 3.20 / 1.69 | 1.34 | 1.16 |
| E50 3D net_AM | 2048x2048 | 3.97 / 1.27 | 3.99 / 2.55 | 4.00 / 1.65 | 0.77 | 0.90 |
| E50 3D turret_01_AM | 8192x4096 | 3.89 / 2.37 | 3.19 / 2.39 | 3.59 / 1.57 | 0.79 | 0.90 |

Detail at native = fine-detail contrast relative to A, median 0.83 for B and 0.93 for C (−17% and −7%).
- **B** moves the colour step one level closer and softens mip 2.
- **C** cuts the colour shift by 29% at a 7% detail cost, near compression noise.
- The colour data is gamma-encoded `_UNORM` (no `_SRGB` views). The game's own HD→SD step fits gamma-space averaging slightly better (13 of 14 textures), so linear-light downsampling isn't worth trying.

### Normals (ANM): both transitions per map

B replaces mip 1, so it changes **two** transitions: mip 0→1 (close range) and mip 1→2 (the next one out). The first pass reported only the worse of the two, which hid the close-range loss.

| Normal map | Mip 0→1 mean A → B | p99 A → B | Mip 1→2 mean A → B | p99 A → B | Bumpiness at mip 1 A → B | Red at mip 1, B vs A |
|---|---:|---:|---:|---:|---:|---|
| Cruiser chassis_01_ANM | 0.923 → 2.802 | 5.33 → 12.52 | 4.380 → 2.626 | 21.17 → 15.55 | 2.65 → 2.80 | identical |
| Cruiser guns_ANM | 0.497 → 2.159 | 4.77 → 6.82 | 3.340 → 1.643 | 14.70 → 12.49 | 2.17 → 2.32 | identical |
| Cruiser hull_01_ANM | 0.771 → 2.381 | 5.61 → 9.33 | 3.734 → 2.132 | 16.91 → 14.60 | 3.18 → 3.40 | identical |
| Cruiser turret_01_ANM | 0.964 → 2.338 | 5.90 → 9.69 | 4.053 → 2.595 | 21.51 → 18.59 | 3.63 → 3.82 | identical |
| E50 3D chassis_01_ANM | 2.039 → 3.939 | 9.45 → 16.55 | 7.858 → 6.818 | 34.28 → 31.72 | 8.11 → 8.38 | identical |
| E50 3D equipment_ANM | 1.164 → 2.823 | 7.15 → 11.39 | 6.456 → 5.325 | 37.04 → 34.89 | 4.79 → 5.04 | 16,979 of 2,097,152 differ, max 82 |
| E50 3D guns_ANM | 1.145 → 3.236 | 6.87 → 14.51 | 6.361 → 4.757 | 35.31 → 31.62 | 4.63 → 5.00 | identical |
| E50 3D hull_01_ANM | 1.253 → 2.852 | 6.94 → 11.24 | 5.354 → 4.282 | 30.83 → 29.03 | 5.54 → 5.60 | 18,092 of 4,194,304 differ, max 74 |
| E50 3D leafs_ANM | 1.556 → 3.723 | 9.01 → 16.03 | 5.000 → 4.056 | 24.30 → 25.70 | 5.54 → 6.36 | 5,036 of 65,536 differ, max 85 |
| E50 3D net_ANM | 1.985 → 3.858 | 9.52 → 14.29 | 8.108 → 7.354 | 33.62 → 32.48 | 7.90 → 8.65 | 53,462 of 262,144 differ, max 80 |
| E50 3D turret_01_ANM | 1.070 → 2.751 | 6.78 → 12.23 | 5.713 → 4.524 | 34.70 → 32.21 | 4.25 → 4.51 | identical |

| Median of 11 maps (degrees, smaller = better agreement) | Mean A → B | p99 A → B | Maps worse with B |
|---|---:|---:|---:|
| Mip 0 → 1 | 1.145 → 2.823 | 6.865 → 12.226 | 11/11 |
| Mip 1 → 2 | 5.354 → 4.282 | 30.834 → 29.030 | 0/11 |

**Reading it**
- B more than doubles the close-range mismatch on every map, to buy about a 20% smaller mismatch one transition further out. That is a trade, not a gain. It is not a recommendation.
- **The cutout mask does change.** Compared texel by texel at mip 1, the red channel is identical on all 4 Cruiser maps and on 3 BPXVI maps (chassis, guns, turret). It differs on the other 4 BPXVI maps (equipment, hull, leafs, net), by up to 74–85/255. The first pass compared each variant with its neighbours and missed this. The game's cutoff value wasn't measured, so no threshold is assumed: any difference keeps A.
- **MIP badges:** B touches only the native level, which is never badged.

## 2. Controlled normal-only comparison

Built with `mip_splice_experiment.py --remeasure <samples> --controlled <baseline.wotmod> --out <dir>`. It reuses the saved sample DDS files; nothing is upscaled or encoded again.

The controlled builder requires a 2× DXT5 normal map with a reported source size matching the first SD level. Verification derives the exact mip 1 byte range from the baseline DDS header.

| Package | Members | Changed in B | Kept at A |
|---|---:|---|---|
| `wotgim_tank_cruiser_iv.wotmod` | 17 | 4 ANM (chassis, guns, hull, turret) at mip 1 | 4 colour maps |
| `wotgim_tank_e50m.wotmod` | 85 | 3 BPXVI ANM (chassis, guns, turret) at mip 1 | 4 BPXVI ANM whose red differs; 7 BPXVI colour maps; 14 unsampled ANM (base tank, ChP21, Halloween); every other colour map |

- **A** is a byte-for-byte copy of the complete local build in `MOD/`, which is only read.
- **B** is built from the same complete archive. It keeps every member, member order, DDS header, HD level, colour map, style and lower mip byte for byte. The only changes are the selected mip 1 range and the package's recipe tag.
- **Metadata:** the package id is unchanged. In `meta.xml`, `[recipe:<digest>]` becomes `[recipe:experiment-anm-native-mip1-<digest>]`, so the app's recipe check (`unified_core`) can't mistake B for a current production build. No production recipe was edited.
- **Refused inputs:** a sample is skipped, with the reason in the manifest, if its scratch A pair differs from the baseline, or if its B changes anything outside the native level. Both inputs in this run were current.
- **Checks on the result:**
  - A equals the baseline file exactly.
  - B has the same unique member list and stored entries, and passes the ZIP check.
  - Every HD/SD pair is valid: same format, HD exactly twice the SD size, one HD level, a full SD chain and exact byte lengths.
  - A final diff against the baseline allows only the selected spans and the recipe tag.
- **Outputs:** `scratch/rdna4_experiments/controlled_anm/<tank>/A|B/<package>`, plus `<package>.manifest.json` listing every changed and skipped path with its reason. The raw first-pass samples (`mip_splice/*/A_*.wotmod`, `B_*.wotmod`) are partial packages that mix colour and normals: **never install them.**

## 2. Selective anisotropic filtering

**Tool changes (offline only):**
- `frame.py draw` now gives every sampler its name, all three filter modes, max anisotropy, mip bias and LOD limits. It also lists what the shader code samples through each slot, with any `sample_b` bias, `sample_l` LOD or `sample_d` gradients.
- New command: `frame.py samplers <frame> [--anisotropic]` lists every sampler object in a frame, with its settings and the shaders that use it. The result is cached in `<frame>_files/samplers.json`.
- Tests are in `tests/test_frame_tool.py`.

**What the frames show (4975, 27845, 24375; all three match the screen):**
- D3D11 hands out one object for identical settings, and the game's anisotropic samplers fall into a few objects:

| Object | Settings | Who uses it |
|---|---|---|
| 95 | 8x, Wrap, LOD 0+ | **Tanks, tracks, buildings and props** (`PBS_tank*`, `PBS_tiled`, `PBS_ext*`, `rigid_skinned`), wetness, mesh particles, volumetric effects, control-point decals. Frame 4975: 2176 binds, 32 shaders; `PBS_tiled` alone is 1630. |
| 70 | 8x, ClampEdge, LOD 0+ | Atlas buildings (`PBS_tiled_atlas_global`), terrain `SmlShift` atlases, GPU particles, `resolve_lighting` |
| 493 | 8x, ClampEdge, LOD 1+ | Terrain `SmlOrig` virtual-texture atlases (`sample_d`) and height maps |
| 494 | 16x, ClampEdge, LOD 1+ | Height-map atlas read with `sample_l`, where anisotropy does nothing |
| 96 | 4x, Wrap | Speedtree leaves, fronds and billboards, water normals, deferred decals |
| 71, 98 | 4x ClampEdge; 1x Wrap | Water ramps; speedtree depth |

- On tanks, `SS_FILTER_TAA_AUTO_ADDRESS_AUTO` serves diffuse, normal, metallic-gloss and the AO/mask map. In `PBS_tank` and `PBS_tank_colourised` the AO/mask map is also read once with `sample_b +2.0` (4975 draw 3651, 27845 draw 742, both checked). The sampler's own bias is 0 everywhere.
- `engine_config.xml` and the preferences have no anisotropy setting. The `SS_FILTER_AUTO_*` names suggest the engine picks the level itself.

**Conclusion: don't ship an override.** A creation-time 16x override changes tanks, buildings, props and the other passes on object 95 together. Tanks can't be singled out where samplers are created: object 95 is shared with every building and prop. The narrowest descriptor match is `ANISOTROPIC, MaxAnisotropy 8, WRAP/WRAP/WRAP, MipLODBias 0, MinLOD 0`. It would leave terrain (ClampEdge), foliage and water (4x) and point, linear and comparison samplers alone, but would change every static hard surface on the map. Targeting tanks only would mean tracking the bound pixel shader in `PSSetShader` and swapping the sampler in `PSSetSamplers`. That is per-draw work the brief rules out. `shadows/proxy/proxy_d3d11.cpp` is unchanged. RenderDoc replays can't change sampler state, so 8x against 16x can only be compared in the game.

## 3. Streaming and frame pacing

**Tool:** `textures/scripts/streaming_variant.py`. Tests: `tests/test_streaming_variant.py`.

The tool checks the packed types and values of both settings in a temporary archive before replacing the output. STOCK must match the original precache node, including its raw bytes.
- It copies the built core mod and changes only `loadrate` (`streaming_config.xml`) and the precache mode (`engine_config.xml`). `STOCK` copies the game's own `AUTO` node.
- `--check DIR` reads every variant back against the baseline.

The six existing variants are in `scratch/rdna4_experiments/streaming/<variant>/zzz_wotgim_core.wotmod`. Each was verified from the packed XML, along with the list of changed entries:

| Variant | Entries changed vs installed core mod | loadrate | Precache |
|---|---|---:|---|
| 120 / OFF (baseline) | none | 120 | OFF |
| 90 / OFF | streaming_config | 90 | OFF |
| 60 / OFF | streaming_config | 60 | OFF |
| 120 / STOCK | engine_config | 120 | AUTO (game's raw node) |
| 90 / STOCK | engine_config, streaming_config | 90 | AUTO |
| 60 / STOCK | engine_config, streaming_config | 60 | AUTO |

**Which limits apply:**
- On this card, `nolimits` 8192 sits below the 16,191 MiB of dedicated memory that game.log reports (`dedicatedVideo 16977985536`). By the static analysis in [ENGINE_NOTES](ENGINE_NOTES.md), that takes the no-limit branch, so the 4096/4096 pools probably don't bind.
- That comes from disassembly, not measurement.
- **No pool changes or 4K caps without evidence of memory pressure.**

## Still to test in the game

All results are pending. Hold these fixed for every run: replay, camera path, resolution, driver settings and FPS cap. Keep A as shipped unless a controlled comparison shows less shimmer with no closer-range regression, missing detail or worse frame pacing.

1. **Normals A vs B, using only the controlled packages.**
   - Setup: the streaming core mod stays at 120/OFF.
   - Close zoom (mip 0→1) and the next transition out (mip 1→2) are judged separately, including slow low-angle motion.
   - Visual runs use clean textures; MIP-badge builds are for residency only, in separate runs.
2. **8x against 16x anisotropy.** This needs a temporary proxy build, which isn't part of this work and needs the user's go-ahead. 8x, mip bias, foliage, terrain and shader-specific sampling stay as they are.
3. **Streaming.** The full protocol, commands and analyzer are in [STREAMING_FRAME_PACING.md](STREAMING_FRAME_PACING.md).
   - Setup: textures stay at A.
   - Order: 120, 90, then 60, all with precache OFF. Then OFF against STOCK AUTO at the best rate.
   - Runs: separate the first load from at least 3 warm runs, alternate the order, and report the spread.
   - Record: load time, time to MIP0, p99 and p99.9 frame times, frames over twice the target budget, and the game's local GPU memory against the DXGI budget.
   - Use an external capture tool during tests only. Don't press Apply mid-test: it reinstalls the shipping core mod.
