# Graphics settings reference

Generated from `schema/graphics_settings.json` by `python scripts/dev/graphics_schema.py`. Edit the schema, not this file.
[README](../README.md) explains what each option does.

| Setting | Key | Type | Default | Values | Needs |
|---|---|---|---|---|---|
| Improved shadow filtering | `dynamic_shadows` | Mod package | On | On or off | - |
| Realistic soft shadows | `soft_scenery_shadows` | Mod package | On | On or off | - |
| Better reflections | `screen_space_reflections` | Game program | Off | On or off | High-resolution shadows |
| Ice & glossy surface reflections | `ssr_surface_reflections` | Game program | Off | On or off | Better reflections |
| Water reflections & shoreline recovery | `ssr_water_reflections` | Game program | Off | On or off | Better reflections |
| Enhanced water surface, waves & foam | `ssr_water_shader` | Game program | Off | On or off | Better reflections |
| New wake and foam | `water_wakes` | Game program | Off | On or off | Enhanced water surface, waves & foam |
| Water trails for every tank | `water_effects` | Mod package | On | On or off | - |
| Smoother ground blending | `terrain_visuals` | Mod package | On | On or off | - |
| Particle optimization V3 | `particle_optimization` | Mod package | Off | On or off | - |
| Realistic wet tanks | `wet_tank_shading` | Mod package | Off | On or off | - |
| Longer shadow distance | `exe_shadow_patch` | Game program | Off | On or off | - |
| Sharper distant shadows | `extend_shadow_detail` | Game program | Off | On or off | Longer shadow distance |
| High-resolution shadows | `universal_atlas` | Game program | Off | On or off | - |
| Shadow detail | `atlas_scale` | Game program | 3 | 2, 3, 4 | High-resolution shadows |
| Extended scenery detail | `sharp_scenery_shadows` | Game program | Off | On or off | High-resolution shadows |
| Adaptive sniper shadows | `sniper_shadow_focus` | Game program | Off | On or off | High-resolution shadows |
| Crisp own-tank shadows | `own_tank_sss` | Game program | Off | On or off | High-resolution shadows |
| 3D mud and snow on tracks | `track_mud` | Game program | Off | On or off | High-resolution shadows |
| Track motion blur | `track_blur` | Game program | Off | On or off | High-resolution shadows |
| Track motion blur strength | `track_blur_strength` | Game program | 5 | 1 to 10 | High-resolution shadows, Track motion blur |
| TAA V8 | `fast_taa` | Game program | Off | On or off | High-resolution shadows |
| TAA V8 sharpness | `taa_sharpness` | Game program | 3 | 0 to 10 | High-resolution shadows, TAA V8 |
| Smoother tank animation uploads | `spread_bone_uploads` | Game program | Off | On or off | High-resolution shadows |
| CPU & frame-time optimizer | `cpu_opt` | Game program | On | On or off | - |
| Faster render-state lookup | `pipeline_hash_opt` | Game program | Off | On or off | CPU & frame-time optimizer |
| Diagnostic logs | `diagnostic_logs` | Diagnostics | On | On or off | - |
