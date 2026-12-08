# Handoff: analyse the EU frame captures and suggest improvements

Written 2026-12-08, at the end of the session that built the frame tracer and fixed the SSAO
banding. Read this first, then [TRACE_CAPTURES.md](TRACE_CAPTURES.md) (tracer, file formats,
frame layout) and `AGENTS.md` at the repo root (project map and hard guards).

## Your task
Analyse the 16 captures in `E:\WoT MOD CACHE AND SHIT\shadow_traces\EU_2.4.2.1\` (its
`README.md` lists each capture's scene). Then give the user a **ranked list of visual-quality
improvements** for World of Tanks EU through this mod. For each one, give:
- the evidence from the captures (pass, draw, dump file, numbers or crops),
- the likely cause, read from the disassembled shader or a constant buffer, not guessed,
- the concrete change (which file or kernel, and which stage),
- its expected cost, and how to measure it.

This is an **analysis and proposal** task. Don't deploy, close the game or edit the user's
game files unless the user approves a specific change. Building or validating a candidate
shader patch offline (WARP via `shadows/build.py`'s `make_mod`) is fine.

## User and preferences
- Hardware: AMD RX 9070 XT 16 GB, Intel Core Ultra 5 250K Plus. EU client at
  `C:\Games\World_of_Tanks_EU_(2)` (2.4.2.1 #1011). The RU client (`A:\Games\Tanki_PT`,
  `Tanki.exe` 1.47) is installed. The user **can't make RU captures**, so stick to EU.
- Wants minimal, tightly optimised code and no FPS loss. Measure any "no performance loss"
  claim, or say it's unmeasured.
- Tests things in game and sends screenshots. Don't drive the game UI.
- Always check whether `WorldOfTanks.exe` is running before any install or deploy step, and
  ask before closing the game.
- Hard guards (see `AGENTS.md`):
  - Never pass `--rebuild-cache` or `--stock`, and never uninstall.
  - Never run app actions against the real game in tests.
  - Not a git repo, so nothing is committed.

## Current mod state (what the captures show)
- Deploy: `python -B unified/unified_core.py --patch-sync`. Verify: `python unified/verify_unified.py`.
- `config.json` `shadows`:
  - profile `universal`, `atlas_scale` 4
  - dynamic shadows, contact shadows (tank-only), water, terrain visuals, godrays and ASM
    static shadows all on
  - exe shadow patch and extended shadow detail on
  - `p_cores_only` on, `max_frame_latency` 0
- Proxy ini `<game>\win64\eu_shadow_proxy.ini`:
  - `AtlasScale=4`, `TreeAtlasScale=2`, `UpgradeDepth32=1`, `UpgradeAsmDepth32=1`
  - `DepthBiasScale=-1` (auto), `SlopeBiasScale=0.20`, `CasterBiasScale=1.00`
  - `BinaryPatch=0` (the EXE is patched on disk instead), `VolumetricGodrays=1`, `AsmStaticShadows=1`
  - `Trace` is **off** now. To take more captures, see TRACE_CAPTURES.md.
- Shader patches in `zzz_wotgim_core.wotmod`, built by `shadows/build.py`:
  - **`shadow_kernel.py`:** `dynamic_shadows.{10,11}` stages 1-18. A 6x6-tap
    texel-centre bilinear-weighted PCF, which replaced stock PCSS.
  - **`ss_shadows_kernel.py`:** `ss_shadows` stages 1-4 (contact shadows).
    - HLSL; receivers are tanks only (G-buffer material id 5).
    - 20 steps, fade based on how wide the view is at the receiver.
    - Ray-marches the R32F hi-Z (since 2026-12-08).
  - **`ao_kernel.py`:** `ssao/ao` stages 1-4. Their taps read the R32F hi-Z (t2) instead of
    the R16F low-precision depth (t0). This fixed the dark arcs on zoomed objects, which
    the user confirmed in game. Band amplitude in the blurred AO went from 6.47 to 0.10.
- Captures are 1280x1360: the user's window size or render scale. Every edge is coarser than
  at native resolution. Ask about it before treating it as a bug.

## What has been tried (don't repeat)
- **Slope bias 0.6 and 1.0:** no visible change to plate-edge teeth or tower bands. Reverted to 0.20.
- **Filter:** wider PCF (6x6) and atlas 4x were kept. They improved soft edges slightly, but
  more filter or atlas tweaks won't fix the plate-edge teeth.
- **Teeth persist when the following are off or at stock:**
  - contact shadows (off)
  - the upscaled textures (stock)
  - in-game shadow quality (at its lowest setting)
- **SSAO bands:** fixed (see above). The cast-shadow mask was clean throughout.
- **RU analysis, offline:**
  - RU's `dynamic_shadows` uses plain 3- or 9-tap Gaussian PCF, not PCSS.
  - Identical to EU: the ASM receivers (9-tap Gaussian, same normal offset),
    `forward_tank_shadow`, and the shadow XMLs (`shadows.xml`, graphics settings and
    presets, `engine_config`).
  - `ssao/ao#13` differs only by an `abs()`, and `ao#3` only in cbuffer size.

