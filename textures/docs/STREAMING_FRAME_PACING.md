# Texture streaming and combat frame pacing (RX 9070 XT)

Status, 2026-12-12: **the offline workflow is ready and tested. The comparison of loadrate and precache variants is still pending.** No comparable live captures of 90, 60 or AUTO exist. Keep 120 / precache OFF until a run under the protocol below beats it.

Each statement is labelled with how we know it:
- **[M]** measured on this PC: a file, a log or a capture you can open again.
- **[S]** static analysis of `win64/WorldOfTanks.exe`, the build installed 2026-12-11. Addresses are RVAs. It shows what the code does, not how often it happens.
- **[D]** documentation, with the source.
- **[H]** hypothesis, still to measure.

Tools: `textures/scripts/frametime_report.py` (tests: `tests/test_frametime_report.py`) and `textures/scripts/streaming_variant.py` (tests: `tests/test_streaming_variant.py`). Both only read their inputs. Neither starts a monitor or the game, or writes anywhere except the output you give them.

## 1. What the settings really do

### Where the values come from [M]

- `paths.xml` searches `res_mods/2.4.2.1` first, then `mods/2.4.2.1/*.wotmod`, then `res/packages`, then `res`.
- `res_mods/2.4.2.1` holds only `readme.txt`.
- Of the installed `.wotmod` files, only `zzz_wotgim_core.wotmod` contains `res/streaming_config.xml`, `res/engine_config.xml` or `texture_detail_levels.xml`. Our core mod is therefore the only source of these settings.
- The installed core mod is byte-identical to `MOD/zzz_wotgim_core.wotmod` (1,901,410 bytes, built 2026-12-12 08:06).

| `streaming_config.xml` | Stock `res/` | Our core mod |
|---|---:|---:|
| nolimits | 4100 | 8192 |
| flatteningFactor | 4 | 4 |
| loadrate | 5 | 120 |
| textures/tanks, content, buildingTiles | 700, 500, 0 | 4096, 4096, 0 |
| geometry/tanks, static | 170, 0 | 512, 0 |

- Stock `engine_config.xml` (sha256 `3c17faff…`) stores `renderer/StreamedTexturePrecache/Mode` as a **blob**, `01 44 ce`, which is base64 for `AUTO`.
- Our core writes the string `OFF`.
- On Dec 11, game.log printed `Streamed Textures Precache enable = 0` at every start. **[M]**

### `loadrate` counts load requests per frame, not MB/s [S]

- The parser (`0x14c3cb0` to `0x14c3dd5`) reads `nolimits` and `loadrate` as integers and `flatteningFactor` as a float, clamped by `maxss`.
- `loadrate` goes to a global (`0x4b999ec`). The request loop compares it with an atomic counter at `[streamer+0x31c]`: `cmp [0x4b999ec], 0` and `cmp counter, loadrate` at `0x14c5337` to `0x14c534e`. Each issued request increments the counter (`lock inc` at `0x14c5986`).
  - Zero means no cap.
  - The cap is checked only in the first of the loop's three passes (`r12d == 0`). On hitting it, the loop moves to the next pass.
- `fn_14c6900` resets the counter to 0 (`xchg` at `0x14c6936`) and calls `ResetEvent` and `SetEvent` for the loader. It runs once per main-thread frame, called from the frame loop at `0x2a1ee3b`. The archived WoT Perf main-thread stacks show it, see section 2.
- **Consequence:** the cap is per frame.
  - At the 165 FPS cap, 120 allows up to about 19,800 requests per second, 60 about 9,900, and stock 5 about 825.
  - 120 and 60 only behave differently in frames where more than 60 requests are waiting in the first pass. That happens in bursts, such as a new vehicle or a fast zoom.
  - A lower value spreads a burst over more frames. It doesn't make a single request any cheaper.
