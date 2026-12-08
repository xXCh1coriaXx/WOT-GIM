# WOT G.I.M GUI Design & Architecture Philosophy

This document defines the UI layout, interaction patterns, state management, and visual conventions for `unified/gui_static/` (`index.html`, `app.js`, `comparison.js`, `styles.css`). All future GUI work must follow these principles so `Vehicles`, `Maps`, `Shadows`, and `Settings` feel like one cohesive application.

---

## 1. Top-Level Information Architecture (5 Tabs)

1. **Dashboard** (`#panel-tanks`, `data-tab="tanks"`): Summary & quick-sync overview only.
   - Displays the **Pending Sync** strip (`#syncPlanCard` when edits or sync actions are pending), **Unified Core Package** summary card, **Configured 4K Vehicles** quick cards (`Enabled` toggle, `Manage` -> jumps to `Vehicles`, `Build & Sync`), and **Camouflages, 3D Attachments & Maps** summary cards. Camouflage `Manage` opens the selected-pattern manager on the Dashboard; map `Manage` opens `Maps`.
   - **Rule:** Never place deep texture galleries, catalogs, or nested inspector modals on the Dashboard.
2. **Vehicles** (`#panel-vehicles`, `data-tab="vehicles"`): Two sub-views (`My Vehicles` and `+ Add from Client`).
3. **Maps** (`#panel-maps`, `data-tab="maps"`): Dedicated top-level workspace for per-map texture packages (`wotgim_map_*.wotmod`, merged into `wotgim_maps*.wotmod` on deploy).
4. **Shadows, Visuals & Proxy** (`#panel-shadows`, `data-tab="shadows"`): VFS Core toggles + Native EXE / D3D11 proxy settings.
5. **Settings & Git** (`#panel-settings`, `data-tab="settings"`): Setup Assistant, client folder (`Browse…`, `Open`, `Auto-Detect`), VRAM profile, Global Upscale Defaults, hardware compute, locked AI model summary, **Storage & Cache Locations** (configurable `storage_root` or per-folder `cache_dir` / `out_dir` / `ov_cache_dir` overrides with live migration banner & move-on-Save workflow), **App & Window Preferences** (`startup_tab`, `minimize_to_tray`, `remember_window`), right-column **Storage & Maintenance** card (disk usage breakdown, stale WoT version mod cleanup, unused texture cache pruning), and Git info.

---

## 2. Unified Domain Workspace Pattern (`Vehicles`, `Maps`)

Every texture domain workspace follows the exact same 6-layer vertical flow:

1. **Top Horizontal Chip Strip** (`.maps-workspace-bar` + `.maps-strip`):
   - Scrollable chips (`.map-chip` with `.map-chip-dot` status indicator and `.map-chip-meta` count/scale summary) to switch the active vehicle or map.
   - Right side holds a domain-specific action if needed (e.g. `+ Add Vehicle`, `+ Add Map`, or catalog meta).
2. **Unified Header Card** (`.map-header-card`):
   - **Left:** Icon/title (`.core-title-row`), `<code>` identifier (vehicle dir or `map_id`), live status pill (`pill-green` / `pill-amber` / `pill-neutral`), concise `.map-header-meta` line, and a collapsible `.map-detail-notice` summary bar (`Show details (N)`) for multi-item validation messages.
   - **Right (`.map-header-controls`):** Scale `<select>`s (`.map-control-field` with `Default (N×)` + explicit overrides) and toggles (`Enabled`, `Include Chassis`, `MIP Badges`).
   - **Bottom (`.map-header-actions`):** Primary actions on the left (`Build & Sync` / `Build & Install`, `Rescan` / `Refresh`); destructive actions on the right (`Uninstall from Game`, `Delete`).
3. **Category Pill Bar** (`.map-category-bar`):
   - Clickable `.map-cat-pill` tabs (`role="tab"`, `aria-selected`) with `.map-cat-count` showing live `selected/eligible` or item counts (e.g. `All`, `Hull` / `Turret` / `Gun` / `Chassis` / `3D Styles` for Vehicles; `All`, `Rocks & Cliffs`, `Buildings`, `Tree Trunks & Bark`, `Environment`, `Decals`, `Blocked` for Maps).
