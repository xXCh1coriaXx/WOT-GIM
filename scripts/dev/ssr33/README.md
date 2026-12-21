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

## Native-resolution capture follow-up

The follow-up uses full 2560 × 1440 opaque hierarchical depth and native
G-buffer normals, with the matching preceding-render HDR producer. It projects
bounded native pixel footprints and tests ray-plane intersections against that
footprint. The full current HDR producer is deliberately excluded from the
current geometry shader. On warm frames, both current and prior observations
require matched native depth and source radiance. On cold isolated views, the
strict path uses current direct SSR seeds whose source world point agrees with
the current native depth and the previous projection. The experimental motion
variant admits cold observations within two half-resolution pixels of the
previous projection, where preceding depth cannot be recovered.

The shared harness selects the native input contract via a 416-byte camera
constant buffer and dispatches the native projection path. Existing 352-byte
cache fixture inputs keep their original path.

```powershell
py -3.12 scripts/dev/ssr33/native_fixtures.py --extract
py -3.12 scripts/dev/ssr33/native_audit.py
zig c++ -target x86_64-windows-gnu -O2 scripts/dev/ssr33/cache-material.cpp -o scratch/ssr33/cache-material.exe -ld3d11 -ldxgi -lole32
py -3.12 scripts/dev/ssr33/native_fixtures.py --dataset captured --variant strict --label native-repro-base
py -3.12 scripts/dev/ssr33/native_fixtures.py --dataset captured --variant strict --front --label native-repro-front
py -3.12 scripts/dev/ssr33/native_fixtures.py --dataset captured --variant motion --front --label native-repro-motion
py -3.12 scripts/dev/ssr33/native_fixtures.py --dataset synthetic --variant strict --front --label native-union
py -3.12 scripts/dev/ssr33/native_merge.py
```

All additional full-resolution data and reports are located in the scratch
`ssr33/diagnosis` directory. The native projection still has no live proxy
hook. The cold motion mode is an exploratory radiance estimate, and the
conservative path remains the preferred basis for further quality work.

## Matched history experiment

After preparing the frozen inputs above, build the shared harness again as
`scratch/ssr33/hybrid.exe` using the same Zig command. A 592-byte block
selects integrated cache traversal and two GPU history slots. Each process
must receive a single uninterrupted group starting with the cold frame.

```powershell
py -3.12 scripts/dev/ssr33/native_fixtures.py --variant patch --label patch
py -3.12 scripts/dev/ssr33/native_fixtures.py --variant paired --label paired
py -3.12 scripts/dev/ssr33/native_fixtures.py --variant hybrid --label ring
py -3.12 scripts/dev/ssr33/native_fixtures.py --variant hybrid --label ring --dataset synthetic --front
py -3.12 scripts/dev/ssr33/history_producer.py
py -3.12 scripts/dev/ssr33/history_ablation.py
py -3.12 scripts/dev/ssr33/history_audit.py
$env:SSR_WARP='1'
py -3.12 scripts/dev/ssr33/history_parity.py
py -3.12 scripts/dev/ssr33/solid_fixture.py
Remove-Item Env:SSR_WARP
```

The audit expects the frozen strict and motion labels `native-union-no-front`
and `native-union-motion` under diagnosis. Use these labels instead of the
example repro labels above in a fresh scratch tree. The one-slot ablation
retains both copies and only disables the older lookup. See
`scratch/ssr33/diagnosis/ring/REPORT.md` for the local results. All added
paths require explicit variant selection. None is enabled in the client.

## Disappearing surfaces on top of the seed patch

The optional 5712-byte fixture block carries the two prior cameras and a
32-entry ring of past views. Each group starts cold. Use the same frozen
inputs and native observations as above. Keep the existing captured patch and
controlled native-union front outputs for paired scoring.

```powershell
zig c++ -target x86_64-windows-gnu -O2 scripts/dev/ssr33/cache-material.cpp -o scratch/ssr33/lost.exe -ld3d11 -ldxgi -lole32
foreach ($ds in 'captured','synthetic') {
    py -3.12 scripts/dev/ssr33/lost.py $ds
    py -3.12 scripts/dev/ssr33/lost.py $ds --temporal --label stable
    py -3.12 scripts/dev/ssr33/lost.py $ds --neighbors --label neighbors
}
py -3.12 scripts/dev/ssr33/lost.py captured --extended --label extended
py -3.12 scripts/dev/ssr33/lost_audit.py captured stable extended neighbors
py -3.12 scripts/dev/ssr33/lost_audit.py synthetic stable neighbors
$env:SSR_WARP='1'
py -3.12 scripts/dev/ssr33/lost.py captured --label lost_disabled --disabled --neighbors --temporal
Remove-Item Env:SSR_WARP
```

The disabled captured smoke checks 7631 through 7633. Use distinct labels
for each run to retain the controls. The audit checks that existing seed
hits remain identical, compares exact current and prior depth support only
after rendering, and writes per-frame audit.json and aggregate summary.json
in diagnosis/lost/{captured,synthetic}. The controlled native-union has
zero cold hits and the same warm hits as the patch. Current depth cannot
identify a changed object behind an occluder. These paths are experiments
only and do not authorize reuse of dynamic geometry in the client.
