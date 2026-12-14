# Replay Lab subsystem

- This is a standalone replay tool. Normal play, Apply and ordinary replay opening must not start developer-only FSR or capture sessions.
- Replay and capture experiments must use the external lab copy and its pinned runtime checks. Never use or modify the live game or deploy from a lab run.
- The in-game Camera Studio runs under the game's Python 2.7. Keep its APIs compatible; engine anchor parameters are constants, not text.
- Consult [GUI design](../docs/GUI_DESIGN.md) before changing replay page behavior and the relevant module docs before changing lab workflows.
