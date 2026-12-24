# GUI static subsystem

Read [GUI design](../docs/GUI_DESIGN.md) first (page contracts, accessibility, draft/save rules).

- `computeApplyState()` in `js/apply.js` is the sole source for the Garage hero and apply bar.
- Keep tank naming/catalogue filtering in `js/tanks.js`; preserve ARIA/focus state across view/control changes.
- Claim Built/Applied only after server confirmation of files/state.
- `js/*.js` are native ES modules (`app.js` entry): use `import`/`export`, no globals/`window.WotGim`; a `let` belongs in its owning module.
- `styles.css` only `@import`s `css/` in order; edit those files. Colours and materials live in `css/tokens.css`; the WoT look of shared classes in `css/skin.css` (last). Build new pages from the shared classes and need no new skin rules.
- Option names, slider limits and the fallback in `js/graphics_schema.js` come from `schema/graphics_settings.json`: edit that, then run `python scripts/dev/graphics_schema.py`.
- Verify with `python scripts/dev/quick_check.py --fast`.
