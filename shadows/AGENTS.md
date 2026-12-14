# Shadow subsystem

- Treat shader sources, builders and proxy as build inputs; changes can require rebuilding the core package. Check `_core_config_signature()` in `unified/core/recipe.py`.
- Keep `.wotmod` output uncompressed (`ZIP_STORED`). Never patch the live game or deploy as part of development checks.
- For proxy changes, use the repository's proxy build and tests only with a scratch setup. Consult [findings](docs/FINDINGS.md) for capture findings and known limits.
- Do not remove legacy patch byte tables: they restore executables patched by older releases.
- Patch day: when `check_client()` rejects the game, `effective_core_shadows()` leaves the client-specific options (`CLIENT_SPECIFIC_KEYS`) out of the build, signature, verify and status without touching saved settings. Update `client_manifest.json`, not those switches.
