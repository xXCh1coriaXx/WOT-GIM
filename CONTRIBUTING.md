# Contributing

Bug reports are welcome through the [issue form](https://github.com/xXCh1coriaXx/WOT-GIM/issues/new/choose). For a larger change, open an issue before you write code.

## Build and check

Requires **Windows 10/11**, **Python 3.12**, **Rust (stable)**, and a World of Tanks EU client for fixture/proxy tests. Running from source keeps settings, cache, and built packages inside the repository.

```powershell
pip install -r requirements.txt                  # numpy, pillow
pip install -e .                                 # points at this checkout only; in another worktree set PYTHONPATH to it
cargo build --manifest-path rust/Cargo.toml --release
.\rust\target\release\wot-gim.exe                # launch Rust WebView2/tray host (or .\launch_unified.bat)

python scripts/dev/quick_check.py --fast         # smoke tests, JS, syntax, DOM IDs, settings schema, ruff, doc budgets
python scripts/dev/quick_check.py                # full Python + Rust test suite
cargo test --manifest-path rust/Cargo.toml       # Rust unit tests
python installer/build_installer.py              # stage from installer/dist_manifest.json and build installer (Inno Setup 6; --stage-only skips ISCC, --music FILE adds Garage music you may share)
```

**CLI shortcuts:** `python -m unified.unified_core --apply` (same as **Apply to game**) · `--stock` (same as **Remove everything**).

The checks need Windows. Tests that need game files skip themselves when there is no client.

## Pull requests

- Branch from `dev/2.0` and open the pull request against it. `main` is what visitors see.
- One change per pull request.
- Add a line under **Unreleased** in [CHANGELOG.md](CHANGELOG.md) for anything a player would notice.
- Say what you checked and what you did not, above all whether it was tried in game.
- Put speed results in [docs/PERFORMANCE.md](docs/PERFORMANCE.md) with the card and resolution.
- Graphics option names, defaults and limits live in `schema/graphics_settings.json`. Run `python scripts/dev/graphics_schema.py` after a change.
- Never commit game files, `.wotmod` packages, `config.json` or cached textures.

The repository rules and code layout are in [AGENTS.md](AGENTS.md).

## FSR 4.1 Replay Lab

This part needs an external workspace that is not in this repository.

Only with Developer mode and an authorized local Engineering connection to a workspace containing the lab, **Replays** reveals an **Open replays with FSR 4.1** switch (always off at startup; never used by normal play or shipped in installers).

- Runs EU `2.4.2` replays inside the isolated `FSR41-Replay-C1` copy with AMD FSR 4.1.2 Native AA (`1440p`, TSSAA Maximum, AMD sharpening `0.15`, stock fallback on unverified maps).
- Copies the replay and `mods\2.4.2.2` + `res_mods\2.4.2.2` (~1.7 GB) after hash/link verification and cleans up on exit.
- Combine with **Save frames with F10** (requires `fsr41-lab/gate-c/build_capture.py`) to inspect FSR frames; logs restoration and RTSS overlay/FPS to `fsr_replay.log`.
