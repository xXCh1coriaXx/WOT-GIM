# Visible particles on the RX 9070 XT

13 December 2026 · Offline D3D11 RenderDoc replay · Windows driver 32.0.32029.2010

**Keep stock for now.** Replacing the pixel shader works in saved frames. Moving the second transparency rejection ahead of lighting produced no meaningful gain. The next experiment should measure how much work the full-resolution six-way smoke shaders do before rejecting pixels.

## What was tested

The Cliff start capture was wot_20261213_073503_695f8a70_frame2691.rdc. The same stock PS 5.0 bytecode 79b2a6b1cde265c5 maps to wg_particles/default_particles.10.dx11.fxo entries 1463 and 1464. An in-game package would need to account for both and validate them against the exact client build. Only offline replacement was verified.

The control rebuilt the original instruction stream byte for byte. The candidate rescheduled the second discard before lighting, preserved the original alpha separately and kept all texture reads, precision, thresholds and output semantics. It is generic DXBC tested on this card. No AMD ISA, occupancy or wavefront counters were collected.

Median summed GPU event durations in ms for this shader alone, excluding warm-up. Four stock/candidate/candidate/stock blocks, each followed by one discard-all diagnostic. The latter removes the visible contribution and changes blend work. It is a cost probe only. All five Frame Inspector indices reported 0.0% screen mismatch.

| Frame | Draws | Stock | Earlier discard | Discard all |
|---|---:|---:|---:|---:|
| 2691 Cliff start | 28 | 0.4191 | 0.4162 | 0.2669 |
| 23480 moving tank dust | 18 | 0.5258 | 0.5264 | 0.2714 |
| 1474 snowy scene | 22 | 1.0633 | 1.0608 | 0.5205 |
| 25814 smoke and dust | 9 | 0.5550 | 0.5547 | 0.2832 |
| 9983 explosion | 40 | 0.7166 | 0.7160 | 0.4078 |

Stock and candidate timing ranges overlap in every frame. Even discard-all retained roughly 49–64% of measured draw time. These counters include replay overhead and other pipeline stages. They cannot isolate fill rate, geometry or memory stalls or predict live FPS.

## Image checks

Both full-resolution render targets matched byte for byte on the first four rows. The finished RGB screen matched exactly on 2691, 1474 and 25814. On 23480 five pixels changed by more than 2/255, versus three with unmodified replacement. Maximum channel deltas were 6 and 5 respectively. On 9983 the candidate changed the screen by at most 1/255. A repeat explosion test found 7 and 38 changed target pixels compared with 23 and 142 on a stock-to-stock replay. Small differences are consistent with replay variation. Motion and temporal stability remain untested.

[Explosion comparison](../images/WOT-GIM-particles-9983.png) shows stock, candidate and 4× absolute RGB difference above the removal diagnostics. Black in a difference panel means little or no change.

## Where to look next

- Cliff 2691 had 0.121 ms in #1140 at 320×171 (5625–5679), 0.420 ms in #1463 at 2560×1369 (5822–5876), 0.123 ms in transparency resolves and 0.009 ms in shimmer. These are single index samples. Particle shadows are excluded.
- Explosion 9983 added 70 full-resolution gpu_particles/six_way_r draws across #187, #186, #188, #151 and #152 (9599–10274). They totalled 0.869 ms in the index. The earlier #224 and #221 draws into the 256-wide atlas are excluded. Suppressing the five full-resolution variants changed 896 pixels by more than 2/255 versus 510,975 for suppressing default #1463. The flash remains visible without those five. This measures their incremental contribution in one frame only.
- Profile #187 first (38 draws, 0.473 ms). Inspect texture fetches and rejection order, measure pixel invocations and run a matched discard-only control on both the flash and a dense smoke plume after the flash. Check depth intersections, soft edges and smoke lighting in motion before considering any package. The small final difference alone cannot establish waste or justify removing any variant.

Raw timing and hash records are in wot-unified-v1/scratch/<frame>fx.json. No changes were made to production code, installed files, AA or shadows.

