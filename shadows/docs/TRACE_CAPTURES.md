# Frame tracer and captures (for agents)

The D3D11 proxy can record what the game actually renders, so shader and shadow questions
can be answered from data instead of guesses. Captures taken so far are archived in
`E:\WoT MOD CACHE AND SHIT\shadow_traces\`: start with `EU_2.4.2.1\README.md`, which
lists each capture's scene and shader state. Each capture is about 1 GB: read slices, don't load
whole folders.

| Set (folder under `shadow_traces\`) | Captures | Scene |
|---|---|---|
| `EU_2.4.2.1` | 16 (`cap_20261208_134810` ... `140216`) | First survey: tanks, tower, landscape, rocks. See its `README.md`. |
| `EU_2.4.2.1_tracks` | `cap_20261208_204613`, `_204617` | Fender shadow lost on the upper track run |
| `EU_2.4.2.1_rocks` | `cap_20261208_205638`, `_205640`, `_205643`, `_205645` | Rocks turning black up close (far to close) |
| `EU_2.4.2.1_rocks2x` | `cap_20261208_211726`, `_211730` | Same rocks with a 2x atlas test |
| `EU_2.4.2.1_tankvs` | `cap_20261208_213200`, `_213202`, `_213205` | Tank casters, first captures with the `vs` column. The shadow-pass VS ownership table below comes from all three. `shaders_20261208_213058.txt` is the session's shader log. |

`analysis\` holds the replay tools and comparison images.

## Taking a capture
1. In `<game>\win64\eu_shadow_proxy.ini` set `Trace=1` (optional `TraceDraws=8000`).
   The proxy reads the ini at game start. The game must be closed to replace `d3d11.dll`,
   so build with `python -B shadows\proxy\build_proxy.py` first.
2. In game, press F10. The game pauses for 1-3 s while it writes
   `win64\shadow_trace\cap_<yyyymmdd_hhmmss>\`. The log line `Trace: capture done` in
   `win64\eu_shadow_proxy.log` gives draw and dump counts.
3. Move captures off C: when done (about 1 GB each), and set `Trace=0`, or remove the key.
   `Trace` is not a key the app writes, so `_proxy_ini_is_generated` treats the ini as
   foreign while the key is set.

Trace mode never changes rendering beyond the normal TankPort settings. With `Enabled=0`, or
in the RU client `Tanki.exe`, it observes only: no atlas scaling, D32 upgrades, binary
patches or latency changes. `Tanki.exe` is wrapped only when `Trace=1`.

Code: `shadows/proxy/trace.{h,cpp}`. Hooks in `proxy_d3d11.cpp`: `CreatePixelShader`, all
Draw* calls, both `OMSetRenderTargets*` calls and `ExecuteCommandList`. Config lives in
`config.cpp` (`Trace`, `TraceDraws`, Tanki neutralisation). The WARP test "Trace capture"
in `build_proxy.py` covers it. The env var `EU_SHADOW_PROXY_TRACE_NOW=1` starts a capture at
device creation (tests only).

## Files in a capture
- `draws.csv`: one row per immediate-context draw. Columns:
  - `ps`: FNV-1a-64 hash of the pixel-shader bytecode.
  - `vs`: FNV-1a-64 hash of the vertex-shader bytecode (right after `ps`). Only captures from `cap_20261208_213200` on have it.
  - `rt0`/`dsv`: pointer, width, height and DXGI format of the bound targets.
  - `vp_*`: viewport 0.
  - `depth_bias`, `slope_bias`, `bias_clamp`, `cull`: the rasterizer state.
  - `srvs`: the pixel-shader SRVs, as `tSLOT:ptr:WxH:fmt:bindflagshex;`.
  Deferred contexts are only counted; the game draws everything on the immediate context.
- `rt_dNNNNN_oK_<pshash>.wtrc`: the content of render target K, or of the DSV when no RTV is
  bound. It is saved at the end of a run of draws into the same target. Each (target, first
  shader) pair is saved once, so almost all dumps come from the first frame. NNNNN is the
  run's first draw. Targets over 64 MB are skipped.
- `depth_dNNNNN_tS_WxH.wtrc`: each depth-stencil texture read as an SRV, saved once: shadow
  atlases, ASM, tree atlas and scene depth.
- `cb_<pshash>_sN_dNNNNN.bin`: constant buffers 0-3, raw bytes, saved once per pixel shader.
- `preview.png` and `summary.txt` are made by `trace_analyze.py preview`.
- `.wtrc` format: a 24-byte header of six uint32 values (magic `WTRC`, version 1, width,
  height, DXGI format, bytes per pixel), then the rows. Format 87 (BGRA8) is stored
  **B,G,R,A** in memory, so shader `o0.x` is byte 2.

## Analysis
```powershell
python -B shadows\trace_analyze.py index "C:\Games\World_of_Tanks_EU_(2)" "A:\Games\Tanki_PT"   # ~1 min
python -B shadows\trace_analyze.py summary <cap_dir>
python -B shadows\trace_analyze.py preview <cap_dir>
python -B shadows\trace_analyze.py png <cap_dir>    # every .wtrc -> PNG (slow, large)
```
- `index` hashes every DXBC blob in `shaders.pkg` and in installed `.wotmod` files into
  `shadows/shader_index.json`. Run it again after a client patch or a shader-mod change.
- In the index, shader names look like `EU:ssao/ao.10.dx11.fxo#3`: the effect file and the
  blob index inside its `effect`. `EU-mod:` means our patched effect.
