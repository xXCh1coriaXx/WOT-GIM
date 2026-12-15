# WOT G.I.M: the recurring 215-second stall (findings for Codex review)

Date: 2026-12-12. Repo: `D:\World of Tanks MOD\wot-unified-v1`, `main` at e8f4b17, with the earlier streaming work still uncommitted. **Nothing was committed, installed or launched, and no live trace was taken.** Streaming stays at loadrate 120 / precache OFF.

Tags: **[M]** measured from archived files, **[S]** static analysis, **[H]** hypothesis.

## Summary

1. **[M] The stall happens when an ally Pl44 Kolczatka (entity 543755985) re-enters the area of interest.**
   - That is replay clock 217.94 s (battle start + 185.6 s), about 561 m from the recorded player, 147.5 s after it left.
   - Its frame costs 22.7 ms median across 12 runs, and goes over 3 budgets in 12 of 12.
2. **[M] Almost every vehicle entering the area of interest costs a 2× to 3× frame.**
   - In 14 archived runs, 28 to 31 of 36 vehicle-enter events land on a frame over 2× budget within ±0.1 s. Randomly timed events reach about 6 (at most 9).
   - Two independent recordings from another session repeat it: 29 of 36 each, and the Kolczatka frame costs 24.0 and 21.9 ms.
   - The largest stall in the archive, 44.6 ms median, is **two** vehicles entering in the same tick at clock 289.14.
3. **[M] The cost sits on the CPU side.**
   - CPUBusy is about equal to FrameTime. GPUBusy stays normal (≈6 ms) while GPUTime stretches to 20 to 24 ms: the GPU idled inside the frame, waiting for work.
   - The cost doesn't grow when the vehicle is closer. Most enters happen at 400 to 565 m, the rank correlation with peak frame time is −0.25, and the stall itself was at 561 m.
   - It depends on the vehicle type: Ziqiang ≈17.8 ms, Kolczatka 17 to 23, LEOX 10 to 14, Kame ≈8.
   - The tanks that were in our 4K/8K packs then (LEOX, Felice) are **not** more expensive than stock tanks.
4. **Unresolved:** which work inside "vehicle enters" costs the time. Candidates are entity and appearance construction, Python, Scaleform markers, D3D11 resource creation, camouflage textures and render-thread sync. The archived ETW traces don't cover any enter event (§3). The next step is one synchronised PresentMon + WPR run on the same replay (§5).
5. **Streaming verdict:** the evidence argues against texture streaming as the main cost, but doesn't rule it out. Keep 120/OFF. Don't run the loadrate A/B before the trace says whether streaming work sits inside these frames.

## 1. Analyzer fixes (`textures/scripts/frametime_report.py`)

The regression tests were written first, and all four failed on the old code. The elapsed-time test failed with exactly the reported `60.0 != 80`.

| Issue | Fix | Tests |
|---|---|---|
| Elapsed time subtracted exclusions on top of a frame span that had already lost them. Overlaps were counted twice. | The window is now clipped to what the capture covers (`effective_window_s`). Exclusions are clipped, sorted and merged with `merge_ranges`, and their union is subtracted once. Frames count when `lo ≤ t ≤ hi` and outside every `[a, b)`. An empty window or nothing left after exclusions raises an error. | `test_elapsed_time_subtracts_the_union_of_clipped_exclusions_once`: leading 0–20 → 80 s, overlapping 10–30 + 20–40 → 70 s, adjacent, trailing, outside the window, unsorted, window clipped to the capture, rate per minute 1/(70/60), boundary rule |
| `compare` could compare different replay segments. | `segment_problem` checks every warm run against the first warm baseline run: time origin, requested window, coverage (starts late or ends early beyond 0.1 s) and normalised exclusions. A missing `end` is also flagged. A problem withholds the verdict and names the run. A baseline problem withholds every verdict. First loads are listed but never checked, and duplicate detection is kept. | `test_compare_withholds_verdicts_for_different_replay_segments`, `test_compare_withholds_runs_with_different_time_zeros` (previously this raised) |
| `verdict` used unreliable p99. | Only eligible warm runs count: valid, same segment, at least 3 per variant. If p99 is unreliable in either group, the result is "insufficient evidence". p99.9 is still gated, and its omission is now stated in the verdict. | `test_unreliable_p99_never_decides`, `test_cpu_and_display_reliability_are_judged_separately` (CPU "better", display "insufficient evidence" for the same runs) |

