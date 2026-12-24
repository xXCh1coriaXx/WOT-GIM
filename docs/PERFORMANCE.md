# Performance results

Except for the tank texture builds, these are GPU times of single passes, replayed offline from saved frames. **They are not FPS**, and none of these changes has a confirmed FPS gain in game. Lower is better.

## Shader passes at 2560×1440

| Change | Card | Before | After | Picture |
|---|---|---:|---:|---|
| TAA V8, smaller groups ([#27](https://github.com/xXCh1coriaXx/WOT-GIM/pull/27)) | RTX 2070 (laptop) | 0.705 ms | 0.591 ms | Same |
| TAA V8, smaller groups (#27) | RX 9070 XT | 0.181 ms | 0.180 ms | Same |
| TAA V8, NVIDIA shader ([#29](https://github.com/xXCh1coriaXx/WOT-GIM/pull/29), [#30](https://github.com/xXCh1coriaXx/WOT-GIM/pull/30)) | RTX 2070 (laptop) | 0.61 ms | 0.57 ms | Same |
| Crisp own-tank shadows ([#32](https://github.com/xXCh1coriaXx/WOT-GIM/pull/32)) | RTX 2070 (laptop) | 0.137 ms | 0.077 ms | Same |
| Crisp own-tank shadows (#32) | RX 9070 XT | 0.0444 ms | 0.0237 ms | Same |
| Realistic soft shadows ([#33](https://github.com/xXCh1coriaXx/WOT-GIM/pull/33)) | RTX 2070 (laptop) | 0.613 ms | 0.588 ms | Same |
| Realistic soft shadows (#33) | RX 9070 XT | 0.1799 ms | 0.1809 ms | Same |

- Each row is one saved frame, so other scenes can differ. Compare before and after within a row only: clocks were not locked, and the runs were made at different times.
- The own-tank rows use a painted test tank over a ninth of the screen. The gain depends on how much of the screen the tank covers.
- The NVIDIA shader needs one 80-byte copy per frame, which is not in its time. Other cards keep the shader from before #29.

## Compared with the game's own passes

| Option | Card | Game | WOT G.I.M |
|---|---|---:|---:|
| TAA V8, whole pass at 2560×1369 | RX 9070 XT | 0.198 ms | about 0.175 ms |
| SSR v3.4 at 1440p, mean of 24 frames | RX 9070 XT | 1.00× | 0.78× |
| SSR v3.5 reflections and water at 1440p, current build | RTX 2070 (laptop) | about 0.40 ms | 0.46 ms |
| SSR v3.5 reflections and water at 1440p, river scene | RTX 2070 (laptop) | about 0.49 ms | 0.57 ms |

SSR v3.5 on the RTX 2070, two saved frames, median of 15 alternating rounds. Not tried in game.

- It costs about 16% more than the game's version there, 0.07 to 0.08 ms per frame. The picture differs by design.
- Trace, resolve, water merge and water surface were swapped inside the same frame. Our trace and resolve cost slightly more, the water surface about the same.
- The game's filter times (0.085 ms reflections, 0.063 ms water) come from two other frames at 2560×1369, scaled up 5%, so its totals are estimates. Our filters take 0.066 and 0.040 ms.
- Water recovery, its setup and the depth copy add about 0.10 ms that the game does not spend.
- The river frame is from a slightly older build, with the current shaders swapped in and that build's leftover blur draws not counted. Neither frame is filled with water.
- The v3.4 row used another method and other frames, so do not compare it with these.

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

## Adding a result

Use the tools in [scripts/dev/gpu_bench](../scripts/dev/gpu_bench/README.md). Give the card, resolution, number of frames and runs, whether the picture changed, and whether it was tried in game. Keep pass times and FPS apart.
