# Findings Index

Read this table first (~2 KB) instead of opening the 19 full reports.

## Architecture Audit

| Topic | 1-line takeaway | File |
|---|---|---|
| Dec 2026 Audit & Option A | RAM/startup bottlenecks (409 MB attachments, 552 MB numpy, 636 MB OpenVINO, 2.88 s replays) + Rust host / Python worker design | [ARCHITECTURE_AUDIT_2026-12.md](ARCHITECTURE_AUDIT_2026-12.md) |

## FSR 4.1 Native AA (`fsr41/`)

| Topic | 1-line takeaway | File |
|---|---|---|
| Plan | Gates A–C roadmap for 1440p Native AA on RX 9070 XT; hold in-game changes until verified | [WOT-GIM-FSR41-plan.md](fsr41/WOT-GIM-FSR41-plan.md) |
| Gate A | WoT ships HDR TSSAA (`anti_aliasing/taa` #1–#4) + G-buffer ch3 motion + jitter; older frames had AA off | [WOT-GIM-FSR41-GateA-findings.md](fsr41/WOT-GIM-FSR41-GateA-findings.md) |
| Gate B brief | 5 TSSAA captures verify resolve, jitter, motion vectors, HDR order; start standalone `fsr41-lab` prototype | [WOT-GIM-FSR41-GateB-Opus.md](fsr41/WOT-GIM-FSR41-GateB-Opus.md) |
| Gate B handoff | SDK v2.4.0 (`4.1.2.4555` DLLs) + Agility SDK + `zig 0.17.1` ABI flags (`WIDL_EXPLICIT_AGGREGATE_RETURNS`) | [WOT-GIM-FSR41-GateB-handoff.md](fsr41/WOT-GIM-FSR41-GateB-handoff.md) |
| Gate C brief | Offline PresentMon CLI spec in `fsr41-evaluation` for paired TSSAA vs FSR 4.1.2 replay tests (1440p/165) | [WOT-GIM-FSR41-GateC-Opus.md](fsr41/WOT-GIM-FSR41-GateC-Opus.md) |
| V3 + FSR4 handoff | Wire Particle V3 into managed graphics; add Cliff-pinned FSR replay option separate from normal play | [WOT-GIM-V3-FSR4-Opus-5.5.md](fsr41/WOT-GIM-V3-FSR4-Opus-5.5.md) |

## RDNA 4 / RX 9070 XT (`rdna4/`)

| Topic | 1-line takeaway | File |
|---|---|---|
| Texture research | Offline mip, selective AF, and streaming experiments across 8 EU `.pkg`s (1541.7 MiB DDS) | [WOT-GIM-RDNA4-texture-research.md](rdna4/WOT-GIM-RDNA4-texture-research.md) |
| Texture brief | Fix mip-transition table, build controlled normal-only A/B test, keep AF/streaming independent | [WOT-GIM-RDNA4-Opus-next.md](rdna4/WOT-GIM-RDNA4-Opus-next.md) |
| Texture findings | Keep chain A: B doubles close-range mismatch and alters alpha cutout mask on 4 BPXVI maps | [WOT-GIM-RDNA4-Opus-findings.md](rdna4/WOT-GIM-RDNA4-Opus-findings.md) |
| Streaming brief | Offline PresentMon workflow comparing `loadrate` 120/90/60 and `precache` OFF vs AUTO | [WOT-GIM-RDNA4-Streaming-Opus.md](rdna4/WOT-GIM-RDNA4-Streaming-Opus.md) |
| Streaming findings | `loadrate` counts requests/frame; `nolimits` checks DXGI dedicated VRAM; keep 120/OFF pending A/B | [WOT-GIM-RDNA4-Streaming-findings.md](rdna4/WOT-GIM-RDNA4-Streaming-findings.md) |
| 215 s stall brief | Fix `summarize`/`compare`/`verdict` window overlap and P99 reliability gating before attributing stall | [WOT-GIM-RDNA4-Stall-Investigation.md](rdna4/WOT-GIM-RDNA4-Stall-Investigation.md) |
| 215 s stall findings | CPU stall at 217.94 s (22.7 ms median) when ally Pl44 Kolczatka re-enters AoI; 4K/8K tanks not costlier | [WOT-GIM-RDNA4-Stall-findings.md](rdna4/WOT-GIM-RDNA4-Stall-findings.md) |
| Visible particles | Early PS 5.0 `default_particles` #1463/#1464 + `six_way_r` #187 diagnostics; 5 PNGs in `images/` | [WOT-GIM-RDNA4-Visible-Particles.md](rdna4/WOT-GIM-RDNA4-Visible-Particles.md) |

## Particles (`particles/`) & Handoffs (`handoffs/`)

| Topic | 1-line takeaway | File |
|---|---|---|
| Steppes V1 | `default_particles` #1463/#1464 + `six_way_r` #187 save time on fireball/dense smoke across 13 captures | [WOT-GIM-Steppes-particles.md](particles/WOT-GIM-Steppes-particles.md) |
| Particles V2 | Extends early soft-depth fade reject before lighting to `six_way_r` #186 and #188 (+3 instr, +1 temp) | [WOT-GIM-particles-v2.md](particles/WOT-GIM-particles-v2.md) |
| Particles V3 | Adds `six_way_r` #151/#152 and moves depth read before colour atlas reads on #186–#188 (658/672 draws) | [WOT-GIM-particles-v3.md](particles/WOT-GIM-particles-v3.md) |
| NEON + Hydrogen | Player UX sprint goals: visible graphics clarity, predictable shadow controls, debug-marking reminders | [WOT-GIM-GEMINI-NEON-HYDROGEN-PLAN.md](handoffs/WOT-GIM-GEMINI-NEON-HYDROGEN-PLAN.md) |
| Opus 5.5 Gate 2 | Dec 14 checkpoint before diagnostics export, Size labels reminder, Studio legend, per-tank storage clear | [WOT-GIM-OPUS-5.5-HANDOFF.md](handoffs/WOT-GIM-OPUS-5.5-HANDOFF.md) |

## Scenery shadows (`asm/`)

| Topic | 1-line takeaway | File |
|---|---|---|
| ASM detail decode | Detail-by-distance is 2 `.rdata` tables (near 8/24/32 m, distant 300/800 m) + ±70 m preset; >70 m drops 8.3→42 cm texels; verified on frame 1474 | [WOT-GIM-ASM-detail-decode.md](asm/WOT-GIM-ASM-detail-decode.md) |