- **[H1]** Whether 120, 90 or 60 changes frame times at all depends on the cost of issuing a request versus the cost the loader threads cause elsewhere. Section 2 found almost no streaming cost on the main thread, so the most likely result is that 120, 90 and 60 can't be told apart. This is exactly what Phase A of the protocol tests.

### `nolimits` compares against the card's dedicated memory, not the OS budget [S] [M]

- `fn_14c7dc0` stores the adapter's dedicated video memory in MB at `[obj+0x30]` (`shr 20` at `0x14c7ed6`). The value comes from `fn_2a02240`, the same function that logs `Adapter memory: dedicatedVideo …`. It stores `nolimits` at `[obj+0x38]`.
- game.log prints `dedicatedVideo 16977985536`, which is **16,191 MiB**. Earlier notes said 16,304 MB. **[M]**
- The limit getter `fn_14c8c40` picks a value by quality tier: the `renderer/streaming` tiers from engine_config, which we set to 1, or index 3 by default. It returns 0 when `dedicatedMB > nolimits / tierValue`.
- With tier 1 and nolimits 8192, 16,191 > 8,192, so the getter returns 0. That is consistent with ENGINE_NOTES' no-limit branch. The callers that read 0 as "no limit" weren't re-traced here.
- **Consequences, which still need confirmation by measurement:**
  - On this card the 4096/4096 texture pools are probably never enforced, so **raising them changes nothing**.
  - `nolimits` 16384 would turn the limit on, because 16,191 < 16,384.
  - The only real ceiling is the OS video memory budget.
- `available texture memory … 4194303kb` in game.log is 0x3FFFFF KiB, a 32-bit clamp at 4 GiB. It is not the budget, and it is not a sign of a limit. **[M]**

### Precache: still contradictory

- **[S]** ENGINE_NOTES §1 traces a precache path that would fix the tank texture size at 2048.
- **[M]** A 2026-12-09 test showed a green `8Kx4K MIP0` badge with precache on.
- That observation was made with the old "Smooth Combat Streaming / Frame Pacing" preset, which was **exactly AUTO + loadrate 60**: `FRAME_PACING_PRECACHE = "AUTO"`, `FRAME_PACING_LOADRATE = 60` in `shadows/patch_xml_optimizations.py` before commit 3db91e1. It is today's `loadrate60_precachestock` variant.
- The preset was removed on 2026-12-09. AUTO and 60 remain experimental.

## 2. Evidence that already exists

### Archived WoT Perf runs [M]

- **Source** — Local capture archive `wot-perf-2026-12-10.zip`. Raw traces are excluded from Git.
- **Capture:**
  - 14 runs of one replay (sha256 `0299edce…`), `v.2.4.2.1 #1011`, RivaTuner cap 165 FPS, Hardware Independent Flip.
  - frames.csv from PresentMon 2.6.1 (CPUStartQPC at 10 MHz, checked against the sum of FrameTime).
- **Settings:**
  - The core mod was the 2026-12-10 build (1,967,652 bytes). At that commit (06745f2) the enthusiast profile was **120 / OFF**.
  - So these runs measure only the baseline, on an older build, with proxy settings and a tank set that both differ from today.
  - They **can't** compare loadrate or precache. They do show the **noise floor** for one fixed setup.

`frametime_report.py compare`, window 30 to 280 s from the first frame, 165 FPS cap (budget 6.06 ms):

| CPU interval, 12 runs without the `slow` label | Range across runs |
|---|---|
| median | 6.061 ms (the cap) |
| p99 | 7.81 to 8.09 ms |
| p99.9 | 13.11 to 13.88 ms |
| frames over 2× (12.1 ms) | 12.0 to 13.7 per minute |
| frames over 3× (18.2 ms) | 0.48 to 1.44 per minute (2 to 6 per run) |

- **Spread on identical setups:** about ±2% at p99, ±3% at p99.9, and up to 3× for the over-3× rate. That rate rests on 2 to 6 events per run, so one run can never decide it.
- The two `slow` runs (p99 about 9.2 ms) were labelled as deliberately different.
- **Display interval:** p99.9 sits at 15.69 to 15.72 ms in all 14 runs, a fixed value however the CPU side varies. It points to a display-side quantum, not game stalls. **That is why the display interval is reported apart and never mixed with the CPU interval.**

