---
name: code-ux-audit
description: Independent read-only audit of WOT G.I.M (UX, architecture, YAGNI, performance, security, edge cases) by a fresh subagent with no prior context. Use when requested. Optional for releases.
---

# Code and UX audit

Follow AGENTS.md and limit review to the requested area. Delegate only when requested. Reviewers send evidence to the task owner for MCP updates.

## The rules

This is **read-only**. You may:

- read the code and `AGENTS.md`
- review existing test evidence and MCP task details
- inspect status through `wot_gim` `gim_read` only after `dev_instance` confirms the intended preview is running

Don't edit, create or delete files, change `config.json`, run builds, or stop or change the running app.

## What to look at

- **Using it:** Is the wording clear? Do loading and errors make sense? Does it work by keyboard, with good contrast and screen-reader labels? Are there buttons that do nothing?
- **Code:** Duplicates, dead code, oversized functions, unclear boundaries, weak error handling, missing locks, missing tests.
- **Speed:** How fast is `/api/status`? Are upscaling, page updates and image caching efficient?
- **Safety:** Race conditions, Windows file locks, requests from other sites, unsafe file paths, and the DDS and `.wotmod` format rules.

## What to report

Group findings into High, Medium and Low impact. For each one, give the `file:line`, why it matters and how to fix it. Separate release blockers from optional improvements. Skip speculative work.
