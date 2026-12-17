# Offline adaptive sniper shadow study

Run from the checkout root with the bundled RenderDoc, Zig, Python 3.12, NumPy and Pillow. Use a read-only capture directory. The working files, DLLs and HTML stay under `scratch/focus2`. Allow space for full-resolution float depth, byte flags and any missing indexes. Do not run two reports concurrently in the same checkout.

```powershell
python scripts/dev/focus/extract.py 'E:\WoT MOD CACHE AND SHIT\frame_captures' --index --export
python scripts/dev/focus/report.py --parity
python scripts/dev/focus/report.py --motion
python scripts/dev/focus/report.py --coverage
python scripts/dev/focus/report.py
```

The first command inventories the modal perspective projection, first matching pyramid draw, G-buffer channel 0, viewport and available cascade constants. Without `--index`, unindexed frames are listed as missing. Without `--export`, it only inventories. A completed viewport sidecar skips re-export. Use a new scratch directory if the captures change. No game executable or replay file is needed.

The CPU reconstruction follows `tank_probe.hlsl` including ceil-sized cells, stride two, flag 5, usable depth and geometric means. Scalar spot checks cover tank pixels and boundaries. Float32 reductions can differ from GPU instructions. The probe contains visible depth, including surfaces that may never receive CSM. Flagged pixels cannot identify individual tanks or hidden casters.

The driver compiles the math functions from `shadows/proxy/sniper_focus.cpp` at -O2. V1 comes from Git object `36e3a275aa9d1cf15339aa30c6d90a165075093b`. Parity recompiles that object as the candidate and checks deterministic outputs. Motion and coverage substitute just one stage at a time. The default compares the working source against V1. Compare `parity.html`, `motion.html`, `coverage.html` and `comparison.html`. The latter links local example thumbnails when present. H flags the frames first indexed after freezing the candidate, distinct from the original tuning set. Similar views or the same map can occur across sessions.

Timings are alternating warm batches of static probes. They exclude capture I/O, device work, hook overhead and clock acquisition in the render callback. Geometry uses a common 600 m range, 3× atlas and 16:9 sphere model to isolate the layout. The driver checks positive overlapping or touching slices, the arcade guard and camera reach along the light direction. Motion uses synthetic target rectangles on the captured background, including a separated pair that cannot both fit one sharp tile. It starts with a valid pick and excludes the staging delay. These are geometry and CPU estimates. They do not measure rendered quality, game FPS or GPU time.

## Controls and rollback

Adaptive sniper shadows requires High-resolution shadows in Universal because that installs the proxy. The in-memory stable fit is enabled independently of Longer shadow distance. Existing atlas profiles without the new key inherit the old enabled behavior. Stock and fresh profiles start with the switch off. The switch controls the existing hook, including sunward extension. Turning it off disables the hook. To compare or restore the V1 algorithm, use the two sniper_focus source files from the pinned Git object in a separate scratch build. No filter, shader pass, atlas size or readback count changes are required.
