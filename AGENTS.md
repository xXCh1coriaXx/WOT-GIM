# Guide for agents

Windows-only Python 3.12 app for World of Tanks (EU) mods. Shell: PowerShell 5.1 (`;` to chain commands).

## Safety & data

- Never touch the live game for tests/experiments; use `WOT_GAME_DIR` and `WOT_GIM_DATA_DIR`. Never close WoT without asking.
- Never run `--rebuild-cache`, delete `cache_upscaled/` PNGs, or deploy/use the installed game unless asked.
- Never commit generated/user files: `config.json`, `MOD/`, `*.wotmod`, `scratch/`, `cache_upscaled/`, `dist/`, `tools/`, `__pycache__/`, `.shadow-port/`, `installer/.cache/`, `installer/build/`.

## Checks & navigation

- Install once: `python -m pip install -e .` (run from repo root).
- `python scripts/dev/quick_check.py --fast` (smoke, JS, syntax, DOM, lint, doc budgets); omit `--fast` for full Python tests; `--full` also builds/tests proxy & CPU opt.
- `python scripts/dev/code_map.py` refreshes [code map](.agents/CODE_MAP.md).
- Read only the scoped doc: [Graphics](shadows/AGENTS.md) · [Findings](shadows/docs/FINDINGS.md) · [Textures](textures/docs/ENGINE_NOTES.md) · [Web](unified/gui_static/AGENTS.md) · [GUI design](unified/docs/GUI_DESIGN.md) · [Camera Studio](unified/replay_lab/AGENTS.md) · [Frames](frame_inspector/AGENT_GUIDE.md).
- Never read `docs/archive/` unless auditing historical experiments.

## Build & config invariants

- `.wotmod` archives must use `ZIP_STORED`.
- Check `_core_config_signature()` before editing Python, in-game, or shader build inputs.
- Keep fixed AI models and config semantics: `Default` = no tank override; never add `camo_textures` to default config.
- Keep old config compatibility: `normalize_shadows()` drops removed options; legacy stock profiles disable EXE/proxy options.
- Keep godray and static-shadow byte tables to restore older patched EXEs.
