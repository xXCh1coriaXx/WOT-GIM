# Track motion blur (`track_blur`, `track_blur_strength`)

Blurs track links, road wheels, sprockets and the 3D mud on them along their motion on screen. Nothing else is blurred.

| Part | File |
|---|---|
| Recognising draws, motion, passes | `shadows/proxy/track_blur.cpp`, `track_blur.h` |
| Shaders | `shaders/main/track_blur.hlsl` |
| Hooks | `context_wrap.cpp`, `post_process.cpp`; the mud's own draws in `track_mud.cpp` |
| Test | the track blur cases of `test_proxy.exe`, via `build_proxy.py` |

## How it works

1. The game writes no motion for links and wheels. Each of their G-buffer draws is repeated into two targets of our own, motion and depth, with this and the last frame's transforms. The depth test against the scene keeps parts behind skirts and hills out.
2. Right after the game's colour grading draw, the finished picture is blurred near moving track pixels. Cells of 8x8 pixels and then larger tiles look for the longest trail; only tiles with one next to them are drawn. The HUD is drawn later.

## Rules

- **Camera pans add no blur**, and neither does the way of the tank: the picture is meant for a camera that follows it.
- Links blur along their path around the wheels, at most as far as they move over the ground. So the top run blurs in full and the run lying on the ground stays nearly sharp.
- Wheels blur around their own hub. With the tank's way added they smeared into cones next to a sharp hull.
- **The shutter is a time, not a share of a frame:** strength / 10 x 1/80 s of game time. A replay at quarter speed blurs as much as at full speed. One exposure lasts at most 40 frames, and a trail reaches at most 3% of the picture's height to each side, so fast wheels do not strobe.
- The vertex shaders are recognised by their constant layout, as for the mud. Gun barrels and mantlets share the wheels' shader and are left out, as they have no round wheels.
- Links in the shader's second placement mode (`trackOffset.y` not 0) stay sharp.
- The blur does not need `track_mud`. With both on, the mud is drawn into the motion target too, except on distant tanks.
- Without a grading draw in the last second, the parts are not drawn again.
- Off means no targets, no shaders and no extra draws.

## Not checked in the game yet

- Whether the last frame's transforms are filled in battle, and what they hold in a pause, a rewind and after a camera cut.
- The frame cost, and the game's own `MOTION_BLUR_QUALITY` at the same time.
- Smoke and dust in front of moving tracks: they are part of the finished picture and can be blurred with the track.
