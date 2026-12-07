---
name: code-ux-audit
description: >-
  Run a fresh, independent read-only audit of WOT G.I.M across UX, code
  architecture, YAGNI, performance, security, and edge cases using a clean
  `flash` subagent with no prior conversation context. Use after every major
  feature or batch of changes before considering work complete.
---

# Independent Code & UX Audit (`code-ux-audit`)

Run a fresh, context-free review of `D:\World of Tanks MOD\wot-unified-v1` after any major feature, refactor, or batch of UI/backend changes.

## Procedure

1. **Invoke a fresh `self` subagent with `Model: "flash"`** (so it has zero prior context or bias from the implementing session) and a **strict read-only** prompt:
   - **Prohibitions:** Do NOT edit, create, or delete files; do NOT modify `config.json`; do NOT run mod build scripts; do NOT call `/api/shutdown` or mutate the running app.
   - **Allowed:** Read files (`AGENTS.md`, `unified/`, `unified/gui_static/`, `textures/scripts/`, `shadows/`, `tests/`), run `python -m unittest discover -s tests -q -b`, and perform read-only `GET http://127.0.0.1:8742/api/status` checks.

2. **Audit Checklist (require concrete `file:line` citations & fixes):**
   - **UX & Product Clarity:** Workflows, terminology, visual hierarchy, loading/error states, accessibility (`<dialog>`, `aria-*`, keyboard nav, contrast), and dead UI controls.
   - **Code Architecture & YAGNI:** Module boundaries, duplication, oversized functions/files, dead code, error handling, concurrency/locking, and test gaps.
   - **Performance & Optimization:** `/api/status` latency/hashing/subprocess overhead, OpenVINO/NCNN/texconv pipeline efficiency, and frontend DOM/SSE/image caching.
   - **Bugs, Security & Edge Cases:** Race conditions, state drift, Windows path/file-locking (`os.replace`), localhost CSRF/path traversal, and DDS/`ZIP_STORED`/VFS invariants.

3. **Required Output Structure:**
   - Grouped by **High Impact**, **Medium Impact**, and **Low Impact / Polish**.
   - A short **Top 5 Quick Wins** list.
   - Exact file paths, symbol names, line numbers, *why* it matters, and *how* to fix it.