## Follow-up — six-way lighting and smoke isolation

**Decision on 13 December 2026.** Leave the stock shader in place. The candidate helped one scene consistently, with negligible or negative changes elsewhere. The original 0.869 ms estimate describes the five draw groups together and cannot be treated as available savings.

### Full-resolution six-way diagnostics

For #187, #186, #188, #151 and #152 together, collect D3D11 pipeline statistics separately from timings. Each timing column is the median of six summed event durations in ms after warm-up, alternating forward and reverse order. The two diagnostic shaders either discard all fragments or output zeros to both targets.

| Frame | PS invocations | Samples passed | Stock | Discard all | Zero output |
|---|---:|---:|---:|---:|---:|
| 9983 | 61,936 | 3,285 | 0.8724 | 0.4699 | 0.4779 |
| 23480 | 113,136 | 4,462 | 0.7168 | 0.4845 | 0.4904 |
| 25814 | 227,260 | 5,066 | 0.5830 | 0.3796 | 0.3825 |
| 17657 | 6,078 | 0 | 0.4926 | 0.3536 | 0.3498 |
| 15899 | 67,284 | 2 | 0.5204 | 0.3155 | 0.3153 |

Invocations, passing samples and changed screen pixels measure different things. On 17657 even the 62 of 64 draws reporting zero PS invocations moved from 0.4672 to 0.3391 ms with discard-all. Shader replacement affects replay timing beyond the cost of pixel arithmetic. The numbers cannot identify a precise bottleneck or a live gain.

### Candidate for six_way_r #187

The original uses 19 DXBC temporaries and tests final transparency after hundreds of instructions. The candidate moves the existing soft-depth fade calculation just after the initial texture reads. It discards zero-fade pixels before lighting and reuses the result later. It keeps the original final rejection and uses one additional temporary. DXBC temporary count does not establish hardware register pressure. The change is portable shader code tested on the 9070 XT.

Final isolated runs used four stock/candidate/candidate/stock blocks per frame. Values are median summed #187 draw durations in ms. The two right columns give the number of finished RGB pixels changing by over 2/255 relative to stock, with unchanged bytecode reloaded as a control.

| Frame | Stock | Candidate | Control pixels | Candidate pixels |
|---|---:|---:|---:|---:|
| 9983 | 0.47460 | 0.47572 | 0 | 0 |
| 23480 | 0.33546 | 0.33680 | 4 | 1 |
| 25814 | 0.21802 | 0.21748 | 0 | 0 |
| 17657 | 0.29792 | 0.29408 | 0 | 0 |
| 15899 | 0.27808 | 0.24460 | 0 | 0 |

A fresh replay of 15899 gave 0.27772 vs 0.24598 ms. #187 had 17,605 invocations and zero passing samples in the statistics run. Intermediate target hashes differed in some runs, including unchanged replacements. Visual equivalence over time remains unverified.

### Which shader draws the industrial plume?

[Smoke isolation comparison](../images/WOT-GIM-smoke-15899.png). Frame 15899 has 27.4% replay mismatch overall. Only the unmarked rectangle x=640–1199, y=720–1359 is used for visual attribution. Removing default #1463 at event 9825 erased the plume and changed 241,891 pixels above threshold. Removing #1140 at event 9527 changed 239,860 pixels and left the plume visible. Removing the low-resolution six-way group changed zero pixels above threshold there. These findings apply to this effect in this scene.

For further work, isolate the single large #1463 draw in 15899 and check its texture sampling and transparency resolve against the explosion and moving dust. Keep both default passes intact. Any future production decision needs motion checks and timing outside per-draw replay.

Scratch data includes <frame>probe.json for counters and controls, <frame>test187.json for paired timings, 15899repeat187.json for the second run, and build187.py for the offline variant.

## Follow-up — default particle #1463, 13 December 2026

