# Claude Opus 5.5 Medium — WOT G.I.M texture follow-up

Work in `D:\World of Tanks MOD\wot-unified-v1`. Read `AGENTS.md`, inspect Git status and preserve the existing work. Continue the offline experiments in `textures/docs/RDNA4_TEXTURE_EXPERIMENTS.md` and `scratch/rdna4_experiments/`. Implement and test the changes below. The target is an RX 9070 XT, with priority on stable battle frame times and less shimmer while retaining fine detail. Longer loading is acceptable.

Keep all production code, defaults, UI, AA, TAA, post-processing, sharpening, shaders and D3D11 proxy unchanged. No game launch, deployment, driver changes, real settings edits, cache generation or migration, commits or pushes. Use existing scratch inputs and read-only local build outputs. Write experimental artifacts only to a new scratch directory. Isolate tests with temporary WOT_GAME_DIR and WOT_GIM_DATA_DIR.

## 1. Correct the interpretation before preparing a comparison

Recompute both transitions from the Cruiser IV and E 50 M BPXVI reports under `scratch/rdna4_experiments/mip_splice/`. A is the current chain. B substitutes the original HD payload at its native resolution. For 2× ANM that is mip 1. These are medians across 11 normal maps, in degrees. Smaller means better agreement.

| Transition | Mean A → B | p99 A → B | Maps with worse mean |
|---|---:|---:|---:|
| Mip 0 → 1 | 1.145 → 2.823 | 6.865 → 12.226 | 11/11 |
| Mip 1 → 2 | 5.354 → 4.282 | 30.834 → 29.030 | 0/11 |

Report both transitions per map. A smaller worst seam hides the close-range tradeoff. The box-average metric cannot establish shimmer in motion or GPU cost. In `textures/scripts/mip_splice_experiment.py`, fix the magnitude dependence in `bumpiness(down)` for averaged vectors. Test a flat field of parallel, non-unit normals. The main seam angles above already use unit lower normals.

Measure the decoded red channel directly between A and B at mip 1. Comparing each map with adjacent levels misses changes. Four BPXVI maps differ — equipment, hull, leafs and net. On the net, 53,462 of 262,144 texels differ, with maximum absolute delta 80/255. Report counts and maximum deltas. Do not infer the game's cutoff from a guessed threshold. Leave AM at A throughout. The median native detail proxy fell about 17% for colour B and 7% for C.

## 2. Build one controlled normal-only comparison

Remove the advice to copy the raw experiment archives into the game. Existing B mixes AM and ANM. The E 50 M sample includes 28 of the full 84 DDS entries. Filtering the export with `--kinds ANM` alone also produces a partial package.

Use the complete local `MOD/wotgim_tank_cruiser_iv.wotmod` and `MOD/wotgim_tank_e50m.wotmod` as read-only baselines. Make scratch A an exact copy. Build scratch B from the same complete archive, substituting only ANM mip 1 where the decoded red channel is identical. Expect four Cruiser and three BPXVI maps if the inputs still match. Leave the other four BPXVI maps at A. Preserve every other texture, style, colour map, HD level, DDS header and lower mip byte for byte. Preserve package identity and document any necessary experimental metadata changes. Avoid a false production recipe match. No production recipe edits.

Reject stale inputs if the selected scratch A pairs differ from the built baseline or B changes anything outside the intended level. Verify the complete member set, unique names, stored compression, ZIP integrity, valid paired HD/SD dimensions, format, mip counts and byte lengths. Verify the final diff against the baseline. Write a short manifest of changed and skipped paths with reasons. Keep raw samples separate. If the baseline is missing or incompatible, report it and finish the other checks.

Keep the offline tools read-only on their inputs. The current cache precheck still calls `get_source_rgba`, which can fall back to overrides, migration or upscaling. Read the verified PNG directly and skip missing or wrong-size inputs. Avoid `load_config` creating a missing config in either experiment tool. Test the failure paths with fixtures. Reuse the saved DDS files for this comparison.

## 3. Keep anisotropy and streaming independent

Review the saved sampler reports. The 8× WRAP descriptor is shared by tanks, buildings, props and other passes. Document that a creation-time 16× override would affect them together. Keep 8×, mip bias, foliage, terrain and shader-specific sampling unchanged. No per-draw interception.

Use the existing six streaming variants. Verify the requested values in the packed XML as well as which entries changed. Keep 120/OFF as the baseline. Document a later live comparison of 120, 90 and 60 with precache OFF, then OFF versus stock AUTO at the best rate. Hold textures at A for streaming runs. Keep 120/OFF for normal-map comparisons. No pool changes or 4K cap without evidence of memory pressure.

For later live testing, use the same replay, camera path, resolution, driver settings and cap. Compare close zoom and the next transition separately, including low-angle motion. Use clean textures for visuals and separate MIP badge runs for residency. Separate first load from at least three warm runs, alternate order and report spread. Track load time, time to MIP0, p99 and p99.9 frame times, frames over twice the target budget, and game-local GPU memory versus DXGI budget. Leave the live results pending.

## Deliver

Update the experiment notes, add focused regression tests, run the affected tests and `git diff --check`, and do a YAGNI pass. Return changed files, scratch paths, exact results, unresolved checks and the next live decision. Keep A as the shipping recommendation until a controlled comparison shows less shimmer without closer-range regressions, missing detail or worse frame pacing.
