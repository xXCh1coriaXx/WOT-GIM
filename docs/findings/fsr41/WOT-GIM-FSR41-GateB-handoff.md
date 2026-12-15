# WOT G.I.M | FSR 4.1 Gate B — handoff to Codex

12 December 2026 · from Claude Opus 5.5 · RX 9070 XT · 2560×1440 · read with `WOT-GIM-FSR41-plan.md` §4 and `WOT-GIM-FSR41-GateB-Opus.md`

**State: setup is done and verified, the design is fixed, and only the shaders are written. The C++ prototype, tests and measurements are not started.** Nothing in the game, proxy, mod repo, settings or drivers was touched. Nothing was committed. Everything lives in `D:\World of Tanks MOD\fsr41-lab\` (not a git repo; keep `third_party/` out of any repo, since SDK binaries must not be redistributed).

## 1. What is already in place (verified)

| Item | Location | Facts |
|---|---|---|
| FFX API headers, SDK tag v2.4.0 | `fsr41-lab/third_party/ffx/include/{api/include, api/include/dx12, upscalers/include}` | `ffx_api.h`, `ffx_api_types.h`, `ffx_api_loader.h`, `ffx_api_dx12.h(.hpp)`, `ffx_upscale.h(.hpp)`. The folder layout matches the SDK, so `upscalers/include/ffx_upscale.h` resolves `../../api/include/...` |
| Signed DLLs | `fsr41-lab/third_party/ffx/bin/` | `amd_fidelityfx_loader_dx12.dll`: 39 184 B, Authenticode **Valid**, AMD, FileVersion **2.3.0.4555** (the loader version was not bumped at the 2.4.0 tag; note it in the report), SHA-256 `E2191D3C0828BE45EB8AFFD4E3EC0378F2293ADC345B772A7170EDCF3B021ECB`. `amd_fidelityfx_upscaler_dx12.dll`: 57 664 272 B, **Valid**, AMD, FileVersion **4.1.2.4555**, SHA-256 `AAD4FCCCCB29084A655F9A4F9F613BD22C8C03FB4A0F8840148CC6543B4CCACE`. Also `amd_fidelityfx_loader_dx12.lib` |
| SDK docs and licence | `fsr41-lab/third_party/ffx/docs/{super-resolution-ml.md, ffx-api.md}`, `third_party/ffx/license.md` | Read both docs before coding (key points in §3) |
| D3D12 Agility SDK 1.621.0 (Microsoft NuGet) | `fsr41-lab/third_party/agility/` | `D3D12Core.dll` and `d3d12SDKLayers.dll` (x64), plus the `.nupkg`. **Use it only for the debug build**: export `D3D12SDKVersion = 621` and `D3D12SDKPath = ".\\D3D12\\"` from the exe, and copy the two DLLs to `<exe dir>\D3D12\`. The release and benchmark build must use the OS runtime (no exports) |
| Shaders | `fsr41-lab/src/shaders.hlsl` | Written, **not yet compiled**. See §4 |

**Environment facts:**
- The only compiler is **zig 0.17.1** (clang with a MinGW target). There is no MSVC, no Windows SDK, no cmake and no dxc. zig's MinGW headers include `d3d11_4.h`, `d3d12.h`, `dxgi1_6.h`, `d3dcompiler.h`, `d3d12sdklayers.h`, and import libs `d3d11`, `d3d12`, `dxgi`, `d3dcompiler_47`. The proxy is built the same way (`wot-unified-v1/shadows/proxy/build_proxy.py`), so copy its zig flags.
- **Define `WIDL_EXPLICIT_AGGREGATE_RETURNS`** before including the D3D12 headers. Without it, struct-returning COM methods (`GetCPUDescriptorHandleForHeapStart`, `GetDesc`) use the wrong ABI under the MinGW Itanium ABI. With it, the out-param form plus an inline wrapper both exist, so `ffxApiGetResourceDX12()` in `ffx_api_dx12.h` still compiles.
- Shaders compile at runtime through `D3DCompile` (System32 `D3DCompiler_47.dll`) as SM 5.0 DXBC. D3D12 accepts `cs_5_0` and `ps_5_0` DXBC. The FSR DLL itself needs CS 6.6 from the driver, not from us.
- **No D3D debug layers are installed in Windows** (`d3d11_1sdklayers.dll` and `D3D12SDKLayers.dll` are missing from System32). D3D12 is covered by the Agility package above. **D3D11 debug validation is a blocker**: it needs the Windows "Graphics Tools" optional feature, which is a system change and was not installed. Ask the user before enabling it. Until then, D3D11 creation with `D3D11_CREATE_DEVICE_DEBUG` will fail with `DXGI_ERROR_SDK_COMPONENT_MISSING`; detect this and report it.
- WoT was not running during this session. Re-check `WorldOfTanks.exe` before any benchmark, and never benchmark while the game or another heavy GPU job runs.

## 2. Required layout and outputs

```
fsr41-lab/
  src/lab.cpp          single C++ file, all modes (to write)
  src/shaders.hlsl     done
  build.ps1            zig c++ -O2 release exe + -DLAB_DEBUG debug exe (Agility exports)
  build/               fsr41lab.exe, fsr41lab_debug.exe (+ build/D3D12/ for the debug exe)
  results/             info.json, quality.json, interop.json, bench.json, png/
  README.md            exact commands, results, blockers (the Gate B report)