**Keep the stock package.** A single early alpha test saved a few microseconds in several captures. It is the most consistent candidate tried so far on this shader, but there is no evidence of a noticeable frame-rate gain.

### Isolating the work

In 15899, event 9825 rendered 307 instances from a 4096×4096 BC3 atlas. It generated 78,823 rasterized primitives and 14,033,206 pixel shader invocations, with 7,559,774 samples passing. The viewport is 2560×1440. Multiple layers of particles can cover the same pixel. These counts do not directly measure the proportion of wasted work.

The first sweep used six measured runs per variant, alternating order. Timings are summed #1463 event durations in ms. Moving depth sampling earlier, fetching the transparency moments unconditionally alongside optical depth, or doing both yielded no consistent saving. Skipping reconstruction and discarding everything were destructive diagnostics confined to replay.

| Frame | PS invocations | Stock | Earlier depth | Earlier moments | Both | Skip reconstruction | Discard all |
|---|---:|---:|---:|---:|---:|---:|---:|
| 15899 | 14,033,206 | 0.30470 | 0.30578 | 0.31142 | 0.31370 | 0.29002 | 0.16164 |
| 9983 | 16,723,753 | 0.71360 | 0.71732 | 0.72066 | 0.72250 | 0.64886 | 0.40986 |
| 23480 | 17,938,608 | 0.52934 | 0.53110 | 0.53086 | 0.53160 | 0.46292 | 0.27312 |
| 25814 | 25,615,600 | 0.55794 | 0.55952 | 0.55744 | 0.55932 | 0.46102 | 0.28488 |

[Same-frame image comparison](../images/WOT-GIM-particles-1463.png) shows stock and candidate alongside the diagnostic that bypasses order-independent transparency reconstruction inside #1463. The separate resolve passes remained enabled. Each difference uses its own sweep's stock image. Skipping reconstruction changed 32,287 explosion pixels above 2/255, with a maximum RGB channel change of 83/255. It changed 44,986 pixels in the previously validated industrial crop. Retain the original reconstruction.

### Early alpha validation

A second sweep tested conditional atlas sampling when the interpolation weight is zero, an exact-zero alpha rejection, and both together. Conditional sampling did not improve timings consistently. The alpha candidate adds discard_z r1.w after the atlas samples are interpolated and multiplied by vertex colour. It leaves the later stock thresholds and all texture filtering unchanged.

The independent validation run used six stock/alpha/alpha/stock blocks, 12 timings per version after warm-up. Medians are specific to this run. Compare within rows because absolute replay times vary between runs. Positive savings favour the candidate.

| Scene | Stock ms | Early alpha ms | Saved µs | Screen pixels over 2/255, candidate / unchanged reload |
|---|---:|---:|---:|---:|
| Industrial 15899 | 0.32230 | 0.31620 | 6.10 | 0 / 0 in verified crop |
| Explosion 9983 | 0.71996 | 0.71714 | 2.82 | 0 / 0 |
| Moving dust 23480 | 0.52858 | 0.52298 | 5.60 | 1 / 4 |
| Smoke and dust 25814 | 0.55710 | 0.55164 | 5.46 | 0 / 0 |
| Cliff start 2691 | 0.41982 | 0.42020 | −0.38 | 0 / 0 |
| Snow 1474 | 1.05996 | 1.05298 | 6.98 | 0 / 0 |

All six paired blocks favoured early alpha in 15899, 23480 and 25814. Five of six favoured stock in 2691. Intermediate target hashes differed for 15899 and 9983, including the unchanged reload. The finished screen hash matched stock on four of six captures. Exact equivalence in motion remains unverified. These results concern generic DXBC on the RX 9070 XT. There was no AMD ISA or occupancy measurement.

The largest measured work reduction with visible consequences came from changing transparency. For a larger gain without changing the image, investigate reducing the number of particle fragments before pixel shading. A live timing comparison would be needed to justify deployment.

Offline files in wot-unified-v1/scratch include build1463.py, buildatlas.py, atlasalpha.dxbc and per-frame fx1463.json, atlas.json and check1463.json results prefixed by frame number. No mod or game files changed.

