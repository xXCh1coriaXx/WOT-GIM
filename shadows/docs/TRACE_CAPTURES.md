# Frame captures

The proxy can record everything the game draws in one frame. That lets you answer shader and shadow questions from real data instead of guessing. For the conclusions so far and the open ideas, see [Graphics findings](HANDOFF_capture_analysis.md).

## Existing captures

They're in `E:\WoT MOD CACHE AND SHIT\shadow_traces\`. Each is about 1 GB, so read only the files you need.

| Folder | Captures | What it shows |
|---|---|---|
| `EU_2.4.2.1` | 16 (`cap_20261208_134810` to `140216`) | Tanks, a tower, landscape and rocks. Its `README.md` describes each one. |
| `EU_2.4.2.1_tracks` | `204613`, `204617` | Fender shadow missing on the upper track |
| `EU_2.4.2.1_rocks` | `205638`, `205640`, `205643`, `205645` | Rocks turning black, from far to close |
| `EU_2.4.2.1_rocks2x` | `211726`, `211730` | The same rocks with a 2× atlas |
| `EU_2.4.2.1_tankvs` | `213200`, `213202`, `213205` | Tank shadow casters. The first captures with the `vs` column. |

`analysis\` has comparison images and the replay tools (`tools\runreplay.py <cap>`).

## Take a new one

1. Close the game. In `<game>\win64\eu_shadow_proxy.ini`, set `Trace=1`. Keep `LogLevel=1` or higher for comparison sampler logging.
2. Start the game and press **F10** where you want the capture. It freezes for 1–3 seconds.
3. Find it in `win64\shadow_trace\cap_<date>_<time>\`. `eu_shadow_proxy.log` says `Trace: capture done`.
4. Move it off C: and set `Trace=0`, or remove the line. While that line is there, the app thinks the file isn't its own and won't remove it.

For replay benchmarks, record the two F11 runs with `Trace=0`. Use a separate replay run for F10 so its capture work is outside the frametime measurements. Keep the replay interval, playback speed, and camera the same.

Recording doesn't change how the game looks. With `Enabled=0`, or in the RU client, the proxy only watches. It touches `Tanki.exe` only when `Trace=1`.

### Capture one shader draw

With `Trace=1`, set `TraceCapturePS` in the `[ShadowProxy]` section of `<game>\win64\eu_shadow_proxy.ini` before starting the game. Use the 16-digit pixel shader hash from `draws.csv`. The baseline hash for the `dynamic_shadows` stage 18 draw in EU 2.4.2.1 #1011 is `10a615d950cdad46`. Use the candidate's hash when capturing the candidate build. The proxy logs `Trace: selected pixel shader` at startup when it reads the setting. Remove the setting after the capture runs.

Each F10 capture saves the first matching immediate-context draw with RT0 bound. The `rt_before_*.wtrc` and `rt_after_*.wtrc` files share a draw number and shader hash. They contain the same mip-0, single-sample 2D target just before and after the draw, even when subsequent passes reuse that target. Check `eu_shadow_proxy.log` if a pair is missing.

For an automated replay, the capture helper sets `TraceTriggerFile` in the same section to a unique file path. The proxy uses that file to start one capture per game process and leaves cleanup to the helper. It logs `Trace: automatic capture armed (TraceTriggerFile)` when ready. With `TraceCapturePS` set, the capture ends as soon as both selected RT0 snapshots are saved and writes `pass_timings.csv` for the draws recorded so far.

## Read one

```powershell
python -B shadows\trace_analyze.py index "C:\Games\World_of_Tanks_EU_(2)"   # names the shaders, about 1 minute
python -B shadows\trace_analyze.py summary <capture folder>
python -B shadows\trace_analyze.py preview <capture folder>
python -B shadows\trace_analyze.py png <capture folder>                     # every texture to PNG: slow and large
```

Run `index` again after a game update or a shader change.

| File | What's inside |
|---|---|
| `draws.csv` | One row per draw with shader hashes (`ps`, `vs`), targets, viewport, bias, cull mode, bound textures, and the pixel shader's slot 1 sampler filter (`ps_s1_filter`) |
| `pass_timings.csv` | GPU elapsed time during capture (`gpu_us`) by immediate-context render-target segment, with the first draw's shader hash and target dimensions. Blank timing values indicate unavailable GPU timestamps. |
| `rt_d<draw>_o<target>_<shader>.wtrc` | What a pass drew. Saved once per target and shader. Over 64 MB is skipped. |
| `rt_before_d<draw>_o0_<shader>.wtrc`, `rt_after_d<draw>_o0_<shader>.wtrc` | RT0 input and output for the draw selected by `TraceCapturePS` |
| `depth_d<draw>_t<slot>_<size>.wtrc` | Depth textures, including shadow atlases |
| `cb_<shader>_s<slot>_d<draw>.bin` | Shader settings (constant buffers 0–3) |
| `preview.png`, `summary.txt` | Made by `trace_analyze.py` |

**`.wtrc` files** have a 24-byte header (`WTRC`, version, width, height, format, bytes per pixel), then the pixels. Load them with `trace_analyze.read_wtrc(path)`. Formats: 87 is BGRA8, 54 is R16F, 10 is RGBA16F and 41 is R32F.

**Easy mistakes**

- BGRA8 is stored blue first, so a shader's `o0.x` is byte 2.
- A segment can span several pixel shaders. Use `first_draw` and `draw_count` to look up all its draws. The timer excludes the recorder's staging copies and deferred command-list execution, but capture overhead can still affect elapsed time.
- `shader_index.json` gives only the first file that contains a shader, so names of shared shaders mislead. The shared depth shader `a71b9f8c` shows up as `wg_controlPointFlag#10`. To be sure a shader is tank-only, search every file in `shaders.pkg` with `dxbc_blobs` and `fnv1a64`.
- About 2% of draws have no name. They're interface shaders made while the game runs.
- To read a shader's code, use `effect.extract_stages`, then `D3DDisassemble` from `d3dcompiler_47.dll`.