New report fields: `requested_window_s`, `coverage_s`, `effective_window_s`, merged `excluded_ranges_s`. Per variant: `segment_problems`, `p99_reliable`. `window_s` is gone.

### The archive recomputed from raw files

Output is in `scratch/rdna4_stall/`: `recomputed_cpu.{md,json}` and `recomputed_display.{md,json}`. The original archive and `scratch/rdna4_streaming/archive_compare.json` are untouched.

- Window 30 to 280 s from the first captured frame, CPUStartQPC at 10 MHz (checked against the sum of FrameTime), 165 FPS cap.
- **Percentiles and counts are unchanged in all 14 runs.**
- `duration_s` changed from 249.989–249.995 (the old span from first to last frame) to 250.000 (the window length).
- One rate changed in the third decimal: run 151749, over 2× per minute, 16.801 → 16.800.
- The archive has no exclusions, so the double-counting bug never affected the published numbers.
- Every archived label still has fewer than 3 warm runs, so `compare` gives no verdict. That is correct: the labels are different experiments, not repeat trials.

## 2. The event, run by run

Every run has exactly one frame over 3× budget (18.18 ms) between 214 and 216 s from its first frame. The full table, with ±5 neighbouring frames, is in `scratch/rdna4_stall/event_table.md`.

| Label | Run | t (s) | FrameTime | CPUBusy | CPUWait | GPUBusy | GPULatency | GPUTime | GPUWait |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| before | 150528 | 215.491 | 23.58 | 23.51 | 0.069 | 6.10 | 0.79 | 23.29 | 17.19 |
| before | 151206 | 215.526 | 20.87 | 20.81 | 0.063 | 6.11 | 1.19 | 20.21 | 14.10 |
| slow | 151749 | 215.496 | 24.49 | 24.44 | 0.058 | 6.09 | 1.77 | 23.15 | 17.06 |
| slow | 152333 | 215.250 | 22.02 | 21.96 | 0.055 | 6.37 | 0.94 | 21.65 | 15.28 |
| again | 152914 | 215.376 | 21.72 | 21.66 | 0.067 | 6.25 | 0.74 | 21.44 | 15.19 |
| again | 153500 | 215.559 | 24.29 | 24.23 | 0.052 | 6.22 | 0.78 | 24.02 | 17.80 |
| loop1-before | 162728 | 215.463 | 24.64 | 24.59 | 0.053 | 6.19 | 1.11 | 24.04 | 17.85 |
| loop1-before | 163315 | 215.524 | 21.48 | 21.43 | 0.048 | 6.03 | 0.69 | 21.26 | 15.23 |
| py-profile-tmp | 164220 | 215.271 | 21.25 | 21.19 | 0.056 | 6.21 | 0.91 | 20.87 | 14.66 |
| py-cprof-tmp | 164918 | 215.332 | 21.29 | 21.24 | 0.051 | 6.27 | 1.18 | 20.67 | 14.40 |
| tbb-pcore-cap-after | 193956 | 215.286 | 24.26 | 24.20 | 0.058 | 6.19 | 1.31 | 23.48 | 17.29 |
| tbb-pcore-cap-after | 194533 | 215.303 | 21.01 | 20.96 | 0.052 | 6.13 | 1.08 | 20.50 | 14.37 |
| rt-pcore-boost-after | 195945 | 215.253 | 24.22 | 24.15 | 0.065 | 5.98 | 0.89 | 23.66 | 17.69 |
| rt-pcore-boost-after | 200530 | 215.325 | 23.92 | 23.88 | 0.045 | 6.13 | 0.77 | 23.42 | 17.29 |

The 12 runs without `slow` match Codex's figures: t 215.253 to 215.559 s, FrameTime 20.87 to 24.64, CPUBusy 20.81 to 24.59, GPUBusy 5.98 to 6.27, GPULatency 0.69 to 1.31.

**Neighbouring frames, all runs:**
- Frame −1 is normal on the CPU side, but its DisplayedTime is 20 to 26 ms because it stays on screen through the stall.
- +1 takes 10.5 to 12 ms and +2 takes 7.6 to 9.5 ms: the excess is spread over 2 to 3 frames.
- From +3 onwards, GPULatency rises to 3 to 4 ms while the CPU catches up and queues work.
- GPUBusy stays at 5.5 to 6.4 ms throughout. **No GPU work moves into later frames**, and there is no sign of paging.

