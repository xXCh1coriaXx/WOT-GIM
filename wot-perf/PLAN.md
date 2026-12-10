# WoT Perf: plan

A small Rust app that records World of Tanks during a replay and writes a report an AI agent (Gemini) can act on. One click for you, one command for the agent.

Status: phases 0 to 3 and 6 are done. Phase 4 is built and tested, and the user runs its trial with Gemini. Written 2026-12-10.

## Decisions made

| Topic | Decision |
|---|---|
| Automation | One-click replay run |
| What Gemini may change | Our D3D11 proxy and shaders, game scripts and mods, game EXE patches. Not settings. |
| Gemini access | Report folder plus command line |
| Rights and tools | The app runs as admin. Rust with the GNU toolchain, no Visual Studio. |

## Why the current one isn't enough

It measures *when* frames were slow, but not *which code* made them slow. In `battle_20261209_233518`, 86 of 113 spikes ended up as "CPU side took longer (too short to tell computing from waiting)". An agent can't fix that.

The one-off deep trace in `checkpoint0_20261210` did answer it, for example:

- The two heaviest stacks on the main thread were RivaTuner's FPS limiter spinning: 6,082 of 28,851 samples (21%). Windows counts this as CPU work, so it makes the main thread look busier than the game makes it.
- The main thread was off the CPU for 2,733 ms in the 30-second trace. Most of that was waiting on two paths in the game's own code, at `worldoftanks+0x2a248ff` and `worldoftanks+0x2acb5d1`.
- Other game threads switched out about 4 million times, mostly inside the TBB threading library.

That took WPR, a 1.6 GB file, a hand-written C# script and manual steps. The new app does this on every run.

## What one run does

1. Check that the game is closed and the replay matches the game version.
2. Add one temporary mod, `zzz_wotperf_bridge.wotmod`, and start the replay.
3. The bridge reports the replay clock: loaded, combat started, time now.
4. Record the whole battle, from battle start (when the countdown ends) until the last few seconds of the replay. Frame times and light counters run throughout. The app records to the end and then drops the last 5 seconds, so it also works when a replay ends early.
5. Take three 20-second deep traces, near the start, middle and end of the battle. The replay's length sets the times, so every run of the same replay traces the same moments. Deep tracing slows the game, so those seconds are left out of the FPS numbers.
6. Close the game, remove the bridge, analyze, and write the report.

The bridge is a separate file, so the installed G.I.M. core is never swapped. That swap is what stopped today's benchmark ("The installed core differs from both checkpoint builds").

## What the agent gets

```
runs\<date>_<time>_<label>\
  report.md        one page: the verdict and the top findings. Read this first.
  findings.json    the same findings for scripts
  stacks.json      merged call stacks, for drill-down
  frames.csv       every frame
  meta.json        versions, file hashes, settings, mods
```

Raw traces are deleted after analysis unless `--keep-trace` is used.

Each finding has:

- **Cost:** ms per frame on average, and in slow frames only.
- **Type:** computing, waiting on a lock, waiting for a worker thread, waiting for the GPU, disk, or memory.
- **Who woke it:** for waits, the thread and code that ended the wait.
- **Where:** module, function start address, class name when known, and the main callers.
- **Who owns it:** `proxy`, `script or mod`, `game exe`, or `not fixable here` (driver, Windows, RivaTuner). Only the first three are ranked as work for Gemini.
- **Evidence strength:** sample count, and how many of the three deep traces it showed up in.

The report always separates **game work per frame** from **limiter time**, so RivaTuner's 165 FPS cap can stay on.

### How code gets a name

| Code | Name comes from |
|---|---|
| Our proxy | `d3d11.pdb`, which the build already makes. It is used only if it matches the loaded DLL. |
| Windows | Microsoft's public symbols, downloaded once. Only Windows file names and IDs are sent. |
| Game EXE | No public symbols. The EXE does contain 212,237 function boundaries and about 27,000 class names, so many virtual functions can be shown as `ClassName::vfunc_12`. The rest are shown as `exe+0x35b7a6`. |
| Game scripts | The time in Python as a whole is known, because the game ships `python27.dll`. Names of single script functions are experimental, see phase 5. |

## Commands

```
wotperf record --label before        run the replay, print the report path
wotperf record --runs 2 --label x    repeat for a fair comparison
wotperf compare before after         did it help?
wotperf show <run> --function X      callers, callees and wakers of one function
wotperf status | cancel
```

- Output is JSON with `--json`. Exit codes tell success, failure and "no clear answer" apart.
- The app window has the admin rights and stays open. The command line sends it requests, so Gemini doesn't need admin rights.
- The app accepts only these commands, from the same Windows user, and only replays you have picked.
- `AGENT_GUIDE.md` ships beside the app: how to read a report, what may be changed, and the loop below.

