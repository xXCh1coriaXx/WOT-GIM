# Guide for agents

WOT G.I.M is a Windows-only Python 3.12 app for building World of Tanks EU mods. The shell is PowerShell 5.1; use `;` to sequence commands.

## Safety and data

- Never use the live game for tests or experiments. Use a fake game folder (`WOT_GAME_DIR`) and scratch data (`WOT_GIM_DATA_DIR`). Never close World of Tanks without asking.
- Never run `--rebuild-cache` or delete `cache_upscaled/` PNGs.
- Never commit user data or generated output: `config.json`, `MOD/`, `*.wotmod`, `scratch/`, `cache_upscaled/`, `dist/`, `tools/`, `__pycache__/`, `.shadow-port/`, `installer/.cache/`, or `installer/build/`.
- Do not use the installed game, cache, or deploy unless the user explicitly asks.

## Checks and navigation

- Install once with `python -m pip install -e .`. Run from the repository root.
- `python scripts/dev/quick_check.py --fast` runs smoke suites, JS, syntax, DOM, lint and doc budgets. Omit the flag for all Python tests. `--full` also builds and tests the proxy with scratch shader fixtures.
- `python scripts/dev/code_map.py` refreshes the [code map](.agents/CODE_MAP.md).
- Hot rules apply by scope. Read only the warm spec for the task.
- [Graphics](shadows/AGENTS.md) · [Findings](shadows/docs/FINDINGS.md) · [Textures](textures/docs/ENGINE_NOTES.md)
- [Web](unified/gui_static/AGENTS.md) · [GUI design](unified/docs/GUI_DESIGN.md) · [Camera Studio](unified/replay_lab/AGENTS.md) · [Frames](frame_inspector/AGENT_GUIDE.md)
- Never read `docs/archive/` unless auditing historical experiments.

## Rules that affect builds and data

- `.wotmod` archives must use `ZIP_STORED`.
- Core fingerprints include selected Python, in-game and shader sources. Check `_core_config_signature()` before editing build inputs; changes can require a rebuild.
- Keep the fixed AI models and config semantics intact: “Default” means no tank override; do not add `camo_textures` to the default config.
- Old configs must keep loading. `normalize_shadows()` drops removed options; legacy stock profiles disable EXE and proxy options.
- Byte tables for godray and static-shadow patches remain for restoring executables patched by older versions.
