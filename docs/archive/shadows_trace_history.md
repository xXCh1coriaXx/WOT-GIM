# Frame captures

What recorded frames have shown so far. **To save or study a new frame, use the [Frame Inspector guide](../../frame_inspector/AGENT_GUIDE.md).** This page keeps the findings, and explains the older captures. For the conclusions and open ideas, see [Graphics findings](HANDOFF_capture_analysis.md).

## Older captures

Our own recorder made these before RenderDoc replaced it. They aren't in this repository: they're on the main development PC, in a folder called `shadow_traces`. Each is about 1 GB, so read only the files you need.

| Folder | Captures | What it shows |
|---|---|---|
| `EU_2.4.2.1` | 16 (`cap_20261208_134810` to `140216`) | Tanks, a tower, landscape and rocks. Its `README.md` describes each one. |
| `EU_2.4.2.1_tracks` | `204613`, `204617` | Fender shadow missing on the upper track |
| `EU_2.4.2.1_rocks` | `205638`, `205640`, `205643`, `205645` | Rocks turning black, from far to close |
| `EU_2.4.2.1_rocks2x` | `211726`, `211730` | The same rocks with a 2× atlas |
| `EU_2.4.2.1_tankvs` | `213200`, `213202`, `213205` | Tank shadow casters. The first captures with the `vs` column. |

`analysis\` has comparison images and the replay tools (`tools\runreplay.py <cap>`).

## Read an older capture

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
| `rt_before_d<draw>_o0_<shader>.wtrc`, `rt_after_d<draw>_o0_<shader>.wtrc` | RT0 input and output for one chosen draw |
| `depth_d<draw>_t<slot>_<size>.wtrc` | Depth textures, including shadow atlases |
| `cb_<shader>_s<slot>_d<draw>.bin` | Shader settings (constant buffers 0–3) |
| `preview.png`, `summary.txt` | Made by `trace_analyze.py` |

**`.wtrc` files** have a 24-byte header (`WTRC`, version, width, height, format, bytes per pixel), then the pixels. Load them with `trace_analyze.read_wtrc(path)`. Formats: 87 is BGRA8, 54 is R16F, 10 is RGBA16F and 41 is R32F.

**Easy mistakes**

- BGRA8 is stored blue first, so a shader's `o0.x` is byte 2.
- A segment can span several pixel shaders. Use `first_draw` and `draw_count` to look up all its draws. The times are approximate.
- `shader_index.json` gives only the first file that contains a shader, so names of shared shaders mislead. The shared depth shader `a71b9f8c` shows up as `wg_controlPointFlag#10`. To be sure a shader is tank-only, search every file in `shaders.pkg` with `dxbc_blobs` and `fnv1a64`.
- About 2% of draws have no name. They're interface shaders made while the game runs.
- To read a shader's code, use `effect.extract_stages`, then `D3DDisassemble` from `d3dcompiler_47.dll`.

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

**Retired patch:** The AO patch made stages 1–4 read precise depth. Our contact shadows, since removed, used it too. Banding fell from 6.47 to 0.10 (captures `135144` and `140059`). The shadow mask itself was clean, so shadow settings couldn't have fixed this. Later builds read precise depth only when zoomed in. See [finding 8](#finding-8-cheaper-shadow-and-ambient-shading-passes). Current builds use stock ambient occlusion.

## Finding 2: jagged "teeth" on sunlit armour

The armour was shadowing itself. The game adds no offset when it reads the shadow map, and the caster offset (2.0 × 0.20 = 0.4) covers less than half a shadow pixel. Our filter reaches 2.5 pixels each way, so it picks up the armour's own depth. The flatter the sunlight hits the surface, the worse it gets: the false shadow went from 0.03 up to 0.5. See captures `135158`, `140209`, `140212` and `140216`.

**Earlier fix (superseded by finding 10).** Stages 1-16 used a 4x4 filter, up to 2x contrast on magnified edges, a wider usable tile and a 1 m blend. The following measurements describe that version on an RX 9070 XT.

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

## Finding 5: blurry shadows of a tank on itself

