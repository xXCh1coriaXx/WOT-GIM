# Performance results

## Whole game, stock against optimized

Replays on an RTX 2070 laptop with an Intel Core i7-10750H (6 cores, 12 threads), two stock and two optimized runs each, screen on, game 2.4.2.2. Not yet measured in a live battle. "Optimized" is the CPU optimizer plus `LosslessGpuOpt`, without other options.

| Test | Map | CPU time | GPU time | 1% low | 0.1% low |
|---|---|---:|---:|---:|---:|
| 1280x768 window | Great Wall | -14.4% | not used | +24.1% | +40.1% |
| 1280x768 window | Steppes | -13.3% | not used | +27.7% | +28.7% |
| 1080p | Great Wall | GPU-limited | -6.6% | +16.1% | +23.8% |
| 1080p | Steppes | GPU-limited | -6.0% | +20.8% | +25.2% |
| 1080p, fast mouse | Great Wall | GPU-limited | -7.1% | +19.7% | +24.2% |
| 1080p, fast mouse | Steppes | GPU-limited | -6.5% | +11.1% | +17.9% |

### With every graphics option on

The same laptop (i7-10750H, RTX 2070) at 1080p, everything against the stock game. The CPU optimizer was on in every run except stock, and most of the better lows come from it (see below). "All on" is every option in the app with shadows at 2x (sharper buildings, SSR v3.4 with surfaces and water, TAA V8 with sharpness 5, crisp own-tank shadows, water shader, foliage culling). "Without the last four" leaves out sharpness, own-tank shadows, water shader and foliage culling.

| Setup | Map | Average FPS | 1% low | 0.1% low | GPU time |
|---|---|---:|---:|---:|---:|
| All on | Great Wall | 135.3 → 141.3 (+4.4%) | +15.3% | +28.9% | -4.2% |
| All on | Steppes | 148.2 → 151.9 (+2.5%) | +16.0% | +27.9% | -2.1% |
| Without the last four | Great Wall | 135.3 → 143.3 (+5.9%) | +17.3% | +29.9% | -5.6% |
| Without the last four | Steppes | 148.2 → 154.6 (+4.4%) | +16.1% | +15.7% | -3.9% |
| All on | Great Wall, fast mouse | 142.3 → 146.6 (+3.0%) | +12.8% | +34.4% | -3.1% |
| All on, culling off on NVIDIA | Great Wall | 135.5 → 142.2 (+5.0%) | +14.5% | +21.9% | -5.0% |
| All on, culling off on NVIDIA | Steppes | 148.7 → 152.8 (+2.7%) | +10.9% | +20.5% | -2.4% |

