# All 2.1 updates together on an RTX 2070 laptop (2026-12-29)

`dev/2.0` 90c40d5 plus `feat/perf-cpu-offload`, against stock and released beta.3. i7-10750H, RTX 2070, WoT EU 2.4.2.2, replays on Great Wall and Steppes, t = 40 to 140 s, installed settings.

## Result

- Every feature switched on in the game (proxy log). The new build's `game.log` had no error that stock's lacked.
- Seven moments per replay looked the same by eye as beta.3 and stock at 1280x768. No breakage seen.
- Proxy picture tests on the RTX 2070 (`build_proxy.py --hardware NVIDIA`) pass.

## 1920x1080, graphics card 98 to 99% busy

Means of two runs; the last row of each map is one run.

| Map | Build | FPS | 1% low | 0.1% low | Frames >12 ms | gpu_ms |
|---|---|---|---|---|---|---|
| Great Wall | stock | 129.9 | 65.2 | 40.8 | 136 | 7.50 |
| | beta.3 | 132.6 | 79.3 | 56.2 | 64 | 7.46 |
| | new | 127.9 | 75.2 | 49.7 | 75 | 7.74 |
| | new, `OwnTankSSS=0` | 133.2 | 82.0 | 61.6 | 53 | 7.43 |
| Steppes | stock | 142.7 | 62.9 | 28.2 | 98 | 6.75 |
| | beta.3 | 143.3 | 81.9 | 50.5 | 47 | 6.87 |
| | new | 139.8 | 82.4 | 54.8 | 48 | 7.06 |
| | new, `OwnTankSSS=0` | 144.3 | 85.6 | 53.6 | 42 | 6.84 |

- The replay-only own-tank shadow (`replay_main` and its two compute passes) costs 0.32 ms a frame on Great Wall and 0.22 ms on Steppes. Live battles keep the contact shader that beta.3 has.
- Without it, the new build is no slower than beta.3.
- There is no NVIDIA version of these passes yet.

## Problems found

- Intel UHD Graphics: `RepeatedUploads` left stale rows (also in beta.3). Now off on Intel (33a01b3).
- Intel UHD Graphics: the scenery and tank shadow shortcut tests change pixels (also in beta.3). The game does not use either shortcut on Intel.
- RTX 2070 hardware: the cinema, own-tank SSS and TAA tests of `test_proxy` fail, the same on beta.3. They are not in the `--hardware` list.

## Not covered

Water-heavy maps, wet-tank dirt and a live battle: only these two replays play on this client version.