**Labels differ, and the event does not:** TBB and P-core scheduling experiments, Python profiler mods and the "slow" runs all show the same stall at the same moment, at 21 to 24.6 ms. The magnitude doesn't track any of those experiments.

## 3. Clock alignment and replay identity

### Replay [M]
- `C:\Users\ADMIN\Desktop\replay_last_battle.wotreplay` has sha256 `0299edce…fde7d`, matching `setup.replay_sha256` in every run's meta.json.
- Glacier (`115_sweden`), client `v.2.4.2.1 #1011`, 30 vehicles, battle duration 264 s.
- The replay in the earlier streaming protocol (`20261211_1428_…105_germany`) is a different battle with a different timeline.

### Build, proxy and mods in the archived runs [M]
- From meta.json: core mod 1,967,652 bytes (2026-12-10, enthusiast **120/OFF** at commit 06745f2), proxy sha `cce5638b…`, AtlasScale 3, MaxFrameLatency 1, RivaTuner at 165.
- Mods: attachments and camos packs, plus 8 tank packs (amx29_belier, centurion, cruiser_iv, ds_pzlnz, e50m, felice, fv4602, leox).
- The `py-*` runs also loaded `zzz_py_sampler_tmp` and `zzz_py_cprof_tmp`. No output from those profilers was archived.

