# SSR-011 | SSR v3.4 Phase 1

Run from the research/ssr34 worktree in the workspace folder. Use one GPU runner. This experiment reads saved frames only. Both runs require the archived ssr-neon-high/controls stock effect and the wot-unified-v1/scratch/ssr3 inventory, fixture manifests, captures, synthetic inputs and worker. The C++ harness includes the archived ssr31/ssr_eval.cpp for its D3D11 fixture loader and draw helpers. Keep those siblings in place.

~~~powershell
New-Item -ItemType Directory -Force scratch/ssr34
zig c++ -target x86_64-windows-gnu -O2 scripts/dev/ssr34/chain.cpp -o scratch/ssr34/chain.exe -ld3d11 -ldxgi -lole32
python scripts/dev/ssr34/events.py
python scripts/dev/ssr34/analyze.py
python scripts/dev/ssr34/chain.py
~~~

events.py runs the portable RenderDoc worker on the saved .rdc files. Optional frame numbers restrict the run. Only set SSR34_RESUME=1 for interrupted runs with identical inputs. Each job replaces both pixel shaders in memory. events-N.json holds five event-duration sweeps in ms and clear/copy metadata. The first sweep warms the GPU. analyze.py validates the stock archive, dimensions, shader identities, pass counts, filter links, order and unique event membership before writing passes.json. It prints the mean, minimum and maximum of frame medians. Inspect the event lists if the capture layout changes. The selected subtotal excludes the full shared draws and proxy dispatch with its UAV clears. Individual GPU counter durations include instrumentation effects and can serialize overlapping work. Their sum cannot determine the cost of a continuous native interval.

chain.py launches a new D3D11 process for each sequence. It reverses sequence order in block two while keeping camera order intact. Each frame has 40 GPU warmups followed by 80 measured draws of the same input. A separate destination receives the history copy on each iteration. Only the last result advances the sequence. Each chain.json sample stores the substitute stencil mask, clear plus trace, clear plus resolve and history copy durations in ms. The printed statistic excludes the artificial mask. Timestamp queries are drained in batches of eight and disjoint batches abort the run. Do not combine these results with RenderDoc event costs.

The controlled set uses 1x1 material placeholders and a different color format. It tests camera sequencing only. Neither run measures CPU hook overhead, sustained frame delivery or the difference between active play, countdown and loading. A verified active-play comparison requires matched native and candidate histories, a complete pass boundary and consistent attribution of mixed-purpose lighting and water shading. Keep the v3.3 seed patch as the independent visual floor.

## SSR-011 capture census and shared draws

Run under PowerShell 7 from the worktree. The file list and results stay in scratch/ssr34/audit. The search covers mounted local drives at the time of this run. Inspect search-errors.log for inaccessible paths. Do not mix results across different capture sets. The paired runner resumes saved samples by file stem.

~~~powershell
$a = 'scratch/ssr34/audit'
New-Item -ItemType Directory -Force $a
rg --files --hidden --no-ignore -g '*.[rR][dD][cC]' -g '!$RECYCLE.BIN/' -g '!System Volume Information/' @((Get-PSDrive -PSProvider FileSystem).Root) 2> "$a/search-errors.log" | Set-Content "$a/files.txt"
python scripts/dev/ssr34/inventory.py
python scripts/dev/ssr34/catalog.py
python scripts/dev/ssr34/links.py
python scripts/dev/ssr34/ablate.py --prepare
$frames = (Get-Content ../wot-unified-v1/scratch/ssr3/inventory.json -Raw | ConvertFrom-Json).frame
python scripts/dev/ssr34/ablate.py @frames 3963 24375 8795 24982 1474 15899 4975 2521 12313 20422 19885 17278
python scripts/dev/ssr34/paired.py
~~~

inventory.py directly opens the seven early unlogged frames and three retired Live Oaks captures in RenderDoc. catalog.py uses the capture settings, event indexes, fixture provenance and those direct results to classify files. A stock pair is positive evidence only. Missing shader metadata is not evidence that a shader was modified. links.py verifies indexed stock-pair draws, preparation, clears, copy direction, filter chains, lighting, water and the next source.

