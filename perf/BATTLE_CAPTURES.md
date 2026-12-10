# Battle recordings

Record a whole battle and find out what held the frame rate back: CPU, GPU, loading, a cap or another program. To look at what one frame draws, use [frame captures](../shadows/docs/TRACE_CAPTURES.md) (F10) instead.

It runs outside the game. It doesn't inject anything or read the game's memory. Nothing is recorded until you press the key, and nothing is uploaded.

## Record a battle

1. In WOT G.I.M, open **Performance** and click **Turn on F11**. Leave the app open.
2. Start the game as usual and join a battle.
3. Press **F11** when the battle begins. **Two rising beeps** mean it's recording.
4. Play for at least 3 minutes. A full battle is better.
5. Press **F11** again. **Three falling beeps** mean it stopped. The report shows up in the **Performance** tab a few seconds later.

One low tone means it didn't start, and the tab says why. Recording also stops by itself when the game closes or after 25 minutes. F11 again starts a new recording.

While it's on, F11 does nothing in other programs. Turn it off when you're done. If you close the app during a recording, the recording is still saved.

**Without the app:** double-click `perf\Record_Battle.bat` and leave the window open. To use another key, run `perf\Record_Battle.bat --hotkey CTRL+F11`. F10 isn't allowed, because the graphics capture uses it. The game itself uses F1 to F9.

For a fair test, don't press F10 during the recording: the graphics capture freezes the game.

## Give it to an agent

Recordings go to `perf_captures\battle_<date>_<time>\` in your storage folder (`E:\WoT MOD CACHE AND SHIT\` on the main PC), a few MB each. Click **Copy Path** in the tab, give the agent that folder path and say what you felt, for example "it stuttered when I zoomed in, about two minutes in".

| File | What's inside |
|---|---|
| `report.md` | The short version. Start here. |
| `summary.json` | The same numbers for a script, the 100 worst spikes, and all settings |
| `frames.csv.gz` | Every frame, from PresentMon |
| `system.csv.gz` | Every 0.1 s: CPU, each core, the game's reads and page-ins, RAM, disks |
| `threads.csv.gz` | Every 0.1 s: CPU time of each game thread |
| `processes.csv.gz` | Every 0.1 s: other programs that did something |
| `gpu.csv.gz` | Every 0.5 s: GPU load and VRAM |
| `meta.json` | Game version, graphics settings, proxy and G.I.M settings, mods, hardware |
| `presentmon.log` | Messages from PresentMon |

All times are `qpc`, the same Windows clock. Divide by `qpc_frequency` in `meta.json` to get seconds. Each sample row covers the time **before** its `qpc`.

Programs are saved by name and resource use only, never command lines or window titles. Account data in the game's `preferences.xml` is left out.

To make the report again:

```powershell
python -B perf\analyze_battle.py <recording folder>
```

## Read the report

**What limited the frame rate**

| Limit | Meaning |
|---|---|
| GPU | The GPU was busy for 85% of the frame or more |
| RivaTuner's FPS cap | The frame took as long as the cap allows |
| CPU side | The game was busy before it handed over the frame. The report says if a thread was really working or only waiting. |
| Taking turns | CPU and GPU each worked part of the frame and barely overlapped |
| Waiting in Present | Both had time to spare: V-sync, a cap or the frame queue |

**1% low** is the average FPS of the slowest 1% of frames. **Uneven frames** took at least half longer or shorter than the one before, which you feel as microstutter. A **spike** took twice as long as the frames around it, and at least 4 ms more.

**Easy mistakes**

- A spike's cause is the most likely one, not proof. "Loading" means the game read much more than usual within the same 0.1 s. Check the line that compares loading during spikes with loading all the time.
- RivaTuner and similar limiters wait **inside** the game, so PresentMon counts that as CPU work. The report knows RivaTuner's cap, but not a cap in the AMD driver.
- Windows counts CPU time in steps of about 16 ms. One CPU spike under 50 ms can't be split into computing and waiting, so the report judges them together when there are at least 20.
- "Flat out" needs one thread at 90% for a second. Threads have numbers, not names: names would need access to the game.
- PresentMon lists GPU work on the row of the frame that asked for it, while the next row does the waiting. `align_gpu()` corrects that. Do the same if you read `frames.csv.gz` yourself.
- AMD frame generation isn't detected reliably. Note if it was on.

## Compare two settings

One recording shows where the limit is. It can't prove that a setting caused it, such as `MaxFrameLatency`, the shadow atlas or Detailed Ground Relief. For that:

1. Pick one saved replay, so both runs show the same scenes.
2. Record the same stretch with the setting on, then off. Restart the game in between and change nothing else.
3. Do each at least twice. If two runs with the same setting differ as much as on and off do, there's no answer yet.

For this checkpoint, keep RTSS, V-sync and display settings unchanged. The table shows whether the replay improved under the same setup; a shared cap can hide extra headroom above the cap.

For a numeric comparison, run:

```powershell
python -B perf\compare_captures.py <A folder> <B folder> --dir-a2 <second A folder>
```

`--dir-a2` and `--dir-b2` can each be repeated; the table compares the mean of each side. The long-frame GPU split follows the baseline threshold: `GPUBusy > 6.06 ms` versus at or below 6.06 ms. The latter includes CPU work **and** waits, so it does not by itself prove a CPU bottleneck. `Game page faults` sums the capture's process page-fault counter; it is not a hard-fault-only count.

## ETW exports

`parse_etw.py` reads WPA table exports saved as CSV, for example:

```powershell
python -B perf\parse_etw.py <WPA CSV folder> --main-thread 4744
```

Export **Computation > CPU Usage (Precise)** for main-thread waits and readying stacks, **CSwitch** data for worker context-switch stacks, and **Memory** page-fault or VirtualAlloc tables for memory stacks. Use the thread ID from the battle summary and keep the game process column in each export so unrelated OS activity is excluded. The output names the source weight column and, when timestamp data exists, reports the peak one-second bucket. Memory burst stacks are ranked by that peak; other stacks are ranked by total weight.

`xperf -i trace.etl -a dumper` writes variable event text and may emit stack fragments on separate lines, even if the output filename ends in `.csv`; that raw dumper format is not a flat table and this parser does not read it. Export WPA tables to CSV instead. A `GeneralProfile` trace includes CSwitch, ReadyThread, SampledProfile and HardFault events, but it does not provide VirtualAlloc or general soft-page-fault stack attribution. Add suitable VirtualAllocation/Memory tracing when those stacks are required; ReferenceSet can collect page-access events but may add overhead and does not guarantee per-event soft-fault stacks.

In WOT G.I.M's **Performance → Replay & Trace** panel, choose a client replay or browse to a `.wotreplay` file, then open it for an F10 `dynamic_shadows #18` capture. The panel also starts a confirmed 30-second WPR recording with a countdown and lists saved F10/WPR artifacts. Use its comparison controls for two F11 recordings or two compatible F10 captures; F10 comparisons check pre-draw target inputs before reporting post-draw pixel deltas.

