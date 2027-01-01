# Water, reflections and wet hulls

Measured offline on F10 captures (RX 9070 XT, 1440p): 34 from one canada_a replay, two of them runs of 8 consecutive frames (burst A 8283-8290, shore and sun glitter; burst B 17098-17105, tank in a lake), plus three older captures from other battles.

## Why water shimmered

Terms swapped out one at a time, each frame of a burst through a simulated TAA, against a supersampled reference:

- Main cause: the distorted reflection lookup. Neighbouring pixels land many texels apart on the half-size reflection, but the mip came from roughness alone. `water_surface.hlsl` now adds the slope spread (`Nx`, `Ny`, projected by `bend`).
- Then the sun glint and a little Fresnel: waves aliased before their own texels did. `settle()` fades a layer from two mips early, over almost seven mips.
- Foam: almost nothing in these frames.

Shipped to new, water pixels only. Flicker: frame-to-frame change after TAA over 8 jitters. Errors: against 64 samples per pixel of the shipped shader, for one frame and for the mean of the 8 jitters. Detail: local contrast against that reference.

| Frame (water variant) | Flicker | One-frame error | 8-jitter error | Detail |
|---|---|---|---|---|
| 8285 (DASX) | -19% | .0162 to .0152 | .0027 to .0089 | +4% to -9% |
| 17100 (DASX) | -22% | .0095 to .0087 | .0019 to .0054 | +6% to -10% |
| 2521 (DASX) | -15% | .0132 to .0122 | .0025 to .0067 | +6% to -7% |
| 16492 (AX, one wave layer) | -15% | .0065 to .0073 | .0012 to .0044 | +4% to -6% |
| 4376 (DASCX) | -4% | .0052 to .0063 | .0008 to .0042 | +4% to -8% |
| 10943, not used for tuning | -16% | .0118 to .0113 | .0022 to .0060 | +5% to -6% |
| 21947, not used for tuning | -11% | .0067 to .0069 | .0013 to .0035 | +5% to -3% |
| 47564, not used for tuning | -16% | .0069 to .0068 | .0014 to .0036 | +6% to -7% |
| 51611, not used for tuning, calm | 0% | .0012 to .0013 | .0003 to .0004 | +2% to +3% |

- Trade-off: less shimmer for a small loss of accuracy once TAA has settled. Distant small waves are flatter than the reference.
- Two constants set it: `.15` in `settle()` (higher calms and flattens distant waves) and the `-4.4` mip offset (higher is softer). `.2` and `-3.4` cut flicker by 27% and 32% but raised the one-frame error on every frame above, by 16% to 41%. Check new values on several battles.
- Only these variants and their `F` twins were drawn; all 96 compile.
- R11G11B10F writes cut the low bits, so each reflection mip lost another 1.5% light (blue 3%): 4.5% (blue 9%) at mip 3. The filter rounds, also before the texture write.
- `ssr_v34_resolve.hlsl`, water only: history alpha was never compared, so a moving tank left holes ahead of its reflection and a ghost behind. History is dropped when it lies more than 0.35 outside the range of the five current hits. In burst B, history lag fell 11% (18% around the tank) and frame-to-frame change rose 8%, because about 0.5% of water pixels also drop good history. Solid surfaces keep the old rule; what leaves the screen cannot be reflected.
- Cost, 40 interleaved runs: water, resolve and filter together -0.6% (8285) and -0.5% (17100), water alone -0.6% (16492). All within noise: no slower.

## Froth and wakes around tanks (`water_wakes`)

- The game keeps a height (x, metres) and foam (y) field of the wakes, in three cascades. y was 0 in both captures: no foam of its own around the tank. `churn` comes from the height instead, up or down, so froth, stirred-up mud and ripples fade with the wake.
- Froth is procedural: noise drawn out along the wake, closed where there is much of it, threads where there is little. It follows steep wakes. Depth probes for things in the water gave it a hard, ragged edge beside the tracks; cells looked like leopard spots.
- Judge brightness only behind the game's exposure and tone mapping, on a moving tank: tuned on the clipped HDR target and a still one, froth was grey mud in game.
- Rings follow the logarithm of the wake's height, so they stay evenly spaced, and run outward.
- Bubbles (`bubblesIn`): one at most per cell of 9 and 15 cm (4.5 and 10 could not be seen from the usual camera), in loose groups where the water is stirred. Each comes up as a pale spot, floats as a small dome, lit on two sides of its rim, and pops after 1 to 3 s; the next one comes up elsewhere in the cell. Full rings looked drawn on. They go with the wake, and before they get smaller than a pixel. +0.04 and +0.05 ms (two frames).
- Away from a wake every pixel is the same as before. Cost with a moving tank's wake in view: +0.08 ms over 0.36 and 0.43 (two frames, 1440p, RX 9070 XT).
- With only the water moving (1/20 s, no TAA), jumping pixels: 7512 before, 7431 now (DASX); 93 and 272 (FDASX) of 691,200.
- Only two variants were drawn (DASX and FDASX). The wake itself stands still in a capture.