```

Load the loader with `LoadLibraryExW(<abs path to third_party/ffx/bin/amd_fidelityfx_loader_dx12.dll>, …, LOAD_WITH_ALTERED_SEARCH_PATH)`. Do **not** copy the DLLs next to the exe. The loader searches for effect DLLs in this order: an already-loaded module, then the exe folder, then the loader folder. After context creation, log the actual path of the loaded upscaler module (`GetModuleHandle` + `GetModuleFileName`). Run `WinVerifyTrust` on both DLLs before loading, and refuse to load if either check fails.

## 3. FSR API facts that drive the design (from the 2.4.0 docs and headers)

- **Context creation:** `ffxCreateContextDescUpscale` with `flags = ENABLE_HIGH_DYNAMIC_RANGE | ENABLE_DEPTH_INVERTED | ENABLE_AUTO_EXPOSURE` (+ `ENABLE_DEBUG_CHECKING` in the debug build), and `maxRenderSize = maxUpscaleSize = 2560×1440` (NativeAA = 1.0×). Do not set `DEPTH_INFINITE`: WoT's far plane is finite. Chain these into `header.pNext`:
  - `ffxCreateContextDescUpscaleVersion{version = FFX_UPSCALER_VERSION}` (mandatory since SDK 2.1)
  - `ffxCreateBackendDX12Desc{device}`
  - `ffxOverrideVersion{versionId}`
- **Pin the provider.** Enumerate with `ffxQueryDescGetVersions` (`createDescType = FFX_API_CREATE_CONTEXT_DESC_TYPE_UPSCALE`, `device` set; call once for the count, then again to fill). Pick the entry named exactly `FSR 4.1.2`, without the trailing ` *` (driver versions carry ` *` and bit 31 of the id). Supplying an override disables automatic driver substitution. After creation, query `FFX_API_QUERY_DESC_TYPE_GET_PROVIDER_VERSION` and fail unless the name starts with `FSR 4.1`. Log every listed version, including any driver one.
- **Memory:** `ffxQueryDescUpscaleGetGPUMemoryUsageV2` (null context, before creation) and `…GetGPUMemoryUsage` (after). AMD's working-set figures are 81 MB at 1080p and 318 MB at 4K, so expect roughly 140 MB at 1440p. Also record `IDXGIAdapter3::QueryVideoMemoryInfo(LOCAL)`.
- **Dispatch (`ffxDispatchDescUpscale`):**
  - Inputs: colour R11G11B10_FLOAT linear HDR, depth R32F device Z, motion RG16F.
  - Output: a UAV texture.
  - `renderSize = upscaleSize = 2560×1440`.
  - `motionVectorScale = (−W, −H)` (WoT stores current UV minus previous UV; FSR wants current→previous in pixels).
  - `jitterOffset` in pixels.
  - `preExposure = 1`, `frameTimeDelta` in **ms**.
  - `cameraNear = 0.25`, `cameraFar` per view (20000 in the new captures).
  - `cameraFovAngleVertical` in radians (53.44° unzoomed).
  - `viewSpaceToMetersFactor = 1`.
  - `enableSharpening = false`.
  - `reset` on the first frame, on cuts and after any skipped frame.
- **Conventions:**
  - Motion vectors must **not** contain jitter unless `ENABLE_MOTION_VECTORS_JITTER_CANCELLATION` is set. WoT's vectors appear jitter-free, so start with cancellation off.
  - AMD's jitter convention shifts the projection by `(+2jx/W, −2jy/H)`. Codex measured WoT's offsets as exactly `(Δm20·W/2, −Δm21·H/2)`, so WoT pixel jitter = `g_TAAParams.xy·(W,H)` should map directly to `jitterOffset`. **The synthetic test must confirm both signs empirically.**
  - AMD's recommended sequence for 1.0× is Halton(2,3) with `ceil(8·1²) = 8` phases (`GETJITTERPHASECOUNT` / `GETJITTEROFFSET` queries). WoT uses 4 phases: `(−0.125,−0.375)`, `(+0.375,−0.125)`, `(+0.125,+0.375)`, `(−0.375,+0.125)`.
- **State handoff:** pass resource states in `FfxApiResource.state` (`COMPUTE_READ` for inputs, `UNORDERED_ACCESS` for output). Shared resources sit in `COMMON` between APIs, so add explicit barriers COMMON→NON_PIXEL_SHADER_RESOURCE / UNORDERED_ACCESS before the dispatch and back to COMMON after. Avoid `ALLOW_SIMULTANEOUS_ACCESS` unless sharing fails without it, because it may disable compression; log if it is needed. After `ffxDispatch`, re-set your own descriptor heaps before recording more of your own work.

## 4. `shaders.hlsl` contract (already written)

`cbuffer Frame : b0` is 24 dwords / 96 bytes. The matching C struct is:

`uint32 sizeX, sizeY, frame, sceneId; float jitterX, jitterY, panX, panY, panPrevX, panPrevY, objX, objY, objPrevX, objPrevY, bandY, bandYPrev, near, far; uint32 flags, loadIters; float pad[2];`

In flags, bit 0 quantises depth to 24-bit unorm (so DX12-only output matches the bridge's D24 path bit-for-bit), and bit 1 writes an exact frame stamp at pixel (0,0) (`stampColour(f)`: R = f%61+1, G = (f/61)%61+1, B = 1, all exact in R11G11B10).

**Scene** (`scene(float2 s)`, s = unjittered screen pixels; a pixel centre p is sampled at `p − jitter`):
- sky band (y < 220, depth 0, no motion, sun HDR 40)
- background (z = 100: rotated thin grid, checker, near-Nyquist fabric strip, sparse HDR sparkles; motion = pan delta)
- five 0.35-px wires (z = 40, parallax 2.5× pan)
- an opaque textured rounded rectangle (z = 12, its own motion, HDR specular dot)
- a translucent striped band (α 0.45) that writes **no** motion

`sceneId` switches the content for the camera-cut test. Depth is reversed and finite. Motion = displacement / size.

| Define | Stage | Bindings | Use |
|---|---|---|---|
| `CS_SCENE` | cs_5_0 | u0 colour R11G11B10, u1 depth R32F, u2 motion RG16F | DX12-only scene |
| `CS_REF` | cs_5_0 | u3 RGBA16F | 8×8 supersampled box-filter reference. Alpha = layer bits of the centre sample: 1 object, 2 band, 4 wire, 8 sky |
| `VS_FS` + `PS_SCENE` | vs/ps_5_0 | RT0 R11G11B10, RT1 RG16F, SV_Depth into D24S8 | D3D11 producer (realistic game formats). Depth state: write on, func ALWAYS |
| `CS_PACK` | cs_5_0 | t0 colour, t1 depth (R24_UNORM_X8_TYPELESS SRV), t2 motion → u0/u1/u2 shared | Fused D3D11 transport pass |
| `CS_DEPTH` | cs_5_0 | t1 → u1 | Depth-only conversion, for the "CopyResource colour/motion + convert depth" variant |
| `PS_CONSUME` | ps_5_0 | t0 HDR → B8G8R8A8 RT | Stands in for `combined_hdr_resolve` |
| `CS_LOAD` | cs_5_0 | u4 R32F, `loadIters` | Calibratable synthetic GPU load (~4–5 ms) for "loaded" benchmarks |

For D3D12, use one root signature: param 0 = 24 root constants at b0, param 1 = UAV table u0–u3.

## 5. Design to implement (`lab.cpp` modes)

1. **`info`.** Select the high-performance adapter (`EnumAdapterByGpuPreference`) and use that same `IDXGIAdapter` for D3D11 (`D3D_DRIVER_TYPE_UNKNOWN`). Log:
   - name, vendor/device id, LUID, dedicated VRAM
   - UMD driver version (`CheckInterfaceSupport(__uuidof(IDXGIDevice))`) and Windows build (`RtlGetVersion`)
   - `D3D12Core.dll` path and version actually loaded, and highest shader model (probe 6.9 down to 6.6)
   - D3D12 format support for R11G11B10/R32F/RG16F: UAV typed store/load, and whether R11G11B10 can be the FSR output
   - D3D11 `OPTIONS5.SharedResourceTier`, and whether `ID3D11Device5`/`ID3D11DeviceContext4` are available
   - FFX version list, pinned id, provider name after creation, memory before/after, context-creation CPU time
2. **`quality`** (B1, DX12 only, must pass before any interop). Run 160 frames per experiment:
   - Schedule:
     - frames 0–59: still camera, object moves (+3.3, sinusoidal y)
     - frames 60–119: pan (2.7, 0.9) px/frame
     - frame 120: cut (`sceneId = 1`, zero motion, `reset`)
     - frames 121–159: still camera
     - the band moves 2 px/frame upward throughout
   - Each frame: scene CS → reference CS → FSR (or copy for no-AA) → read back output (R11G11B10) and reference (RGBA16F) → CPU metrics in tonemapped space x/(1+x).
   - Experiments:
     - `noaa`
     - `fsr_amd` (Halton-8, correct signs)
     - `fsr_mvflip`
     - `fsr_jitflip`
     - `fsr_wot4`
     - `fsr_nojitter`
     - `fsr_noreset`
     - `fsr_amd_repeat` (determinism: compare frames 59/119/159 bitwise against `fsr_amd`)
   - Metrics:
     - RMSE overall, on the object, on static background and in the **disocclusion trail** (object rectangle at frames f−1..f−8 minus at f, computed on the CPU from the known positions)
     - temporal instability = mean |out_f − out_{f−1}| on static background in frames 10–59
     - NaN/Inf count
     - orientation/shift = argmin MAE over integer shifts ±2 against the reference (expect 0,0)
     - cut ghosting in frames 120–123, with and without reset
   - Aggregate per phase (A 10–59, B 70–119, C 130–159). Save 640×360 PNG crops (stored-deflate PNG writer) for the reference, `noaa`, `fsr_amd`, `fsr_mvflip`, `fsr_jitflip` and `fsr_wot4` at frames 55 and 110.
   - Expected: `fsr_amd` beats `noaa`; the flipped variants are clearly worse. That proves the sign conventions for the real game. Then compare WoT's 4-phase sequence with Halton-8 on the same synthetic scene. **Never re-label recorded game inputs with a different jitter.**
3. **`interop`** (B2 correctness). Create every shared resource **on D3D12** with `D3D12_HEAP_FLAG_SHARED`, `ALLOW_UNORDERED_ACCESS` and state COMMON, then `CreateSharedHandle` → `ID3D11Device1::OpenSharedResource1` (close the handles afterwards).
   - Transport set: colour R11G11B10, depth R32F, motion RG16F, output R11G11B10, about 59 MB. A 256-B stamp buffer is opened in D3D11 as `ID3D11Buffer`; if buffer sharing fails, fall back to a 1×1 R32_UINT texture and log it.
   - Two shared fences (`D3D12_FENCE_FLAG_SHARED` → `ID3D11Device5::OpenSharedFence`): **ready** (D3D11→DX12) and **done** (DX12→D3D11), with monotonic values.
   - **Per-frame CPU order (no waits on unsubmitted values):**
     1. Record the DX12 list first. If recording fails, take the stock path: D3D11 produce + consume only, with no signal and no wait.
     2. D3D11: produce, then pack, then `Signal(ready, v)`, then `Flush()`.
     3. DX12: `queue->Wait(ready, v)`, `ExecuteCommandLists`, `Signal(done, v)`.
     4. D3D11: `Wait(done, v)`, then `CopyResource(colourRT ← sharedOut)` (WoT writes the resolve back into the same HDR target), copy the stamp to a staging ring, then consume, then `Flush()`.
   - Tests:
     - **Identity round trip:** the DX12 side does `CopyResource(out ← colour)` and `WriteBufferImmediate(stamp, f)`. Validate the colour pixel (0,0) == `stampColour(f)` and stamp == f asynchronously, 3+ frames later, with `Map(DO_NOT_WAIT)`, outside the timed path.
     - 1 vs 2 transport sets. One set is safe because the D3D11 queue serialises, so prove it.
     - Injected failure (a) before the D3D11 signal and (b) after the signal but before DX12 execute. Both must leave no D3D11 wait, recover, and use FSR `reset` on the next good frame.
     - Resize 2560×1440 → 1920×1080 → back (drain with a CPU fence wait, release, recreate).
     - Teardown with no leaks (`ReportLiveDeviceObjects` in debug).
     - **Bridge parity:** FSR through the bridge vs DX12-only FSR on identical frames (depth quantised); expect bit-exact or report the difference.
     - A watchdog: a frame not complete within 2 s counts as a hang and aborts.
     - Run everything under the debug exe (D3D12 debug layer + FFX `DEBUG_CHECKING` + message callback), and dump info-queue errors and warnings.
4. **`bench`** (B2 cost). Use the release exe and the OS runtime. Keep 3 frames in flight (throttle with a D3D11 event-query ring, excluded from submit time). The timed path has no allocations, readbacks or object creation.
   - Configurations:
     - **C0 D3D11 control:** produce + consume.
     - **C1 DX12-only FSR:** scene CS + FSR, with D3D12 timestamps around FSR.
     - **C2 identity bridge**
     - **C3 bridge + FSR**
     - Variants: pack fused vs CopyResource + depth CS; DX12 **direct vs compute** queue; idle vs loaded (`CS_LOAD` calibrated to ~4–5 ms); optional paced loop at 180 FPS (user's display; high-resolution waitable timer) measuring intervals between GPU completion timestamps.
   - D3D11 timestamps per frame:
     - T0 start
     - T1 after produce
     - T2 after pack
     - T3 after wait + writeback; T3 − T2 = sync latency + DX12 work
     - T4 end
   - D3D12 timestamps bracket the DX12 list. Also record the CPU submit time (QPC, including `ffxDispatch` on its own), wall-clock throughput, VRAM and the debug-free run.
   - Schedule: 3+ runs per configuration, alternating order; 300 warm-up + 4000 measured frames per run, so p99.9 rests on ~12k samples.
   - Report cold initialisation (context creation, first frame) separately. Give count, median, p95, p99, p99.9, run spread, and stalls (frames > 2× median).
   - **Bridge overhead** = e2e(C3) − e2e(C0) compared with FSR alone (C1). Compare with the stock TSSAA three-draw median of **0.2461 ms** (rough capture timing, not live headroom).

## 6. Known constraints and decisions

- Out of scope until Gate C is authorised: the game, the proxy (`wot-unified-v1/shadows/proxy`), the mod repo, `preferences.xml`, drivers, deployment, commits.
- No frame generation, no sharpening, no driver override, no silent FSR 3 fallback.
- Feed the raw input of TAA #9 (linear HDR, before the stock exposure/√/luma transform), never the stock resolved colour. The HDR target and the stock destination can alias, so preserve the raw scene first (the pack copy does this).
- Keep stock `taa#5` (full-resolution outlines), `taa#6` (AO/contact shadows), velocity downsampling, SSR, bloom, grading and UI.
- The five TSSAA captures are not consecutive. Never feed them as adjacent frames.
- Pass condition (plan §4): correct provider, no stale output or hangs, clean debug validation (D3D11 part blocked, see §1), repeatable quality, and an extra cost that fits measured headroom. Live headroom is unknown, so report costs and leave the performance decision open.

## 7. Open blockers for the user

1. **The D3D11 debug layer** needs the Windows "Graphics Tools" optional feature (a system change). Get the user's OK, or report the D3D11 validation gap.
2. **Their FPS cap** (the display is 180 Hz, the cap is unknown) is needed to turn costs into a budget verdict.