Seen at 3× shadow resolution, while shadows on the ground looked crisp. Both use the same map and shader. Checked on the seven RenderDoc frames `wot_20261210_210923_frame*.rdc` against ray-traced shadows of the same models (six of them; `1927` was checked by eye).

- **The 6×6 filter was too wide.** It covered about 24×45 mm, as thick as a handrail: 12–30 screen pixels on a turret up close, 2–5 on the ground.
- **The stock shadow bounds leave 12 pixels (at 1×) unused on each side.** Armour near that border, which is close to the camera, read the wrong spot and got a solid false shadow (frame 7052).
- **The sharp map blended into the next one over 4 m.** The next one is about ten times coarser, and in close-ups that covered the player's own tank.

**Fix:** `shadow_kernel.py` uses 4×4 taps in stages 1–16, sharpens the edge by up to 2× where it's magnified, reads up to the border, and blends over 1 m. Trees are unchanged. Replaying the frames on an RX 9070 XT:

- shadow error on tanks fell by 30–86%
- the pass went from 0.21–0.37 ms to 0.12–0.18 ms
- ground shadows kept their shape, with slightly cleaner edges

A 4× map removes another 8–20% of the error. Drawing the shadow map from front faces instead of back faces was much worse, and a smaller bias didn't help. **It hasn't been confirmed in game yet.**

## Finding 6: two shadows of the same part

At some angles a handrail had its thin, correct shadow and a wide dark band beside it. Seen in the RenderDoc frames `wot_20261210_220038_frame*.rdc`, clearest in `24982` and `31437`.

The band was our own contact shadow. It looked for things in the way using only the picture on screen, so it couldn't know how thick they were. It assumed up to 2% of the distance, at most 1.5 m, which turns a rail into a wall. Twigs in front of the camera also left marks on the tank.

Shadow error against ray tracing, lower is better:

| Frame | Shadow map only | With our contact shadows | With the game's own |
|---|---:|---:|---:|
| `24982` | 0.036 | 0.073 | 0.037 |
| `12038` | 0.031 | 0.056 | 0.031 |
| `14519` | 0.015 | 0.016 | 0.015 |
| `16522` | 0.034 | 0.065 | 0.034 |
| `26762` | 0.019 | 0.029 | 0.019 |
| `27845` | 0.030 | 0.056 | 0.030 |
| `30808` | 0.026 | 0.064 | 0.028 |
| `31437` | 0.031 | 0.094 | 0.032 |

Shorter and thinner versions were tried (rays of 2–15 cm, thickness of 1–10 cm). The best ones only matched having none. Distant tanks in `30808` didn't gain either.

**Fix:** removed from the mod, so the game's own version runs. Don't add it back. All frames come from one map with a very low sun, so a high sun is untested.

## Finding 7: scenery shadows are equally sharp at any height

The top of a tower cast an edge as hard as its feet. The scenery shadow map has texels of 1 cm near the camera, and the game's filter (`asm#13–18`) reaches about one texel whatever the height, so every edge is 1–2 cm wide. The sun is 0.53° across: 30 m up, a real edge is about 28 cm wide.

**Fix:** `asm_soft.hlsl` finds what blocks the sun, measures how far away it is and widens the filter to match. Contact stays sharp and the edge softens gradually with the gap. Notes for later work:

- One map holds 384 tiles of 256 texels. The 160 m around the camera has four levels of detail (1, 2, 4 and 8 cm texels) and the rest of the map three more, up to 1.7 m. Wide blurs read a coarser level, so they cost no extra reads, and the filter eases into it before switching to hide the seam.
- The game loads the `.10` file. Stages 13–18 run at maximum Shadow Quality: odd ones fade into the distant tiles, and each pair adds a cloud layer. Lower qualities keep the game's filter.
- On RDNA 4 the filter's reads are almost free and the search for the blocker is what costs. Sharing it across each 2×2 pixel block and leaving early where nothing blocks the sun took the pass from up to 0.5 ms to 0.12–0.24 ms (the game's own: 0.09–0.15 ms). 16-bit maths was slower.
- The game draws a tile once and keeps it: none of the 26 saved frames redraws one. Doubling the map's resolution (`SceneryAtlasScale=2`) therefore costs video memory, not speed. The filter uses the extra texels by itself.