## Geometry and overdraw — 13 December 2026

**Keep the stock tessellation.** The domain shader does less work when capped, but the particle surfaces still cover essentially the same pixels. The most aggressive cap changed pixel shader invocations by at most 24 in any frame, out of 6.58–48.28 million. My earlier suggestion that lowering tessellation could reduce overdraw is unsupported by these captures.

The stock hull shader 65b3f9839eb20e0c maps to default_particles #9 and #10. It rejects triangles wholly beyond a screen edge. For the others it computes a fractional-odd factor from 15 down to 3 with increasing clip-space W, limited by twice the absolute first size component. The domain shaders interpolate particle attributes and sample lighting data. Changing that sampling density can affect shading within an unchanged silhouette.

Each cap adds one minimum after the existing limits. The experiment retained all four output factors, stock culling, domain and pixel shaders, particle count, textures and transparency. A separate variant zeroed all factors for zero input alpha. Across six frames this extra test changed neither domain nor pixel invocation counts.

Timing includes every draw sharing this hull shader, including pixel variants #1463 and #1467 where present. These totals have a different scope from the earlier #1463-only numbers. Each sweep included an unchanged replacement control and a warm-up per shader. Values are median summed GPU event durations in ms over six runs per variant, alternating forward and reverse order. Compare against stock within the same sweep.

| Frame | Stock A | Cap 13 | Cap 9 | Cap 5 | Stock B | Cap 11 | Zero-alpha cull |
|---|---:|---:|---:|---:|---:|---:|---:|
| 15899 | 0.33360 | 0.33412 | 0.33052 | 0.30706 | 0.33362 | 0.33398 | 0.33406 |
| 9983 | 0.82546 | 0.82614 | 0.81978 | 0.80318 | 0.82780 | 0.82332 | 0.82832 |
| 23480 | 0.53998 | 0.54152 | 0.53700 | 0.51748 | 0.53914 | 0.53928 | 0.54034 |
| 25814 | 0.58426 | 0.58532 | 0.57550 | 0.54834 | 0.57934 | 0.57796 | 0.58120 |
| 2691 | 0.41924 | 0.41896 | 0.41326 | 0.39080 | 0.41350 | 0.41810 | 0.41872 |
| 1474 | 1.06294 | 1.06024 | 1.03234 | 0.99082 | 0.98134 | 0.95392 | 0.97722 |

[Particle geometry comparisons](../images/WOT-GIM-tessellation.png) show selected crops and 8× amplified RGB differences. The table counts pixels with any channel changing by more than 2/255. Frame 15899 uses the previously verified crop only. Other frames use the entire screen. The two right columns give full-frame domain invocations for the affected draws.

| Frame | Cap 13 | Cap 11 | Cap 9 | Cap 5 | Stock DS | Cap 5 DS |
|---|---:|---:|---:|---:|---:|---:|
| 15899 | 0 | 0 | 345 | 75,516 | 31,647 | 14,664 |
| 9983 | 8 | 585 | 1,152 | 11,458 | 31,183 | 18,378 |
| 23480 | 6 | 53 | 171 | 1,097 | 20,453 | 7,872 |
| 25814 | 147 | 2,331 | 6,779 | 24,920 | 26,265 | 9,660 |
| 2691 | 0 | 84 | 510 | 4,159 | 36,993 | 10,590 |
| 1474 | 1 | 1 | 1 | 0 | 68,122 | 11,856 |

Unchanged reloads changed at most four pixels above threshold. Cap 5 saved 0.022–0.072 ms but changed smoke and explosion shading. In snow the same cap saved the most time while keeping all RGB deltas within 2/255. A single frame does not establish a safe way to identify this case across scenes or in motion.

No live FPS or RDNA-specific ISA conclusion follows. A future overdraw experiment should target projected particle coverage or overlapping transparent layers, with image checks for soft edges and temporal stability. Neither global tessellation reduction nor zero-alpha patch rejection warrants deployment.

