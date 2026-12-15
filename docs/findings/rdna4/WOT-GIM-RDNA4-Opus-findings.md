# WOT G.I.M texture follow-up: findings for Codex review (2026-12-12)

This responds to `WOT-GIM-RDNA4-Opus-next.md`. Codex's three findings were each checked independently and all three are confirmed and fixed.

**Recommendation: keep A (the current chain) as shipped.** Production code, defaults, UI, AA, TAA, shaders and the D3D11 proxy are unchanged. Nothing was launched, deployed, committed or pushed. Every live result is still pending.

Full notes: `wot-unified-v1/textures/docs/RDNA4_TEXTURE_EXPERIMENTS.md`.

## 1. Corrected interpretation

### Normal maps: both transitions

B puts the game's own HD payload at mip 1. Angles are in degrees; smaller means better agreement between adjacent levels.

| Median of 11 maps | Mean A → B | p99 A → B | Maps worse with B |
|---|---:|---:|---:|
| Mip 0 → 1 (close range) | 1.145 → 2.823 | 6.865 → 12.226 | 11/11 |
| Mip 1 → 2 | 5.354 → 4.282 | 30.834 → 29.030 | 0/11 |

Per map:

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

**Reading it:**
- **B is a trade, not a gain.** It more than doubles the close-range mismatch on every map to make the next transition out about 20% smaller. The first report quoted only the worse of the two transitions, which hid this.
- **The bumpiness bug is fixed.** Angles are now taken between normalised vectors on both sides. A test with a flat field of parallel non-unit normals gives 0°.
- **The cutout mask does change.** Red now comes from a direct texel-by-texel comparison of A and B at mip 1. It differs on 4 BPXVI maps (equipment, hull, leafs, net). The game's alpha cutoff wasn't measured, so no threshold is assumed: any difference keeps A.
- **The box-average metric can't show shimmer in motion or GPU cost.**

### Colour maps: stay A

Detail at the native level, median against A: splice B 0.83 (−17%), 50% blend C 0.93 (−7%). Colour stays A in every comparison.

## 2. Controlled normal-only comparison

Inputs:
- Baselines: the complete local `MOD/wotgim_tank_cruiser_iv.wotmod` and `MOD/wotgim_tank_e50m.wotmod`, read only.
- Normals: the saved sample DDS files. Nothing was upscaled or encoded again.

| Package | Members | Changed in B | Kept at A |
|---|---:|---|---|
| Cruiser IV | 17 | chassis, guns, hull, turret ANM at mip 1 | 4 colour maps |
| E 50 M | 85 | BPXVI chassis, guns, turret ANM at mip 1 | 4 BPXVI ANM whose red differs; 14 unsampled ANM (base tank, ChP21, Halloween); every colour map |

What the two packages are:
- A is a byte-for-byte copy of the baseline.
- B keeps every member, member order, DDS header, HD level, style, colour map and lower mip byte for byte. The only changes are the selected mip 1 ranges.
- **Metadata:** the package id is unchanged. In `meta.xml`, `[recipe:<digest>]` becomes `[recipe:experiment-anm-native-mip1-<digest>]`, so `unified_core`'s recipe check can't mistake B for a current build. No production recipe was edited.

Verification:
- **Refused inputs:** stale samples (scratch A differs from the baseline) and samples whose B changes anything outside mip 1 are skipped. Both inputs in this run were current.
- **Every package:**
  - Every member is present exactly once.
  - Every entry is stored uncompressed, and the ZIP integrity check passes.
  - Every HD/SD pair is valid: same format, HD exactly twice the SD size, one HD level, a full SD chain and exact byte lengths.
  - The final diff against the baseline allows only the selected spans and the recipe tag.
- **Manifests:** each package has one listing every changed and skipped path with its reason.
- **Raw first-pass archives:** these are partial and mix colour and normals. The advice to install them was removed, and the notes now say never to install them.