## Status update (2026-12-08, later)
- **Track/fender shadow loss:** fix applied (proxy front-culls rigid tank casters via
  `FrontCullCasterVS`, receiver bias cap lowered to about 0.5 cm). Awaiting in-game verification
  captures. See TRACE_CAPTURES.md.
- **Rocks black/patchy up close:** fixed and confirmed in game (`MAP_RULES_VERSION` 5 keeps the
  source blue of map `_NM`). See ENGINE_NOTES.md section 6.
- Not covered by front-cull: skinned tank parts, tracks, `uvtransform_skinned`.

## Open leads, ranked by likely value
1. **Update 2026-12-08:** resolved as receiver self-shadowing acne, and fixed in
   `shadow_kernel.py` with a receiver slope bias, deployed 2026-12-08. See TRACE_CAPTURES.md
   Findings. The original lead follows.
   **Plate-edge "teeth" (the shadow terminator).** Captures 135158, 135207 and 140209-140216
   show it. The dynamic-shadow mask (o0.x of `dynamic_shadows#7`, byte 2 of the BGRA8 mask
   dump) steps per triangle on curved armour, with fine self-shadow lines on faces turned
   away from the sun.
   - Candidate fix: in the receiver patch, fade the shadow near N·L = 0 using the smooth
     G-buffer normal, or add a normal-offset bias that scales with the texel size.
   - Check the stock receiver's normal-offset code first (`shadow_kernel.py` STOCK_LAYOUTS
     and the stock disassembly).
   - Caster passes use cull back, slope bias 0.4 and depth bias 0. Front-face culling of
     casters is another option.
2. **Remaining R16F users.** SSAO stages 9-10 (the G-buffer-only variant) still read the
   low-precision depth. Check which other passes read half-res R16F depth or normals:
   - SSR (`std_effects/ssr`, R32F and R16F targets)
   - water `half_screen`
   - god rays (`f54` targets)
   - `bilateral_blur` and `bilateral_upsample`, whose depth-aware weights could cause halos
3. **Static ASM and far cascades in sniper zoom.** Distant receivers use cascades 1-2
   (4096²) and ASM (6144x4096 D32).
   - Compare shadow sharpness per cascade in the landscape captures (140040, 140042), and
     the rocks (140128, 140132).
   - The ASM D16→D32F upgrade changes how DepthBias is interpreted, and the proxy doesn't
     convert ASM bias. Look for acne or peter-panning on static objects.
4. **AO quality now the input is precise.** Radius and strength live in
   `g_packedParams0/1` (ao cbuffer `$Globals`). Each capture has a `cb_<hash>_s0_*.bin` for it.
   Check whether the AO blur or upsample now over-darkens contact areas, or whether it
   could be thinned out to save time.
5. **TAA and render resolution.** Check the TAA passes (`taa#1/#6/#9/#10`) and whether an
   upscaler path exists. The 1280x1360 output is the biggest single limit on edge quality.
6. **Cost audit.** `draws.csv` has no GPU timings. If you need costs, propose adding D3D11
   timestamp queries per pass to `shadows/proxy/trace.cpp`. Don't guess.

## How to work efficiently
- **Shader index:** build it once with `python -B shadows\trace_analyze.py index
  "C:\Games\World_of_Tanks_EU_(2)"` (about 1 min) → `shadows/shader_index.json`.
- **Per-capture files:** `summary.txt` and `preview.png` exist in every capture folder except 134810.
- **Pass outputs:** `rt_dNNNNN_oK_<pshash>.wtrc`. Read them with
  `trace_analyze.read_wtrc(path)` → `(dxgi_format, uint8 array HxWxBpp)`.
  - BGRA8 (87) is stored B,G,R,A: shader `o0.x` is index 2.
  - R16F (54) and RGBA16F (10): `.view(np.float16)`. R32F (41): `.view(np.float32)`.
- **Measuring banding:** detrend a column-averaged row profile, then take the FFT energy at
  the suspect period. A ready helper (`capidx.py`) is in the previous session's scratchpad.
  The scratchpad may be gone, so re-create it if so.
- **Disassembly:** `shadows/effect.extract_stages(effect_bytes)`, then `D3DDisassemble`
  from `d3dcompiler_47.dll` via ctypes. The resource names in RDEF identify each input slot.
- **Before trusting a slot:** confirm which texture is bound from the `srvs` column of
  `draws.csv`, not from the shader's names.
- **Shader patches:** follow `ao_kernel.py` (bytecode operand edit) or
  `ss_shadows_kernel.py` (HLSL compiled with d3dcompiler_47, ps_4_0, stock RDEF and
  signatures kept).
  - Register any new kernel in `build.py` (EFFECT_SPECS, SHADOW_RECIPE_SOURCES) and in
    `unified/unified_core.py` (the `_core_config_signature` source list and the shaders.pkg
    members).
  - Then run `python -m unittest discover -s tests -q -b`. Only
    `test_warm_api_status_latency_under_10ms` is known to be flaky.

## Deliverable
One message to the user. Rank the improvements by expected visual gain per cost, and give
the evidence for each (capture, pass, dump file, numbers or crops). Mark what you verified
and what you only inferred. Ask which ones to implement. If you make comparison images, save
them under `E:\WoT MOD CACHE AND SHIT\shadow_traces\analysis\`.