ablate.py verifies the original DXBC by FNV against the event index and rebuilds each zero-sample variant byte for byte. It changes only the named texture's sample_l instructions to mov zero with the original destination. The mixed draws retain their other inputs. Each group runs alone with the other group restored. The worker discards one warmup pair, then measures three pairs in each order. It reads the final group target outside the counters before replacement, with zero samples, and after restoration. Restoration must match exactly. Output changes establish that the sample mattered somewhere in the target. An unchanged target can still have GPU work.

paired.py subtracts the two group times within each pair, then takes a frame median and averages frame medians. Negative differences are retained. The resampling range is descriptive only because consecutive frames share scene content. These differences include compiler optimizations of dependent calculations. Water samples the merged reflection map, so this measurement cannot separate its SSR and cubemap contributions. Keep these diagnostics separate from the complete native budget.

## Fresh native baseline

The fresh 2.4.2.2 capture dataset is under scratch/ssr34/vanilla. The physical clean-client copy uses the manifest-verified signed stock executable and stock renderer configuration, with empty mod directories and system D3D11. The cloned engine preferences-path setting was adjusted for isolation, but the game still used its normal Windows profile. The original preferences were recovered and restored byte-for-byte following the capture sessions. Treat live_capture.py as an explicitly authorized clean-client capture entry point. Its profile variables are insufficient to guarantee Windows profile isolation.

Use native.py with optional captured frame stems to select the measurement set, followed by budget.py. The same RenderDoc worker used for offline stock substitutions now exports native resource links, shader identities, clears and copies and seven raw event-counter sweeps. The reflection sampling variants are generated from each capture's actual consumer shaders. The budget summary verifies native atlas size, 1440p dimensions, history copy and both filter chains, and records the active-play aggregate target and each individual native frame cap. For the selected frames, capture provenance and reproduction details see scratch/ssr34/vanilla/METHOD.md; results in scratch/ssr34/vanilla/measurements/budget.json.

## SSR-013 | Phase 2 architecture comparison

Use the same worktree and one hardware runner. Requires the sibling wot-ssr33/scratch/ssr33/diagnosis archive (base/captured, front-ring/synthetic, full_source, native_observations, patch) and wot-unified-v1/scratch/ssr3/captures. Allow 22 GiB scratch space. Run from the checkout root.

~~~powershell
New-Item -ItemType Directory -Force scratch/ssr34/phase2
zig c++ -target x86_64-windows-gnu -O2 scripts/dev/ssr34/phase2.cpp -o scratch/ssr34/phase2/bench.exe -ld3d11 -ldxgi -lole32
python scripts/dev/ssr34/phase2.py prepare bench audit
~~~

The three arguments can also be run separately in sequence. The harness compiles shaders and allocates buffers once. It uses the v3.3 D3D11 helpers and seed patch. Each frame has one unscored pair then six pairs with alternating order. GPU timestamps include geometry production, clears, seed validation or warm bypass, tile selection where enabled, projection, resolve, composition and late HDR retention. Only the prior frame supplies history. The controlled fixtures supply split depth, normal and packed color from their frozen snapshots, with validity regenerated on GPU. Captured frames use original normalized depth, G-buffer normals and later HDR. No reference imagery enters the shaders.

Inspect timing.csv, audit.json and summary.json under scratch/ssr34/phase2. Totals are medians per frame then arithmetic means by group. Stage medians need not sum to the total. The audit checks the final repetition, including every hit and composite word, protected pixels, alpha, eligibility and retained observations. The captured control must also reproduce archived patch output. A final explicitly invalidated 7632 follows the controlled sequence and is excluded from rollups. Frame groups come from archived hasSource flags. These do not implement automatic cut or countdown detection.

