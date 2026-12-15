# Particle shaders v2 | RX 9070 XT

**Use v2 for the next gameplay test.** It reduced the cost of the Steppes fireball and light dust substantially within the affected draws, with smaller gains in dense smoke. Lingering smoke and several older frames were effectively unchanged. A shipping decision still needs motion, client loading and live timing checks.

[Experimental package](../../../scratch/particle_v2/WOT-GIM-particles-v2-EU-2.4.2.1-experimental.wotmod) · [Visual comparisons](../../../scratch/particle_v2/comparison.png) · [V1 Steppes report](WOT-GIM-Steppes-particles.md)

## What changed

EU 2.4.2.1 #1011 only. Use one version at a time. V1 and v2 share a mod ID and override the same two FXO paths. The package is separate from the G.I.M core and remains uninstalled.

V2 retains the zero-alpha test in default_particles #1463 and #1464 and the soft-depth test in six_way_r #187. It applies that depth test to #186 and #188. These two variants have a one-instruction offset and different register use from #187. The new code computes the existing depth fade just after the atlas interpolation, skips the lighting work at exactly zero fade, and reuses the result at the original multiplication. It retains the final alpha rejection. The change adds three instructions and one DXBC temporary per new variant. Geometry, lighting formulas, filtering, transparency reconstruction, shadows and AA are unchanged.

Across all 13 Steppes captures, the new variants cover 90 and 108 additional draws. Coverage within full-resolution default_particles and six_way_r rises from 400 to 598 of 672 draws (59.5% to 89.0%). This is a draw count, not a time estimate. Spawn frames 3386, 4679 and 5040 did not invoke either new shader and were omitted from the new comparison.

## Timing

All four affected pixel shader groups are counted in all three modes, even when a group is stock in v1. The earlier v1-only study used a smaller event set. Compare the columns within this run. Stock is the median summed event time. Savings are medians of four paired block differences. Each block used stock, v1, v2, v2, v1, stock after warm-up. Positive values mean faster. Independent medians need not add up exactly.

| Frame | View | Flagged | Stock ms | V1 saved ms | V2 saved ms | V2 vs stock | Extra vs V1 ms | Blocks faster vs V1 |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| 29319 | Fireball | 0.0% | 2.6382 | +0.1695 | +0.2738 | +10.4% | +0.1061 | 4/4 |
| 29986 | Dense smoke | 0.0% | 5.1688 | +0.1277 | +0.1716 | +3.3% | +0.0450 | 4/4 |
| 18486 | Light dust | 0.0% | 1.6271 | +0.0114 | +0.1961 | +12.1% | +0.1859 | 4/4 |
| 31554 | Lingering smoke | 0.0% | 2.5655 | -0.0068 | -0.0063 | -0.2% | -0.0034 | 1/4 |
| 10049 | Close-up | 0.0% | 1.0368 | +0.0053 | +0.0053 | +0.5% | +0.0002 | 3/4 |
| 9983 | Cliff explosion | 0.0% | 1.3690 | +0.0018 | +0.0012 | +0.1% | +0.0019 | 3/4 |
| 23480 | Moving dust | 0.0% | 1.0820 | +0.0035 | +0.0034 | +0.3% | -0.0005 | 2/4 |
| 25814 | Mixed smoke | 0.0% | 1.0693 | +0.0039 | +0.0141 | +1.3% | +0.0099 | 4/4 |
| 11133 | Rocky ridge | 0.0% | 1.1097 | +0.0738 | +0.1036 | +9.3% | +0.0323 | 4/4 |
| 24070 | Front explosion | 20.8% | 2.0081 | +0.0888 | +0.1940 | +9.7% | +0.1038 | 4/4 |
| 33846 | Overhead explosion | 16.1% | 1.4537 | +0.0227 | +0.1184 | +8.1% | +0.0958 | 4/4 |
| 28221 | Dust | 1.2% | 1.4489 | +0.0550 | +0.0750 | +5.2% | +0.0200 | 4/4 |
| 10562 | Moving tank | 3.3% | 1.3092 | +0.0011 | +0.0448 | +3.4% | +0.0436 | 4/4 |

The last four rows are diagnostic because parts of those replays diverged from the game. Frame 34718 is shown for reference in the image sheet but excluded from conclusions because 98.1% of its replay was flagged. Reported percentages are for affected GPU draws only. The shaders use generic Direct3D 11 bytecode tested on this RX 9070 XT. There is no native RDNA 4 ISA or live FPS claim.

## Repeat checks

On a fresh replay the timing order was v2, v1, v1, v2, repeated four times. The per-shader columns compare the draws of that group. The total includes all four groups. For images, four additional comparisons alternated v1, v2 and a control that reloaded unmodified #186 and #188 while leaving v1 active. The ranges count pixels changing by over 2/255 in any RGB channel relative to v1 outside flagged cells. Persistent means above threshold in all four v2 comparisons and none of the control comparisons.

| Frame | Extra vs V1 ms | #186 saved ms | #188 saved ms | V2 changed pixels | Reload changed pixels | Persistent |
|---|---:|---:|---:|---:|---:|---:|
| 29319 | +0.1054 | +0.0241 | +0.0808 | 31 to 197 | 57 to 208 | 0 |
| 29986 | +0.0449 | -0.0172 | +0.0589 | 570 to 2064 | 1522 to 2565 | 1 |
| 18486 | +0.1890 | +0.1308 | +0.0575 | 0 to 3 | 0 to 1 | 0 |
| 31554 | -0.0012 | -0.0017 | -0.0001 | 0 to 0 | 0 to 0 | 0 |
| 24070 | +0.1016 | +0.0625 | +0.0397 | 31 to 72 | 24 to 343 | 0 |
| 33846 | +0.0972 | +0.0519 | +0.0451 | 7 to 41 | 22 to 28 | 0 |

The fireball and light-dust gains held up on the repeat. In dense smoke #186 cost about 0.017 ms extra while #188 saved about 0.059 ms. I kept #186 because its repeat savings on light dust and the fireball were 0.131 and 0.024 ms. Lingering smoke showed a small loss against v1. The balance depends on the effects in view.

No obvious missing smoke or clipped explosion edges were visible in the reviewed stills. Dense smoke had one persistent pixel unique to v2 under the test above. The control also varied. These checks do not prove exact equivalence or exclude temporal artifacts.

## Package verification

The two FXO archives contain 1,718 shader records. Exactly five differ from stock and two from v1. The stock signatures, reflection and dependency metadata are preserved. The new shaders passed D3D11 WARP validation. The outer archive is stored without compression and the test harness loaded the extracted bytecode. None of the 12 installed WOTMODs checked contained either FXO path. The identical mod ID and paths mean v1 and v2 should never be loaded together.

SHA-256 `e9718d3b47509c83cdaa7bb031893dac4071f5e276199aaf3f946f433e15ca76`

[Builder, raw timing data and stills](../../../scratch/particle_v2). The build uses the local EU shader package and the previously validated v1 file. No installation or change to the managed mod cache was made.
