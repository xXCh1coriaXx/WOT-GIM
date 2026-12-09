---
name: code-ux-audit
description: Independent read-only audit of WOT G.I.M (UX, architecture, YAGNI, performance, security, edge cases) by a fresh subagent with no prior context. Use on request or before a release.
---

# Code and UX audit

Get a second opinion from a fresh subagent that hasn't seen the conversation. A different or cheaper model than the one that wrote the code works best. Give it everything below.

## The rules

This is **read-only**. You may:

- read the code and `AGENTS.md`
- run `python -m unittest discover -s tests -q -b`
- open `http://127.0.0.1:8742/api/status`

Don't edit, create or delete files, change `config.json`, run builds, or stop or change the running app.

## What to look at

- **Using it:** Is the wording clear? Do loading and errors make sense? Does it work by keyboard, with good contrast and screen-reader labels? Are there buttons that do nothing?
- **Code:** Duplicates, dead code, oversized functions, unclear boundaries, weak error handling, missing locks, missing tests.
- **Speed:** How fast is `/api/status`? Are upscaling, page updates and image caching efficient?
- **Safety:** Race conditions, Windows file locks, requests from other sites, unsafe file paths, and the DDS and `.wotmod` format rules.

## What to report

Group findings into High, Medium and Low impact. For each one, give the `file:line`, why it matters and how to fix it. Finish with the five best quick wins.
