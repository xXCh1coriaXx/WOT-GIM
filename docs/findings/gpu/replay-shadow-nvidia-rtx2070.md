# Replay contact shadows on an RTX 2070 (2026-12-30)

The replay-only pass of `own_tank_sss.hlsl` (two compute passes, then `replay_main`) is what 2.0.0-beta.4 adds to a replay frame over beta.3 ([coexist-2.1-rtx2070](coexist-2.1-rtx2070.md)).

## NVIDIA version

`shaders/nvidia/kOwnTankSssReplayVs.hlsl` draws only the 2x2-tile (32 px) blocks that hold a tile `cs_replay_tiles` marked, instead of the whole screen.

- Pass total, mean of 22 saved frames at 1426x1008: 0.244 to 0.210 ms and 0.238 to 0.206 ms (two runs, -14 %). Heaviest frame (a tank close up): 1 to 2 % faster.
- Output: identical on every one of 452,710 shadowed pixels, and on the frames of the new `--check-own-tank-sss 2` picture test (software renderer and the card).

**For the main PC:** `main/own_tank_sss.hlsl` has a new entry `vs_replay` (one full-screen rectangle) with the `REPLAY_BLOCKS` switch, and the proxy now draws replays with it. The other entries compile to the same bytes as before. AMD and Intel get no other change. An indirect tile draw was rejected on AMD before (SHD-013); this vertex-shader version was not measured there.

## Tried and not kept

| Idea | Pass total |
|---|---|
| 16 px tiles instead of 32 px blocks | -11 %, heaviest frame 4 % slower |
| 64 px blocks | -12 % |
| Ray chunks of 16 steps, with tiles | 1 to 2 % more, heaviest frame 3 to 9 % slower |
| Ray chunks of 4 steps | +7 % |
| 2, 4 or 8 depths read ahead | +2 to +5 % |
| Cull of 32 to 64 px chunks in two halves | under 1 % |
| One clipped triangle per tile | 0 % |

The tile compute pass (about 0.035 ms) was not changed.

## How it was measured

RenderDoc crashes the game at start on this laptop (access violation in `dxgi.dll`), with beta.3's proxy and beta.4's. Instead, a local proxy build saved the pass's inputs (depth, two G-buffer targets, three constant buffers) every 10 s of the Great Wall and Steppes replays; `scripts/dev/gpu_bench/sss_bench.cpp` times and compares variants on them.

## For the main PC: Fast TAA darkens on NVIDIA (not changed, also in beta.3)

`test_proxy --check-fast-taa`, mode 1, on the RTX 2070: after a light fade the flat picture ends 6.87 % too dark (worst pixel 7.6 %); WARP ends 0.11 % off and Intel 0.28 %. This card rounds a UNORM UAV store up from a fraction of 0.555, not 0.5, which the dithered history of `main/fast_taa.hlsl` adds up. Adding `0.055 / 255` to `dither` as a trial gave -0.28 % on the card (and +4.9 % on WARP, so a fix has to be NVIDIA only and will not match the main shader byte for byte). This test is therefore still not in the `--hardware` list; the cinema and own-tank shadow tests now pass there and are.

## In the game: beta.3 against this build

Great Wall and Steppes replays, 1920x1080, `replay_bench.py`, two runs per arm (2026-12-30), graphics card at 99 % load. GPU time per frame: this build +4.1 % (+0.31 ms) and +3.0 % (+0.21 ms), 1 % low FPS -4.4 % and -2.2 %; with `OwnTankSSS=0` -0.2 % and -0.1 %. So the difference is the replay contact shadows. The pass saving above is too small to show in these whole-frame numbers. No live battle was measured.
