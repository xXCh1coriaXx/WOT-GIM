# Graphics settings reference

Generated from `schema/graphics_settings.json` by `python scripts/dev/graphics_schema.py`. Edit the schema, not this file.
[README](../README.md) explains what each option does.

| Setting | Key | Type | Default | Values | Needs |
|---|---|---|---|---|---|
| Improved shadow filtering (PCF) | `dynamic_shadows` | Mod package | On | On or off | - |
| Realistic soft shadows | `soft_scenery_shadows` | Mod package | On | On or off | - |
| Better reflections (SSR v2.7) | `screen_space_reflections` | Mod package | On | On or off | - |
| Water trails for every tank | `water_effects` | Mod package | On | On or off | - |
| Smoother ground blending | `terrain_visuals` | Mod package | On | On or off | - |
| Particle optimization V3 | `particle_optimization` | Mod package | Off | On or off | - |
| Longer shadow distance | `exe_shadow_patch` | Game program | Off | On or off | - |
| Sharper distant shadows | `extend_shadow_detail` | Game program | Off | On or off | Longer shadow distance |
| High-resolution shadows (D32) | `universal_atlas` | Game program | Off | On or off | - |
| Shadow detail | `atlas_scale` | Game program | 3 | 2, 3, 4 | High-resolution shadows (D32) |
| Extended scenery detail | `sharp_scenery_shadows` | Game program | Off | On or off | High-resolution shadows (D32) |
| Adaptive sniper shadows | `sniper_shadow_focus` | Game program | Off | On or off | High-resolution shadows (D32) |
| Crisp own-tank shadows | `own_tank_sss` | Game program | Off | On or off | High-resolution shadows (D32) |
| TAA V6 | `fast_taa` | Game program | Off | On or off | High-resolution shadows (D32) |
| TAA V6 sharpness | `taa_sharpness` | Game program | 0 | 0 to 10 | High-resolution shadows (D32), TAA V6 |
| Faster bushes | `foliage_cull` | Game program | Off | On or off | High-resolution shadows (D32) |
| SSR v2.7 in the proxy (follows Better reflections) | `ssr_v2` | Game program | Off | On or off | High-resolution shadows (D32) |
| Experimental SSR v3.1 | `ssr_v3` | Game program | Off | On or off | High-resolution shadows (D32), Better reflections (SSR v2.7) |
| CPU & frame-time optimizer | `cpu_opt` | Game program | On | On or off | - |
| Diagnostic logs | `diagnostic_logs` | Diagnostics | On | On or off | - |
