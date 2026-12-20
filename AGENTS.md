# Guide for agents

## Solo release

Follow workspace `AGENTS.md`. Ship existing features in `2.0 Release`. Keep other work in Backlog unless requested. Fix scoped blockers only.

- One feature per worktree.
- Commit before handoff.
- Merge to `dev/2.0` only after checks pass.
- Install only from `dev/2.0` through Apply.

Use `wot_gim` MCP and Development. Check checkout and `dev_instance` first. Preview shares assets. See `gim_edit(op="help")` for guarded edits and isolated tests.
1. `board_read(op="list"|"roadmap"|"get"|"handoff")`. Reuse IDs or `create(criteria=[...])` once (`replace_criteria=true` to drop checks). `claim(lane="primary"|"parallel")`: max 1 active `primary`.
2. Pass `actor` + `revision`; read back on conflict. Use `batch` (`check`+`handoff`), `check`, or `complete(check_all=true, evidence=...)`; confirm via `get`.
3. `handoff(status, note)` unfinished work. Report IDs and status. Never edit DB/seed. `test_ui(check_focus=true)` is preview-only.

Windows Python 3.12 + Rust GNU x64, PowerShell 5.1 (`;` to chain).

## Navigation

1. Start with [.agents/INDEX.md](.agents/INDEX.md).
2. Follow scoped `AGENTS.md` and index guides. UI: [GUI design](unified/docs/GUI_DESIGN.md). Preserve unrelated edits.
3. Skip `docs/archive/` or `docs/findings/*/` unless auditing that topic.

## Safety & data

- Scratch only via `WOT_GAME_DIR` and `WOT_GIM_DATA_DIR`. Ask before launching/closing WoT, replays, deploying or publishing.
- Never run `--rebuild-cache`, delete `cache_upscaled/` PNGs, or deploy/use the installed game unless asked.
- Never commit generated/user files: `config.json`, `MOD*/`, `*.wotmod`, `scratch/`, `cache_upscaled*/`, `dist/`, `tools/`, `rust/target/`, `__pycache__/`, `.shadow-port/`, `installer/.cache/`, `installer/build/`.

## Checks

- `python -m pip install -e .` if needed.
- `python scripts/dev/quick_check.py --fast` (or `dev_test(suite="quick_fast")`); omit `--fast` for full Python tests; `--full` builds/tests proxy & CPU opt.
- Run `scripts/dev/install_hooks.ps1` once per clone to enable the pre-push ruff + `quick_check --fast` hook (`git push --no-verify` skips it).
- `python scripts/dev/code_map.py` (or `dev_build(target="code_map")`) refreshes [code map](.agents/CODE_MAP.md).

## Build & config invariants

- `.wotmod` archives must use `ZIP_STORED`.
- Rust (`wot-gim.exe`) owns HTTP/WebView2/tray/SSE; Python `unified.worker` runs jobs via JSONL `"v": 1`.
- SSoT schemas: `schema/{graphics_settings,config_and_textures}.json`; `schema_version` (`1`) auto-migrates + `config.v{N}.bak.json` (422 if >1).
- Structured errors: `unified/core/errors.py` (`GimError`) & `wotgim-core/src/error.rs` (`AppError`).
- Check `_core_config_signature()` before editing Python, in-game, or shader build inputs.
- Fixed AI models/config: `Default` = no tank override; never add `camo_textures` to default config.
- Old config compatibility: `normalize_shadows()` drops removed options; legacy stock profiles disable EXE/proxy options.
- Keep godray and static-shadow byte tables to restore older patched EXEs.
