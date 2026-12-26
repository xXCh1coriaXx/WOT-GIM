# Proxy shaders

- `main/`: every shader. Work on the picture here. Intel and unknown cards always run these.
- `nvidia/`, `amd/`: faster versions for one brand, with the same picture as `main/`. One DLL holds all of them and picks by graphics card.

## Add a version for one brand

1. Time it first. Add it only if it is faster on that brand and the main shader cannot be made as fast.
2. Name the file after the symbol it replaces in `SHADERS` (`build_proxy.py`), for example `nvidia/kFastTaaResolveCs.hlsl`. Set a switch and include the main shader, so that changes to the picture reach every version.
3. Run `build_proxy.py`. It fails if the name is unknown, if the shader's group has no test in `PICTURE_TESTS`, or if one byte of the test picture differs from the main shader's.

The build test uses the software renderer. Run `build_proxy.py --hardware` on a PC with that brand's card as well: a driver can round differently. A shader that stands in for one of the game's keeps its shader model, because from 5_0 on drivers may reorder the maths. A version may need its own bindings: `fast_taa.cpp` asks `shader_override::CardVendor`. The water shaders are packed separately and cannot have versions yet.