Offline evidence is in scratch/buildtess.py, scratch/buildhull.py and frame-numbered tess.json and hull.json files.

## Particle coverage and AMD tooling — 13 December 2026

**Keep the stock quad boundaries.** Reducing their projected area saves GPU time but clips visible content. The smallest measured inset caused larger differences than reloading unmodified shader bytes in every scene.

The stock vertex shader 81050c9ef1101b41 uses unit-square corner coordinates for position and both atlas frames. The offline variants remap both coordinates with the same inset and leave the interpolation weight, pixel shader and tessellation code unchanged. The resulting sampling grid for domain lighting can still shift. Each percentage is the fraction removed from each edge. One warm-up and six measured repetitions per variant, alternating forward and reverse order, produced these median summed replay GPU times for the affected draws.

| Scene | Stock ms | 1.5625% ms | 3.125% ms | 6.25% ms | Time saved at 6.25% | Fewer PS invocations at 6.25% |
|---|---:|---:|---:|---:|---:|---:|
| 15899 | 0.32246 | 0.31526 | 0.30830 | 0.29180 | 9.5% | 22.7% |
| 9983 | 0.71878 | 0.70554 | 0.69224 | 0.66840 | 7.0% | 21.8% |
| 23480 | 0.52722 | 0.51576 | 0.50140 | 0.47742 | 9.4% | 22.5% |
| 25814 | 0.55618 | 0.53632 | 0.51542 | 0.47622 | 14.4% | 22.6% |
| 2691 | 0.41984 | 0.41454 | 0.40804 | 0.39640 | 5.6% | 24.1% |
| 1474 | 1.06318 | 1.03702 | 1.01028 | 0.95534 | 10.1% | 17.5% |

[Matched crops from the six frames](../images/WOT-GIM-particle-coverage.png) show the strongest changed regions with differences amplified 8×. Below, each cell reports pixels changing by over 2/255 and the maximum channel difference on a 0–255 scale. Only the verified rectangle in 15899 is counted. All other comparisons use the full screen.

| Scene | Unchanged reload | 1.5625% | 3.125% | 6.25% |
|---|---:|---:|---:|---:|
| 15899 | 0 / 0 | 1,000 / 5 | 2,327 / 18 | 6,586 / 33 |
| 9983 | 1 / 3 | 259 / 16 | 492 / 15 | 2,791 / 28 |
| 23480 | 3 / 11 | 354 / 18 | 647 / 22 | 1,281 / 32 |
| 25814 | 0 / 0 | 1,440 / 28 | 2,816 / 25 | 5,408 / 43 |
| 2691 | 0 / 0 | 458 / 19 | 854 / 33 | 1,378 / 33 |
| 1474 | 0 / 0 | 95 / 139 | 190 / 139 | 429 / 139 |

**Atlas evidence.** The 4096×4096 alpha texture and the two UV origins and signed tile extents from each instance gave 2,485 instance records across six frames. These are repeated observations, not distinct assets. Rounding to texel boundaries yielded 318 with a clear 1/64 margin on all four sides of both frames. Using fractional boundaries and including the surrounding mip-zero bilinear footprint with wrapping left 129. None qualified in Cliff start or snow. This conservative screen for candidates cannot guarantee a safe trim at smaller mips, under animation or with changed tessellation. A universal crop is unsuitable.

