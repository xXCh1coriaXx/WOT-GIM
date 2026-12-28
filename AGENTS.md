# Guide for agents

## Solo release

Follow workspace `AGENTS.md`. Ship existing features in `2.0 Release`. Keep other work in Backlog unless requested. Fix scoped blockers only.

- One feature per worktree.
- Shaders: `shadows/AGENTS.md` first.
- Commit before handoff.
- Merge to `dev/2.0` if asked and checks pass.
- Install only from `dev/2.0` through Apply.
- Update the user's Development app first, before any installer or request to test: `dev_build(target="private_host")` after app changes (it copies the Product build). It may stay open: the build swaps its exe aside; ask the user to restart it.

Use `wot_gim` MCP and Development; check checkout and `dev_instance` first (preview shares assets). See `gim_edit(op="help")` for guarded edits.
1. `board_read(op="list"|"roadmap"|"get"|"handoff")`; reuse IDs or `create(criteria=[...])` once (`replace_criteria=true` to drop checks). `claim(lane="primary"|"parallel")`: max 1 active `primary`.
2. Pass `actor`+`revision`; read back on conflict. Use `batch` (`check`+`handoff`), `check`, or `complete(check_all=true, evidence=...)`; confirm via `get`.
3. `handoff(status, note)` unfinished work; report IDs/status. Never edit DB/seed. `test_ui(check_focus=true)` is preview-only.

Windows Python 3.12 + Rust GNU x64, PowerShell 5.1 (`;` to chain).

## Navigation

1. Start with [.agents/INDEX.md](.agents/INDEX.md).
2. Follow scoped `AGENTS.md` and index guides. UI: [GUI design](unified/docs/GUI_DESIGN.md). Preserve unrelated edits.
3. Skip `docs/archive/` or `docs/findings/*/` unless auditing that topic.

## Safety & data

- Scratch only via `WOT_GAME_DIR` / `WOT_GIM_DATA_DIR`. Ask before launching/closing WoT, replays, deploying, or publishing.
- Never run `--rebuild-cache`, delete `cache_upscaled/` PNGs, or deploy/use the live game unless asked.
- Never commit `config.json`, `MOD*/`, `*.wotmod`, `scratch/`, `cache_upscaled*/`, `dist/`, `tools/`, `rust/target/`, `__pycache__/`, `.shadow-port/`, `installer/{.cache,build}/`.

## Checks

- `python -m pip install -e .` if needed.
- `python scripts/dev/quick_check.py --fast` (`quick_fast`); omit `--fast` for Python; `--full` builds proxy/CPU opt.
- `scripts/dev/install_hooks.ps1` enables pre-push ruff + `quick_check --fast`.
- `python scripts/dev/code_map.py` (`dev_build(target="code_map")`) refreshes [CODE_MAP](.agents/CODE_MAP.md).

## Build & config invariants

- `.wotmod` uses `ZIP_STORED`. Rust (`wot-gim.exe`) owns HTTP/WebView2/tray/SSE; Python `unified.worker` emits JSONL `"v": 1`.
- Schemas: `schema/{graphics_settings,config_and_textures}.json`; `schema_version` (`1`) auto-migrates + `config.v{N}.bak.json` (422 if >1).
- Errors: `unified/core/errors.py` (`GimError`) & `wotgim-core/src/error.rs` (`AppError`). Check `_core_config_signature()` before Python/shader edits.
- Fixed AI models: `Default` = no override; never add `camo_textures` to default config.
- `normalize_shadows()` drops removed options; legacy stock disables EXE/proxy options. Keep godray/static-shadow tables to restore older EXEs.
- When changing/retiring visual features, update comparison previews (`unified/gui_static/...`, `comparison.js`, `index.html`) and delete obsolete ones.