The recorder is `shadows/proxy/trace.cpp`, and `build_proxy.py` tests it.

## What happens in a frame

1. Ground texture
2. Objects: colour, normals and materials (`PBS_*`)
3. Tank and object shadows into the main atlas. In draws with `dsv_w` 8192, that's a 4× atlas: 8192² for the nearest area and 4096² for the next two.
4. Tree shadows (1024×2048)
5. Light rays (`volumetric_shadows`)
6. Precise depth, "hi-Z" (R32F)
7. A half-size, **low-precision** copy of it (`ssao/ao#13`, R16F)
8. Ambient shading (`ssao/ao#3`)
9. Contact shadows (`ss_shadows`)
10. Smoothing of the ambient shading
11. Shadow mask: `dynamic_shadows#7/#18` and `volumetric_shadows#1` write `o0.x`, and `asm#35` writes `o0.y` and `o0.z`
12. Lighting, water, particles, anti-aliasing, bloom, then the interface

## Finding 1: dark arcs on zoomed objects

It was ambient shading, not shadows. The low-precision depth turns a smooth distant surface into steps: the water tower had 551 depth values, and only 15 after conversion. Each step got its own shading band.

**Fix:** `ao_kernel.py` makes stages 1–4 read the precise depth. Contact shadows use it too. Banding fell from 6.47 to 0.10 (captures `135144` and `140059`). The shadow mask itself was clean, so shadow settings couldn't have fixed this.

## Finding 2: jagged "teeth" on sunlit armour

The armour was shadowing itself. The game adds no offset when it reads the shadow map, and the caster offset (2.0 × 0.20 = 0.4) covers less than half a shadow pixel. Our filter reaches 2.5 pixels each way, so it picks up the armour's own depth. The flatter the sunlight hits the surface, the worse it gets: the false shadow went from 0.03 up to 0.5. See captures `135158`, `140209`, `140212` and `140216`.

**Fix:** `shadow_kernel.py` adds an offset that follows the surface slope in stages 1–16. Replaying the captures on an RX 9070 XT:

- false shadow dropped to 0.01–0.05 (0.13 at the flattest angle in `140209`)
- 95.5–99.8% of real shadow was kept, and no pixel got darker
- no measurable cost: 0.088–0.095 ms per draw, against 0.092–0.100 ms before

## Finding 3: fender shadow missing on the tracks

The offset from finding 2 also wiped out thin shadows. Pixels lost, by offset limit:

| Capture | 2 cm | 1 cm | 0.5 cm |
|---|---:|---:|---:|
| `204613` | 403 | 211 | 102 |
| `204617` | 1779 | 1453 | 989 |

Contact shadows can't fill the gap, because they change with the view. No setting made them stable.

**Fix:** the proxy draws rigid tank parts into the shadow map from their **back** faces. The shadow then starts further from the lit surface, so the limit (`RECEIVER_BIAS_LIMIT`) could drop to about 0.5 cm (8.5e-6).

- It picks parts by the hash of their vertex shader, listed in `FrontCullCasterVS`: `b3a74bec86f9cb71` (`PBS_tank_colourised`) and `be04eb514ea30424` (`PBS_tank`). The pixel shader is shared with other objects, so it can't be used.
- `build_proxy.py` tests it. **It hasn't been confirmed in game yet.**

Vertex shaders seen casting shadows:

| Pixel shader | Vertex shader | Cull | Used by |
|---|---|---|---|
| `7bcaf66e24e40e7f` | `b3a74bec86f9cb71` | Back | Rigid hulls and turrets (`PBS_tank_colourised` #515). **Covered.** |
| `a71b9f8c872c4e79` | `5a527ae32f546d53` | Back | 23 skinned effects: tanks, flags, cloth. Shared, so it can't be picked out. |
| `a03bb7b986f5c645` | `f70c92547a9fad77` | Back | Destructible objects |
| `15bc9115c67a57b5` | `5eeb460ed85b83b4` | None | Tank tracks |
| `25edc2fdcc6db98b` | `e5b96c3e05b117b4` | None | `PBS_tank_uvtransform_skinned_ao` |

Parts with cut-out transparency (probably #514 and #516–#518) are left out on purpose. They have only one side, so back faces would cast the wrong shadow. That pairing is a guess, not checked.

## Finding 4: rocks turning black up close

The rock shader multiplies colour by the blue channel of the map's normal texture, and our old map upscaler had set blue to 0. Black pixels went from 0% far away to 53% close up. Keeping the original blue fixed it, confirmed in game. Map textures were later removed from the mod. See [engine notes, section 6](../../textures/docs/ENGINE_NOTES.md#6-map-textures-no-longer-in-the-mod).
