# SSR v3.3 isolated DX11 research

This executable assembles a world-space observation cache from frozen buffers and runs SM5 compute on a hardware D3D11 device or WARP. It is an offline research entry point. The game proxy does not load it.

## Reproduction

Run from the root of the isolated worktree with Python 3.12, NumPy, Pillow and Zig. The previously frozen SSR v3.1 and v3 fixture trees are expected in the sibling `wot-unified-v1/scratch` directory. The R11G11B10 fixture decoder is in the existing sibling `ssr-v2/scripts` directory. All generated files go to this worktree's `scratch/ssr33`.

```powershell
New-Item -ItemType Directory -Force scratch/ssr33
zig c++ -target x86_64-windows-gnu -O2 scripts/dev/ssr33/cache-material.cpp -o scratch/ssr33/cache-material.exe -ld3d11 -ldxgi -lole32
py -3.12 scripts/dev/ssr33/provenance.py
py -3.12 scripts/dev/ssr33/solid_fixture.py
$env:SSR_WARP='1'
py -3.12 scripts/dev/ssr33/solid_fixture.py
Remove-Item Env:SSR_WARP
py -3.12 scripts/dev/ssr33/run.py synthetic 0
py -3.12 scripts/dev/ssr33/run.py synthetic 1
py -3.12 scripts/dev/ssr33/run.py synthetic 2
py -3.12 scripts/dev/ssr33/run.py captured 2
py -3.12 scripts/dev/ssr33/run.py synthetic 2 --variant cache-fine
py -3.12 scripts/dev/ssr33/run.py captured 2 --variant cache-fine
py -3.12 scripts/dev/ssr33/disabled_parity.py
py -3.12 scripts/dev/ssr33/protection.py
py -3.12 scripts/dev/ssr33/summary.py
```

| Mode | Work |
| --- | --- |
| 0 | Source-validated SSR observations and water projection |
| 1 | Ordinary surface cache and sparse ray traversal |
| 2 | Ordinary surface cache, water projection and residual ray traversal |
| 3 | Disabled cache and SSR/environment control |

The frame input consists of prior-frame HDR source color, the current SSR hit and resolved buffers, current signed depth and normals, environment and current gloss. The shader uses a prior receiver snapshot copied on the GPU. The prior-camera constants accompany that snapshot. No planar resource is bound to the executable. The scoring script loads the reference only after the candidate exits.

The test harness uses fixed 1280 × 720 fixtures, 2,097,152 bounded cache slots and an occupancy hash. It clears the cache at each independent sequence, expires controlled static observations after 32 frames, and restricts captured dynamic-unknown surfaces to short-lived depth and normal agreement. Neither object identity nor exposure reconstruction is established for arbitrary live scenes. The recorded RX 9070 XT timings cover compute dispatches, clears, indirect argument copy and the retained receiver copy. Fixture upload, offline staging readback and game-hook overhead are outside that measured interval.

`draw_probe.py` and `draw_world.py` explore two stored RenderDoc static draw records and match available radiance. These operate on the previously captured data through the existing offline RenderDoc exporter. They do not supply candidates to the observation cache.

This research retains the retired planar imagery as an offline quality control. The real captured water coverage and controlled temporal quality did not establish a viable runtime replacement. The v3.3 path remains isolated from `shadows/proxy` and the installed client.