### Gemini's loop

1. `record --runs 2 --label before`
2. Pick the top finding that it may change, and make **one** change.
3. `record --runs 2 --label after`
4. `compare`. Keep the change only if the verdict is "better", otherwise undo it.

`compare` says better, worse or **no clear answer**. It needs at least two runs per side, and the ranges must not overlap. It refuses to compare different replays or game versions, and lists every other difference between the two sides.

## The window

One screen:

- Replay file, with Browse
- **Record** and **Cancel**
- Current step and progress
- List of runs, with Open report, Copy path, and Compare for two selected runs

No charts, themes or settings pages.

## How it's built

One `wotperf.exe` for both the window and the commands.

| Part | Job |
|---|---|
| `etw` | Starts the Windows trace and reads it: context switches, wake-ups, CPU samples, call stacks, thread names, disk |
| `frames` | Runs PresentMon for frame and GPU times. Not rewritten, because it is proven. |
| `symbols` | Names for proxy, Windows and game code |
| `replay` | Starts and closes the game, installs and removes the bridge |
| `analyze` | Links stacks to frames, finds bottlenecks, compares runs |
| `app` | Window, command line, and the link between them |

Main libraries: `windows` (Windows APIs), `eframe` (window), `clap` (commands), `serde` (JSON). The small in-game bridge stays in Python because the game requires it.

## Phases

Each phase ends with a check. If it fails, we stop and rethink.

**0. Prove the risky parts (first, small)**
- Install Rust, then build an empty window with the GNU toolchain.
- Record 20 seconds with stacks from our own Windows trace. Measure file size, lost events and slowdown.
- *Done when:* no lost events, and stacks reach into `WorldOfTanks.exe`.
- *Results so far (2026-12-10):*
  - Rust 1.100 GNU works, with two fixes in `.cargo\config.toml` and `build.py`: imports come from Zig's `dlltool` and linking uses Rust's own LLD. With the default linker the EXE builds but crashes at start.
  - The reader matches the old analysis of `baseline_002753.etl`: 28,851 samples, 2,732.8 ms off the CPU, 2,257.6 ms blocked. It takes about 40 seconds for that 1.6 GB file.
  - Our own 20-second trace of the stall test program: 80 MB, no lost events, and each stall's time within about 3% of the truth. Normal frames took about 2% longer while tracing.
  - 20-second trace of the real game during a replay: 421 MB, no lost events, analyzed in 4 seconds. Stacks reach into `WorldOfTanks.exe`, and 97% of CPU samples have one.
  - Cost in the game: 161.9 FPS while tracing, against 164.2 before and 164.8 after. 95% of frames took 6.98 ms or less, against 6.14 ms before. RivaTuner's 165 FPS cap was on, so the real cost may be higher.

**1. Trace analysis**
- Read trace files, build stacks, name functions, classify waits.
- *Done when:* it reads the saved `baseline_002753.etl` and matches the known results: 28,851 main-thread samples and 2,732.8 ms off the CPU, within 1%. A test program with deliberate stalls must also get the right function names and causes.
- *Results (2026-12-10):*
  - The old trace still matches. All four planted stalls get the right function, cause and waking thread, with times within 3% of the truth.
  - Names: our proxy from its PDB, Windows from Microsoft's symbols, and 51,090 virtual functions in the game EXE by class. A function that can't be named reliably shows its start address.
  - A file that changed after the trace gets no names, instead of wrong ones.
  - For waits on another game thread, the analysis also shows what that thread was doing meanwhile.
  - Time is split into computing, limiter, TBB, each kind of wait, and the cost of the trace itself (about 3% of the main thread).
  - Try it: `wotperf summary <trace.etl> WorldOfTanks.exe`

**2. Replay runner**
- Bridge mod, start and stop, cleanup after a crash or cancel.
- *Done when:* three runs in a row finish unattended, and the `mods` folder is identical afterwards, including after a cancel and a killed app.
- *Results (2026-12-10), in the real game with a 264-second battle:*
  - Three full replays in a row finished unattended. Each took about 5.5 minutes: 57 s loading (including the countdown), 264 to 265 s of battle, 4 s closing.
  - The `mods` folder was identical (SHA-256 and file times) after each one, after a cancel, and after a killed app once wotperf had started again.
  - Runs use windowed fullscreen through the game's own `-borderless 1` option. The game saves that as the user's setting, so wotperf notes the old values and puts them back, also after a killed app.
  - The game's Python has no working `ctypes`. The bridge uses plain Python only: it adds lines to `bridge.jsonl` with the wall clock, which wotperf converts to the trace clock.
  - Started by an elevated wotperf, the game gets normal rights. Tested with the fake game only.
  - Try it: `wotperf replay <file.wotreplay>`
  - In two of the five runs the game was not the window in front. Phase 3 now brings it to the front and checks it.

