# Proxy shaders

- `main/`: every shader. Work on the picture here. Intel and unknown cards always run these.
- `nvidia/`, `amd/`: faster versions for one brand, with the same picture as `main/`. One DLL holds all of them and picks by graphics card.

## Who edits what

| Folder | Edited on |
|---|---|
| `main/` | the main PC (AMD RX 9070 XT) only |
| `nvidia/` | the laptop (NVIDIA RTX 2070) |
| `amd/` | nobody for now: `main/` is already tuned on AMD |

1. Change and test `main/` on the main PC. Push when the user asks.
2. The laptop pulls it, runs `build_proxy.py --client <game folder> --hardware` and times it. For big changes it also checks its Intel graphics with `--hardware Intel`.
3. If NVIDIA can save time, the laptop adds or updates a version in `nvidia/`. If `main/` has a problem, it reports it to the main PC.

## Add a version for one brand

1. Time it first. Small gains count, because they add up, but the gain must show again in a second measurement and the main shader cannot be made as fast.
2. Name the file after the symbol it replaces in `SHADERS` (`build_proxy.py`), for example `nvidia/kFastTaaResolveCs.hlsl`. Set a switch and include the main shader, so that changes to the picture reach every version.
3. Run `build_proxy.py`. It fails if the name is unknown, if the shader's group has no test in `PICTURE_TESTS`, or if one byte of the test picture differs from the main shader's.

The build test uses the software renderer. Run `build_proxy.py --hardware` on a PC with that brand's card as well: a driver can round differently. A shader that stands in for one of the game's keeps its shader model, because from 5_0 on drivers may reorder the maths. A version may need its own bindings: `fast_taa.cpp` asks `shader_override::CardVendor`. If a driver rejects a version, the main shader runs instead. A folder of test shaders (`--shaders-only`) needs the version's own file, such as `kFastTaaResolveCsNvidia.dxbc`: that card ignores the main one. The water shaders are packed separately and cannot have versions yet.

## Shaders only one brand has

Some work is only done on NVIDIA, so its file has no partner in `main/`. It lets the proxy skip work whose result cannot be seen. Each one has its own picture test in `build_proxy.py`:

- `water_box.hlsl`: finds out whether any water is on screen (`water_skip.cpp`).
- `scenery_shadow.hlsl`: a faster version of the soft scenery shadow filter in the mod package, `shadows/asm_soft.hlsl`. Change the two together (`scenery_shadow.cpp`).
- `scenery_shadow_highest.hlsl`: the farthest depth around each shadow texel, so that fully shadowed pixels skip the soft filter (`scenery_shadow.cpp`).
- `clear_shapes.hlsl`: drops interface shapes that are fully transparent (`empty_pass.cpp`).
- `used_tiles.hlsl`: marks the screen tiles near the tank outline, so that its smoothing skips the rest (`used_tiles.cpp`).
- `fast_smoke.hlsl`, `fast_leaf_colours.hlsl`: the game's smoke layer without its empty pixels, and its tree leaves without a repeated texture read (`fast_surfaces.cpp`).
- `shading_upscale.hlsl`: brings the half-size corner and contact shadows to full size with gathers in place of single reads (`shading_upscale.cpp`).

The soft vehicle shadows (`kFastTankShadow`) use the mod package's own source, `shadows/shadow_resolve.hlsl`, with the steps marked `MAD` merged.

`shader_patches.h` (outside these folders, written by `patch_game_shaders.py`) holds changes to the game's own compiled shaders, for NVIDIA as well: the lighting and the ground tiles skip reads that cannot change a pixel.

To use one on another brand, time it there first and change the vendor check in its `.cpp`.
