# Dynamic tank shadows for World of Tanks EU

This local `.wotmod` targets EU **2.4.1.1 #993**, client build `2653317`. It changes the dynamic-shadow receiver filter used by eight pixel-shader variants in each Direct3D 11 effect archive. Both archive profiles are included.

## Findings

Lesta Public Test `1.43.0.0 #2239` shipped a shadow update visible from the High preset. Disassembly of `dynamic_shadows.11.dx11.fxo` shows compact 3- and 9-tap hardware comparison filters in its pixel shaders. Eight stock EU variants use a blocker-depth search followed by wide filtering. Each of those EU variants includes 16 or 25 blocker-depth reads and 17 to 51 comparison instructions. The totals include conditional paths and cannot predict the time spent rendering a frame. [Lesta 1.43 release notes](https://tanki.su/ru/content/archive_release_notes/1_43_release/)

The RU resolve also uses a different atlas slot and cascade constant layout, including detailed-area and normal-bias inputs. The equivalent stock map environment fields and the byte-identical `system/data/shadows.xml` provide no way to supply that contract to EU. The port implements the compact filtering step on EU's existing cascade textures and comparison sampler. The installed Lesta client served as the research reference. The builder takes its input only from the installed EU client.

## Implementation

The replacement applies three or nine taps per cascade using a fixed symmetric footprint scaled by EU's existing kernel-size constant. It drops the raw blocker search, retaining EU's cascade selection, optional cascade blending, atlas bounds, depth convention, fallback path and distance fade. The footprint replaces EU's blocker-dependent penumbra, so edge softness can change. The other shader stages, effect routing, and graphics presets retain their stock values. The override applies wherever EU calls the patched variants. The archives do not identify a battle-only route.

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

In-game checks are yours. Start with one close-up battle replay on Ultra, compare an identical camera segment with and without the package, and keep the 300 m mod out of both runs. Look at the shadow along the tracks and under the hull during movement, then check the hangar for missing or broken shadows. Frame pacing and visible improvement are pending that comparison.