### Clocks [M] [S]
| Clock | Source | Origin |
|---|---|---|
| PresentMon `CPUStartQPC` | QPC, 10 MHz (checked against the sum of FrameTime) | PresentMon was started by WoT Perf when it saw the bridge's `countdown` state (WoT Perf `record.rs`: `Event::Countdown => self.prepare()`) |
| WoT Perf battle start | `qpc_at(bridge.time)`: the game's wall clock converted to QPC (`replay/bridge.rs`) | not saved in meta.json |
| Deep traces | QPC, `deep_traces_at_seconds` relative to that battle start | 33.2, 119.5, 205.8 s, each lasting 20 s |
| Replay packet clock | the `.wotreplay` stream (decoded offline, see below) | countdown at 2.3 s, battle at 32.3 s (matching the bridge's `replay_time` 32.33–32.58), end at 296.7 s |

**How capture time and replay clock were lined up:** per run, an offset was found that maximises the coincidence of vehicle-enter packets with frames over 2× budget.
- Result: **2.46 to 2.78 s** (capture t = clock − offset), with 28 to 31 of 36 events hit against a random-time null of about 6 (`enter_alignment_per_run.txt`, `enter_offsets.json`).
- This agrees with two independent constraints:
  - The countdown starts at clock 2.3 s, plus PresentMon's start-up lag.
  - The capture lasts 294.4 s and ends when WoT Perf closes the game after the battle ends at clock 296.7.
- **Uncertainty:** about ±0.15 s between runs. The 215 s frame lies within ±0.1 s of the Kolczatka packet in every run.
- The deep-trace overhead gives a coarser estimate: battle start at capture ≈31 to 34.5 s (`trace_alignment.txt`). Its ±2 s is consistent, but it's biased by trace start-up time.

**The archived ETW does not cover the event:**
- The stall is at battle + ≈183 s. Deep trace 2 covers battle + 119.5 to 139.5 s, and trace 3 starts at battle + 205.8 s.
- The checkpoint 0 WPR trace (`baseline_002753.etl`, 30 s, started by hand, a different process) has no saved alignment.
- `threads.csv` in the checkpoint 0 recordings has 0.1 s samples with 15.6 ms CPU resolution. At the stall, several TBB workers and the busiest thread rise by one quantum, which is inside quantisation noise (`checkpoint0_threads.txt`). **It can't attribute the stall.**

### Replay decoding (offline, the user's own file)
- Blowfish ECB (the published replay key) and zlib, in a pure-Python implementation that passed the standard Blowfish test vector. Kept in the scratchpad, not in the repo.
- The stream parses cleanly: 84,838 packets ending exactly at the end of the data.
- Packet types are inferred from consistency, not documentation:
  - type 5 = entity enters AoI (first u32 is a vehicle ID from the header)
  - type 4 = leaves (4-byte payload)
  - type 10 = position (x, y, z floats at byte 8)
  - types 22/23 = arena period
- **These inferences are the weakest link.** The statistics back them: other packet types show no association with stalls.

## 4. Causes, ranked by evidence

| # | Hypothesis | Supporting | Against | Status |
|---|---|---|---|---|
| 1 | **Creating a vehicle on the client when it enters the AoI costs 8 to 23 ms of CPU-side frame time** | 28 to 31 of 36 enters hit in 14 runs, plus 2 independent runs. The double enter costs 44.6 ms. The cost depends on the vehicle type. CPUBusy ≈ FrameTime, and the GPU idles inside the frame | 5 to 8 enters per run have no spike (`enter_events.md`) | **Strongly supported [M]** |
| 1a | ...the work is entity and appearance construction on the main thread (Python `CompoundAppearance` / `model_assembler` / components) | The client caches appearances in the background at load (`appearance_cache.pyc` identifiers: `_cacheAllVehicles`, `loadResourceListBG`), so construction is what's left at enter time. Cost tracks the vehicle type | Identifiers only, no decompiled code | [H] |
| 1b | ...Scaleform vehicle marker, minimap or player panel updates (render-thread sync) | Deep traces show the main thread waiting on the render thread: 0.85 ms per frame on average, **2.6 ms in slow frames**, with the render thread in Scaleform | Never seen at an enter event | [H] |
| 1c | ...D3D11 resource creation or texture streaming for the new model | A new model must get its buffers and some texture mips | Cost doesn't depend on distance (400 to 565 m, where LOD and mips are small). The packed tanks aren't costlier. The main thread spent ≈0.02% of traced time in streaming code and 0 ms in disk waits (traces outside the event) | **Weakened, not excluded** |
| 1d | ...camouflage or attachment textures applied at construction (our camos and attachments packs were loaded) | Camouflage is applied when the appearance is built (`vehicle_systems/camouflages.pyc`) | No per-vehicle outfit data was checked | [H], testable |
| 2 | Extra work in the same tick adds to the Kolczatka entry (22.7 ms against 17.0 for the first Kolczatka entry) | 122 non-position packets in ±0.2 s against 49 to 86 at other enters. Property updates for the T-54S and T30 in the same tick | Packet semantics unknown | [H] |
| 3 | GPU stall, video memory paging or eviction | none | GPUBusy is normal, the GPU idles inside the frame, and no GPU work is displaced | **Contradicted [M]** |
| 4 | Tracing or profiling artefact | none | The stall is outside every deep-trace window, has the same size in runs with and without profiler mods, and also appears in the checkpoint 0 recordings (no deep traces) | **Contradicted [M]** |
| 5 | Disk reads on the main thread | none at the event | Main-thread disk wait was 0.000 ms in the traces, but those don't cover enters. Vehicle resources are background-loaded at arena load [S] | Unlikely, unverified |

## 5. Next measurement: one synchronised PresentMon + WPR run (user, admin)

The tools were checked on this PC:
- `wpr.exe`, `tracerpt.exe` and `logman.exe` are present.
- WPR profiles available: GeneralProfile, CPU, GPU, DiskIO, FileIO, VirtualAllocation.
- Not installed: xperf and WPA.
- PresentMon 2.6.1 (signed, sha256 `809c3396…`) is in `wot-perf-2026-12-10.zip`.
- .NET 8, 9 and 10 runtimes are installed for the archived TraceEvent analyser (`perf_captures/checkpoint0_20261210/etl-analysis/`).
- This session isn't elevated, so the user must run the steps.

**Target:** the same replay (sha `0299edce…`) and the same client build (`v.2.4.2.1 #1011`).
- Kolczatka enter at clock 217.94 (battle timer ≈ **11:54**).
- Double enter at clock 289.14 (timer ≈ **10:43**, after the player dies, under the post-mortem camera).
- If the client updates and the replay won't play, first set up a repeatable enter event on an available replay with the same enter-event fit (`scratch/rdna4_stall` scripts), using PresentMon only. Never match by elapsed time alone.

**Clock:** WPR records ETW timestamps in QPC by default, and PresentMon `--qpc_time` writes `CPUStartQPC` on the same clock, so no conversion is needed. The replay timeline is tied to both through the enter-event fit. As a cross-check, run `PresentMon --etl_file` on the WPR file: the GPU profile records DxgKrnl present events, so frames can be rebuilt from the same file.

Steps, in one admin PowerShell window with the game closed:

```powershell
$out = "D:\World of Tanks MOD\wot-unified-v1\scratch\rdna4_stall\live1"
New-Item -ItemType Directory -Force $out | Out-Null
wpr -status   # must say no recording is in progress
```

1. Start the replay normally and leave it at 1×. Don't touch the camera.
2. When the battle timer shows **12:15**, start both recorders (about 100 s, which covers 11:54 and 10:43):
   ```powershell
   $pm = Start-Process "D:\World of Tanks MOD\wot-unified-v1\tools\presentmon\PresentMon.exe" -PassThru -ArgumentList "--process_name WorldOfTanks.exe --output_file `"$out\frames.csv`" --qpc_time --timed 100 --terminate_after_timed --no_console_stats"
   wpr -start GeneralProfile -start GPU -filemode -instancename WotGimStall
   ```
3. When the timer shows **10:35**, or after PresentMon exits by itself:
   ```powershell
   wpr -stop "$out\stall.etl" -instancename WotGimStall
   tracerpt "$out\stall.etl" -summary "$out\summary.txt" -o "$out\events.xml" -of XML -lr
   Select-String -Path "$out\summary.txt" -Pattern "Lost|Buffers"
   ```
   **Check for missing events:** lost events or lost buffers must be 0. Otherwise repeat with the CPU profile only.
4. **Cleanup:**
   - `wpr -status` must show nothing running. If a run aborted, use `wpr -cancel -instancename WotGimStall`.
   - Exit the game.
   - Delete `events.xml` after checking, since it is large.
   - Nothing stays installed or running.
5. **Overhead:** CPU sampling plus context switches with stacks costs roughly 0.2 ms per frame (WoT Perf measured 0.226 ms) and will add a little to the stall. Record one more PresentMon-only run (step 2 without `wpr`) for the same segment and compare the two enter frames. That gives the trace's effect on the event itself.

**Analysis (offline, agent):**
- Fit the enter-event offset on `frames.csv`, take the stall frame's QPC range `[CPUStartQPC, +FrameTime]`, and compare it with ±10 normal frames and the same moment in the PresentMon-only run.
- In the ETL, for that range:
  - main-thread CPU samples by module and function (`worldoftanks`, `python27`, Scaleform, `d3d11` / `amdxx`)
  - main-thread context switches and readying thread (waiting vs working, and who wakes it)
  - render-thread and loader-thread activity
  - FileIO / DiskIO reads, especially vehicle, camouflage and attachment files
  - DxgKrnl allocation, residency and paging events
  - `CreateTexture2D` / `CreateBuffer` call stacks
- That decides between 1a, 1b, 1c and 1d.

## 6. What to optimise

- **No default changes.** Keep loadrate 120 / precache OFF and texture chain A. No capture supports a different setting.
- **Run the loadrate A/B (120 / 90 / 60, then OFF against AUTO) only if the trace puts streaming or texture creation inside enter frames (1c or 1d).** Use the protocol in `textures/docs/STREAMING_FRAME_PACING.md`, now with fixed analyzer windows. Judge the enter-frame spikes separately from full-window p99, p99.9 and the rates over 2× and 3×. Check pop-in, time to MIP0 on several vehicles, and load time.
- **If 1d (camouflage textures) shows up, the smallest reversible test is one PresentMon-only A/B with the camos pack removed for the same replay.** That needs the user's go-ahead, because it changes installed mods.
- **If 1a or 1b is confirmed, the cost is in the game's own code.** No texture or streaming setting addresses it, and the honest recommendation is to leave settings alone.

## 7. Changed files (uncommitted)

- `textures/scripts/frametime_report.py`: `merge_ranges`, corrected `summarize`, `segment_problem`, rewritten `compare` and `verdict`, report fields.
- `tests/test_frametime_report.py`: 4 new regression tests, 3 updated for the new behaviour (17 in total).
- `textures/docs/STREAMING_FRAME_PACING.md`: analyzer semantics and the stall result.
- Scratch outputs only: `scratch/rdna4_stall/`. Decoder and packet cache in the session scratchpad.

## Verification

- `python -m unittest tests.test_frametime_report tests.test_streaming_variant`: 22 OK.
- `git diff --check` (new files included): clean.
- YAGNI pass: no unused imports or functions. The replay decoder stays out of the repo, because only this investigation needs it.
