---
name: code-ux-audit
description: Independent read-only audit of WOT G.I.M (UX, architecture, YAGNI, performance, security, edge cases) by a fresh subagent with no prior context. Use on request or before a release.
---

# code-ux-audit

Spawn a fresh subagent with no conversation history. Prefer a different or cheaper model than the one that wrote the code, so its view is independent. Give it the brief below.

**Read-only.** It must not edit, create or delete files, change `config.json`, run build scripts, call `/api/shutdown` or change the running app. It may read `AGENTS.md` and the code, run `python -m unittest discover -s tests -q -b`, and send `GET http://127.0.0.1:8742/api/status`.

**Check:**
- **UX:** workflows, wording, loading and error states, accessibility (`<dialog>`, `aria-*`, keyboard, contrast), dead controls.
- **Code:** module boundaries, duplication, oversized functions, dead code, error handling, locking, test gaps.
- **Performance:** `/api/status` latency and subprocess cost, OpenVINO/NCNN/texconv throughput, DOM/SSE/image caching.
- **Bugs and security:** races, state drift, Windows file locking (`os.replace`), localhost CSRF and path traversal, the DDS / `ZIP_STORED` / VFS invariants.

**Output:** findings grouped into High, Medium and Low impact. Each finding gives `file:line`, why it matters and how to fix it. End with a Top 5 quick wins list.