4. **Filter Toolbar** (`.section-toolbar.catalog-toolbar`):
   - Search `<input type="search">` + focused `<select>`s (`All origins`, `All types (AM + NM)` on both Vehicles & Maps) + boolean filter checkboxes (`Selected`, `Not selected`, `Built`, `Cached`) + right-aligned `role="status"` summary.
5. **Contextual Bulk Action Bar** (`.camo-selection`, for selectable catalogs):
   - Live selection count (`N selected · M unavailable`), contextual bulk toggle button (`Select all <active category/results>` / `Clear <...>`), and `Remove unavailable` button when needed.
6. **Inline Visual Texture Gallery** (`.catalog-grid` + `.camo-card`):
   - Lazy-loaded DDS thumbnails (`/api/texture-image?...&thumb=1`, with tangent-space normal reconstruction for DXT5nm normal maps so `_ANM`/`_NM` textures preview as readable purple/blue normals), concise title/subpath, `AM`/`NM` + status/dimension pills, and selection toggle.
   - Vehicles shows equipped camouflages and then equipped 3D attachments below the tank texture gallery.
   - Clicking any card preview opens the shared `#textureComparison` dialog (`comparison.js`: `Split` / `Vanilla` / `Upscaled`, `Fit` / `100%` / `200%`, `[`/`]`/`V` keyboard shortcuts) scoped to the **currently filtered list**.

---

## 3. Global Header, Save Config, & Live Inheritance

- **Sticky compact `.top-header`**:
  - Status pills: `WoT v…`, sync state (`#pillSync`), `TQ`, `git` (with full details on hover).
  - Tab buttons show `.tab-dot` amber indicators when a domain has unsaved edits or pending sync actions.
  - **Global `#btnSaveConfig` button**: Visible on every screen. Shows `Saved ✓` (`.btn-saved`, disabled) when clean, or `Save Config (N)` (`.btn-save-dirty`, amber) when any tab has unsaved edits. Clicking it calls `flushUnsavedEdits()` across Settings, Shadows, Vehicles, camouflage selection, and Maps.
  - **No scattered local Save buttons** inside individual tabs.
  - **Global `#btnApplySync` button**: Flushes unsaved edits first, then builds/syncs everything pending.
- **Global Upscale Defaults & Live Inheritance**:
  - `config.json` stores `defaults: { tank_am_scale, tank_anm_scale, camo_scale, map_scale, map_normal_scale }`.
  - Items set to `Default` omit their per-item scale key (`null` override) so changing a Global Default in Settings updates them live without rewriting per-item config entries.
  - **Never** serialize resolved default scales back into per-item config keys when saving other toggles (`enabled`, `mark_badges`, `textures`).
- **Locked AI Models**:
  - `4x-PBRify_UpscalerSPANV4` (Albedo/Maps/Camos), `4x-Normal-RG0-DXT5nm` (Tank/Map Normals), `4xLSDIRCompactC3` (hidden internal alpha/camo masks). Settings shows a read-only summary box instead of model dropdowns.

---

## 4. Truthful Status & Visual Tokens

- **Built status accuracy**: `/api/tank-textures`, `/api/camo-textures`, and `/api/map-albedo` must verify that the DDS dimensions inside the built `.wotmod` match the current target `(tw, th)` (`_archive_dds_dims`) before reporting `built: true`.
- **MIP badge rules**: Badges (`stamp_mip_badges`, `stamp_camo_mip_badges`) only stamp strictly upscaled levels (`0 <= level < extra_mips`), show explicit `WxH` on non-square textures (e.g. `4Kx2K MIP0`), and carry `MAP_RULES_VERSION` / `BADGE_RULES_TAG` so stale marked archives trigger rebuilds.
- **Pill semantics**: `pill-green` = synced/installed/built; `pill-amber` = rebuild needed / warning / unsaved; `pill-accent` = coupled atlas / highlight; `pill-neutral` = pending / informational.
- **Accessibility**: Keep `role="tablist"`, `role="tab"`, `aria-selected`, `role="tabpanel"`, `role="status"`, and `hidden` attributes in sync on every tab/subview switch.