**It hasn't been confirmed in game yet.**

## Finding 8: cheaper shadow and ambient shading passes

**Shadow maps: one read can do the work of four.** The tank and tree filters read the shadow map once per texel: 16 and 36 times per pixel. The game's sampler for that map (`SS_DEPTH_ATLAS`) is linear, so one read placed between two texels returns both, already weighted. 4 and 9 reads now give the same picture: over eight saved frames no pixel differs by more than 2 of 255 steps.

**Retired ambient shading patch: exact depth only with zoom.** Reading the full-size precise depth (finding 1) tripled the cost of the pass. The error of the low-precision copy depends on the zoom: on average 1 of 255 steps in the normal camera (53° and wider), 2–6 at 20–30° and 7–16 below 14°. Views wider than 44° now use the copy again. Frames where it seems larger have it under the interface panels, where the game writes a fake depth.

GPU time at 2560×1440 on an RX 9070 XT, with the game closed:

| Pass | Game's own | Before | Now |
|---|---:|---:|---:|
| Tank shadows (`dynamic_shadows#7`) | 0.07–0.13 ms | 0.11–0.18 ms | 0.08–0.12 ms |
| Tree shadows (`dynamic_shadows#18`), trees nearby | 0.05–0.06 ms | 0.20–0.29 ms | 0.07–0.10 ms |
| Ambient shading (`ssao/ao#3`), normal camera | 0.08–0.15 ms | 0.22–0.34 ms | 0.07–0.14 ms |
| Ambient shading, zoomed in | 0.11–0.15 ms | 0.32–0.34 ms | unchanged |

The game's half-size level of the precise depth (its second mip) doesn't work as a cheap replacement. It keeps the farthest of every 2×2 pixels, which shifts the shading on slopes.

## Finding 9. Reflections and ambient shading on EU 2.4.2.1

Offline at 2560×1440. Each row gives the median of 12 RenderDoc GPU event timings per shader, alternating the order across six rounds. The baseline is the captured shader. Compare the pictures with Frame Inspector's `try` command. The timings come separately from `EventGPUDuration`.

| Frame | Event | Pass | Before (ms) | After (ms) |
|---|---:|---|---:|---:|
| 24375 | 2158 | SSR | 0.04454 | 0.04560 |
| 4975 | 5738 | SSR | 0.06752 | 0.06418 |
| 2521 | 5891 | SSR | 0.05140 | 0.05694 |
| 24375 | 1920 | AO | 0.14052 | 0.13604 |
| 4975 | 5393 | AO | 0.14016 | 0.13546 |
| 12313 | 4219 | AO, zoom | 0.31208 | 0.23842 |
| 8795 | 3075 | AO, zoom | 0.27400 | 0.20962 |