The budget.json active mean limit applies to the whole reflection pipeline. This comparison starts from resident half-resolution fixture inputs including resolved SSR. It excludes upstream trace, resolve, receiver and environment preparation, downstream game consumers, fixture transfers, compilation and readback. The seed and candidate share inputs, but the stock Phase 1 camera samples differ. Reject an architecture that already exhausts the budget here. Do not infer native per-frame margins or live pacing from these timings.

## SSR-014 | Phase 3 RDNA 4

Keep the Phase 2 fixture tree and audited seed outputs fixed (ddd65d1). Allow about 16 GiB more scratch space. Use one hardware runner from the worktree root.

~~~powershell
New-Item -ItemType Directory -Force scratch/ssr34/phase3
zig c++ -target x86_64-windows-gnu -O2 scripts/dev/ssr34/phase2.cpp -o scratch/ssr34/phase3/bench.exe -ld3d11 -ldxgi -lole32
python scripts/dev/ssr34/phase3.py bench audit
~~~

The fourth harness argument enables split observation storage and directs writes to the Phase 3 scratch tree. The three-argument Phase 2 mode retains its original layout. Dispatch uses one row per source plane with 3,686,400 threads each (14,400, 28,800 or 57,600 groups). Unselected 256 and tiled 256/128/64 share validation, color retention, geometry and resolve. Each frame rotates the starting variant through eight scored repetitions after a warmup. Selection includes clears and cold validation. Two extra diagnostic passes count attempted winner atomics per destination and source plane outside timing. Excess writes count all attempts after the first at each address. These are logical counts, not hardware stall or bandwidth counters.

The sign bit of nonnegative linear depth carries validity. Reject signed depth inputs. Keep the original normal and previous HDR bits. The audit checks reconstructed depth, normal, validity, HDR and all four variants' final hits and composites against Phase 2, plus exact per-address counter parity. The archived seed was checked against v3.3 in Phase 2. Rank the captures by the number of 16 × 16 tiles with at least one partially covered or missing water pixel, then split at the median. See scratch/ssr34/phase3/{timing.csv,frames.json,summary.json}. The Phase 2 timing exclusions still apply.

## SSR-015 | Phase 4 motion and camera history

Use the audited Phase 2 fixture tree including cut/7632, the archived ssr31 planar references, the ssr3 synthetic sequence, metadata and capture_worker.py, and original RDC files referenced by scratch/ssr34/job-*.json. Run the existing portable RenderDoc worker serially before the D3D11 test. The worker reads archived files only.

~~~powershell
New-Item -ItemType Directory -Force scratch/ssr34/phase4
python scripts/dev/ssr34/motion_extract.py
zig c++ -target x86_64-windows-gnu -O2 scripts/dev/ssr34/phase2.cpp -o scratch/ssr34/phase4/bench.exe -ld3d11 -ldxgi -lole32
python scripts/dev/ssr34/phase4.py register bench audit
~~~

The fifth harness argument is the extracted velocity root. Registration links full-resolution G-buffer channel 3 before SSR to the later velocity input, exports at trace time and compares current minus prior UV against camera reprojection with and without jitter. Sample opaque texels on an eight-pixel grid, then check the actual physical positions mirrored from the seed fills. The turret and pier rectangles in the bridge burst are visual sanity checks only. They are never used by the shaders.

All six policies use the 64-thread tiled split layout and GPU camera invalidation. An eye displacement of at least four world units, projection scale change of at least 10% or first ray corner displacement of at least 0.35 invalidates the previous observation. These experimental thresholds are not engine event signals. For warm starts, validate skips seed construction when history is usable. The candidate mask is local to the resolve invocation. No separate texture, frame delay, temporal blend or reference image is used. Missing velocity in controlled fixtures disables both velocity-based experiments. Age limit distinguishes the two fixture formats in this harness only.