When staged cores are available, the panel offers a session-only **Replay core** selector: **Current build** (default), **Checkpoint baseline (36 taps)**, or the backend-labeled candidate. Staged choices restore the previously installed core when the replay closes. Compare using the same scene and baseline display settings; the panel keeps its launch buttons disabled while a staged replay is active.

**Run Replay Benchmark** uses the applied G.I.M. core with dynamic shadows and builds two temporary copies for the comparison. The copies differ only in the tested shadow shader. It copies the selected replay into a results folder, then compares paused baseline and candidate F10 captures. If the image check passes, it records two full combat runs per build. The replay clock marks the combat window so loading and end screens stay outside the results. The report shows the pixel check, four-run frametime comparison and verdict. G.I.M. restores the previous core and proxy files when the replay closes, and requests closure only for replay instances the job launched. Optional WPR runs separately and may require Windows administrator approval. Use **Cancel** to stop the job and finish restoring the previous files.

In the GUI, the selected replay and WPR choice remain set after an error or cancellation. A new attempt clears the active recovery message and shows the previous result separately; use **Retry Benchmark** after an error or cancellation. No separate Apply & Sync is needed.

## What it costs

Measured on the main PC with a test program, 10 pairs of runs with and without recording:

| Test | Average FPS | 1% low |
|---|---:|---:|
| CPU-limited, 84 FPS | −0.2% | No measurable change |
| 880 FPS (extreme) | −0.6% | −5% |

It hasn't been measured in the game.

## How it works

`record_battle.py` starts [PresentMon](https://github.com/GameTechDev/PresentMon) for frame times and samples Windows' own counters (`winstats.py`). `analyze_battle.py` writes the report.

It needs PresentMon 2.x and looks in this order: the `WOT_GIM_PRESENTMON` variable, `tools\presentmon\`, then the copy that comes with RivaTuner. Admin rights aren't needed if your account is in Windows' Performance Log Users group. It already is on the main PC.

It was checked with a test program that stalls on purpose in known ways. The analyser found every stall and named the right cause, or, for stalls under 50 ms, the right cause for the group. `tests/test_battle_capture.py` covers the analysis with made-up data.

**If the report can't explain something**, Windows Performance Recorder shows exactly which thread waited for what. It needs admin, makes files of several GB and slows the game more, so keep it to about 30 seconds: `wpr -start GeneralProfile -filemode`, then `wpr -stop trace.etl`.
