# Moving G.I.M. to a new game client

`client_manifest.json` is the one place a client update is made (see `tests/test_client_manifest.py`).
`scripts/dev/client_remap.py` drafts it for you. It only reads the game and writes to a scratch folder.

## 1. Draft the manifest

You need the **stock** exe the current manifest was made from (its SHA-256 is `STOCK_EXE_SHA256`; the
installed exe is usually patched, so use a stock copy such as the one in `.shadow-port/<version>/`), and the
new game folder after the client has fully updated (client and sd content; the HD content isn't needed).

```
python scripts/dev/client_remap.py --old-exe <stock old WorldOfTanks.exe> --old-client <old game folder> ^
    --client <new game folder> --out scratch/remap-<version>
```

Outputs `client_manifest.draft.json`, `remap_report.txt` and `remap_report.json`.

Read the report:

- **Exe sites**: each is found by the bytes around it in the old exe. `inferred` means it took its
  neighbour's shift. The **stock-byte checks** compare each new offset with the stock bytes the patchers
  expect there, independently of the search. All must match.
- **Needs manual work**: sites the tool could not place. Fix those by hand as in commit `e06d1da`.
- **Shader effects**: every effect file the builders patch, with its stage count and how many stages are
  byte-identical to the old client's. Any `changed` effect needs its patch (`shadows/*_kernel.py`) checked
  against the new bytecode before the option is trusted.
- **Notes**: renamed files, changed engine/streaming configs.

## 2. Commit the manifest

1. Copy the draft over `client_manifest.json` (only once the stock-byte checks pass and `CLIENT_REALM` is EU).
2. `python shadows/proxy/build_proxy.py` to regenerate `shadows/proxy/generated_manifest.h`.
3. Update the docs that name the version (`README.md`, `CHANGELOG.md`, `shadows/README.md`).
4. Rebuild the proxy and CPU optimizer if their sources hold client literals the manifest doesn't cover.
5. Run the test suites and `scripts/dev/quick_check.py` (use the managed fixture directory or set WOT_FIXTURE_DIR).
6. An in-game check needs explicit approval.

Until the manifest is updated, a client that doesn't match pauses the client-specific options and
leaves textures, engine and streaming settings working.

### Places the manifest does not cover

The proxy recognizes shaders by hash, so an unknown one keeps the game's own shader and the feature silently does
nothing. After a shader change, redo these from the new bytecode:

- Hashes: `shadows/proxy/cinema.cpp` (`kGradingShaders`), `ssr_v34.cpp`, `fast_taa.cpp`, `foliage_cull.cpp`,
  `sniper_focus.h` (`kDepthPyramidPs`), `water_surface_variants.h`, and the front-cull caster lists in
  `eu_shadow_proxy.ini` and `config.cpp`.
- Texture and sampler slots: `fast_taa.cpp`, `ssr_v34.cpp`, `ssr_v34_trace.hlsl`, `ssr_v34_resolve.hlsl`,
  `shadow_resolve.hlsl`, `asm_soft.hlsl` (binding names) and `WATER_*` in `build_proxy.py`.
- Stage numbers, counts and instruction positions: `shadows/build.py`, `shadow_kernel.py`, `particle_kernel.py` and the
  stage numbers the proxy tests use. Effect paths are also in `schema/graphics_settings.json`.
- `shadows/shader_index.json`: `python shadows/trace_analyze.py index <game folder>`.

## 2.4.3.0 (Common Test #1023, 2026-12-24)

The manifest and shaders in the repository are for this client. When 2.4.3 reaches EU, draft the manifest again with
the Common Test exe as `--old-exe`. If the shader report says every effect is unchanged, only the manifest needs work.

- Exe: all sites placed, 22/22 stock-byte checks matched. `OFF_PATCH_D_STEP` was inferred from its neighbour.
- Shaders: the `.10`/`.11` pair became one `.1.dx11.fxo`, compiled for shader model 5. The patched stages run the same
  code as in 2.4.2.2, but texture and sampler slots moved, and default particles 1463/1464 are now 1310/1311.
- `engine_config.xml` differs only in the preferences file name (`preferences_ct.xml`).
- The app reads the game version as `2.4.3.0` but the Common Test's mod folder is `2.4.3.0 Common Test`, so Apply keeps
  the client-specific options paused there. Test builds on it by hand (`shadows/build.py --client`,
  `build_proxy.py --client`).
