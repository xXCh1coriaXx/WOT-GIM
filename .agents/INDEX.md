# Agent Routing Index

Need to edit or inspect X? Read **ONLY** the 1–2 files listed below before touching code.

| Task / area | Read first (1–2 files) | Primary code |
|---|---|---|
| Repo symbols & line numbers | `.agents/CODE_MAP.md` | — |
| UI layout, tabs, ARIA, draft/apply state | `unified/gui_static/AGENTS.md`, `unified/docs/GUI_DESIGN.md` | `unified/gui_static/js/*.js`, `index.html`, `css/*.css` |
| Texture comparison modal / CSS | `unified/docs/GUI_DESIGN.md` | `unified/gui_static/comparison.js`, `css/pages.css` |
| Backend HTTP routes, bootstrap, jobs | `rust/crates/wotgim-host/src/http_server.rs` | `rust/crates/wotgim-core/src/worker.rs`, `status.rs` |
| Shared schemas, migrations, errors | `schema/graphics_settings.json`, `schema/config_and_textures.json` | `unified/core/{schema,migrations,errors}.py`, `rust/crates/wotgim-core/src/{schema,migrate,error}.rs` |
| On-demand Python worker CLI | `unified/worker.py` | `unified/worker.py`, `unified/unified_core.py`, `unified/diagnostics.py` |
| Rust core & native WebView2 tray host | `docs/findings/ARCHITECTURE_AUDIT_2026-12.md` | `rust/crates/wotgim-core/src/`, `rust/crates/wotgim-host/src/` |
| Tank upscaling, cache, camo/attachments | `textures/docs/ENGINE_NOTES.md` | `textures/scripts/dds_pipeline.py`, `tank_packer.py`, `dml_upscaler.py`, `fast_upscaler.py` |
| Garage sync & attachments index | `.agents/CODE_MAP.md` | `unified/garage_sync/attachments.py`, `mod_wotgim_garage.py` |
| Shadows, particles, water, proxy, CPU opt | `shadows/AGENTS.md`, `shadows/docs/FINDINGS.md` | `shadows/build.py`, `*_kernel.py`, `shadows/proxy/`, `shadows/cpu_opt/` |
| Replay Lab & Camera Studio | `unified/replay_lab/AGENTS.md`, `docs/CAMERA_STUDIO.md` | `unified/replay_lab/store.py`, `mod_wotgim_replay_cam.py` |
| RenderDoc frame inspection | `frame_inspector/AGENT_GUIDE.md` | `frame_inspector/frame.py` |
| Past RDNA4 / FSR4.1 / particle / stall studies | `docs/findings/INDEX.md` | `docs/findings/{fsr41,rdna4,particles,handoffs}/` |