Read-only fixes in the tools:
- The upscale is now read directly from the verified cached PNG. A missing, legacy-named or wrong-size PNG skips the texture. `get_source_rgba` and its fallbacks to overrides, migration or upscaling are no longer used.
- `config.json` is read as it is and never created (previously through `load_config`).
- Both failure paths are tested with fixtures.

## 3. Anisotropy and streaming

**Anisotropy:** the game's 8x WRAP sampler is one D3D11 object shared by tanks, tracks, buildings, props, wetness, particles and volumetric effects. This was seen in frames 4975, 27845 and 24375. A 16x override applied where samplers are created would change all of them together. 8x, mip bias, foliage, terrain and shader-specific sampling stay as they are. There's no per-draw interception and no proxy change.

**Streaming:** all six existing variants were read back from the packed XML against the installed core mod.

| Variant | Entries changed | loadrate | Precache |
|---|---|---:|---|
| 120 / OFF (baseline) | none | 120 | OFF |
| 90 / OFF | streaming_config | 90 | OFF |
| 60 / OFF | streaming_config | 60 | OFF |
| 120 / STOCK | engine_config | 120 | AUTO (game's raw node) |
| 90 / STOCK | engine_config, streaming_config | 90 | AUTO |
| 60 / STOCK | engine_config, streaming_config | 60 | AUTO |

There are no pool changes and no 4K cap without evidence of memory pressure. The engine notes suggest the pools don't bind on a 16 GB card (`nolimits` 8192 is below the reported 16,304 MB), but that comes from disassembly, not measurement.

## Verification

- **Affected tests:** 36 pass (`test_mip_splice_experiment`, `test_streaming_variant`, `test_frame_tool`). They also pass with temporary `WOT_GAME_DIR` and `WOT_GIM_DATA_DIR`, and nothing was written to either folder.
- **Full suite:** 585 of 586 pass. The one failure is the known machine-speed test `test_warm_api_status_latency_under_10ms`, at 11.5 ms against its 10 ms limit.
- **`git diff --check`:** clean, including the new files.

## Files

Changed or new in `wot-unified-v1`:
- `textures/scripts/mip_splice_experiment.py`
- `textures/scripts/streaming_variant.py`
- `tests/test_mip_splice_experiment.py`
- `tests/test_streaming_variant.py`
- `textures/docs/RDNA4_TEXTURE_EXPERIMENTS.md`
- From the first pass: `frame_inspector/{frame.py, replay_side.py, shaders.py, AGENT_GUIDE.md}`, `tests/test_frame_tool.py`, `AGENTS.md` (one link line) and `.agents/CODE_MAP.md`

Scratch outputs in `wot-unified-v1/scratch/rdna4_experiments/`:
- `controlled_anm/remeasured.json` and `controlled_anm/anm_transitions.md`
- `controlled_anm/cruiser_iv/{A,B}/wotgim_tank_cruiser_iv.wotmod` plus its manifest
- `controlled_anm/e50m/{A,B}/wotgim_tank_e50m.wotmod` plus its manifest
- `streaming/<six variants>/zzz_wotgim_core.wotmod`
- `mip_splice/` holds the raw first-pass samples, which are not for install

## Still to test in the game

Hold these fixed for every run: replay, camera path, resolution, driver settings and FPS cap.

1. **Normals A vs B**, using only the controlled packages, with the core mod at 120/OFF. Judge close zoom (mip 0→1) and the next transition out (mip 1→2) separately, including slow low-angle motion. Use clean textures for visuals and separate MIP-badge runs for residency.
2. **8x vs 16x anisotropy.** This needs a temporary proxy build and the user's go-ahead.
3. **Streaming** at loadrate 120, 90 and 60 with precache OFF, then OFF vs AUTO at the best rate, with textures held at A.
   - Runs: separate the first load from at least 3 warm runs, alternate the order and report the spread.
   - Record: load time, time to MIP0, p99 and p99.9 frame times, frames over twice the target budget, and the game's local GPU memory against the DXGI budget.

**Next live decision:** whether test 1 is worth running at all, given B's measured close-range loss. The default is to keep A.
