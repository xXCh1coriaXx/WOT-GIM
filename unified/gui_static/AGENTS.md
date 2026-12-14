# GUI static subsystem

Read [GUI design](../docs/GUI_DESIGN.md) before changing this directory; it defines page behavior, shared components, accessibility and draft/save rules.

- Keep `computeApplyState()` in `js/apply.js` as the single source for the Garage hero and apply bar.
- Keep tank naming and catalogue filtering in `js/tanks.js`; preserve accessibility state when changing views or controls.
- Do not claim a build or apply succeeded until the server confirms the resulting files/state.
- `js/*.js` are native ES modules (`app.js` is the entry): share code with `import`/`export`, no globals or `window.WotGim`. A `let` written by another module lives in the module that owns it.
- `styles.css` only `@import`s `css/` (tokens, base, components, pages) in cascade order; edit those files.
- Run the GUI checks with `python scripts/dev/quick_check.py --fast`.
