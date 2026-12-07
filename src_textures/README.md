# Your own textures

Put hand-made textures here to use them instead of the AI-upscaled ones. This folder sits in the program folder (in a checkout, the repo root).

## Tanks

Mirror the tank's folder inside the game files, starting at the nation:

```
src_textures\<nation>\<vehicle folder>\<sub folders>\<texture name>.png
```

Example: the hull of a Cruiser Mk IV 3D style called `MySkin`:

```
src_textures\british\GB59_Cruiser_Mk_IV\_skin\MySkin\Cruiser_Mk_IV_hull_01_AM.png
```

## Camouflages

Put the file directly in this folder, named after the camouflage texture, for example `src_textures\mapbox_summer.png`.

## Rules

- Use `.png`, `.tga` or `.dds`. The name may also end in `_hd` (for example `..._AM_hd.png`).
- Any size works. The image is resized to the target size.
- Normal maps (`_ANM`) are cleaned up automatically. Blue is set to 0 and the normals are kept valid.
- Your file takes priority over the upscale cache. It never overwrites the cache, so removing your file brings the upscaled version back.
- After adding or changing a file, rebuild that tank: click **Build Single** (or **Rebuild**) on its Dashboard card. For camouflages, use **Build Selected** under **Browse Client → Camouflages**.
