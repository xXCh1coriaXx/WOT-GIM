# Steppes particle test on the RX 9070 XT

13 December 2026 · EU 2.4.2.1 #1011 · RenderDoc D3D11 replay · session 195803_bf70101b

**Keep the package experimental.** The fireball and dense smoke showed consistent savings in all four timing blocks. Lingering smoke benefited little. The two nearly matched spawn views each got slightly slower. These timings cover specific particle draws. No live FPS or motion test was performed.

[Comparison images](../../../scratch/particle_pair/steppes/comparison.png) · [Tested WOTMOD](../../../scratch/particle_pair/WOT-GIM-particles-EU-2.4.2.1-experimental.wotmod) · [Earlier investigation](../rdna4/WOT-GIM-RDNA4-Visible-Particles.md)

## Coverage and results

The default particle shader ran in all 13 captures. Six-way #187 ran in 10. Together they account for 400 of 672 full-resolution draws in the default_particles and six_way_r families. The denominator excludes particle shadows, lower-resolution stages, emissive effects and resolves. The unchanged entries were default #1467 and six-way #151, #152, #186 and #188.

Stock is the median summed GPU duration for the matched draws. Savings are the median of four within-block stock-minus-package differences, each using stock, pair, pair, stock after warm-up. Positive savings favour the package. Percentage uses stock time for the matched draws only. The last column compares the package and unchanged shader reload against stock, counting pixels with an RGB channel difference over 2/255 outside flagged cells.

| Frame | View | Replay flagged | Default + six-way / family draws | Stock ms | Saved ms | Saved % | Blocks faster | Pixels pair / reload |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| 29319 | Fireball | 0.0% | 3 + 42 / 87 | 1.6944 | +0.1647 | +9.72% | 4/4 | 57 / 54 |
| 29986 | Dense smoke | 0.0% | 8 + 44 / 96 | 3.0559 | +0.1192 | +3.90% | 4/4 | 1,803 / 1,628 |
| 31554 | Lingering smoke | 0.0% | 16 + 18 / 52 | 2.4488 | +0.0067 | +0.27% | 3/4 | 0 / 0 |
| 18486 | Light dust | 0.0% | 12 + 18 / 48 | 0.9663 | +0.0076 | +0.78% | 4/4 | 0 / 0 |
| 10049 | Close-up | 0.0% | 10 + 24 / 51 | 0.9255 | +0.0050 | +0.55% | 4/4 | 0 / 0 |
| 3386 | Spawn | 0.0% | 3 + 0 / 4 | 0.0323 | -0.0001 | -0.25% | 2/4 | 0 / 0 |
| 5040 | Spawn | 0.0% | 5 + 0 / 6 | 0.1240 | -0.0015 | -1.25% | 0/4 | 0 / 0 |
| 24070 | Front explosion | 20.8% | 20 + 30 / 82 | 1.3886 | +0.0933 | +6.72% | 4/4 | 335 / 55 |
| 33846 | Overhead explosion | 16.1% | 4 + 36 / 67 | 0.8730 | +0.0226 | +2.58% | 4/4 | 27 / 31 |
| 28221 | Dust | 1.2% | 12 + 28 / 66 | 1.1658 | +0.0535 | +4.59% | 4/4 | 4 / 4 |
| 10562 | Moving tank | 3.3% | 8 + 24 / 49 | 0.9775 | +0.0018 | +0.19% | 4/4 | 0 / 0 |
| 4679 | Spawn | 21.2% | 3 + 0 / 4 | 0.0314 | -0.0005 | -1.65% | 0/4 | 0 / 0 |
| 34718 | Full-screen flames | 98.1% | 6 + 26 / 60 | excluded | excluded | excluded | excluded | excluded |

The first seven frames passed the screen comparison with no flagged cells. For the next five, timing covers all affected draws and is diagnostic only. Visual conclusions exclude flagged parts of the image. Frame 34718 replayed much darker than the game across almost the entire screen. Only shader identification is used there. The image sheet retains it to document this limitation.

## What changed

- In 29319 the matched draws saved 0.161–0.172 ms per block, with a median 0.157 ms contribution from the #187 draw group. In 29986 the pair saved 0.117–0.120 ms per block, with a median 0.112 ms contribution from the #187 group. Those contributions are measured within the combined test, not separate shader-only runs.
- The initial 29986 index recorded 1.046 ms in #186 and 1.019 ms in #188. Their disassemblies share 478 consecutive lines with #187, including soft depth fade and the late discard. Both have different bytecode and remain unmodified. They are the next candidates for separate offline validation. Their measured time is not a prediction of savings.
- No clear gain emerged at spawn. Frame 5040 lost about 0.0016 ms. Treat these small differences cautiously.

## Repeated image checks

Four additional comparisons per scene alternated stock, package and unchanged reload in forward and reverse order. Counts below use the same threshold and mask. The last column counts positions that changed in all four package comparisons and none of the four unchanged reloads.

| Frame | Pair pixel range | Reload pixel range | Persistent pair-only pixels |
|---|---:|---:|---:|
| 29319 | 36 to 164 | 37 to 236 | 0 |
| 29986 | 1077 to 1873 | 1638 to 2295 | 3 |
| 24070 | 39 to 303 | 38 to 327 | 0 |
| 33846 | 20 to 33 | 21 to 43 | 0 |

No obvious clipping or loss of smoke was visible. The three persistent positions in 29986 warrant caution. These observations cannot establish exact equivalence or rule out flicker. The unchanged reload also varied between runs.

The package SHA-256 remained 7fcab96aa8ef5e159a5b4c2ebbccf87386bb547a6dbae42de5d8215f2afd6f8e. Both bytecodes were extracted from the package and verified before replay. No game files were changed. Per-frame results, counters and PNGs are in [the Steppes test folder](../../../scratch/particle_pair/steppes).
