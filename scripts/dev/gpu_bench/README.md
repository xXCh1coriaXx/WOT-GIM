# Offline D3D11 shadow benchmarks

Run the tools from the checkout root on saved RenderDoc frames. The native tools use the
hardware D3D11 device and GPU timestamp queries. All extracted assets, executables, and
results belong outside Git. Keep captured frames read-only.

- Run alone with the game closed. Avoid other GPU workloads.
- Time the old and new shaders alternately. The benches rotate the starting variant and
  discard warm-up cycles and disjoint timestamps.
- The benches use the hardware GPU with the most video memory and print its name. Set `BENCH_GPU` to part of a
  name (`$env:BENCH_GPU = 'RTX 2070'`) to choose another. Compare variants on one GPU, never output between GPUs.
- Score real captured frames before synthetic fixtures.

## Build and extract

Use Zig from PATH and Python 3.12. Choose an output directory outside the checkout.
The extractor runs inside the existing RenderDoc installation, and requires a new
directory for each extraction. The capture manifest contains the capture SHA-256 and
selected event IDs.

```powershell
$out = 'D:\shader-bench-results'
New-Item -ItemType Directory -Force $out
zig c++ -O2 -std=c++17 scripts/dev/gpu_bench/pass_bench.cpp -ld3d11 -ldxgi -ld3dcompiler_47 -o "$out/pass_bench.exe"
zig c++ -O2 -std=c++17 scripts/dev/gpu_bench/cast_bench.cpp -ld3d11 -ldxgi -o "$out/cast_bench.exe"
zig c++ -O2 -std=c++17 scripts/dev/gpu_bench/dispatch_bench.cpp -ld3d11 -ldxgi -o "$out/dispatch_bench.exe"
python scripts/dev/gpu_bench/extract.py '<capture.rdc>' "$out/frame10650" --pass dyn7=4368 --pass dyn18=4404 --pass vol1=4414 --cast --cost
```

`--dry-run` checks the inputs and prints the job without starting RenderDoc. `--timeout` sets how many seconds to wait for it (default 600).

The example event IDs belong to SHD-007 frame 10650. Find event IDs for other captures
with the Frame Inspector. Use `--renderdoc <qrenderdoc.exe>` from a feature worktree.
Use only the modes needed. The cost export has the median of three counter passes
after one warm-up, a list of missing event durations, and sums of returned counters.
These sums are aggregate replay event estimates. Missing values are null.

## Compare

```powershell
& "$out/pass_bench.exe" "$out/frame10650" dyn7 '<baseline.dxbc>' '<candidate.dxbc>'
& "$out/cast_bench.exe" "$out/frame10650"
```

The first shader is the baseline. Pass results report median GPU time per draw,
p10/p90, percent change, differing pixel count, pixels differing by more than 8/255,
and maximum per-channel error. For HDR targets it only counts pixels whose bytes differ. The baseline-versus-captured-output line helps identify
a replay mismatch. The replay starts with a cleared render target, so channels that
the shader does not write can differ from a capture containing earlier passes.

Compute passes use `--dispatch NAME=EVENT` in the extractor and `dispatch_bench.exe`, with the same arguments and
rotation as `pass_bench`. The bench reads each shader's thread group size and dispatches enough groups for the
same output, so variants may differ in group size. It counts texels whose raw bytes differ. It supports direct
dispatches with 2D texture outputs only. The shader must match the captured pass: the SSR and TAA
shaders of another version may bind other inputs.

Caster results compare recorded draw order with the fill-first ordering of recognized
caster pairs and report depth texels changed in each cascade. Check the baseline
against the captured atlas before using the benchmark to judge an optimization.
The harness is specific to the SHD-007 6144 x 9216 D32 atlas and fullscreen quads.
It does not reconstruct arbitrary blend, stencil, scissor or texture-view state.

## SHD-007 reproduction

Use the original six fullscreen frame folders (1735, 8734, 10650, 14220, 19815,
3251) and four caster folders (1735, 8734, 10650, 14220) under the local
`scratch/shd007` archive. The first shader for dyn7 is `v/patch7.dxbc`, compared
with `v/prod7-10.dxbc`. For dyn18 and vol1 use the corresponding captured
`<pass>.ps.dxbc` as baseline and compare `v/prod18-10.dxbc` and
`v/prod1-10.dxbc`. Keep #7 compiled with strict maths.

On RX 9070 XT, the December 19 paired comparison with the retained executables
matched all 18 fullscreen pixel-difference results. Median savings were 17.85%,
30.6%, and 36.45% respectively. The old/new tool timings differed by under 1%.
The two latter shaders had zero pixel changes in all six frames. #7 changed up
to 209 pixels, with up to 80 exceeding 8/255. Brave was using the GPU video
codec engine during this run.

Vehicle fill-first changed zero depth texels in all four tests. The default
binds the captured vertex streams across 16 slots. For direct comparison with
the old SHD-007 executable, use the historical four-slot replay explicitly.
Save stdout alongside the capture manifest since the first line identifies
which binding mode ran.

```powershell
& "$out/cast_bench.exe" "$out/frame10650" --legacy-four-slots
```

All four legacy runs reproduced the original atlas discrepancy counts.
Three repeat pairs on frame 8734 resolved an initial timing outlier.
The old and legacy baseline and fill-first medians agreed within 1% in
the matched runs (using the median of the three repeats for 8734).
Historical variant-specific log output was unavailable, so these comparisons
use fresh runs of the retained original executable.

| Frame | Legacy atlas mismatch | Default atlas mismatch |
| --- | ---: | ---: |
| 1735 | 77,424 | 10,133,294 |
| 8734 | 0 | 0 |
| 10650 | 0 | 0 |
| 14220 | 185 | 0 |

The frame 1735 default replay still has an unresolved discrepancy with the
captured atlas. Legacy mode preserves the old measurement method for
reproduction. Use only captures with a validated baseline for quality conclusions.

The historical aggregate target (25% across all shadow work) remains unmet
in unzoomed frames. These tests are saved-frame GPU measurements.

For TAA scoring use the separate `taa-v5/README.md` in the workspace beside the integration checkout. Its capture and scoring data stay outside Git.
