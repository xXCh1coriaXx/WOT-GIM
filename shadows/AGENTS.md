# Shadow subsystem

## Proxy shaders: who edits what

Folders in one DLL, never a Git branch per brand. Check this PC's card first.

- `proxy/shaders/main/`: edited only on the main PC (AMD RX 9070 XT). Picture quality and speed for every card.
- `proxy/shaders/nvidia/`: edited on the RTX 2070 laptop. Faster, same picture. The laptop reports problems in `main/`, it does not fix them.
- `proxy/shaders/amd/`: empty for now.

Steps and limits: [shaders/README.md](proxy/shaders/README.md).

## Rules

- Shader sources, builders, and proxy are build inputs; check `_core_config_signature()` in `unified/core/recipe.py`.
- `.wotmod` must use `ZIP_STORED`. Never patch/deploy to the live game in dev checks.
- Test proxy changes with `shadows/proxy/build_proxy.py` and scratch setups only. See [findings](docs/FINDINGS.md) and [water, reflections, wet hulls](docs/WATER.md), [track mud](docs/TRACK_MUD.md), [track motion blur](docs/TRACK_BLUR.md).
- Keep legacy patch byte tables to restore older patched EXEs.
- Patch day: when `check_client()` rejects the client, `effective_core_shadows()` omits `CLIENT_SPECIFIC_KEYS` from build, signature, verify, and status without mutating saved config. Update `client_manifest.json`, not those switches.