---

## 5. Garage Sync Integration (`unified/garage_sync/`)

- A read-only Python 2.7 Hangar exporter (`mod_wotgim_garage.pyc`, packed into `zzz_wotgim_core.wotmod`) writes `%LOCALAPPDATA%\WOT-GIM\garage_snapshot.json`.
- `GET /api/garage` surfaces matched vehicles, full 3D styles, equipped camouflages, and individually mounted 3D attachments.
  - **Vehicles → `+ Add from Client`**: `In My Garage` filter toggle (`#catalogGarageOnly`), `In Garage` + `3D: <Style>` pills on cards, auto-enables equipped 3D style chassis when added, and shows `#garageHintBanner` when no snapshot exists yet.
  - **Vehicles → `My Vehicles`**: equipped 3D styles and per-pattern previews and Upscale toggles in `#vehGarageCamosRow`. Pattern selection is shared by all vehicles using the texture.
  - **Vehicles → My Vehicles**: equipped attachments offer a 2× upscale toggle and lazy AM/ANM previews. Snapshot records without accessory data prompt for a fresh hangar export.
  - **Dashboard**: the camouflage card opens a lazy selected-pattern manager. The selected attachment list keeps saved IDs removable after unequipping an accessory. Each asset group uses one shared package across vehicles.
  - **Dashboard**: Shows unselected equipped garage camo count on `#camosCardContainer`.

---

## 6. Visual Identity & Design Tokens

- **Palette**: Tactical dark/orange WoT industrial theme defined in `styles.css` (`--bg-base: #100f0d`, `--bg-surface: #1b1b19`, `--bg-elevated: #282824`, `--accent: #fd5102`, `--accent-hover: #ff7537`, `--text-main: #f9f5e1`, `--text-muted: #b8b5a8`).
- **Typography**: `--font-heading` (`Bahnschrift Condensed`, uppercase headings and tab buttons), `--font-sans` (`Segoe UI`), and `--font-mono` (`Cascadia Code` / `Consolas` — never `--mono`).
- **Geometry & Surfaces**: Sharp industrial `--radius: 4px` and `--radius-sm: 3px`, subtle inner card top highlight, and a dark checkerboard backdrop on `.camo-card-preview`.
- **Texture Type Pills**: `.pill-type-am` (amber/orange) for Albedo (`AM`) and `.pill-type-nm` (lavender/blue) for Normals (`NM`).

---

## 7. Hard Rules & Anti-Patterns for Agents

- **No raw error walls**: Never concatenate semicolon-separated backend validation strings into headers or cards; always summarize to 1 line with a collapsible `Show details (N)` list (`parseStatusDetail`).
- **Readable normal previews**: Always render WoT DXT5nm (`_ANM`/`_NM`/`_BANM`) previews via tangent-space reconstruction (`_reconstruct_dxt5nm_preview` in `unified/web_gui.py`), never raw RG0/blue channels.
- **Layout discipline**: Keep `.maps-workspace-bar` horizontal (`flex-direction: row`), keep search inputs wide (`min-width: 240px`), and keep `.form-row` in Settings strictly 2 columns per row.
- **Navigation & saving**: Keep the 5-tab IA, sticky `.top-header`, global `#btnSaveConfig` (never add local per-tab Save buttons), and `.tab-dot` attention indicators.
- **Test contract preservation**: Preserve existing DOM IDs referenced by `app.js` and keep `  init();`, `loadCamoCatalog`, `saveCamoCatalogSelection`, and `camoGeneration` intact for `tests/test_camo_ui_races.js`.

---

## 8. Mandatory Pre-Finish UI Verification Checklist

1. Verify every `$("...")` DOM ID in `unified/gui_static/app.js` exists in `unified/gui_static/index.html` or dynamic templates.
2. Run `python -m unittest discover -s tests -q -b` (all tests passing).
3. Run `node --test tests/test_camo_ui_races.js` when Node.js is available.
