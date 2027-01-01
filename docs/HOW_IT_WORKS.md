# How WOT G.I.M works

WOT G.I.M builds everything on your PC from your own game files, then installs it in one step that it can undo. This page is for readers who want to know what is changed and where. To use the app, see the [README](../README.md).

## The parts

| Part | What it is |
|---|---|
| `wot-gim.exe` | The app: window, tray icon and the local server behind the interface (Rust) |
| Python worker | Started by the app to upscale textures, patch shaders and build packages |
| `.wotmod` packages | The mods the game loads from `mods\<version>` |
| `win64\d3d11.dll` | Graphics proxy: sits between the game and Direct3D 11 |
| `win64\version.dll` | CPU and frame-time optimizer |

## What each option changes

| Tag in the app | What it touches | Examples |
|---|---|---|
| **Mod package** | Only `.wotmod` files | Tank textures, camouflages, shadow filtering, ground blending, Camera Studio |
| **Game program** | `WorldOfTanks.exe`, `d3d11.dll` or `version.dll` | 600 m shadows, high-resolution shadows, SSR, TAA V8, CPU optimizer |

Game program options go beyond what Wargaming officially allows for mods. All of them can be turned off.

| Package | Contents |
|---|---|
| `wotgim_tank_<tank>.wotmod` | Textures of one tank |
| `wotgim_camos.wotmod` | Camouflages you chose |
| `wotgim_attachments.wotmod` | 3D attachments you chose |
| `zzz_wotgim_core.wotmod` | Graphics pack: shaders, water and texture streaming settings |
| `wotgim_camera_studio.wotmod` | Camera Studio, in replays only |

## What happens on Apply

1. The app saves your changes and works out which packages are out of date.
2. It builds those in the output folder. Finished upscales are reused.
3. Each package is checked before it goes near the game.
4. The old packages are moved to a backup folder and the new ones take their place. Every step is written to a journal first.
5. The game program options are set to match your choices.

If a step fails, the PC loses power or you cancel, the journal is used to put the previous files back before the next Apply or **Remove everything**.

If another package has taken the same filename, recovery keeps the conflicting file and the backup. Move the conflicting file to a safe folder before retrying. Leave the recovery folder intact. New journals identify installed files by content. Older journals can only check package ownership.

## What the graphics proxy does

The game asks `d3d11.dll` for its graphics device. The proxy passes those calls to the real Direct3D and steps in only where an option needs it:

- It makes the shadow maps larger and more precise.
- It recognises certain game shaders by their exact contents and runs its own version instead. A shader it doesn't know is left alone.
- It skips passes with nothing to draw and texture reads that cannot matter (`LosslessGpuOpt`).
- The game writes the few constants that 3D track mud reads back into plain memory first (`ConstantShadow`), because reading the graphics driver's memory is slow.
- It holds main shaders for every card, and faster versions for NVIDIA or AMD where one helps, with the same picture. It picks by graphics card. So far only TAA V8 has one, for NVIDIA.

It writes a short log to `win64\eu_shadow_proxy.log`. Its settings, and those of the CPU optimizer, are listed in [shadows/README.md](../shadows/README.md).

## After a game update

Addresses and shaders inside the game change with updates. `client_manifest.json` names the one game build the options were made for. On any other build the client-specific options pause, and textures, ground blending and Camera Studio keep working. [CLIENT_UPDATE.md](CLIENT_UPDATE.md) describes how support for a new build is made.
