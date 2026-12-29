# CPU frame time on the i7-10750H (2026-12-29)

MSI GL65, RTX 2070, 1280x768 windowed, client 2.4.2.2, `replay_bench.py` on Great Wall (gw) and Steppes (st),
100 s window. "CPU opt only" = stock EXE plus `version.dll`. "Full mod" = the installed set: patched EXE, d3d11 proxy
(`eu_shadow_proxy.ini` with `SceneryDistanceDetail=1`, `OwnTankSSS=1`), 4 wotmods. Frames were CPU limited.

## Before and after `fffae64` (CPU opt only, 2 runs each, means)

| Map, build | cpu_ms | 1% low | 0.1% low | >7 ms | >12 ms |
|---|---|---|---|---|---|
| gw stock | 6.47 | 73.1 | 43.3 | 4955 | 89 |
| gw c620ce2 | 4.74 | 107.3 | 69.7 | 555 | 17 |
| gw this branch | 4.72 | 109.5 | 71.4 | 496 | 18 |
| st stock | 5.83 | 77.2 | 44.5 | 2443 | 75 |
| st c620ce2 | 4.37 | 116.1 | 67.6 | 189 | 19 |
| st this branch | 4.34 | 114.9 | 66.5 | 206 | 21 |

No change within run-to-run spread, as expected: with no E cores the new auto pinning does what the old one did.

## Where the full mod's extra CPU goes (gw, single runs, full mod 6.03 ms)

| Left out | cpu_ms |
|---|---|
| d3d11 proxy | 5.09 |
| patched EXE | 5.71 |
| wotmods | 5.92 |
| `SceneryDistanceDetail` only | 5.19 (>7 ms 2835 -> 836, 1% low 92.9 -> 101.9) |
| any one other proxy feature | 5.93 - 6.08 |
| all optional proxy features | 5.09 |

`SceneryDistanceDetail` is most of the proxy's CPU cost (0.84 of 0.94 ms). The shadow tile update, one node of the game's TBB flow graph
that the main thread waits for, goes from 0.25 to 0.83 ms per frame:

- polygon clip test `0x17b4600`: 0.05 -> 0.20 ms (more tiles in the wider rings);
- index rebuild `0x2ab2e90` with its clears and copies: about 0.08 -> 0.38 ms (16x the near index texels);
- tree walk and the rest: the remainder. The render thread adds about 0.3 ms (tile draws, index upload).

Ideas not tried, each needs engine code rewritten: skip index fills that child tiles fully cover; rebuild the index
only when the tile tree changes; replace the clip's word-by-word zeroing of 1 KB per call (about 0.02 ms).

## Threads (full mod, `Profile=1`, `ProfileEveryMs=4`)

- Main runs the flow graph and calls Present. It is on a processor 95% of the time; about a third of that is waiting
  inside TBB while one worker finishes a single node.
- The render command thread is busy about half the time. The third and later workers mostly sleep.
- Python: `mod_wotgim_own_tank` took about 0.16 ms per frame on main. It does not start with the proxy's
  `OwnTankSSS` off (`267c19c`; an equal fix measured here gave no tracker samples with it off, 0.159 ms with it on).

## Scheduling switches (gw, full mod)

| Switch | Result against the default |
|---|---|
| `TbbThreads=6` | cpu_ms +2.3% (2 runs) |
| `TbbThreads=3` | 5 pairs: cpu_ms +0.6%, 1% low +1.2 fps, 0.1% low +3.3 fps, both within spread |
| `Mmcss=0` | 1% low 87.6 against 93.9 fps (2 runs) |
| `TbbSpin=0`, `TbbWorkerPriority=1`, `ThreadPriority=0` | no clear difference (2 runs each) |

Defaults stay. `PinMainRender` and `PinTbbWorkers` were not measured here: with no E cores they cannot change
placement.

## The 1.1 s beat and long frames

- Frames slow down for about 100 ms every 1.097 s in every run: +1.5 ms per frame stock, +0.6-0.8 ms with the
  optimizer. Suspect, not proven: with the game closed, `WmiPrvSE.exe`, the WMI service host and
  `Feature_Manager.exe` (child of the "MSI Foundation Service") used the processor in bursts on the same period, but
  only about a fifth of one core between them during a burst. Test: stop that service and rerun `replay_bench.py`.
- All numbers above carry this beat, and also up to 0.4-0.5 ms in the first 50 ms after each of the benchmark's
  samples, from starting `nvidia-smi` (it now reads NVML in process). Both hit every variant alike.
- No main-thread sample sat in a file call (four profiles, about 50,000 samples): no file I/O there to move.
- Frames over 12 ms: about 20 per 100 s. A third (gw; a quarter on st) recur at the same replay moments. In them the
  main thread runs more game Python (a tank appearing: visuals, camouflage) and waits on flow-graph tasks.

## To measure on the Core Ultra 250K

Matched pairs against the defaults, one switch at a time: `PinTbbWorkers=0`, `PinMainRender=0`, `ThreadPriority=0`,
`Mmcss=0`, `TbbThreads=6`, `TbbSpin=0`; and `SceneryDistanceDetail=0` to size its cost there.

## Trap

A profiler that makes system calls while the thread is suspended measures itself: the old stack walk took about a third
of the main thread's time and showed waiting that was not there. The walk now makes none (35 us per sample, 0.8%).