### Recurring stalls are on the CPU, not the GPU or video memory [M]

- One stall over 3× lands at **≈215 s in all 12 runs** (±1 s). Others recur in 5 to 6 of the 12 runs: ≈64, 91 and 104 s.
- A replay is deterministic, so these come from content, not random noise.
- In every such frame, `CPUBusy` is about equal to the frame time (19 to 24 ms), while `GPUBusy` stays at its normal 5.4 to 6.4 ms and `GPULatency` under 1.8 ms.
- The GPU wasn't stalled or paging when they happened.

### WoT Perf deep traces [M]

Three 20 s ETW windows per run, main thread:

- About **13 ms in 60 s, roughly 0.02%,** ran inside the streaming module (`0x14b0000` to `0x14d0000`). Almost all of it was `fn_14c6900`, the per-frame counter reset and wake.
- Waiting for the disk: **0.000 ms** per frame.
- The largest stall-related wait is `fn_2a24880`, waiting for the render thread: 0.85 ms per frame on average, **2.6 ms in slow frames**. The render thread was mostly in Scaleform (GUI) and the D3D11 interface.
- **Limit:** the traces cover 60 of the 250 s, and their time base relative to frames.csv isn't recorded, so the ≈215 s stall may lie outside them.
- **[H4]** The recurring stalls are main-thread or render-thread work, such as vehicle creation, GUI or Python, rather than texture streaming. Only a one-off ETW trace of that moment can confirm it (section 5, item 6).
- **Update, 2026-12-12 [M]:** the ≈215 s stall coincides with an ally Pl44 Kolczatka re-entering the area of interest at replay clock 217.94 s. Almost every vehicle that enters the area of interest costs a 2× to 3× frame (28 to 31 of 36 events per run, against about 6 by chance). The cost doesn't depend on distance, and our 4K/8K tanks aren't costlier. Which work inside the enter costs the time is still open.

### Load times (game.log, Dec 11, today's 120/OFF) [M]

- 26 battle loads. `Total space loading time` has a median of **5.38 s** (4.49 to 7.91 s, two cached reloads at 0.6 s).
- On the same map it still varies: 105_germany took 5.44 to 6.77 s. **Load-time comparisons need repeated runs too.**

### Tools that can't help [D]