**Reflections.** `ssr.10#8` reads signed water depth (half-size R32F in 24375). Replacing it with scene depth would lose water information. The new 16-step march reuses its last depth sample and fades both projections with the 16th power. The alpha images show stronger edge weighting on 4975 and 2521. The temporal resolve (#2) has no depth input and the .11 effect contains only two stages. The half-screen water effect has no low-precision depth binding. Check edge stability in motion in game.

**Reflection detail.** With the same 16-step march, stage 2 reuses the four adjacent hits to recover contrast. The colour adjustment is capped at 18% per channel and fades with confidence. Coverage and temporal weights keep the original formulas. The resolve went from 120 to 127 DXBC instruction slots with eight temporary registers and 11 texture samples in both versions. Median event times over 12 samples per version were 0.03014 → 0.03100 ms on 4975, 0.02516 → 0.02590 ms on 2521 and 0.02862 → 0.02998 ms on 24375. Water distortion makes the difference subtle. Recheck shimmer during camera movement in game.

**Retired AO patch.** Stage 3 computes elevation using the squared distance already needed for falloff. In zoom, the two inner taps per direction use full precision. The outer two and all wide-view taps use R16F with a small outward bias. Against the same 16 taps using R32F, mean absolute error in the wide-view AO target (0–255) fell from 1.799 to 1.212 on 24375 and 0.909 to 0.628 on 4975. The zoomed comparison was against the previous all-precise patch. Replay mismatches cover 10.9% of 12313 and 17.4% of 8795, so exclude the marked areas from visual judgments. Current builds use stock ambient occlusion.

**Tank contact.** On 31437, rejecting front faces for the skinned caster VS `e5b96c3e05b117b4` left the screen unchanged. Doing so for tracks (`5eeb460ed85b83b4`) removed visible shading. These were pixel-shader discard experiments on the two no-cull draws. The shared pixel shader called `rigid_skinned.10#13` on 24375 does not identify a tank vertex shader.

## Finding 10: small tank shadows and cascade transitions

The previous contrast ramp clipped faint details when magnified. With four bilinear comparison reads per map, the revised filter blends visibility v toward v*v*(3-2*v) as the projected filter width increases from 1.5 to 3 pixels. The curve keeps both endpoints and the midpoint. The nearest maps blend over 2 m. All map weights ease in and out over their respective bands, including the final fade. The configured distance and atlas dimensions stay unchanged.

The secondary projection is fetched once. Each map reuses projected texels for derivatives and filtering. The derivatives stay outside the branch so neighbouring pixels agree. Only pixels that blend maps calculate the second slope bias and sharpening strength. This removed one temporary register and preserved the revised image byte for byte on all six frames below.

### RX 9070 XT capture measurements

RenderDoc event duration for dynamic_shadows stage 7 in milliseconds. Each pair used the same saved frame, replacing just the pixel shader. Values are medians of ten runs after warmup, alternating order. Distances are capture settings.

| Frame | Range | Original | Revised |
|---|---:|---:|---:|
| 27845 | 300 m | 0.10486 | 0.10006 |
| 26762 | 300 m | 0.12366 | 0.12410 |
| 4975 | 600 m | 0.11984 | 0.11518 |
| 2521 | 600 m | 0.10556 | 0.10316 |
| 12313 | 600 m | 0.09720 | 0.09480 |
| 8795 | 600 m | 0.09828 | 0.09574 |

### Sensitivity to small sample shifts

In the two close-ups, offset the lookup by +/-0.125 atlas texel on each axis separately, holding the scene fixed. For each pixel take the magnitude of the horizontal and vertical differences in the shadow mask on a 0-255 scale. Exclude replay mismatch blocks. The RMS value emphasizes large jumps.

| Frame and crop (x, y, width, height) | RMS before / after | Mean before / after |
|---|---:|---:|
| 27845 (1250, 500, 1120, 590) | 14.66 / 11.44 | 5.61 / 5.44 |
| 26762 (470, 580, 1250, 430) | 7.80 / 6.29 | 1.50 / 1.64 |

Large changes fell in both crops. The second crop had a higher average change as more faint coverage survived. This synthetic test measures sensitivity to sampling position. The captures do not establish live FPS, frame pacing, or stability during camera motion. Check small shadows on both tanks during a slow zoomed pan, then check the final fade near 600 m. Use frames 12313 and 8795 for timing only where replay mismatches affect distant scenery.

## Finding 11 — Wide views can put both detailed maps behind the camera

Cliff session `wot_20261213_073503_695f8a70`, EU #1011, 600 m, 3× atlas. Each pair has identical camera XYZ and different orientation and vertical FOV. A stage 7 diagnostic output the primary map index before filtering. The previous filter still showed coarse coverage on 23081.

| Frame | FOV | LOD scale | Original first / second split (m) | Tank primary map |
|---|---:|---:|---:|---|
| 23081 | 76.87° | 1.28120 | −31.40 / −17.90 | Far |
| 23480 | 63.66° | 1.06096 | 8.41 / 53.95 | Near |
| 29429 | 76.87° | 1.28120 | −31.40 / −17.90 | Near, reversed volume |
| 30407 | 92.79° | 1.54652 | −79.35 / −104.46 | Near, reversed volume |

These are reconstructed distances before target focus. Using 0.25 m near, three cascades, 600 m far and 0.9183 times the recorded LOD scale reproduces the captured box extents. A weight above one extrapolates beyond the logarithmic split. A reversed box may still overlap visible geometry depending on light direction. Frame 30407 had a 5.9% screen mismatch, so exclude marked regions from colour comparisons.

Both split calls now use the preset directly, predicting 19.43 / 73.84 m on this path. This also removes the multiplier at narrow FOV. Verify both zoom directions and distant subjects in a new replay. Saved frames already contain the old maps. Keep the 600 m range, 3× atlas and filter constant for comparison.

Terrain draws 3047 in 23081 and 2731 in 23480 use the same adaptive mesh vertex shader. It reads `g_lodCameraPos.w`, but `g_tessZoomMode=0` selects the constant 15 m fade in both. Compare mesh selection and virtual texture residency separately if terrain changes persist.

After applying the fix, six Cliff captures from session `wot_20261213_080049_4cc879aa` showed ordered splits at vertical FOVs from 20.53° to 53.44°. The first boundary measured 19.4 m in four views and 22.3 m in the two spawn views. The second stayed near 73.8 m and the last near 600 m. Frame 30777 had a 24.3% replay mismatch. These captures confirm the projection changes at normal and narrow FOVs. The original 76.87° and 92.79° cases still need matching post-fix captures.

## Finding 12: dashed lines in scenery shadows up close

FSR replay `wot_20261213_214314_fsr_109479a8`, frame 23460, `asm.10#17` (draw 3840). On the ammo box in front of the Cupola camera, the scenery shadow had parallel one-pixel dashes and dots. A diagnostic output showed they sat exactly on the boundaries of the 20 m tile's texels (8.3 cm), where the four pixels of a 2×2 quad rounded `at` to different texels.

The blocker search reads a quarter of an 8×8 block per pixel and the quad adds the quarters together with `ddx_fine`/`ddy_fine`. When the pixels started from different texels, the four quarters came from two different blocks: some texels counted twice, others never. Turning the sharing off removed the dashes (and left a checkerboard), turning the receiver slope off did not.

**Fix (`asm_soft.hlsl`):**

- All four pixels start the search from the top-left pixel's position, taken with fine derivatives before any branch. Neighbours differ by far less than 2×, so the subtraction is exact and the origin is identical in the whole quad.
- A quad whose pixels lie in different 20 m tiles, or more than 8 texels apart, searches per pixel and scales its quarter by 4, like a quad on two surfaces.
- The receiver plane uses `ddx_fine`/`ddy_fine`. Where the quad bends (a crease or a silhouette mixes two planes) the slope fades to zero.
- The 8×8 filter and the blocker search clamp their reads to the 256-texel tile that holds the pixel. The 4×4 filter reaches no further than the game's own.

Replays on an RX 9070 XT, GPU time of the draw, median of 8:

| Frame | Event | Before | After | Pixels changed |
|---|---:|---:|---:|---:|
| 23460 (FSR, 1× atlas) | 3840 | 0.297 ms | 0.318 ms | 0.6% |
| 16734 (FSR, 1× atlas) | 5611 | 0.202 ms | 0.213 ms | 0.8% |
| `4cc879aa` 19848 (3×) | 5754 | 0.252 ms | 0.265 ms | 0.6% |
| `bf70101b` 29986 (3×) | 5053 | 0.138 ms | 0.143 ms | 0.1% |

The changed pixels are the dashes on 23460 and the dotted texel grid on the snow track in 16734. Soft penumbras keep their shape. The large faceted shapes left on the ammo box come from the coarse 20 m tile and were there before. **It hasn't been confirmed in game yet.**

## Finding 13: Cupola, FSR replays and the cascade splits

The five FSR frames (16734 to 24629) show the nearest dynamic cascade 0.3 × 0.6 m wide in the Cupola view. Those replays run the **stock** executable: the FSR lab pins `FSR41-Replay-C1/win64/WorldOfTanks.exe` to the stock SHA-256 and its `replay-build/eu_shadow_proxy.ini` to `AtlasScale=1`, `UpgradeDepth32=0` and no `FrontCullCasterVS`.

In the stock split code (file offset `0x2AC5B3B`), a camera within 12 m of its target replaces the first split with the distance to the target plus 0.5 m. In Cupola that distance is close to zero. The patched EXE reads the first split as `max(calculated, distance + 3 m)` and only when that still lies before the second split, so it can't collapse. The other path at `0x2AC5DD2` is taken when the byte at `+0x58` of the dynamic-shadow object is set. Within the shadow module only its constructor writes it (to 0, at `0x2AC479F`). That path also skips the target query, so it never overrides the split.

`bf70101b` frame 10562 shows a 62 × 132 m nearest cascade. Its camera's field of view is 2.15 rad, the widest Camera Studio lens (`_FOV_MAX`). The split itself is the normal 19.4 m: a slice of a 123° view that deep is that wide. No EXE change was made for it. Narrowing the split with the field of view needs about 24 bytes of code and the `.text` slack has 22 left after the caster-bias cave.

**Receiver bias at 1×.** The 0.5 cm receiver bias cap was set for front-culled casters on the proxy's atlases. On the stock atlas (FSR replays, or the proxy turned off), lit armour shadowed itself in diagonal bands (16734 draw 5585, 23460 draw 3814). `shadow_kernel.py` now reads the atlas width it already measures: below 2500 texels the cap is 2 cm (3.5e-5), as before front culling. On 3× frames (`bf70101b` 29986 draw 5027) the output is identical. On 16734 and 23460 1–4% of the shadow mask changes, mostly on lit tank parts (the periscope and its hoses in 23460).

To get the mod's 3× shadows in FSR replays, the lab's `replay-build` would need a proxy that combines AMD's frame routing with ours, a patched EXE copy and a new INI. All of them are pinned in `fsr_replay.py` (`RUNTIME`), so that's a lab rebuild with new hashes, not a change here.

## Finding 14: where the cinema filter draws

`post_processing/wg_color_grading.10#10` (`a08e2541a2268f79`) writes the finished picture to the 2560×1440 `B8G8R8A8_UNORM` screen in both FSR frames (16734 event 8172, 20789 event 5285). It reads a copy of the screen made just before it and the G-buffer movement channel, and the interface draws after it. The proxy's cinema filter (`shadows/proxy/cinematic_camera.hlsl`) is one extra full-screen pass right after any of the eleven pixel shaders of `wg_color_grading.10` #10–#24 (`.11` uses the same code), on 8-bit or 10-bit targets only, and only while Camera Studio keeps `cinema_filter.bin` for this game process.

To check it offline, the grading shader was rewritten in HLSL from its assembly and `try` reproduced both frames exactly (0.0% of pixels changed). The film was then added on top of that copy in the same `try` shader. On 20789, every film keeps the muzzle flash clipped white, because the vignette and the blast flare act before the film curve. The first draft darkened the flash to grey. The darkest corners keep a slight film-base lift instead of crushing to black. Its GPU time was not measured: it is about 11 texture reads per pixel and one 14 MB copy at 1440p.



# Graphics findings and open ideas

What we tried while improving shadows on EU 2.4.2.1 in December 2026, what worked, and what's left. Read this before starting new shadow work, so you don't repeat tests. The evidence and the capture tools are in [TRACE_CAPTURES.md](TRACE_CAPTURES.md).

## Solved

| Problem | Cause | Fix |
|---|---|---|
| Dark arcs on zoomed objects | Ambient shading read a low-precision depth texture | `ao_kernel.py` sampled precise depth. The mod now uses stock ambient occlusion. |
| Jagged "teeth" on sunlit armour | Armour was shadowing itself | `shadow_kernel.py` adds a small offset that follows the surface slope |
| Missing shadow between fender and track | That offset was too big | The proxy draws rigid tank parts from their back faces (`FrontCullCasterVS`), so the offset could drop to about 0.5 cm. **Not yet confirmed in game.** |
| Blurry shadows of a tank on itself, and solid false shadows on the turret in close-ups | The 6×6 filter was as wide as a handrail. Near the border of the sharp shadow map it also read the wrong spot. | `shadow_kernel.py` uses 4×4 taps with sharpened edges, reads up to the border, and blends into the coarser map over 1 m instead of 4 m. See [finding 5](TRACE_CAPTURES.md#finding-5-blurry-shadows-of-a-tank-on-itself). **Not yet confirmed in game.** |
| Scenery shadows as sharp at the top of a tower as at its feet | The game's filter has one width for every height | `asm_soft.hlsl` widens it with the distance to what casts the shadow. See [finding 7](TRACE_CAPTURES.md#finding-7-scenery-shadows-are-equally-sharp-at-any-height). **Not yet confirmed in game.** |
| Two shadows of the same part on a tank, at some angles | Our own contact shadows treated every thin part as up to 1.5 m thick | Removed from the mod. The game's own contact shadows are back. See [finding 6](TRACE_CAPTURES.md#finding-6-two-shadows-of-the-same-part). |
| Rocks turning black up close | Map textures lost their blue channel | Fixed, and map textures were later removed from the mod |

## What didn't help

- A slope bias of 0.6 or 1.0. No visible change, so it went back to 0.20.
- More shadow filtering for the "teeth". The teeth came from the armour shadowing itself.
- Turning off contact shadows, using stock textures, or lowering the game's shadow quality. The "teeth" stayed, so none of these caused them.
- Copying the RU client. Its shadow filter is simpler than ours, and its static shadows work the same way as EU's.

## Ideas still open

Roughly in order of expected value:

1. **Depth halos.** Check light rays and bilateral blurs. AO stages 9–10 bind low-precision depth but lack a hierarchical-Z binding. Capture an active draw before attempting a replacement. The SSR and water draws checked in [finding 9](TRACE_CAPTURES.md#finding-9-reflections-and-ambient-shading-on-eu-2421) already use R32F depth.
2. **Static and distant shadows in sniper zoom.** Compare the sharpness of each shadow distance in captures 140040, 140042, 140128 and 140132.
3. **Anti-aliasing and resolution.** The captures were 1280×1360, the user's window size. That limits edge quality more than anything else, so ask before calling it a bug.
4. **What each effect costs.** Captures include GPU time per pass (`pass_timings.csv`). Use it before making any claim about speed.

## Tessellation and parallax

**Ground tessellation.** What the captures show for the main terrain pass:

- The relief reaches 120 m (`g_vtDisplacementFadeParams.w`) and is only a few centimetres tall.
- The ground is divided up to 17 times per edge close up, fading out at 70 m (`g_tessFactorMax`, `g_tessDistanceRcp`). The shader allows 33.
- It's only divided where tanks left track marks. A "near camera" boost adds detail within 15 m, but again only on track marks.

Read these values from `cb_c17276e2038d5b74_s0_*`. Other passes use the same names with leftover values, such as 32 and 60 m.

**Detailed Ground Relief** (`terrain_kernel.py`) was a test option. It is left out of 1.0; the patch and its tests stay here, unused. It removes the track-mark condition and moves the boost from 15 m to 60 m. **Its look and FPS cost haven't been checked in game.** Watch for sinking tracks, flickering bumps and odd ground shadows, because the shadow pass still uses the coarse ground.

**Parallax.** Shell marks on tanks already use it, with up to 32 steps. Adding it to tanks or buildings would need height maps, which the game doesn't have. Not worth doing.

## How to work on this

- The user wants small, fast code and **no FPS loss**. Measure it, or say it isn't measured.
- The user tests in game and sends screenshots. Don't control the game yourself.
- Find the cause in a capture or in the shader code. Don't guess.
- Check which texture is really bound (the `srvs` column in `draws.csv`). Shader names can mislead.
- Try patches offline first. `shadows/build.py` checks them with Direct3D, without the game.
- A new shader patch has to be registered in `build.py` (`EFFECT_SPECS`, `SHADOW_RECIPE_SOURCES`) and in `_core_config_signature()` in `unified_core.py`. Use the dynamic shadow kernel as a model for small bytecode edits. For compiled HLSL, see the removed `git show cded181:shadows/ss_shadows_kernel.py`.
- Save comparison images in the `analysis` folder next to the captures.