- `shader_index.json` maps a hash to only the **first** fxo that contains it, so shared shaders get
  misleading names (the shared depth PS `a71b9f8c` shows as `wg_controlPointFlag#10`). To decide
  whether a shader is tank-only, scan every fxo in `res/packages/shaders.pkg` with
  `trace_analyze.dxbc_blobs` + `fnv1a64` and collect all owners.
- About 2% of draws are unindexed. Those are UI (gameface) shaders compiled at runtime.
- To disassemble a stage, load `effect.extract_stages` (or the blob index from
  `trace_analyze.dxbc_blobs`) and call `D3DDisassemble` from `d3dcompiler_47.dll`.

## EU 2.4.2.1 frame layout (from these captures)
The order within a frame:
1. Terrain virtual texture
2. G-buffer (`PBS_*`, 4 MRTs)
3. Dynamic-shadow casters (8192x12288 D32 atlas: cascade 0 = 8192², cascades 1-2 = 4096²;
   slope bias 0.4, depth bias 0, cull back; rigid tank casters front-cull since the
   `FrontCullCasterVS` fix below). The atlas pass is the draws with `dsv_w` 8192.
   `cull` in `draws.csv` is the D3D11 enum: NONE=1, FRONT=2, BACK=3.
4. Tree casters (1024x2048)
5. `volumetric_shadows` (godrays)
6. hi-Z (`auxiliary/hierarchical_z`, R32F 1280x1360 with mips)
7. `ssao/ao#13`, which copies the hi-Z into a half-res **R16F** "low-precision depth"
8. `ssao/ao#3` (AO)
9. `ss_shadows` (contact shadows)
10. AO TAA and bilateral blur/upsample into the shadow-mask RT
11. Receivers write the mask RT (BGRA8). Shader channels, which land in memory as B,G,R,A:
    - `dynamic_shadows#7/#18`: o0.x
    - `asm#35`: o0.y and o0.z
    - `volumetric_shadows#1`: o0.x
12. Lighting (`resolve_lighting`), water, particles, TAA, bloom, `combined_hdr_resolve`,
    then the gameface UI.

## Findings so far (2026-12-08)
- **Dark arcs on zoomed objects** were SSAO, not shadows. R16F depth keeps about 11 bits,
  so a distant surface becomes depth terraces (the water tower: 551 distinct R32F depths,
  15 after R16F). SSAO shades each step.
  - Fix: `shadows/ao_kernel.py` repoints ao stages 1-4 from t0 (R16F) to t2 (R32F hi-Z).
  - Our contact shadows (`ss_shadows_kernel.py`) now ray-march the hi-Z too.
  - Verified: band amplitude in the blurred AO went from 6.47 to 0.10 (capture 135144 vs 140059).
