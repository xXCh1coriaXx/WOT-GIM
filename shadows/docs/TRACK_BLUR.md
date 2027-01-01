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
- Only the smoothed time per frame is known to the CPU. The shader compares the game's clock of this and the last frame as well, or one frame after a stutter would get the trail of many. When that clock runs backwards (a replay jumped back), that one frame has no blur.
- A camera cut needs no rule: both places of a part are seen from this frame's camera. A part that moved over 3 m in a frame was placed anew and gets no trail.
- Wheels blur along the rim, by the angle turned since the last frame. The straight way between the two places made spirals at large angles. More than half a turn per frame counts as the rest of the turn, so the trail is then too short.
- Spray, smoke and dust lie in the finished picture. The game keeps how much light its particles let through (`g_revealage` of `resolve_oit` #4) until the next frame, and the blur reads it: a pixel only takes colour from pixels that show about as much of them as itself. So drops and puffs stay as drawn, and the track behind even haze still blurs. Without that draw nothing is held back.
- Links in the shader's second placement mode (`trackOffset.y` not 0) stay sharp.
- The blur does not need `track_mud`. With both on, the mud is drawn into the motion target too, except on distant tanks.
- Without a grading draw in the last second, the parts are not drawn again.
- Off means no targets, no shaders and no extra draws.

## Cost

GPU timestamps in a replay, RX 9070 XT, 2560x1440, strength 5, one tank near the camera. The CPU time is 0.02 to 0.03 ms.

| View | GPU |
|---|---|
| Driving, usual distance | 0.15 ms |
| Driving, close up | 0.29 ms |
| Paused | 0.13 to 0.17 ms |

The frame rate was limited by the display with the blur on and off, so FPS were not compared. Most of the cost is the search for moving tiles, which grows with the resolution.

## Checked in the game

Lab client, replays only, mostly a Centurion Mk. 5/1:

- Driving, turning, reversing, stopping and standing, playback from 0.1x to normal speed and paused.
- `FastTAA` on and off; the game's anti-aliasing at maximum, high and off; MSAA high; resolution scale 0.6; the game's own `MOTION_BLUR_QUALITY` high.
- A jump in the replay, which loads the battle anew: the blur goes on right after it.

Not checked: live battles, other graphics cards, many tanks close by, and a rewind to an earlier moment (the jumps tried ended at the time they started from).

Known: where spray or smoke changes quickly from pixel to pixel, the track behind it blurs less. Transparent things that the game draws without its particle system, and thin grass, are still blurred with the track. Fine grain shows in long trails when the game's anti-aliasing is off.
