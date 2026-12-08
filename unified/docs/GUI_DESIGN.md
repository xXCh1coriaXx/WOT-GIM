# WOT G.I.M GUI Design & Architecture Philosophy

This document defines the UI layout, interaction patterns, state management, and visual conventions for `unified/gui_static/` (`index.html`, `app.js`, `comparison.js`, `styles.css`). All future GUI work must follow these principles so `Vehicles`, `Maps`, `Shadows`, and `Settings` feel like one cohesive application.

---

## 1. Top-Level Information Architecture (5 Tabs)

1. **Dashboard** (`#panel-tanks`, `data-tab="tanks"`): Summary & quick-sync overview only.
   - Displays the **Unified Core Package** summary card, **Configured 4K Vehicles** quick cards (`Enabled` toggle, `Manage` -> jumps to `Vehicles`, `Build & Sync`), and **Camouflages & Map Packages** summary cards. Camouflage `Manage` opens the selected-pattern manager on the Dashboard; map `Manage` opens `Maps`.
   - **Rule:** Never place deep texture galleries, catalogs, or nested inspector modals on the Dashboard.
2. **Vehicles** (`#panel-vehicles`, `data-tab="vehicles"`): Two sub-views (`My Vehicles` and `+ Add from Client`).
3. **Maps** (`#panel-maps`, `data-tab="maps"`): Dedicated top-level workspace for per-map texture packages (`*_albedo.wotmod`, merged into `maps_albedo*.wotmod` on deploy).
4. **Shadows, Visuals & Proxy** (`#panel-shadows`, `data-tab="shadows"`): VFS Core toggles + Native EXE / D3D11 proxy settings.
5. **Settings & Git** (`#panel-settings`, `data-tab="settings"`): Setup Assistant, client folder, VRAM profile, Global Upscale Defaults, hardware compute, locked AI model summary, and Git info.

---

## 2. Unified Domain Workspace Pattern (`Vehicles`, `Maps`)

Every texture domain workspace follows the exact same 6-layer vertical flow:

1. **Top Horizontal Chip Strip** (`.maps-workspace-bar` + `.maps-strip`):
   - Scrollable chips (`.map-chip` with `.map-chip-dot` status indicator and `.map-chip-meta` count/scale summary) to switch the active vehicle or map.
   - Right side holds a domain-specific action if needed (e.g. `+ Add Vehicle`, `+ Add Map`, or catalog meta).
2. **Unified Header Card** (`.map-header-card`):
   - **Left:** Icon/title (`.core-title-row`), `<code>` identifier (vehicle dir or `map_id`), live status pill (`pill-green` / `pill-amber` / `pill-neutral`), and concise `.map-header-meta` line.
   - **Right (`.map-header-controls`):** Scale `<select>`s (`.map-control-field` with `Default (N×)` + explicit overrides) and toggles (`Enabled`, `Include Chassis`, `MIP Badges`).
   - **Bottom (`.map-header-actions`):** Primary actions on the left (`Build & Sync` / `Build & Install`, `Rescan` / `Refresh`); destructive actions on the right (`Uninstall from Game`, `Delete`).
3. **Category Pill Bar** (`.map-category-bar`):
   - Clickable `.map-cat-pill` tabs (`role="tab"`, `aria-selected`) with `.map-cat-count` showing live `selected/eligible` or item counts (e.g. `All`, `Hull` / `Turret` / `Gun` / `Chassis` / `3D Styles` for Vehicles; `All`, `Rocks & Cliffs`, `Buildings`, `Tree Trunks & Bark`, `Environment`, `Decals`, `Blocked` for Maps).
4. **Filter Toolbar** (`.section-toolbar.catalog-toolbar`):
   - Search `<input type="search">` + focused boolean filter checkboxes (`Selected`, `Not selected`, `Built`, `Cached`, `All origins`) + right-aligned `role="status"` summary.
5. **Contextual Bulk Action Bar** (`.camo-selection`, for selectable catalogs):
   - Live selection count (`N selected · M unavailable`), contextual bulk toggle button (`Select all <active category/results>` / `Clear <...>`), and `Remove unavailable` button when needed.
6. **Inline Visual Texture Gallery** (`.catalog-grid` + `.camo-card`):
   - Lazy-loaded DDS thumbnails (`/api/texture-image?...&thumb=1`), concise title/subpath, status/dimension pills, and selection toggle.
   - Vehicles shows equipped camouflages and then equipped 3D attachments below the tank texture gallery.
   - Clicking any card preview opens the shared `#textureComparison` dialog (`comparison.js`: `Split` / `Vanilla` / `Upscaled`, `Fit` / `100%` / `200%`, `[`/`]`/`V` keyboard shortcuts) scoped to the **currently filtered list**.

---

## 3. Global Header, Save Config, & Live Inheritance

- **Sticky `.top-header`**:
  - Status pills: `WoT v…`, sync state (`#pillSync`), `TQ`, `git`.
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

- A read-only Python 2.7 Hangar exporter (`mod_wotgim_garage.pyc`, packed into `zzz_wot_unified_v1_core.wotmod`) writes `%LOCALAPPDATA%\WOT-GIM\garage_snapshot.json`.
- `GET /api/garage` surfaces matched vehicles, full 3D styles, equipped camouflages, and individually mounted 3D attachments.
  - **Vehicles → `+ Add from Client`**: `In My Garage` filter toggle (`#catalogGarageOnly`), `In Garage` + `3D: <Style>` pills on cards, auto-enables equipped 3D style chassis when added, and shows `#garageHintBanner` when no snapshot exists yet.
  - **Vehicles → `My Vehicles`**: equipped 3D styles and per-pattern previews and Upscale toggles in `#vehGarageCamosRow`. Pattern selection is shared by all vehicles using the texture.
  - **Vehicles → My Vehicles**: equipped attachments offer a 2× upscale toggle and lazy AM/ANM previews. Snapshot records without accessory data prompt for a fresh hangar export.
  - **Dashboard**: the camouflage card opens a lazy selected-pattern manager. The selected attachment list keeps saved IDs removable after unequipping an accessory. Each asset group uses one shared package across vehicles.
  - **Dashboard**: Shows unselected equipped garage camo count on `#camosCardContainer`.
