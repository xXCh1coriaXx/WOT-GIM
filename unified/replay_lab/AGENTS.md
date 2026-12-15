# Replay Lab subsystem

- Standalone replay tool: normal play, Apply, and ordinary replay launches must never start dev-only FSR or capture sessions.
- Replay/capture experiments must use the external lab copy and pinned runtime checks; never modify or deploy to the live game.
- In-game Camera Studio runs on WoT's Python 2.7: keep APIs compatible; engine anchor params are constants, not text.
- Read [GUI design](../docs/GUI_DESIGN.md) before changing replay page behavior.