**RDNA 4 tooling.** The portable [AMD Radeon GPU Analyzer 2.15 release](https://github.com/GPUOpen-Tools/radeon_gpu_analyzer/releases/tag/2.15) was checked against the published SHA-256. Its DX11 command recognized gfx1201 and the RX 9070 XT but explicitly rejected DX11 compilation for that target with the captured PS 5.0 DXBC. RenderDoc's available disassembly targets for these replays stopped at RDNA 2. No native RDNA 4 ISA, physical register counts or occupancy were obtained. The actual replay measurements on the 9070 XT remain valid for these captures, with no live FPS claim.

For further investigation, prioritize actual gameplay profiling before adding an asset-specific solution. Current data does not justify shipping any global coverage change. Scratch evidence includes buildtrim.py, tiles_fn.py, frame-numbered tiles.json and trim.json, the shader variants and PNGs. No production changes.

## Combined experimental package, 13 December 2026

**Keep this as a test build for EU 2.4.2.1 #1011.** The two packaged shaders together reduced replay GPU time most clearly in the rocky ridge and industrial frames. Most other gains were below 0.010 ms. There is no live FPS, motion or client-loading validation.

[Offline package](../../../scratch/particle_pair/WOT-GIM-particles-EU-2.4.2.1-experimental.wotmod) and [matched images](../../../scratch/particle_pair/comparison.png). SHA-256 is `7fcab96aa8ef5e159a5b4c2ebbccf87386bb547a6dbae42de5d8215f2afd6f8e`.

The package changes only default_particles.10 entries 1463 and 1464 (identical original bytecode, early zero-alpha rejection) and six_way_r.10 entry 187 (early zero-depth-fade rejection). The other 1,715 shader records and dependency metadata in these effects are unchanged. Neither .11 effect contained the target bytecode. The uncompressed outer archive, inner effect round trips, DXBC checksums, reflection, signatures and D3D11 WARP validation passed. No exact resource path collision appeared in 12 installed EU WOTMODs. The pair is generic DXBC measured on the RX 9070 XT. All changes remain in the offline test folder.

RenderDoc loaded shader bytes extracted from the verified package. Each block used stock, alpha, depth, both, then the reverse order. Each variant ran eight measured times after warm-up. Stock ms is the median summed time for affected events only. Savings in microseconds are medians of four within-block differences between the two stock and two variant readings averaged separately. This limits the influence of changing GPU speed. Positive values indicate faster rendering. The last two scenes used only the default shader, so the pair there is effectively alpha alone.

| Frame | Stock ms | Alpha µs | Depth µs | Both µs | Blocks faster | Pixels over 2/255, pair / unchanged reload | Pair max delta /255 |
|---|---:|---:|---:|---:|---:|---:|---:|
| 15899 | 0.60272 | 4.38 | 32.64 | 40.82 | 4/4 | 0 / 0 | 0 |
| 9983 | 1.19426 | 0.11 | 5.31 | 5.42 | 4/4 | 0 / 0 | 0 |
| 23480 | 0.86342 | 2.80 | -1.60 | 4.48 | 4/4 | 4 / 3 | 6 |
| 25814 | 0.77406 | 5.53 | 2.12 | 7.08 | 4/4 | 0 / 0 | 0 |
| 17657 | 0.65610 | 0.17 | 4.80 | 9.51 | 4/4 | 0 / 0 | 0 |
| 11133 | 0.89344 | -1.10 | 75.25 | 73.80 | 4/4 | 0 / 0 | 0 |
| 2691 | 0.41536 | n/a | n/a | -1.69 | 0/4 | 0 / 0 | 0 |
| 1474 | 1.06598 | n/a | n/a | 8.11 | 4/4 | 0 / 0 | 0 |

In a fresh run reversing the block order, the median paired savings were 71.6 µs on 11133, 4.5 µs on 9983 and about 0.05 µs on 2691. Treat Cliff as neutral. In 9983 the original run had a timing shift partway through, making the unpaired median difference of 34 µs misleading. The depth change alone accounts for most of the largest gains.

Seven of eight first-run finished screen hashes matched stock. In 23480 four pixels changed above threshold versus three for unchanged replacement. In the repeated explosion run both the pair and the unchanged reload changed one pixel above threshold. Intermediate render targets did not always match, including some unchanged controls. As before, only the previously verified 15899 crop is used for visual attribution. No static comparison rules out flicker or effects that accumulate across frames.

Raw measurements and package builder are in wot-unified-v1/scratch/particle_pair. Production source, game, managed cache, AA and shadow configuration were left untouched.