The six policies are the seed, center-depth rejection, joint velocity and depth rejection, motion-compensated prior color, supported central prior color and its guarded version. The last requires at least one pixel of camera motion and four-neighbor depth continuity in both frames. For captures it also requires velocity agreement within half a pixel. Controlled geometry lacks object motion labels and tests only the geometric branch of this guard. Twelve repetitions in rotating order follow one warmup. Timing includes detection, mask evaluation, geometry, projection, resolve, composition and history copy. The same exclusions and stock comparison limits as Phase 2 apply. Additional tests perturb previous camera position by ten units or double its horizontal projection scale on 7632. Each must match the cold seed, and the next 7633 must match normal warm processing for each policy. These are synthetic discontinuities, not recorded zoom sequences.

See scratch/ssr34/phase4/{registration.json,timing.csv,audit.json,summary.json}. Score aligned differences of reference-relative RGB errors using virtual point reprojection and the v3.3 depth tolerance. Edge contrast measures horizontal RGB differences at reference depth discontinuities. The static planar reference can identify regressions but cannot label dynamic objects. The audit enforces bitwise seed parity, protected pixels and alpha, and counts lost reference-correct fills. Summaries report means of per-frame medians and descriptive repeat extrema. Zero temporal values on isolated frames with no aligned predecessor are undefined.

## SSR-016 | Phase 5 combined validation

Use the frozen Phase 2 input tree, Phase 4 outputs for policy 0 and the Phase 1 stock fixture dependencies. All outputs live under scratch/ssr34/phase5. One hardware runner, no client launch.

~~~powershell
New-Item -ItemType Directory -Force scratch/ssr34/phase5
zig c++ -target x86_64-windows-gnu -O2 scripts/dev/ssr34/phase2.cpp -o scratch/ssr34/phase5/bench.exe -ld3d11 -ldxgi -lole32
zig c++ -target x86_64-windows-gnu -O2 scripts/dev/ssr34/chain.cpp -o scratch/ssr34/phase5/chain.exe -ld3d11 -ldxgi -lole32
python scripts/dev/ssr34/phase5.py run stock timing quality recheck
python scripts/dev/ssr34/phase5_plots.py
~~~

The sixth harness argument selects candidate or seed. Both read the same frozen inputs. The candidate runs Phase 4 policy zero with compact observations, 64-thread tiled projection and camera checks. It does not consume velocity. The seed uses the 256-thread v3.3 patch and full observations. Phase 5 writes to separate folders for every pass. Only the last scored pair of hit and composite buffers per frame and pass is read back. Compare all these files against frozen outputs and record DXBC SHA-256 per build. Use the same candidate for all image, submission and timing checks. Run, stock, timing, quality and recheck can be invoked separately in order.

Each pass warms each frame once then takes eight measurements with the previous observation held constant until advancing. Within each frame take the median across repeats then the median across three passes. Average the resulting per-frame values. CPU submission uses QueryPerformanceCounter around D3D11 commands including timestamp insertion, excluding query wait, uploads, loading and readback. The follow-up changes isolated frame order and preserves both full bursts. Stock timing measures only trace, resolve, clears and history copy on corresponding fixtures. Never add it to or substitute it for the separately captured native graph. See build.json, frames.json, quality.json, summary.json, recheck.json and the raw per-pass CSV files.

## SSR-017 | Direct observation redesign

From the same isolated checkout, preserve the Phase 2 input tree, Phase 4 sequence and outputs, and Phase 5 quality.json and frames.json. Build one hardware runner for all layouts. Run serially on the 9070 XT.

~~~powershell
New-Item -ItemType Directory -Force scratch/ssr34/redesign
zig c++ -target x86_64-windows-gnu -O2 scripts/dev/ssr34/direct.cpp -o scratch/ssr34/redesign/mixed.exe -ld3d11 -ldxgi -lole32
python scripts/dev/ssr34/redesign.py run direct tiles mixed mixed2 mixed3
python scripts/dev/ssr34/redesign.py combine
~~~

The optional command below reproduces the rejected split projection experiment. It deliberately exits with a parity failure on the measured setup. Audit an existing run without invoking D3D11 by passing just its label.

~~~powershell
python scripts/dev/ssr34/redesign.py run planes
~~~

