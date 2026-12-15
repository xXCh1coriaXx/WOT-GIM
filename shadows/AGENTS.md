# Shadow subsystem

- Shader sources, builders, and proxy are build inputs; check `_core_config_signature()` in `unified/core/recipe.py`.
- `.wotmod` must use `ZIP_STORED`. Never patch/deploy to the live game in dev checks.
- Test proxy changes with `shadows/proxy/build_proxy.py` and scratch setups only. See [findings](docs/FINDINGS.md).
- Keep legacy patch byte tables to restore older patched EXEs.
- Patch day: when `check_client()` rejects the client, `effective_core_shadows()` omits `CLIENT_SPECIFIC_KEYS` from build, signature, verify, and status without mutating saved config. Update `client_manifest.json`, not those switches.
