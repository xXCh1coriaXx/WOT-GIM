# Particle performance V3 | Radeon RX 9070 XT

**Experimental build for World of Tanks EU 2.4.2.1 #1011.** Only one particle package should be active at a time. V1, V2 and V3 share a mod ID and override the same files. No package was installed during testing.

[WOTMOD](../../../scratch/particle_v3/final/WOT-GIM-particles-v3-EU-2.4.2.1-experimental.wotmod) · [V2 and V3 comparison](../../../scratch/particle_v3/final/comparison.png) · [V2 study](WOT-GIM-particles-v2.md)

## Changes

V3 applies the existing soft-depth rejection to six_way_r #151 and #152. For #186, #187 and #188 it starts the scene-depth texture read earlier and tests the fade before the two colour atlas reads. A zero fade skips the remaining lighting work. The original lighting and transparency math, final rejection thresholds, geometry, texture filtering and quality settings remain in place. The default particle effect is byte-identical to V2.

The five six-way variants plus default #1463 and its bytecode twin #1464 replace seven of the 1,718 records across the two FXO archives. Coverage on the 13 Steppes captures rises from 598 to 658 of the 672 full-resolution draws of these two families. The 14 remaining draws are default #1467. Coverage counts draws, not GPU cost.

## Direct stock comparison

All timings sum the same full-resolution default particle and six-way draws in the frame, including unchanged #1467. The figures are GPU event durations from saved D3D11 replays. They cannot establish live FPS. The bytecode is portable DXBC and no native RDNA 4 ISA or occupancy claim is made.

A fresh run used three blocks of V3, V2, stock, stock, V2, V3 after warm-up. Stock is the median of six timings. Each saving is the median of the three within-block differences of means. Columns are independently rounded. In an initial verification pass a fallback kept V2 active for the stock label. Those data were discarded. The corrected harness checks that no replacements remain and verifies every original shader hash on each stock selection.

| Frame | View | Stock ms | V2 saved vs stock ms | V3 saved vs stock ms | V3 vs stock | Extra vs V2 ms |
|---|---|---:|---:|---:|---:|---:|
| 29986 | Dense smoke | 5.4784 | +0.1732 | +0.2665 | +4.9% | +0.0907 |
| 29319 | Fireball | 2.7641 | +0.2807 | +0.2989 | +10.8% | +0.0153 |
| 31554 | Lingering smoke | 2.5716 | +0.0016 | +0.0734 | +2.9% | +0.0719 |
| 18486 | Light dust | 1.7261 | +0.1944 | +0.2183 | +12.6% | +0.0208 |
| 9983 | Cliff explosion | 1.6833 | +0.0031 | +0.0132 | +0.8% | +0.0097 |

## V2 versus V3 across captured scenes

Separate run with five blocks of V2, V3, V3, V2 per frame. A positive delta means V3 saved GPU time. Small deltas with mixed block results should be treated as neutral. The last four frames have a partial mismatch with the real game screen, so their timings are diagnostic. The full-screen flame capture 34718 was excluded because 98.1% of its replay was flagged. The spawn frames contain neither newly covered shader and are omitted.

| Frame | View | Flagged | V2 ms | Extra saved ms | Faster blocks | Pixels over 2/255, V3 / reload |
|---|---|---:|---:|---:|---:|---:|
| 29986 | Dense smoke | 0.0% | 4.9247 | +0.0915 | 5/5 | 2,573 / 1,180 |
| 29319 | Fireball | 0.0% | 2.4698 | +0.0203 | 5/5 | 198 / 65 |
| 31554 | Lingering smoke | 0.0% | 2.5703 | +0.0578 | 5/5 | 0 / 0 |
| 18486 | Light dust | 0.0% | 1.5305 | +0.0193 | 5/5 | 1 / 3 |
| 9983 | Cliff explosion | 0.0% | 1.6748 | +0.0051 | 4/5 | 1 / 0 |
| 11133 | Rocky ridge | 0.0% | 1.1520 | +0.0258 | 5/5 | 0 / 0 |
| 23480 | Moving dust | 0.0% | 1.2581 | +0.0012 | 5/5 | 1 / 2 |
| 25814 | Smoke and dust | 0.0% | 1.1382 | +0.0026 | 4/5 | 0 / 0 |
| 10049 | Close-up | 0.0% | 1.1009 | +0.0008 | 3/5 | 0 / 0 |
| 28221 | Dust | 1.2% | 1.4939 | +0.0510 | 5/5 | 0 / 0 |
| 33846 | Overhead explosion | 16.1% | 1.4477 | +0.0127 | 4/5 | 35 / 25 |
| 24070 | Front explosion | 20.8% | 1.9452 | +0.0170 | 5/5 | 64 / 35 |
| 10562 | Moving tank | 3.3% | 1.3659 | +0.0075 | 5/5 | 0 / 0 |

## Visual regression checks

The comparison counts pixels where an RGB channel differs from V2 by more than 2/255, outside flagged cells. The control explicitly reloads unchanged shaders. Four additional comparisons in the five unflagged stock test frames alternated V2, V3 and reload in forward and reverse order. Persistent means above threshold in all four V3 comparisons and none of the control comparisons.

| Frame | V3 range | Reload range | Persistent |
|---|---:|---:|---:|
| 29986 | 1,407 to 2,896 | 1,426 to 2,355 | 2 |
| 29319 | 56 to 173 | 82 to 117 | 0 |
| 31554 | 0 to 0 | 0 to 0 | 0 |
| 18486 | 0 to 3 | 0 to 3 | 0 |
| 9983 | 0 to 1 | 0 to 1 | 0 |

The stills do not show obvious lost smoke or clipping. Dense smoke is sensitive to replay order, and differences remain even when reloading unchanged code. Exact pixel equivalence, temporal stability and live loading remain unverified.

## Decisions from the screening runs

- #151 and #152 helped on light dust, the earlier Cliff explosion and the ridge. #1467 was generally within a fraction of a microsecond and was left stock.
- The shortcut for the full-visibility branch in transparency reconstruction saved less than 0.008 ms in each frame's median and sometimes lost time. V3 retains the original math.
- A second depth rejection before any atlas fetch helped dense smoke slightly more, but the Cliff explosion lost 0.022 ms in those three six-way stages versus 0.010 ms for the simpler reordering. V3 uses the simpler reordering. The final package combines this with #151 and #152, so the complete timings above differ from that isolated experiment.

## Validation

The new shader bytes were read back from the final package. Signatures, reflection, checksums, D3D11 WARP validation, effect wrapper integrity, archive compression and exact changed-record checks passed. The package does not touch the installed game, managed cache, AA, shadows, geometry or texture filtering.

SHA-256 `3e020d00f42920da99fbbf86df42c9f5a90e2cac7b851de7cedc0f4e87935245`

[Local benchmark files and builder](../../../scratch/particle_v3)
