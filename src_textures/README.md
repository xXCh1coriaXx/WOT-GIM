# Use your own textures

Made your own art? Put it in this folder and the app uses it instead of the AI version.

**For a tank**, copy the folder path from the game files, starting with the nation:

```
src_textures\<nation>\<vehicle folder>\<sub folders>\<texture name>.png
```

For example, the hull of a Cruiser Mk IV 3D style called `MySkin`:

```
src_textures\british\GB59_Cruiser_Mk_IV\_skin\MySkin\Cruiser_Mk_IV_hull_01_AM.png
```

**For a camouflage**, put the file straight in this folder, named after the camouflage texture: `src_textures\mapbox_summer.png`.

Then build the tank again from its card on the **Dashboard**, or click **Apply & Sync**.

## Good to know

- `.png`, `.tga` and `.dds` all work. Names ending in `_hd` are fine too.
- Any size works. It's resized for you.
- Normal maps (`_ANM`) are cleaned up for you.
- To go back to the AI version, remove your file and build again. The original is never overwritten.
