# WOT G.I.M — Investigate the recurring 215-second frame stall

## Brief for Claude Opus 5.5 Medium

Work in `D:\World of Tanks MOD\wot-unified-v1`. Read `AGENTS.md`, check Git status and preserve existing changes. Target the Radeon RX 9070 XT at the recorded 165 FPS cap. The priority is fewer long frames in combat while preserving full texture detail. Longer initial loading is acceptable.

**First fix the offline analyzer. Then determine what evidence can identify the recurring stall.** Keep loadrate 120 and precache OFF. No available capture establishes a better streaming configuration.

## What Codex verified

Start with `textures/docs/STREAMING_FRAME_PACING.md`, `scratch/rdna4_streaming/archive_manifest.csv` and the original PresentMon CSVs referenced by that manifest. Use `scratch/rdna4_streaming/archive_compare.json` as a cross-check.

The archive contains 14 runs of the same replay on an older build. The figures below exclude the two runs labelled `slow`. The remaining run labels include profiling and scheduling experiments. Preserve those labels and check the differences before treating them as repeat trials. No archived run establishes the effect of 90, 60 or AUTO.

The analysis window was 30–280 seconds **from the first captured frame**. Convert the archived CPUStartQPC deltas using the verified 10 MHz frequency. At 165 FPS, a frame has 6.06 ms and three frame budgets equal 18.18 ms.

| Measurement across 12 runs | Observed range |
|---|---:|
| P99 frame time | 7.81–8.09 ms |
| P99.9 frame time | 13.11–13.88 ms |
| Frames over three budgets between 214 and 216 seconds | Exactly one in each run |
| Timestamp of that frame | 215.253–215.559 s |
| FrameTime | 20.87–24.64 ms |
| CPUBusy | 20.81–24.59 ms |
| GPUBusy | 5.98–6.27 ms |
| GPULatency | 0.69–1.31 ms |

The spike appears in the CPU-side interval. PresentMon alone cannot identify the responsible thread, distinguish computation from a synchronization wait, or exclude streaming, driver work or paging. The archived ETW windows lack a confirmed alignment to this frame. Treat all proposed causes as hypotheses.

## 1. Fix and test the offline analyzer

Edit `textures/scripts/frametime_report.py` and `tests/test_frametime_report.py`. Update the streaming notes to match. Add regression tests before changing behavior.

1. **Correct elapsed time.** In `summarize`, intersect the requested window with capture coverage. Clip, sort and merge exclusions, then subtract their union once. Apply consistent boundary rules to frame selection. Reject empty or zero-duration windows. Test leading, trailing, overlapping, adjacent and out-of-window exclusions. For a capture spanning 0–100 s, excluding 0–20 must leave 80 s. Excluding 10–30 and 20–40 must leave 70 s. Both currently report 60 s. Verify the resulting rates per minute as well.
2. **Prevent comparisons of different replay segments.** In `compare`, check time origin, requested windows, effective coverage and normalized exclusions across warm runs. Allow normal frame-boundary jitter. Withhold a verdict and explain why when a capture ends early or a different segment is selected. Keep first loads separate and preserve duplicate detection.
3. **Respect sample reliability.** In `verdict`, use the existing P99 reliability flag for both groups, just as P99.9 is gated. A short run must never win on an unreliable percentile. Require at least three eligible warm runs per variant. Explain omitted metrics and return insufficient evidence when the remaining data cannot support a decision. Test CPU and display intervals separately.

Recompute the archived summary from raw inputs into a new scratch directory. Explain any numerical changes. Produce a per-run table containing the label, timestamp and FrameTime, CPUBusy, CPUWait, GPUBusy and GPULatency. Check nearby frames for displaced GPU work. Keep the original archive intact.

## 2. Establish what happened at the stall

Find the exact archived replay and confirm its hash if available. Check which build, proxy, mods and profiling settings were active. The newer replay in the streaming protocol may have a different timeline. Never assume that 215 s from capture start equals 215 s from battle start.

Look for a trustworthy clock alignment between PresentMon, the game log and archived ETW traces. Document the clock source, origin, conversion and alignment uncertainty. If a trace covers the event, compare the affected frame with nearby normal frames and the same replay moment in other runs.

Follow the delayed thread and its dependencies. Check main-thread execution, render-thread waits, worker activity, vehicle creation, Python and Scaleform, D3D11 resource creation and uploads, disk reads, scheduling delays and video-memory residency events. Distinguish a thread waiting for work from the thread causing the delay. Identify the strongest supporting and contradicting evidence for each plausible cause.

If existing traces cannot identify the cause, prepare one short synchronized PresentMon and ETW capture protocol for the user. Verify locally available tools and providers before giving commands. Include prerequisites, a common clock or alignment marker, capture start and stop, output paths, cleanup and a check for missing events. Account for tracing overhead. If the original replay cannot be reproduced, first establish a repeatable event on the available replay. Do not claim a match based on elapsed time alone.

## 3. Decide what to optimize

Prioritize the smallest reversible change supported by the trace. If streaming remains plausible, compare 120, 90 and 60 with precache OFF using chain A. Rotate the order, separate first loads and collect at least three warm runs per variant. Then compare OFF with stock AUTO at the best supported rate. Keep 120 if inconclusive.

Hold the replay, camera path, FPS cap, driver settings, resolution, textures and other mods fixed. Compare the recurring spike separately from full-window P99, P99.9 and rates above two and three frame budgets. Check for pop-in, delayed detail and MIP0 access on multiple vehicles. Record load-time tradeoffs. Recommend a default change only if benefits exceed run-to-run variation without poorer visuals or worse tail latency.

## Scope and deliverables

Keep this pass offline. No game launch, live tracing, installation, production changes, driver edits, cache clearing, texture regeneration, persistent monitoring, commits or pushes. Leave AA, TAA, FSR, AF, shaders and the proxy unchanged. Use temporary WOT_GAME_DIR and WOT_GIM_DATA_DIR for tests.

Return the analyzer fixes, regression tests, archived event table, evidence-ranked findings, and the next measurement or optimization justified by the data. Clearly mark unresolved questions. Run the affected tests, perform a YAGNI pass and run `git diff --check`. Save the findings in Markdown for Codex review.
