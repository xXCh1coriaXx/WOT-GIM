# WOT G.I.M: texture streaming and frame pacing (handoff for Codex)

Date: 2026-12-12. Base: `main` at e8f4b17. **Nothing is committed.** The full findings, commands and protocol are in `wot-unified-v1/textures/docs/STREAMING_FRAME_PACING.md`.

**Result:** the offline workflow is built and tested, but the performance comparison is **pending**. No comparable live captures of 90, 60 or AUTO exist. Keep 120 / precache OFF.

Tags: [M] measured, [S] static analysis of `win64/WorldOfTanks.exe`, [D] documentation, [H] hypothesis.

## Key findings

1. **[S] `loadrate` counts load requests per frame, not MB/s.**
   - An atomic counter `[streamer+0x31c]` is compared with the loadrate global `0x4b999ec` (`0x14c5337` to `0x14c534e`) and incremented per request (`0x14c5986`).
   - `fn_14c6900` resets it once per main-thread frame (`0x14c6936`), called from `0x2a1ee3b`, and wakes the loader with `SetEvent`. The cap is checked only in the first of three passes.
   - 120 vs 60 differ only in burst frames with more than 60 waiting requests. [H1]: they will be indistinguishable.
2. **[S][M] `nolimits` is compared with DXGI dedicated memory, not the OS budget.**
   - The value comes from `fn_2a02240`, which logs `dedicatedVideo 16977985536`, i.e. 16,191 MiB (earlier notes said 16,304).
   - `fn_14c8c40` returns 0 when `dedicatedMB > nolimits / tier`. With tier 1, 16,191 > 8,192, which is consistent with the no-limit branch. The 4096 pools are then probably not enforced.
   - The `available texture memory 4194303kb` log line is a 32-bit clamp, not a budget.
3. **[M] The settings come only from our core mod.** `res_mods` is empty, and no other mod has the configs. The core mod is identical to `MOD/`.
4. **[M] The old AUTO/60 observation was the removed "Frame Pacing" preset.** Its values were `FRAME_PACING_PRECACHE = "AUTO"` and `FRAME_PACING_LOADRATE = 60` before 3db91e1. Shipping either again re-adds a feature the user removed, so the user decides.
5. **[M] Archived WoT Perf runs** (14 PresentMon 2.6.1 captures, 165 FPS cap, old 2026-12-10 build at 120/OFF) give a noise floor for one fixed setup:

   | Metric | Range |
   |---|---|
   | p99 | 7.81 to 8.09 ms |
   | p99.9 | 13.1 to 13.9 ms |
   | frames over 2× per minute | 12.0 to 13.7 |
   | frames over 3× per minute | 0.48 to 1.44 |

   - Display p99.9 sits at 15.69 to 15.72 ms in every run (display-side), so display and CPU intervals are kept apart.
6. **[M] Combat stalls are on the CPU.**
   - A stall over 3× lands at ≈215 s in 12 of 12 runs, others at ≈64, 91 and 104 s in about half.
   - In those frames CPUBusy is about equal to the frame time, while GPUBusy stays normal (≈6 ms). No sign of GPU stalls or paging.
   - In the deep traces, the main thread spent ≈0.02% of its time in streaming code and 0 ms waiting for the disk. [H4]: the stalls aren't texture streaming.
7. **[M] Load times** (game.log, 26 loads on Dec 11): median 5.38 s, 4.5 to 7.9 s. The same map varies by up to 1.3 s.
8. **[D] AMD RMV, RGP and RDP support DX12 and Vulkan only**, so they can't see this D3D11 game. No performance counter shows the DXGI budget. Proxy signals: GPU Process Memory Local Usage against 16,191 MiB (AMD guide: keep ≤ ~80%).

## Code (uncommitted)

- **New `textures/scripts/frametime_report.py`:** offline PresentMon analyzer, standard library only.
  - Analyses one process and its busiest swap chain, refusing mixed PIDs.
  - Keeps the CPU interval and the display interval apart. NA and Dropped frames count as not displayed, never as 0 ms.
  - Checks the time column against the sum of the intervals (QPC rate, s/ms).
  - Can count from the game.log battle start and reports the space loading time.
  - Reports nearest-rank percentiles and flags unreliable p99 and p99.9.
  - Gives rates over 2× and 3× budget, and the largest stalls with CPU and GPU busy times. Optionally lines up typeperf counters by wall clock and reports when clocks don't overlap.
  - `compare` uses a manifest. Warm runs are kept apart from first loads, the same file can't count twice, and runs with mixed time zeros are refused. The verdict requires non-overlapping ranges.
- **`textures/scripts/streaming_variant.py`:** `inspect_variant` also returns `precache_type`.
- **New `tests/test_frametime_report.py`** (13 tests, synthetic data only), plus one more assertion in `tests/test_streaming_variant.py`.
- **Docs:** new `textures/docs/STREAMING_FRAME_PACING.md`. In `ENGINE_NOTES.md` and `RDNA4_TEXTURE_EXPERIMENTS.md`, the 16,191 MiB correction and links. A link in `AGENTS.md`. `CODE_MAP.md` refreshed.
- **Untouched:** production defaults, fingerprint files, proxy and app code.

## Verification

- `python -m unittest tests.test_frametime_report tests.test_streaming_variant`: 18 OK.
- Full suite: 601 tests, 8 failing.
  - The user started `WorldOfTanks.exe` during the session. The replay, apply and storage tests refuse to run while it is up ("already running" and HTTP 409). The machine-speed test also fails.
  - The same failures happen on a clean HEAD worktree. The one that passed there also passes with this diff applied in that worktree.
- `git diff --check`, including the new files: clean.
- The six variants were re-verified against the current core mod. The STOCK node is blob `01 44 ce`, identical to the game's own.

## Next (user, live)

- Phase A: 120/90/60 OFF, 4 rotated rounds, R1 as first loads.
- Phase B: OFF vs AUTO at the winner, 4 rounds.
- MIP badge runs for time to MIP0.
- Exact PowerShell commands and the decision rule are in the doc, sections 4 and 5. A one-off ETW trace of the ≈215 s stall is the best next diagnostic.