**3. Report and compare**
- *Done when:* two unchanged runs compare as "no clear answer", and a deliberate 1 ms delay in a test build of the proxy is found, named and reported as "worse".
- *Results (2026-12-10), six runs of the same 264-second battle in the real game:*
  - Two unchanged pairs, 20 minutes apart: "no clear answer". Work per frame was 4.82 and 4.80 ms, then 4.78 and 4.78 ms.
  - A test proxy with a planted delay: "worse", with `ProxyContext::Map` at the top of the changed functions. That is where the delay was. Going back to the normal proxy: "better".
  - Average frame time rose by only 0.45 ms, because RivaTuner's cap hid part of the delay. That is why work per frame is the main number.
  - Sizes are approximate. The delay cost the render thread 1.09 ms per frame, but work per frame rose by 1.7 ms. It isn't work hidden behind the FPS cap, that was checked. The likely reason is tracing overhead on waits, which more than doubled in number. The report and the comparison say so.
  - A change in work per frame counts from 3% (about 0.15 ms). It was 2% at first, but unchanged runs 80 minutes apart drifted by 1.8%. Smaller improvements come out as "no clear answer".
  - All six runs had the game in front the whole time, with no lost trace events. A run where it isn't in front at least 98% of the time is marked unusable.
  - One run takes just under 6 minutes, so a before/after test with this replay takes about 23 minutes.
  - Started by an elevated wotperf, the real game ran and closed normally.
  - Try it as admin: `wotperf record <file.wotreplay> --label before --runs 2`, then `wotperf compare before after`

**4. Window, commands and agent guide**
- *Done when:* Gemini completes one full loop using only `AGENT_GUIDE.md`.
- *State (2026-12-10):* everything is built. It was tested with a fake game that draws real frames.
  - Worked from commands without admin rights: record, status, cancel, compare and show. A second recording at the same time is refused.
  - Closing the window during a recording closes the game first, stops all recorders and cleans the mods folder.
  - Commands can't name a replay file. They always play the one picked in the window.
  - `record` says right away when a run can't be compared.
  - The window opts out of RivaTuner's overlay, which was drawn on top of it. RivaTuner's settings and the game are not affected.
  - First try of the trial: Gemini's shell runs on a hidden desktop. It opened the window there, where nobody sees it and the game can't start. The app now refuses that, and the guide says to ask the user.
  - Second try: with the window opened on the user's desktop, Gemini recorded two usable runs of the real game (`loop1-before`, 4.72 ms of work per frame both times).
  - **Still open:** the rest of that loop, which is one change, two runs after it, and the comparison.

**5. Script names (experiment)**
- Python code shows up only as time in `python27.dll`. A sampler inside the bridge may be able to name the running script function. It would run separately so it can't distort timings.
- *Dropped if* the samples are biased or it costs more than 2% of frame time. Scripts would then be reported as one total.

**6. Remove the old one from G.I.M.**
- Done on 2026-12-10, together with the launch button in G.I.M.'s Performance tab and the offer in its installer.
- Went: the battle recorder, replay benchmark, their API and tab sections, and their tests.
- Stayed: F10 shader captures and the image comparison. They show what the GPU draws, which is a different job.
- The old code is in the Git history, in the commit before its removal.

## Who does what

- **Claude (main):** phases 0 and 1, the analysis in phase 3, reviewing and testing everything.
- **Sonnet, medium effort:** replay runner, window, commands, report writing and their tests, one part at a time.

Two agents never edit the same files at once.

## Risks

| Risk | Plan |
|---|---|
| Deep traces get huge. The old one was 1.6 GB for 30 s. | Record only the needed events, 20 s at a time, and delete afterwards. Phase 0 measures it. |
| Tracing changes what it measures | FPS comes only from the seconds without deep tracing. Both sides of a comparison are traced the same way. |
| Game updates move code | Every report stores the EXE's hash. Reports from different versions are never compared by address. |
| The game hangs or won't close | Every wait has a time limit. After that the app asks before force-closing the game, and cleanup also runs at the next start. |
| Full battles take time. A before/after test is 4 runs, so about 40 minutes for an 8-minute battle. | It runs unattended. Pick a shorter replay for quicker tests. |
| A replay is not a live battle | Network and input handling differ. The report says so. |
| EXE patches | The app never patches anything. It only reports addresses and the exact EXE version. Patches break with updates and may be against the game's rules, so that stays your decision for each patch. |

## Not included

Live battle recording, automatic fixing, settings advice, charts, GPU shader profiling, and other games. G.I.M.'s installer can install it, so it has no installer of its own.