- The cast-shadow mask on the tower was clean. Shadow bias and filter changes can't fix banding.
- Plate-edge teeth: self-shadowing acne on **sun-facing** armour, not the terminator.
  - Evidence (mask `o0.x`): on lit tank pixels, the false partial shadow grows as the
    geometric N·L falls: 0.03 at N·L > 0.7, up to 0.4-0.5 at N·L < 0.2. Captures 135158,
    140209, 140212 and 140216 all show it.
  - Cause: the stock receiver (`dynamic_shadows#7`) binds only hi-Z and the atlas, and has no
    receiver bias. The proxy scales the stock caster slope bias 2.0 by `SlopeBiasScale` 0.20,
    to 0.4. That is less than half a texel, while the 6x6 kernel spans ±2.5 texels.
  - In sniper zoom, the tank sits in cascade 2: a light-space strip of about 8.5 x 54 m
    (texels about 1 x 6.6 mm).
  - Fix (2026-12-08): `shadow_kernel.py` adds a receiver slope-scaled bias to stages 1-16.
    It takes the receiver plane slope from screen derivatives, biases 3 texels and clamps the
    result at `RECEIVER_BIAS_LIMIT` (3.4e-5, about 2 cm; now 8.5e-6, about 0.5 cm, see the
    track-shadow fix below). The secondary cascade slope is taken before its branch.
  - GPU replay of the captured inputs (RX 9070 XT): false shadow per N·L bin drops to
    0.01-0.05 (0.13 in the most grazing bin of 140209), and 95.5-99.8% of hard shadow is
    kept. No pixel gets darker.
  - Cost on the full-screen pass at 1280x1360: old 0.092-0.100 ms, new 0.088-0.095 ms per
    draw. No measurable increase.
  - Replay and emulator tools: `E:\WoT MOD CACHE AND SHIT\shadow_traces\analysis\tools`
    (`runreplay.py <cap>`). Comparison images are in `analysis\`.
- The window renders at 1280x1360 (no upscaler), so every edge is coarser than at native
  1440p+.
- SSAO stages 9-10 (the G-buffer-only variant, no hi-Z bound) still read R16F. They were
  not used at these settings.

## Track/fender shadow loss and the tank front-cull fix (2026-12-08)
Captures: `EU_2.4.2.1_tracks\cap_20261208_204613` and `_204617`. The fender's shadow on the upper
track run was lost. Two causes:
- **Receiver bias erodes the fender's shadow edge.** Coherent lost pixels by bias cap:

  | Capture | 2 cm | 1 cm | 0.5 cm |
  |---|---:|---:|---:|
  | 204613 | 403 | 211 | 102 |
  | 204617 | 1779 | 1453 | 989 |

  A signed per-tap planar bias (emulated) still lost about 1000 pixels in 204617.
- **Contact shadows (`ss_shadows`) are view-dependent.** No parameter stabilises them: the
  617/613 ratio stays 0.86-0.88 across steps 32, no jitter, thickness 3%, ray 12% and fade 1.

**Fix:** the proxy front-face culls rigid tank casters in the shadow pass (a front-culled caster
writes the far surface, so the receiver bias can shrink).
- It is keyed on the **vertex-shader bytecode hash** (FNV-1a 64), because the depth PS is shared
  with world geometry. Ini key `FrontCullCasterVS` (hex list, up to 16). A matching VS is
  registered at `CreateVertexShader` (max 64 objects). Only active in the shadow pass;
  `RSGetState` still returns the game's logical state.
- Tested on WARP in `shadows/proxy/test_proxy.cpp` section 5a' via `build_proxy.py`.
- Enabled list: `b3a74bec86f9cb71` (`PBS_tank_colourised` blob #515) and `be04eb514ea30424`
  (`PBS_tank` blob #515).
- With front-cull in place, `RECEIVER_BIAS_LIMIT` in `shadows/shadow_kernel.py` goes from about
  2 cm (3.4e-5) to about 0.5 cm (8.5e-6).
- **Status:** applied, awaiting in-game verification captures.

Shadow-pass caster pairs (all three `_tankvs` captures; owners from a full fxo scan):

| PS | VS | cull | VS owners |
|---|---|---|---|
| `a71b9f8c872c4e79` | `5a527ae32f546d53` | BACK | 23 skinned effects (`PBS_tank_skinned` + colourised, `PBS_ext_skinned`, flags, cloth, fur, `lightonly_skinned`...). Shared with world objects, so not keyable. |
| `7bcaf66e24e40e7f` | `b3a74bec86f9cb71` | BACK | `PBS_tank_colourised` (+ `_te_preview`) blob #515 only: rigid hull/turret depth VS |
| `a03bb7b986f5c645` | `f70c92547a9fad77` | BACK | `PBS_ext_rigid_skinned_havok_fade` (world destructibles) |
| `15bc9115c67a57b5` | `5eeb460ed85b83b4` | NONE | `PBS_tank_tracks` only |
| `25edc2fdcc6db98b` | `e5b96c3e05b117b4` | NONE | `PBS_tank_uvtransform_skinned_ao` only |

`PBS_tank` (and `PBS_tank_precise_edge`) has the same depth VS in blob #515 (`be04eb514ea30424`,
tank-only). Both tank effects have depth techniques at blobs #514-#521; the #515 VS pairs with the
opaque depth PS `7bcaf66e` (#520).

Not covered: skinned tank parts (shared VS `5a527ae3`), tracks and `uvtransform_skinned` (drawn
with cull NONE). The VSes of blobs #514 and #516-#518 probably pair with the alpha-tested depth PS
(#519/#521, e.g. `11efc11c` in `PBS_tank`). They are left out on purpose: front-culling
single-sided alpha-tested parts would swap which planes cast. This pairing is inferred, not checked.
Before these hashes were known the key was empty, so the `_tankvs` captures were taken with the
feature off.

## Rocks turning black up close (2026-12-08, fixed)
Captures: `EU_2.4.2.1_rocks` (`205638`/`40`/`43`/`45`), `EU_2.4.2.1_rocks2x`; fix confirmed in game
(captures `_tankvs\cap_20261208_213200`/`02`/`05`). Texture-pipeline cause, see
`textures/docs/ENGINE_NOTES.md` section 6.
- Shader `PBS_tiled_atlas_global.10.dx11.fxo#2`: t0 `g_atlasAH` (runtime atlas), t1 blend, t2 GBMT,
  t3 MAO, t4 dirt, t5 `g_globalTex` (the object's `_NM`). It samples t5 at `v1.zw`: normal from
  `.wy`, albedo multiplier `2 * t5.z` (blue), applied as `mul o2.xyz`.
- Black share of the rock material (albedo < 6/255): far 0%, mid 0%, closer 3%, close 53%. With a
  2x atlas test it was still 7% mid and 29% close, so atlas size was not the cause.
- Fix: `MAP_RULES_VERSION` 5 keeps the source blue channel of map `_NM` textures.
