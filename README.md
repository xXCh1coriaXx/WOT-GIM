# Dynamic tank shadows for World of Tanks EU

This local `.wotmod` targets EU **2.4.1.1 #993**, client build `2653317`. It changes the dynamic-shadow receiver filter used by eight pixel-shader variants in each Direct3D 11 effect archive. Both archive profiles are included.

## Findings

Lesta Public Test `1.43.0.0 #2239` shipped a shadow update visible from the High preset. Disassembly of `dynamic_shadows.11.dx11.fxo` shows compact 3- and 9-tap hardware comparison filters in its pixel shaders. Eight stock EU variants use a blocker-depth search followed by wide filtering. Each of those EU variants includes 16 or 25 blocker-depth reads and 17 to 51 comparison instructions. The totals include conditional paths and cannot predict the time spent rendering a frame. [Lesta 1.43 release notes](https://tanki.su/ru/content/archive_release_notes/1_43_release/)

Lesta's 1.43 comparison shows clearer barrel shadows on the hull and more defined track contact shadows. Its shader moves the receiver along the surface normal before selecting a cascade. It uses a different atlas slot and cascade layout, including detailed-area and normal-bias inputs supplied by Lesta's engine. The port works with existing EU cascade data. [Before](https://ptl-ru-cdn.tanki.su/dcont/fb/image/1.43_new_effects3_screenshots_2560x1440_lg_spb_mt_before_2.jpg) · [After](https://ptl-ru-cdn.tanki.su/dcont/fb/image/1.43_new_effects3_screenshots_2560x1440_lg_spb_mt_after_2.jpg)

## Implementation

The replacement applies three or nine taps per cascade, including a center tap in both cases. It limits how much surrounding lit texels can wash out a shadow detected at the center. This preserves narrow shadows captured by the EU atlas at the same tap count as the first port.

For the off-center taps, the shader estimates the surface slope from the same reconstructed position EU uses. It measures derivatives before cascade selection, transforms them into each cascade, and adjusts the depth comparison using the tap's actual displacement after atlas clamping. It uses stock receiver depth when the projected plane is ill-conditioned or screen depth changes sharply. This corrects the sample depths on sloped receivers such as glacis plates. EU still chooses which geometry to draw into the shadow atlas and how to place each cascade, so detail missing from the atlas and whole-shadow projection remain separate problems.

The fixed footprint replaces EU's blocker-dependent penumbra. EU supplies the existing cascade selection, blending, atlas bounds and distance fade. This override applies wherever EU calls the patched variants.

| Stages per archive | Stock blocker reads | Port blocker reads | Port comparison samples per cascade |
| --- | ---: | ---: | ---: |
| 1, 2, 9, 10 | 16 | 0 | 3 |
| 3, 4, 11, 12 | 25 | 0 | 9 |

Stages 1, 3, 9 and 11 keep the conditional second-cascade path, which can repeat the sample count listed above. The original scene-depth read also remains.

The packaged bytecode is generated from the exact EU stock effects. `shadow_kernel.py` is the production implementation and `compact_filter.hlsl` expresses the filter math separately from the proprietary effect wrapper. `effect.py` handles the wrapper's stage offsets, lengths and checksums. The builder verifies the original shader archives by SHA-256, checks that the edited stages can be reversed to the original effect byte for byte, compares reflection and signatures, and validates every edited shader using Direct3D WARP. [Direct3D pixel-shader validation](https://learn.microsoft.com/en-us/windows/win32/api/d3d11/nf-d3d11-id3d11device-createpixelshader)

## Build and try it

Run from this directory with Python 3.12 on Windows. The default client is `C:\Games\World_of_Tanks_EU_(2)`. Pass `--client` for a different path to the same supported build.

```powershell
python -B build.py
python -B build.py --install
```

The first command writes `dist\zz_eu_dynamic_tank_shadows.wotmod`. The second also installs the package in the active EU `mods\2.4.1.1` folder. Close the game before installing or removing a mod. To roll back, remove `zz_eu_dynamic_tank_shadows.wotmod` from that folder and restart EU.

## Confirm that the shader is running

`python -B build.py --probe` builds the diagnostic copy under `dist\probe`. Add `--install` to install it in place of the clean copy. Both use the same active filename.

In battle or a replay, point the camera at sunlit ground. Look just down and right of the crosshair for a large shadow checkerboard centered about 55% from the left and 60% from the top of the screen. It covers about a fifth of the viewport in each dimension. A **3×3 grid** marks a receiver running the revised filter outside the marker. A **5×5 grid** marks an alternate EU receiver with stock filtering outside the marker. The diagnostic covers all 18 pixel receiver variants in this effect. Aim at a broad, nearby surface if the marker falls on sky, UI, or an area skipped by the pass.

`game.log` in the EU install records `Mod package '…/zz_eu_dynamic_tank_shadows.wotmod' loaded` at startup. The diagnostic also prints `[eu-shadow-probe]` lines with a length and CRC check for the effect bytes visible through `ResMgr`. The package line confirms mounting. The readback identifies the resource returned to scripts. The checkerboard confirms which shader group actually ran.

After checking the marker, close EU and run `python -B build.py --install` to load the clean copy for comparisons. The two copies can also be swapped by replacing the active `.wotmod` with the file of the same name from `dist` or `dist\probe`.

In-game checks are yours. Start with a close-up battle replay on Ultra and compare the same camera segment and graphics settings. Look for the barrel's shadow across the upper hull, narrow shadows around the tracks, and any flicker or dark speckling as the camera moves. The first port is reproducible from Git commit `240b7a3` for an A/B comparison. Frame pacing and visible improvement are pending in-game checks.