## Wet hulls

- The client keeps one wet level per tank (function RVA `0x2265240`) and `PBS_tank*` draws it. It reads `maps/dirt_presets/*.xml`: `matkinds` 0 = driving through water, 1 = standing in water, **2 = standing on land**, then ground kinds. Raising 2 wets every parked tank.
- Stock: a ford gives about .20 (submerged share of the height), gone in 40 s, visible for about 22 s; standing in water, a tank dries.
- `shadows/wet_tanks.py` sets `waterStrength` of 0 and 1 to at least .15 and `dryingSpeed` to at least 100, for everyone with `water_effects` on. By the client's formula the hull bottom looks wet for 55 s after a .20 ford, a quarter of the height for 40 s.
- Rain wetness and puddles (`environment.xml`) stay stock.

## Realistic wet tanks

`wet_tank_shading`, off by default. `shadows/wet_shading.py` patches the pixel shaders with a wet block in 15 `PBS_tank*.10` effects and `PBS_wheel_skinned.10` (`.11` has none) and inserts `wet_shading.hlsl` after the engine has blended the stickers in. `patch_vertex_dxbc` passes the place on the tank in free components.

- The game's own wet paint is the floor: its bumps break the sun into sparks. Never smooth, dim or tint it; gloss on upright plates mirrors the banks: moss. Never white, but for froth: falling water is clear, with the sun on one edge.
- Wet line: paint is wet below `level * (1.5 + .25 * dirt texture)` of the tank's height. Above level .22 it rises faster, up to turret and gun. After 2.4 m of water: .76, 7 s later .60, 14 s .50, 22 s .40.
- Three phases that blend, by seconds since each height left the water (`ageAt`): sheet to 1.15, streams to 4.8, then trickles. The proxy (`wet_age.cpp`) writes the time to a free float, +44 in `g_dirtWetParams`, which vertex shaders name in a `WGWA` chunk. 0 (no proxy): guessed from the level. For hulls it also keeps the tilt and the push of driving over 3.6 s (`Ways`, six free floats): threads bend. Turrets and guns get their hull's.
- Sheet: clear film, a few broad fronts, no fine ripples. Streams and trickles are analytic threads (`running`): thick heads run fast and evenly, thin ones stick and slip. From .020 to .034 m per pixel they fade. More below seams (occlusion map). Dry after 26 s, sunny open plates first, seams last.
- Froth (`froths`): broken shreds near the waterline and on what came out less than 2.5 s ago (`ageAt`), most on fronts, streams and in hollows, sliding down. Three sizes of the noise in the water map, since one size looked like camouflage or worms. The line reaches 1.2 m above the lake at rest, because the wake laps up there and hides what is lower. The shader does not know the speed: a tank that stands in water keeps a thin line. From .0035 to .0085 m per pixel it blends into a pattern 1.6 times as large and denser, which fades over about 3 s: the near one could not be seen from the usual camera.
- The game moves the depth in steps, about four a second, the last from .16 to 0: froth went out in one frame. `Clock::Depth` spreads each step over .3 s and the proxy writes that back to `g_dirtWetParams.z`, so wet line and sheet follow it too. The clock itself keeps the raw depth. Two tanks with nearly the same depth and level can be taken for each other for a moment; the line then jumps.
- The glint of the sun: where water should mirror it, the normal turns to halfway between sun and camera, and the game lights it. As albedo it shone in shadows.
- Wheels and tracks (`is_chassis`) only get dark and glossy, with sun on their edges. Turrets in a skinned effect without `_colourised` get that too.
- `wet_textures.py` writes the height of water to the empty blue channel of `Dirt2NM.dds` and `Dirt3NM.dds`, RGBA8 instead of BC3: +4.2 MB each in the package and +4.2 MB of video memory per map.
- Three fixed speeds by steepness: a smooth one shifts all threads. Still drops: a grid of 1.4 to 5.6 cm by distance, flat, not like rivets.
- Stickers take over some of the finish below. Registers come from the blending: 70 `_fade` and `_ao` shaders move the paint after the wet block.
- Shaders with a shorter wet block only get the wet line. `PBS_tank_gdr` and `*preview*` stay stock. Shader Model 4.0 programs become 5.0.
- Cost, one tank, 1440p, RX 9070 XT: bending threads at own distance +0.29 over 0.76, close-ups +0.34 to .69 over 0.91 to 1.36; far +0.09 to .21; dry +0.02 to .05. Froth adds 0.01 to .03 at own distance and .05 close up; the larger pattern and softer edges another .01 to .03 and .03 to .06, until 6 s after the water.
- Track mud (GFX-017) scales x and y of `g_dirtWetParams`; this reads z and w.
- Judge in game or on a whole replayed frame: offline pictures had one light and a nearly still tank.