- Foliage culling costs this card more than it saves: about 0.05 ms per frame in timed replays. All on without it: 135.7 → 142.3 on Great Wall (+4.9%) and 148.8 → 152.5 on Steppes (+2.5%), one pair each. The last two rows of the table have it off, the others had it running. The option is now removed: see [Tried and dropped](#tried-and-dropped).
- On Steppes, own-tank shadows, the water shader or sharpness switched off one at a time gave 150.8 to 152.0 FPS, against 152.3 and 151.4 with everything on: they cost too little to measure.
- Two stock and two "all on" runs each, but one run each for "without the last four" and for the fast mouse.

### CPU and graphics apart

The same laptop and setup, with every graphics option on or off and the CPU optimizer on or off. Change against stock, two runs of each at 1080p. "Graphics" is all options and graphics speedups together.

| Setup | Map | Average FPS | 1% low | 0.1% low |
|---|---|---:|---:|---:|
| CPU optimizer only | Great Wall | +2.1% | +18.9% | +36.8% |
| Graphics only | Great Wall | -0.9% | +2.8% | +6.9% |
| Both | Great Wall | +5.2% | +16.3% | +23.9% |
| CPU optimizer only | Steppes | +1.8% | +16.7% | +19.9% |
| Graphics only | Steppes | -2.7% | -0.6% | +3.7% |
| Both | Steppes | +2.6% | +18.8% | +34.2% |

- The better lows come almost entirely from the CPU optimizer.
- The graphics part adds every visual option, and its speedups pay for most of their cost. Without the CPU optimizer the average is slightly below stock.
- The two help each other: with the graphics part on, the CPU optimizer adds 5 to 6% average FPS, against about 2% without it.
- The 0.1% lows are noisy, so do not read the gaps between "CPU optimizer only" and "Both" as real.

### Reading these

- Keep the screen on. With it off, the stock game was slower and the CPU saving read 26% instead of 14%.
- The 0.1% low is about 20 frames, and moved by up to 20% between equal runs.

The rest, except for the tank texture builds, is GPU time of single passes, replayed offline from saved frames. **Those are not FPS.** Lower is better.

## Shader passes at 2560×1440

| Change | Card | Before | After | Picture |
|---|---|---:|---:|---|
| TAA V8, smaller groups ([#27](https://github.com/xXCh1coriaXx/WOT-GIM/pull/27)) | RTX 2070 (laptop) | 0.705 ms | 0.591 ms | Same |
| TAA V8, smaller groups (#27) | RX 9070 XT | 0.181 ms | 0.180 ms | Same |
| TAA V8, NVIDIA shader ([#29](https://github.com/xXCh1coriaXx/WOT-GIM/pull/29), [#30](https://github.com/xXCh1coriaXx/WOT-GIM/pull/30)) | RTX 2070 (laptop) | 0.62 ms | 0.60 ms | Same |
| TAA V8, NVIDIA shader, not used on AMD | RX 9070 XT | 0.181 ms | 0.181 ms | Same |
| Crisp own-tank shadows ([#32](https://github.com/xXCh1coriaXx/WOT-GIM/pull/32)) | RTX 2070 (laptop) | 0.137 ms | 0.077 ms | Same |
| Crisp own-tank shadows (#32) | RX 9070 XT | 0.0444 ms | 0.0237 ms | Same |
| Realistic soft shadows ([#33](https://github.com/xXCh1coriaXx/WOT-GIM/pull/33)) | RTX 2070 (laptop) | 0.613 ms | 0.588 ms | Same |
| Realistic soft shadows (#33) | RX 9070 XT | 0.1799 ms | 0.1809 ms | Same |

- Each row is one saved frame, so other scenes can differ. Compare before and after within a row only: clocks were not locked, and the runs were made at different times.
- The own-tank rows use a painted test tank over a ninth of the screen. The gain depends on how much of the screen the tank covers.
- The NVIDIA shader needs one 80-byte copy per frame. Its RTX 2070 time includes the copy (middle of three runs, about 0.026 ms saved); its RX 9070 XT time does not. Other cards keep the shader from before #29.

### Soft shadows on NVIDIA

Time of the pass on an RTX 2070 (laptop). Part of `LosslessGpuOpt`; other cards keep their own shaders.

| Pass | Measured | Before | After |
|---|---|---:|---:|
| Scenery shadows | 1080p replay, Steppes | 0.247 ms | 0.220 ms |
| Scenery shadows | 1080p replay, Great Wall | 0.324 ms | 0.318 ms |
| Vehicle shadows | 1440p saved frames | 0.153, 0.171 ms | 0.145, 0.163 ms |

- Vehicle shadows drew the same picture in 35 million random pixels.
- Scenery shadows can be 1/255 off where a value lies right between two steps: 14 in a million pixels of the harshest test, none in others.

## Ground, wall and leaf shaders

Part of `LosslessGpuOpt`. Time to fill a 1920×1080 screen once in a standalone test with made-up textures, 600 samples, two runs. The test pictures match the game's exactly on both cards.

| Shader | Card | Game | WOT G.I.M |
|---|---|---:|---:|
| Ground, fully loaded | RTX 2070 (laptop) | 0.83 ms | 0.42 ms |
| Ground, fully loaded | RX 9070 XT | 0.190 ms | 0.097 ms |
| Wall | RTX 2070 (laptop) | 0.31 ms | 0.28 ms |
| Wall | RX 9070 XT | 0.066 ms | 0.056 ms |
| Leaves | RTX 2070 (laptop) | 0.077 ms | 0.070 ms |
| Leaves | RX 9070 XT | 0.022 ms | 0.022 ms |

- Ground that is still fading in saves nothing.

## Compared with the game's own passes

| Option | Card | Game | WOT G.I.M |
|---|---|---:|---:|
| TAA V8, whole pass at 2560×1369 | RX 9070 XT | 0.198 ms | about 0.175 ms |
| SSR v3.4 at 1440p, mean of 24 frames | RX 9070 XT | 1.00× | 0.78× |

## Tank texture builds

Full AI on an RTX 2070 (laptop, 8 GB), game closed, empty cache. Seconds for a whole build, two runs each in the order 3, 2, 1, 1, 2, 3. "Models" is how many AI models may be loaded at once.

| Build | Models | Time | Peak video memory |
|---|---:|---:|---:|
| MBT-B, 8 textures, old eviction (one run) | 1 | 1710 s, card reset | 7.8 GiB |
| MBT-B, 8 textures | 1 | 84.2, 84.4 s | 1.7 GiB |
| MBT-B, 8 textures (now used on this card) | 2 | 78.7, 78.6 s | 3.1 GiB |
| MBT-B, 8 textures | 3 | 77.7, 79.2 s | 3.1 GiB |
| MBT-B and Prototipo 6 at once, 12 textures | 1 | 137.5, 137.5 s | 1.7 GiB |
| MBT-B and Prototipo 6 at once, 12 textures | 2 | 138.4, 138.3 s | 3.1 GiB |
| MBT-B and Prototipo 6 at once, 12 textures | 3 | 137.4, 138.9 s | 3.1 GiB |

- All runs without a reset gave byte-identical textures for the same build.
- The one-tank build includes the running gear, the two-tank one does not, so their MBT-B parts differ.
- Two models are faster for one tank only. With two tanks at once the limit makes no real difference.
- The old eviction ran once and was not repeated. It had loaded 7 copies when the card reset; that they filled the memory and caused the reset fits the code, but was not proven. It already used the 512 px tiles for 8 GB cards. An earlier build of 6 textures finished without a reset (output kept, no report).
- Not tested: the game open during a build, camouflages or attachments beside a tank, and cards of other sizes.
- These tanks need only the colour and normal models, so three loaded models were not tested. Memory was read every 0.1 s, so shorter peaks can be missed.

## Tried and dropped

| Idea | Result |
|---|---|
| Fewer readbacks and checks in the proxy | No FPS change in eight replays on an RTX 2070 (136.5 and 136.5 FPS on Great Wall) |
| Skipping interface panels whose inputs did not change | 0.4% less CPU time, no better lows |
| Skipping repeated Direct3D state calls | They cost only 0.02 ms per frame |
| Skipping sky pixels in the game's ambient shading (RTX 2070) | Same picture, no less time |
| Merging every step of the vehicle shadow maths (RTX 2070) | Changed rare pixels, so only some steps are merged |
| Smoke particles, tank paint layers and distant trees with fewer reads (RTX 2070) | Slower than the game's shaders |
| Foliage culling (the former **Faster bushes** option) | In the game it built its depth picture every frame (0.023 ms) but skipped no leaves, because the end-of-frame reset threw that picture away. Kept working, it saves nothing on an RX 9070 XT (−0.002 to +0.071 ms in four pairs of real frames) and 0.4 to 7.6% of the leaf pixels go wrong |
| Copying the view matrix for foliage culling instead of a small compute pass (RTX 2070) | Capture and leaves together 0.241 → 0.258 ms on Great Wall |
| Packing the reflection camera later, beside the filters (RTX 2070) | Nothing saved: the 0.1 ms booked to it was the game's own reflection trace |
| 3 worker threads instead of 4 on 6 cores | 9% less total processor time, but Steppes frames took 2% longer to prepare |

## Adding a result

Use the tools in [scripts/dev/gpu_bench](../scripts/dev/gpu_bench/README.md). Give the card, resolution, number of frames and runs, whether the picture changed, and whether it was tried in game. Keep pass times and FPS apart.
