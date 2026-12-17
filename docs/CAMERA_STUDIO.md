# Camera Studio

Camera Studio adds a free camera and a film window to World of Tanks replays. It's a separate package, `wotgim_camera_studio.wotmod`, that you switch on or off at the top of the **Replays** tab. It only runs in replays, never in a battle.

## Start

1. Turn on **Camera Studio** in the **Replays** tab and click **Apply to game**.
2. Close World of Tanks, then click a replay in the list.
3. Press **F3** for the free camera, and **F4** for the film window (or hold **Ctrl** and click **Studio**). Hold **Ctrl** to use the window.

Hold **Shift** as you drag a slider for quarter-speed adjustments. Right-click a slider to reset it. Film sliders return to the selected film's values. A dot marks tabs with active effects. Hover over a control for help or over a saved look for its contents.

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

In the game, click **?** next to the window's **x** to see the keys.

## Camera

Camera and tracking settings carry through a rewind in the same replay. The free camera reacts to shots and hits, and cannon blasts move the trees and grass around them. Choose **Handheld** for operator sway and a softer recoil recovery, or **Fixed** for a steady view with a brief vibration when the gun fires or the tank takes a hit. **Shot & hit reaction** controls the strength in both modes. Each blast reaches the camera in layers: a fast rattle, the blast wave, then the slow heave of the ground. Shells that hit the ground thump through the ground first (1200 m/s) and the air arrives later (343 m/s), so the shock follows the flash. A shell that passes within 14 m whips the camera when it goes by, close blasts punch the lens up to 1.8° wider for a moment, and the hand-held sway shivers for about three seconds after something close. Destroyed tanks and ammo-rack explosions shake hardest. Heavy tanks driving within 25 m make the ground rumble. Shells landing within 120 m of the camera blow the grass and bushes away from the impact (at most four a second); this needs a Camera Studio rebuild. Setting **Shot & hit reaction** to 0 turns all of it off.

## Tank

The camera follows the tank that recorded the replay. Switch on **Other tanks too** to choose another one; **T** then locks on to the one in the middle of the screen. The camera can also circle the tank, attach to its hull, turret or gun, or sit on the commander's **Cupola**, where the flying keys move your seat. Cupola has its own blur, which starts on with **Near only**, the nearest focus and 0%.

## Time and look

Play at any speed, jump in time, blur the background (**Both**, **Far only** or **Near only**) and add black bars. Turn **Blur** on to see the focus controls. **On centre** samples five nearby points to steady the focus. **On tank** includes the barrel when its bounds are available. **Reset look** turns the effects off, and they end with the replay.

## Film

The **Film** page lays a film look over the picture: **35mm Film**, **Fury**, **16mm War**, **Golden** or **Cold Steel**. Each one brings its own contrast, colour, dark edges and grain. **Filter strength**, **Film grain**, **Halation** (the glow around bright light), **Lens fringing** and **Warmth** fine-tune it, and the film is saved with the look. **Sharpness** at the top of the page sharpens the picture, with or without a film, and leaves hard edges without halos. The picture flares for a moment when a blast goes off close by. The interface stays as it is.

**Reset film** turns off both the film and sharpening, keeping your blur, bars, colour and HUD settings. **Off** in the film list keeps independent sharpening. The filter releases its render targets when both effects are off.

**Film filter active** means the graphics proxy acknowledged the grade. The film needs the graphics proxy (**Apply to game** with shadows on) and works in replays only: it is off in battles, and whenever the studio rests, for example while a rewind rebuilds the world. Replays opened with FSR 4.1 run the lab's own proxy and show no film yet.

## Audio

Within 3 m of the tank, the free camera hears it from the inside. In Cupola mode the sound follows your tank, with an engine mix that grows louder as it drives. The **Audio** tab sets how loud the turning turret, the tracks, the engine and the idling engine are, and from how far you hear them.

The other tanks around you keep their outside sounds, lifted by how near they are: the 8 nearest within **Nearby range** (55 m to start with), with half the lift at 12 m and none at the edge of the range. Within 25 m you also hear the 3 nearest turrets turn. **Nearby tanks** sets how loud they are, and works whether **Other tanks too** is on or not. Every sound goes back to the game's own volume when a tank leaves the range or is destroyed, when you rewind, leave the free camera or turn **Sounds from inside the tank** off. The replay itself mutes everything while it is paused, faster than 4× and while it jumps in time.

## Keep your settings

**Save settings**, at the bottom of every tab, makes every later replay start with your current look, Tank options, flying speed and Camera sliders. To keep several looks, press **Save** and a number in the **Look** tab, then press that number in any replay.