All layouts read resident full-resolution depth and normals and reconstruct validity when sampled. Only the prior HDR resource is bound as a shader input. Each path resolves and composes together, retaining a diagnostic hits UAV so its cost is included. Each 16 × 16 demand tile expands by one tile in every direction to cover the 12-pixel splat bound. The direct path appends each distinct cold seed once and dispatches the compacted list. The tiles path groups source lanes into 8 × 8 blocks and packs prior receiver signs and eligibility. The planes experiment specializes current and previous traversal. Mixed uses tile traversal for explicit starts and separate 64-thread linear dispatches when a prior frame was supplied. The GPU camera checks still reject incompatible prior frames. The shader file name selects the matching dispatch and buffer layout.

Each frame warms up one pair and scores twelve alternating pairs. Mode 0 includes explicit history copies. Mode 1 alternates producer buffers and requires depth, normals and HDR to survive for the next frame. The latter is a conditional cost estimate. Both tiled modes include the packed mask copy. Extra storage in the harness isolates repetitions so the same prior data survives every trial. The order and five extra reset/recovery probes come from Phase 4. Check the last repetition of both paths against frozen v3.3 hashes. Mixed summary uses the median of three pass medians per frame then the arithmetic mean by group. Stage medians may not sum to the total. The same timing exclusions as Phase 5 apply.

## SSR-018 | Receiver tracing in the water merge

`receiver/` replays the native reflection chain of the 18 vanilla frames, fuses the filter draws into compute and recovers missing reflections inside the water merge. It needs the Phase 2 fixtures and the planar references. Export first with `native_export.py`, then `script.py`. Build the two programs one after the other because they share the zig cache.

~~~powershell
zig c++ -target x86_64-windows-gnu -O2 -std=c++20 scripts/dev/ssr34/receiver/bench.cpp -o scratch/ssr34/receiver/bench.exe -ld3d11 -ldxgi -lole32
zig c++ -target x86_64-windows-gnu -O2 -std=c++20 scripts/dev/ssr34/receiver/quality.cpp -o scratch/ssr34/receiver/quality.exe -ld3d11 -ldxgi -lole32
python scripts/dev/ssr34/receiver/validate.py final90
python scripts/dev/ssr34/receiver/timing.py scratch/ssr34/receiver/final/pass0.txt scratch/ssr34/receiver/final/pass1.txt scratch/ssr34/receiver/final/pass2.txt
~~~

`bench.exe <modes> <reps> <out> <verify> <folders>` takes `native`, `fused` or `<label>:<DEFINES>`; the frozen build is `final:`. Verify mode compares every native draw with its capture.

Result: 0.802 of native mean cost and no slower frame. Quality passes on the captured and warm groups and fails several controlled motion phases, so this is not a finished replacement.

## SSR-019 | Receiver fixes and the water surface

Set `SSR34_OUT` to a new folder so the SSR-018 evidence stays as it is. The programs, labels and exports are then read and written there. The native chains of SSR-018 can be reused as they are.

~~~powershell
$env:SSR34_OUT = 'scratch/ssr34/receiver2'
python scripts/dev/ssr34/receiver/native_export.py --water
python scripts/dev/ssr34/receiver/script.py --water
python scripts/dev/ssr34/receiver/validate.py final2:
~~~

`--water` exports only the water surface draws, which are replayed apart from the chain. `water.hlsl` replaces the stock pixel shader `051129e047d46922` in every mode with a colon, such as `f:`. `validate.py` takes `--tune` or `--holdout` to score one half. Add `--scores` for trial variants: it deletes the hit and merge images of that run after scoring, about 2 GB. Do not reject variants on the QUICK list of `score.py`. It has no slow yaw or fast tilt frame and includes two held-out ones.

Result: 0.822 of native mean cost, with the worst frame at 0.995. Captured, warm, controlled and reverse pass on the full table. Still, slow yaw, fast tilt and stop fail, and warm fails on the held-out frames alone, so this is still not a finished replacement.