- **AMD:**
  - Radeon Memory Visualizer, Radeon GPU Profiler and the Radeon Developer Panel support **DirectX 12 and Vulkan only**, not D3D11 ([RMV](https://gpuopen.com/rmv/), [RGP](https://gpuopen.com/rgp/), [RDP manual](https://gpuopen.com/manuals/rdp_manual/rdp_manual-index/)). WoT is D3D11, so AMD's paging and residency view isn't available.
  - The [RDNA performance guide](https://gpuopen.com/learn/rdna-performance-guide/) is written for explicit APIs. Its one transferable rule: query the budget and use only about 80% of VRAM to make eviction unlikely.
- **Microsoft:**
  - [DXGI_QUERY_VIDEO_MEMORY_INFO](https://learn.microsoft.com/en-us/windows/win32/api/dxgi1_4/ns-dxgi1_4-dxgi_query_video_memory_info) and [QueryVideoMemoryInfo](https://learn.microsoft.com/en-us/windows/win32/api/dxgi1_4/nf-dxgi1_4-idxgiadapter3-queryvideomemoryinfo) describe the budget as per process and changing. A process over it "will likely experience stuttering".
  - [Residency](https://learn.microsoft.com/en-us/windows/win32/direct3d12/residency): the budget fluctuates with background processes.
  - **The engine never reads the budget (section 1). No performance counter exposes it, so nobody can see it from outside the process.** The closest outside signals are `\GPU Process Memory(pid_*)\Local Usage` for the game and `\GPU Adapter Memory(*)\Dedicated Usage` for the card, read against 16,191 MiB. Microsoft explains the Task Manager GPU counters in [GPUs in the Task Manager](https://devblogs.microsoft.com/directx/gpus-in-the-task-manager/).
- **PresentMon:** [console app README](https://github.com/GameTechDev/PresentMon/blob/main/README-ConsoleApplication.md).
  - Values are in ms. `MsBetweenPresents` / `FrameTime` is the CPU presentation interval. `MsBetweenDisplayChange` / `DisplayedTime` is the display interval. A frame that was never shown is `NA`.
  - Without admin rights, the ETW session fails unless the user is in Performance Log Users.

## 3. The six variants (Step 1) [M]

`streaming_variant.py --check scratch/rdna4_experiments/streaming` against today's `MOD/zzz_wotgim_core.wotmod`, which is byte-identical to the installed copy. The node type is now reported:

| Variant | Changed entries | loadrate | Precache (type, value) |
|---|---|---:|---|
| loadrate120_precacheoff | none | 120 | string `OFF` |
| loadrate90_precacheoff | streaming_config | 90 | string `OFF` |
| loadrate60_precacheoff | streaming_config | 60 | string `OFF` |
| loadrate120_precachestock | engine_config | 120 | blob `01 44 ce` |
| loadrate90_precachestock | both | 90 | blob `01 44 ce` |
| loadrate60_precachestock | both | 60 | blob `01 44 ce` |

- The STOCK node equals the game's own `res/engine_config.xml` node in type and bytes.
- The variants were built 2026-12-12 14:13 from the 08:06 core mod, so they aren't stale.
- **Rebuild them if `MOD/zzz_wotgim_core.wotmod` changes.** `--check` then reports changed entries beyond the two settings.

## 4. Live measurement protocol (Steps 4 and 5)

The user runs these steps. The agent only analyses the files afterwards.

### Hold fixed and record

- Texture chain A as shipped, 8x AF, the AA and TAA preset, resolution, driver version, and RivaTuner at **165 FPS**.
- The same mods and proxy settings. Don't press Apply in the app during the series: it reinstalls the shipping core mod.
- One replay, played at 1× with the replay's own camera. Record its SHA256 (`Get-FileHash`).
  - A tank in our packs is a good choice, for example `20261211_1428_uk-GB159_FV4602_Victorious_105_germany.wotreplay`.
  - The recorded camera is deterministic. Free-camera moves like low angles, fast zoom and repeated turns aren't repeatable, so do them only in the badge runs and qualitative runs.
- Use the analysis window from battle start (game.log). Pick a fixed `--start/--end` that every run uses, for example 20 to 240 s.

### One-time setup (admin PowerShell)

1. Run the examples from the repository root. Set `$game` to your client directory and `$replay` to the full path of a compatible replay. Place PresentMon 2.6.1 at `tools\presentmon\PresentMon.exe`.
2. With the game closed, save a copy of the active core mod at `$backup` outside the game folder. Keep that copy until the series is complete.

### Swap a variant (game closed)

```powershell
$mods = "$game\mods\2.4.2.1"
$v = "loadrate90_precacheoff"   # one of the six folders
Copy-Item "$PWD\scratch\rdna4_experiments\streaming\$v\zzz_wotgim_core.wotmod" "$mods\zzz_wotgim_core.wotmod"
Get-FileHash "$mods\zzz_wotgim_core.wotmod"
```

To restore at the end:

```powershell
Copy-Item -LiteralPath $backup -Destination "$mods\zzz_wotgim_core.wotmod"
```

### Record one run (admin PowerShell, game closed)

Each run is one game launch: replay, then exit. Set `$v` and `$r` (for example `120_off` and `w1`).

```powershell
$out = "$PWD\scratch\rdna4_streaming\captures\${v}_$r"
New-Item -ItemType Directory -Force $out | Out-Null
$pm = Start-Process "$PWD\tools\presentmon\PresentMon.exe" -WindowStyle Hidden -PassThru -ArgumentList "--process_name WorldOfTanks.exe --output_file `"$out\frames.csv`" --date_time --timed 420 --terminate_after_timed --no_console_stats"
$tp = Start-Process typeperf -PassThru -WindowStyle Hidden -ArgumentList "`"\GPU Process Memory(*)\Local Usage`" `"\GPU Adapter Memory(*)\Dedicated Usage`" `"\GPU Engine(*engtype_3D)\Utilization Percentage`" `"\Process(WorldOfTanks)\IO Read Bytes/sec`" `"\PhysicalDisk(_Total)\Disk Read Bytes/sec`" -si 1 -sc 420 -f CSV -o `"$out\counters.csv`""
Start-Process "$game\win64\WorldOfTanks.exe" -ArgumentList "`"$replay`""
```

After the replay, exit the game and wait for both recorders to stop. Then copy game.log:

```powershell
Wait-Process -Id $pm.Id, $tp.Id; Copy-Item "$game\game.log" "$out\game.log"
```

- Both recorders stop by themselves after 420 s, which covers a 30 s load and a replay of up to about 6 min. Nothing keeps running.
- Keep the game window in front and don't touch the PC during a run.
- **Check the first capture straight away** with the `run` command below. It confirms that PresentMon's `CPUStartDateTime` format and the counter clock line up. A clock mismatch is reported, never guessed.

### Run order

| Phase | Runs | Order |
|---|---|---|
| A: loadrate, precache OFF | 4 rounds × 3 variants = 12 runs | R1: 120, 90, 60 (all marked first load, first launch after each swap of a new variant). R2: 90, 60, 120. R3: 60, 120, 90. R4: 120, 90, 60 (warm). |
| B: OFF vs AUTO at the Phase A winner (120 if inconclusive) | 4 rounds × 2 = 8 runs | R1: AUTO (first load), OFF. R2: OFF, AUTO. R3: AUTO, OFF. R4: OFF, AUTO. |
| Residency (separate) | 1 per variant still in play | MIP badge build (ENGINE_NOTES §3). Record how many seconds after battle start the player's tank shows green MIP0 at close zoom, and whether it stays green through zoom and turns. Clean textures for every timing run. |

That is 20 timing runs of about 6 min each, roughly 2 hours. At ~6 min a run, it's about 1.2 h for Phase A alone.

### Analysis

One run:

```powershell
python textures/scripts/frametime_report.py run "scratch\rdna4_streaming\captures\120_off_w1\frames.csv" --fps-cap 165 --game-log "scratch\rdna4_streaming\captures\120_off_w1\game.log" --start 20 --end 240 --counters "scratch\rdna4_streaming\captures\120_off_w1\counters.csv"
```

Comparison: create `scratch\rdna4_streaming\captures\runs.csv` with one row per run:

```
variant,run,file,first_load,start,end,game_log
120_off,r1,120_off_r1/frames.csv,yes,20,240,120_off_r1/game.log
120_off,r2,120_off_r2/frames.csv,,20,240,120_off_r2/game.log
...
```

Then:

```powershell
python textures/scripts/frametime_report.py compare "scratch\rdna4_streaming\captures\runs.csv" --fps-cap 165 --baseline 120_off --json "scratch\rdna4_streaming\captures\phaseA.json"
python textures/scripts/frametime_report.py compare "scratch\rdna4_streaming\captures\runs.csv" --fps-cap 165 --baseline 120_off --interval display
```

### How the tool decides (`verdict`)

- Window: `[start, end]` is clipped to what each capture covers (`effective_window_s`). Exclusions are `[a, b)`, clipped, merged, and subtracted once from the counted time.
- Warm runs only. First loads are listed apart, along with their space loading time, and are never checked against the segment.
- **withheld:** a warm run starts late or ends early by more than 0.1 s, or uses another time origin, window or exclusion set than the first warm baseline run, or the manifest has no `end`. A problem in a baseline run withholds every verdict.
- **insufficient evidence:** fewer than 3 eligible warm runs per variant, or p99 unreliable in either group (each run needs 1,000 valid frames in the window).
- Key metrics: p99, p99.9 (only when every run has at least 10,000 valid frames, otherwise its omission is stated), and frames per minute over 2× and over 3×.
- **better:** some key metric's worst run beats the baseline's best run, and no key metric's best run is worse than the baseline's worst run.
- **worse:** some key metric's best run is worse than every baseline run.
- **inconclusive:** anything else. Ranges overlap, so the difference sits inside run-to-run spread.
- It counts stalls as frames, so a metric with only a few events, like over 3×, rarely separates on its own. That's on purpose.

## 5. Decision table and ranked options

| Question | Measured so far | Decide with |
|---|---|---|
| 120 vs 90 vs 60 (OFF) | **pending.** [S] says the cap is per frame and only matters in bursts. [M] shows ≈0.02% main-thread time in streaming | Phase A verdicts on CPU and display |
| OFF vs AUTO | **pending.** The MIP0 cap is contradicted by the 12-09 badge | Phase B verdicts, MIP0 badge time, first-load spikes |
| Is video memory near the budget? | **pending.** No GPU-side stall during the archived recurring spikes | Peak `Local Usage` vs 16,191 MiB. Above ~80% (≈12.9 GiB), eviction becomes plausible |
| What causes the recurring ≈215 s stall? | A vehicle entering the area of interest (Kolczatka, replay clock 217.94) [M]. CPU-side, doesn't depend on distance [M] | One synchronised PresentMon + WPR run (stall findings §5). Run the loadrate A/B only if streaming shows up inside enter frames |

Rule from the brief: **adopt a variant only if it is "better" on CPU and not "worse" on display, its first loads aren't worse, and the badge runs show no slower MIP0 and no loss of MIP0.** If results conflict, keep 120/OFF and take the next discriminating measurement named in the table.

Options ranked by benefit, then risk and cost:

| # | Option | Expected benefit | Risk | Cost |
|---|---|---|---|---|
| 1 | Keep 120/OFF (no change) | baseline | none | none |
| 2 | Run Phases A and B (measurement only) | settles H1 and H2 with evidence | none (restore step above) | ~2 h of user time |
| 3 | Watch peak `Local Usage` in the same runs | finds out whether over-budget paging is possible at all | none (typeperf at 1 s, only during the run) | included in 2 |
| 4 | If Phase A finds 60 or 90 better: change the enthusiast `loadrate` | fewer burst spikes, which [H1] doubts | low: requests only wait one more frame | one value in `VRAM_PROFILES`. Changes the core fingerprint, so users rebuild |
| 5 | If Phase B finds AUTO better with MIP0 intact: precache AUTO | moves texture work into loading ([H2]) | medium: the 2048 cap path [S]. **It re-adds the removed Frame Pacing preset**, so the user decides | small, but the fingerprint and verify_unified's OFF check change |
| 6 | One-off ETW of the ≈215 s stall (`wpr -start CPU -start GeneralProfile`, `wpr -stop x.etl`, then read it with the archived WoT Perf `etl-analysis` or WPA) | names what really causes the combat stalls | none if run once and stopped | 1 run + analysis. Not part of this work |
| 7 | **Don't:** raise the pools, set nolimits ≥ 16,191, or try RMV or RGP | none: the pools aren't enforced, a higher nolimits turns the limit on, and those AMD tools don't support D3D11 | - | - |

## 6. What this work changed

- `textures/scripts/frametime_report.py`: new offline analyzer, standard library only.
- `textures/scripts/streaming_variant.py`: `inspect_variant` now also returns `precache_type`.
- `tests/test_frametime_report.py` (17 tests, synthetic PresentMon, typeperf and game.log files) and `tests/test_streaming_variant.py`.
- No production defaults, core fingerprint files, proxy or app code were changed.
