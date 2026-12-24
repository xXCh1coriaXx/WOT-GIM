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

1. Copy the draft over `client_manifest.json` (only once the stock-byte checks pass and the realm is EU).
2. `python shadows/proxy/build_proxy.py` to regenerate `shadows/proxy/generated_manifest.h`.
3. Update the tests and docs that name the version (same list as `e06d1da`: `README.md`, `CHANGELOG.md`,
   `shadows/README.md`, `tests/test_fsr_replay.py`, `tests/test_game_data_cache.py`, `tests/test_shadow_splits.py`).
4. Rebuild the proxy and CPU optimizer if their sources hold client literals the manifest doesn't cover.
5. Run the test suites and `scripts/dev/quick_check.py` (use the managed fixture directory or set WOT_FIXTURE_DIR).
6. An in-game check needs explicit approval.

Until the manifest is updated, a client that doesn't match pauses the client-specific options and
leaves textures, engine and streaming settings working.

## Common Test 2.4.3.0 #1022 (dry run, 2026-12-20)

- Exe: all 45 sites moved and were placed; 22/22 stock-byte checks matched. Mechanical.
- Shaders: **every** patched effect changed (all stages recompiled, 0 identical). The `.10`/`.11`
  effect pair became one `.1.dx11.fxo`. Terrain went from 177 to 137 stages and default particles from 1493
  to 1334. Shader patching (shadows, SSR, TAA, ASM, volumetric, terrain, particles) needs real rework if
  this reaches EU as is.
- `engine_config.xml` changed (12728 to 12731 bytes).

### Places the manifest does not cover

`client_shaders.read_fxo` finds the `.1` files for the remap tool and the proxy tests. These still hold 2.4.2.2
values and must be redone from the 2.4.3 bytecode. The proxy recognizes shaders by hash, so an unknown one keeps
the game's own shader and the feature silently does nothing:

- `shadows/proxy/cinema.cpp` (`kGradingShaders`), `ssr_v34.cpp`, `fast_taa.cpp`, `foliage_cull.cpp`,
  `sniper_focus.h` (`kDepthPyramidPs`) and `water_surface_variants.h`: shader hashes.
- `shadows/proxy/build_proxy.py`: the stage numbers its tests take from each effect.
- `shadows/build.py` and `particle_kernel.py`: effect paths, stage counts and patched stage numbers. The `.10`/`.11`
  spec pairs become one spec, and packages must use the `.1` name to replace the game's file. The same paths are in
  `schema/graphics_settings.json`.
