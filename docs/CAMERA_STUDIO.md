# Camera Studio

Camera Studio adds a free camera and a film window to World of Tanks replays. It's a separate package, `wotgim_camera_studio.wotmod`, that you switch on or off at the top of the **Replays** tab. It only runs in replays, never in a battle.

## Start

1. Turn on **Camera Studio** in the **Replays** tab and click **Apply to game**.
2. Close World of Tanks, then click a replay in the list.
3. Press **F3** for the free camera, and **F4** for the film window (or hold **Ctrl** and click **Studio**). Hold **Ctrl** to use the window.

Hold **Shift** as you drag a slider for quarter-speed adjustments. Right-click a slider to reset it. Film sliders return to the selected film's values. A dot marks tabs with active effects. Outside the free camera the window has the **Time**, **Look**, **Film**, **Audio** and **Keys** tabs. Hover over a control for help or over a saved look for its contents.

Hold **Compare** on Look or Film to see the picture without either tab's effects. Release it to restore your settings.

## Keys

| Key | What it does |
|---|---|
| **F3** | Free camera on or off |
| **F4** | Film window |
| **W A S D**, **Q E** | Fly |
| Scroll (hold **Shift** for fine steps) | Zoom |
| **Alt** + scroll | Flying speed |
| Middle mouse button | Reset the zoom |
| **Alt** + **W A S D** | Turn the camera |
| **[** **]**, or **Alt** + **Q E** | Tilt the horizon (hold **Shift** for fine steps) |
| **R** | Level the horizon |
| **T** | Lock on to a tank |
| **Space** | Pause or play the replay |
| **Up** / **Down** | Faster or slower |
| **Left** / **Right** | Back or ahead 20 seconds |
| **Home** / **End** | Start or end of the replay |
| **V** | Hide or show the HUD |

In the game, the **Keys** tab lists these, and the game's own free camera keys (fly speed, numpad turning, zoom, follow the ground and more). That last list comes from the game's settings.

## Camera

**Cinema**, **Realistic**, **Action** and **Steady** are ready-made movement and recoil settings; **Custom** brings back your own for this replay. Camera and tracking settings carry through a rewind in the same replay. Rewinding more than about 10 s can crash or freeze the game, with or without the mod: to go further back, restart the replay and jump forward. The studio says so when a replay starts and at the foot of its window. The free camera reacts to shots and hits, and cannon blasts move the trees and grass around them. Choose **Handheld** for operator sway and a softer recoil recovery, or **Fixed** for a steady view with a brief vibration when the gun fires or the tank takes a hit. **Shot & hit reaction** controls the strength in both modes. Shots and blasts shake fully within 15 m, fade with distance and do nothing from 120 m. Calibre sets the length and the range: a bigger gun shakes longer and is felt farther (122 mm and up reach the full 120 m, 75 mm about 94 m, 37 mm about 66 m), and a heavy gun or blast nearby leaves a short trembling behind. Each blast reaches the camera in layers: a fast rattle, the blast wave, then the slow heave of the ground. Shells that hit the ground thump through the ground first (1200 m/s) and the air arrives later (343 m/s), so the shock follows the flash. A shell that passes within 14 m whips the camera when it goes by, close blasts punch the lens up to 1.8° wider for a moment, and the hand-held sway shivers for about three seconds after something close. Destroyed tanks and ammo-rack explosions shake hardest. Heavy tanks driving within 25 m make the ground rumble. Shells landing within 120 m of the camera blow the grass and bushes away from the impact (at most four a second); this needs a Camera Studio rebuild. Setting **Shot & hit reaction** to 0 turns all of it off.

## Tank

The camera follows the tank that recorded the replay. Switch on **Other tanks too** to choose another one; **T** then locks on to the one in the middle of the screen. The camera can also circle the tank, attach to its hull, turret or gun, or sit on the commander's **Cupola**, where the flying keys move your seat. Cupola has its own blur, which starts on with **Near only**, the nearest focus and 0%.

## Time and look

Play at any speed (a pause, with **Space** or **Pause**, comes back at that speed) and jump in time. **Back** goes 5 seconds back (or 1, 3 or 10) and waits 1.5 seconds between rewinds; neither it nor the timeline goes back more than 10 seconds. You can also blur the background (**Both**, **Far only** or **Near only**) and add black bars. Turn **Blur** on to see the focus controls. **On centre** samples five nearby points to steady the focus. **On tank** includes the barrel when its bounds are available. **Reset look** turns the effects off, and they end with the replay.

## Film

The **Film** page lays a film look over the picture: **35mm Film**, **Fury**, **16mm War**, **Golden** or **Cold Steel**. Each one brings its own contrast, colour, dark edges and grain. **Filter strength**, **Film grain**, **Halation** (the glow around bright light), **Lens fringing** and **Warmth** fine-tune it, and the film is saved with the look. **Sharpness** at the bottom of the page sharpens the picture, with or without a film, and leaves hard edges without halos. The picture flares for a moment when a blast goes off close by. The interface stays as it is.

**Reset film** turns off both the film and sharpening, keeping your blur, bars, colour and HUD settings. **Off** in the film list keeps independent sharpening. The filter releases its render targets when both effects are off.

**Film filter active** means the graphics proxy acknowledged the grade. The film needs the graphics proxy (**Apply to game** with shadows on) and works in replays only: it is off in battles, and whenever the studio rests, for example while a rewind rebuilds the world.

## Audio

The **Audio** tab sets the game's own volumes while you watch: **Everything**, **Vehicles**, **Effects**, **Ambience**, **Voice**, **Music** and **Interface**. These are the game's sound settings, so a change stays after the replay. Right-click a slider to go back to the volume the replay started with.

## Effects

Shots look the same in the free camera as in the normal camera. The game gives guns of 40 mm or less only a small flash and a little smoke.

## Keep your settings

**Save settings**, at the bottom of every tab but **Keys**, makes every later replay start with your current look, Tank options, flying speed and Camera sliders. To keep several looks, press **Save** and a number in the **Look** tab, then press that number in any replay.
