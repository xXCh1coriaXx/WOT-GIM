"""Tk interface for the standalone TankPort profile tool."""

from __future__ import annotations

import queue
import threading
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from shadows.build import DEFAULT_CLIENT, MOD_DIRECTORY, MOD_NAME
from shadows.proxy_config import _clamp_float, _clamp_int, ProxySettings, load_ini
from shadows.exe_patches import TARGET_SHADOW_FOCUS_RANGE
from shadows.profile_apply import (
    PROFILE_NAMES, STREAMING_FROM_LABEL, STREAMING_LABELS, UNIVERSAL_ATLAS_SCALES,
    VISUAL_MOD_REL_PATH, WATER_MOD_REL_PATH, apply_profile, collect_status, has_4k_texture_mods,
    restore_previous,
)

BADGE_STYLES = {
    "green": {"bg": "#e6f4ea", "fg": "#137333", "bd": "#a8dab5"},
    "gray": {"bg": "#f1f3f4", "fg": "#5f6368", "bd": "#dadce0"},
    "amber": {"bg": "#fef7e0", "fg": "#b06000", "bd": "#f6d57a"},
    "red": {"bg": "#fce8e6", "fg": "#c5221f", "bd": "#f3b7b3"},
    "blue": {"bg": "#e8f0fe", "fg": "#1967d2", "bd": "#aecbfa"},
}

PROFILE_DESCRIPTIONS = {
    "universal": (
        "Recommended",
        "green",
        "Recommended for normal play: Safe everyday setup combining visual, shadow, and streaming "
        "improvements with automatic backup and one-click rollback.",
    ),
    "replay": (
        "Offline / Tuning",
        "blue",
        "Offline replays & tuning: Exposes full shadow-distance, bias, and atlas-scale controls "
        "for offline replay testing and screenshots.",
    ),
    "stock": (
        "Clean Restore",
        "gray",
        "Stock: Cleanly restores World of Tanks EU to unmodified stock files.",
    ),
}

OPTION_HELP: dict[str, tuple[str, str, str, str]] = {
    "profile_universal": (
        "Universal Profile (Recommended for normal play)",
        "Applies safe everyday shadow, water, terrain, and texture streaming improvements with automatic backups and one-click rollback.",
        "GPU cost depends on the selected D32 atlas scale.",
        f"mods\\{MOD_DIRECTORY}\\*.wotmod, WorldOfTanks.exe (.bak created), res\\*.xml, win64\\d3d11.dll (if atlas enabled)",
    ),
    "profile_replay": (
        "Replay Original Profile (Offline replays & tuning)",
        "Unlocks full shadow-distance, vertex-shader bias, rasterizer slope bias, and custom 1×–4× shadow atlas controls.",
        "Higher GPU/VRAM usage at 3×–4× atlas scales; ideal for screenshots and offline replays.",
        f"win64\\d3d11.dll, win64\\eu_shadow_proxy.ini, WorldOfTanks.exe (.bak), mods\\{MOD_DIRECTORY}\\*.wotmod, res\\*.xml",
    ),
    "profile_stock": (
        "Stock Profile (Clean Restore)",
        "Removes TankPort mods and proxy files, and cleanly restores WorldOfTanks.exe and XML configs back to unmodified EU stock.",
        "Restores baseline stock game performance and visuals.",
        "Restores WorldOfTanks.exe, res\\engine_config.xml, res\\streaming_config.xml; removes TankPort mods & d3d11.dll",
    ),
    "water": (
        "Shallow-water effects",
        "Ports Lesta shallow-water waves, wakes, and splash effects so every tank interacts dynamically with water.",
        "Negligible GPU cost.",
        f"mods\\{MOD_DIRECTORY}\\{WATER_MOD_REL_PATH.name}",
    ),
    "visual": (
        "Terrain blending",
        "Uses the RU client's setting for how ground textures mix where they meet.",
        "No noticeable GPU cost expected.",
        f"mods\\{MOD_DIRECTORY}\\{VISUAL_MOD_REL_PATH.name}",
    ),
    "universal_shadow_patch": (
        "Tune executable shadows (300 m dynamic, 50 m trees)",
        "Extends dynamic shadow draw distance from 70 m (100 m cap) to 300 m and tree shadows from 12 m to 50 m.",
        "Low GPU cost; eliminates close-range shadow pop-in.",
        "win64\\WorldOfTanks.exe (automatic .exe.bak backup created before patching)",
    ),
    "universal_atlas": (
        "D32 shadow atlas (Direct3D proxy)",
        "Scales the main shadow atlas with 32-bit floating-point depth and applies caster and rasterizer bias tuning.",
        "Larger atlases use more GPU time and VRAM. 3× is the default.",
        "win64\\d3d11.dll, win64\\eu_shadow_proxy.ini, win64\\WorldOfTanks.exe (.bak created)",
    ),
    "extend_shadow_detail": (
        "Keep detailed shadows farther out",
        f"Extends the camera-target shadow focus to {TARGET_SHADOW_FOCUS_RANGE:g} m and moves dynamic cascade boundaries farther out.",
        "A larger near cascade covers more ground and may slightly soften close-up shadow edges.",
        "win64\\WorldOfTanks.exe (uses the existing shadow preset table)",
    ),
    "streaming_mode": (
        "4K texture streaming profile",
        "Raises texture streaming budgets and turns off texture precache so 4K tank skins load rapidly without blurry pop-in.",
        "Stock: baseline | Midrange: 8 GB VRAM | Enthusiast: needs 16 GB+ VRAM.",
        "res\\streaming_config.xml (.bak created) and precache flags in res\\engine_config.xml",
    ),
    "binary_patch": (
        "Apply Binary Patch (Caster VS Alignment + 300m Distance Unlock)",
        "Applies shadow distance unlock and vertex-shader caster bias alignment (either on disk or in-memory via the Direct3D proxy).",
        "Low GPU cost; prevents detached or floating tank shadows.",
        "win64\\WorldOfTanks.exe (.bak) or in-memory via win64\\d3d11.dll",
    ),
    "patch_disk": (
        "Patch WorldOfTanks.exe Directly on Disk",
        "Writes binary shadow edits directly into WorldOfTanks.exe instead of patching only in memory at startup.",
        "No FPS difference vs in-memory; creates WorldOfTanks.exe.bak first.",
        "win64\\WorldOfTanks.exe and win64\\WorldOfTanks.exe.bak",
    ),
    "use_wotmod": (
        "Install dynamic-shadow shader package",
        "Installs TankPort's custom DX11 shadow filtering shaders (smooth, sharp-edged filter sized to the shadow atlas).",
        "Negligible GPU cost; fixes shadow acne and softens edges.",
        f"mods\\{MOD_DIRECTORY}\\{MOD_NAME}",
    ),
    "dyn_dist": (
        "Dynamic Shadow Distance (m)",
        "Maximum distance in meters where vehicles and dynamic objects cast real-time shadows (stock: 70–100 m, recommended: 300.0 m).",
        "Slight GPU cost at extreme distances (300 m keeps near cascades unchanged).",
        "win64\\WorldOfTanks.exe / win64\\eu_shadow_proxy.ini",
    ),
    "tree_dist": (
        "Tree Shadow Distance (m)",
        "Distance in meters where foliage and trees cast dynamic shadows (stock: 12.0 m).",
        "Low GPU cost; 50 m blends naturally; near cascades stay unchanged.",
        "win64\\WorldOfTanks.exe / win64\\eu_shadow_proxy.ini",
    ),
    "caster_scale": (
        "Caster VS Bias Scale",
        "Scales the vertex-shader shadow caster bias to match higher-resolution atlases (stock: 1.00, recommended: 0.20 with 3× atlas).",
        "Zero FPS impact; reduces gaps between tank hulls/tracks and shadows.",
        "win64\\WorldOfTanks.exe / win64\\eu_shadow_proxy.ini",
    ),
    "fixed_cancel": (
        "Cancel Hardcoded +0.0001 VS Bias",
        "Cancels the game's hardcoded 60 mm vertex-shader depth offset via an executable trampoline (stock: 0.0000, recommended: 0.0001).",
        "Zero FPS impact; eliminates floating track/turret shadow gaps.",
        "win64\\WorldOfTanks.exe / win64\\eu_shadow_proxy.ini",
    ),
    "slope_scale": (
        "Rasterizer Slope Bias Scale",
        "Scales Direct3D rasterizer slope-scaled depth bias during shadow-map rendering (stock: 1.00, recommended: 0.20).",
        "Zero FPS impact; fine-tunes shadow self-shadowing vs peter-panning.",
        "win64\\eu_shadow_proxy.ini (read by win64\\d3d11.dll)",
    ),
    "atlas_scale": (
        "Shadow Atlas Scale (1–4×)",
        "Multiplies shadow-map atlas dimensions (2× = 4096×6144 test, 3× = 6144×9216 crisp RU match, 4× = ultra).",
        "3× needs ~8 GB+ VRAM; 4× has steep VRAM/GPU cost.",
        "win64\\eu_shadow_proxy.ini (read by win64\\d3d11.dll)",
    ),
    "upgrade_d32": (
        "Upgrade Shadow Atlas to 32-bit D32_FLOAT",
        "Upgrades shadow-map depth precision from 16-bit D16 to 32-bit floating-point D32_FLOAT to eliminate shadow banding.",
        "Uses ~2× shadow-map VRAM; eliminates shimmering & precision stripes.",
        "win64\\eu_shadow_proxy.ini (read by win64\\d3d11.dll)",
    ),
    "browse": (
        "Browse for WoT EU Folder",
        "Opens a folder picker to point TankPort at your World of Tanks EU installation directory (containing win64\\WorldOfTanks.exe).",
        "Read-only scan; immediately refreshes installation status.",
        "No files modified",
    ),
    "recommended": (
        "Recommended Setup (Preview TankPort 2.0 Sweet Spot)",
        "Pre-selects Universal with 3× D32 Atlas, 300 m/50 m shadows, Water, Terrain Blending, and auto-detected 4K Streaming.",
        "Balanced TankPort 2.0 sweet spot; nothing is written to disk until you click Apply Profile.",
        "Preview only — click Apply Profile to write changes",
    ),
    "apply": (
        "Apply Profile",
        "Safely backs up stock files first, validates mod conflicts, and atomically applies the selected profile and checkboxes to your WoT EU folder.",
        "Close World of Tanks before applying; full rollback snapshot is saved.",
        "Managed TankPort files inside the selected WoT EU folder",
    ),
    "restore": (
        "Restore Previous",
        "Reverts your WoT EU folder to the exact snapshot saved right before your previous TankPort profile change.",
        "Restores previous files cleanly with zero leftover edits.",
        f"Restores files recorded in .shadow-port\\{MOD_DIRECTORY}\\previous.zip",
    ),
    "refresh": (
        "Refresh Status",
        "Re-scans the selected WoT EU folder on disk and updates every status badge, summary, and UI checkbox.",
        "Read-only scan; modifies no files.",
        "No files modified",
    ),
    "tech_details": (
        "Show Technical Details",
        "Expands a detailed diagnostic panel showing exact byte-patch states, INI flags, XML tuning values, backup paths, and recovery state.",
        "Read-only view for advanced troubleshooting.",
        "No files modified",
    ),
}


class _Tooltip:
    """Lightweight delayed hover tooltip that stays inside screen bounds."""

    def __init__(self, widget: tk.Widget, text: str | object) -> None:
        self.widget = widget
        self._text_source = text
        self._after_id: str | None = None
        self._tip_win: tk.Toplevel | None = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")
        widget.bind("<Destroy>", self._hide, add="+")

    def _resolve_text(self) -> str:
        if callable(self._text_source):
            return str(self._text_source())
        return str(self._text_source)

    def _schedule(self, _event=None) -> None:
        self._cancel()
        self._after_id = self.widget.after(420, self._show)

    def _cancel(self) -> None:
        if self._after_id is not None:
            try:
                self.widget.after_cancel(self._after_id)
            except tk.TclError:
                pass
            self._after_id = None

    def _show(self) -> None:
        self._after_id = None
        text = self._resolve_text().strip()
        if not text or not self.widget.winfo_exists():
            return
        self._destroy_window()
        win = tk.Toplevel(self.widget)
        win.wm_overrideredirect(True)
        try:
            win.wm_attributes("-topmost", True)
        except tk.TclError:
            pass
        frame = tk.Frame(win, bg="#1f2937", bd=1, relief="solid", padx=8, pady=5)
        frame.pack()
        lbl = tk.Label(
            frame,
            text=text,
            justify="left",
            wraplength=360,
            bg="#1f2937",
            fg="#f8fafc",
            font=("Segoe UI", 8),
        )
        lbl.pack()
        win.update_idletasks()
        x = self.widget.winfo_rootx() + 18
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 4
        sw = win.winfo_screenwidth()
        sh = win.winfo_screenheight()
        ww = win.winfo_reqwidth()
        wh = win.winfo_reqheight()
        if x + ww > sw - 8:
            x = max(8, sw - ww - 8)
        if y + wh > sh - 8:
            y = max(8, self.widget.winfo_rooty() - wh - 4)
        win.wm_geometry(f"+{x}+{y}")
        self._tip_win = win

    def _destroy_window(self) -> None:
        if self._tip_win is not None:
            try:
                self._tip_win.destroy()
            except tk.TclError:
                pass
            self._tip_win = None

    def _hide(self, _event=None) -> None:
        self._cancel()
        self._destroy_window()

class ShadowPatcherApp:
    def __init__(self, root: tk.Tk, client: Path) -> None:
        self.root = root
        self.client = client
        self.root.title(f"TankPort for WoT EU — {MOD_DIRECTORY}")
        self.root.resizable(True, True)
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(0, weight=1)

        style = ttk.Style(self.root)
        try:
            if "vista" in style.theme_names():
                style.theme_use("vista")
        except tk.TclError:
            pass
        style.configure("TLabel", font=("Segoe UI", 9))
        style.configure("TCheckbutton", font=("Segoe UI", 9))
        style.configure("TButton", font=("Segoe UI", 9))
        style.configure("TLabelframe.Label", font=("Segoe UI", 9, "bold"), foreground="#1f2937")
        style.configure("TNotebook.Tab", font=("Segoe UI", 9, "bold"), padding=(12, 4))

        self.var_client = tk.StringVar(value=str(client))
        self.var_exe_status = tk.StringVar()
        self.var_proxy_status = tk.StringVar()
        self.var_engine_status = tk.StringVar()
        self.var_streaming_status = tk.StringVar()
        self.var_mod_status = tk.StringVar()
        self.var_water_mod_status = tk.StringVar()
        self.var_visual_mod_status = tk.StringVar()
        self.var_bak_status = tk.StringVar()
        self.var_conflicts = tk.StringVar()
        self.var_show_tech = tk.BooleanVar(value=False)
        self.var_tech_details = tk.StringVar(value="")

        self.var_profile = tk.StringVar(value=PROFILE_NAMES["universal"])
        self.var_profile_badge = tk.StringVar()
        self.var_profile_desc = tk.StringVar()

        self.var_help_title = tk.StringVar()
        self.var_help_changes = tk.StringVar()
        self.var_help_impact = tk.StringVar()
        self.var_help_files = tk.StringVar()

        self.var_binary_patch = tk.BooleanVar(value=True)
        self.var_patch_disk = tk.BooleanVar(value=True)
        self.var_streaming_mode = tk.StringVar(value=STREAMING_LABELS["stock"])
        self.var_use_visual_mod = tk.BooleanVar(value=True)
        self.var_use_wotmod = tk.BooleanVar(value=True)
        self.var_use_water_mod = tk.BooleanVar(value=True)
        self.var_universal_shadow_patch = tk.BooleanVar(value=True)
        self.var_universal_atlas = tk.BooleanVar(value=False)
        self.var_universal_atlas_scale = tk.StringVar(value="3")
        self.var_extend_shadow_detail = tk.BooleanVar(value=False)
        self.var_dyn_dist = tk.StringVar(value="300.0")
        self.var_tree_dist = tk.StringVar(value="12.0")
        self.var_caster_scale = tk.StringVar(value="0.20")
        self.var_fixed_cancel = tk.StringVar(value="0.0001")
        self.var_slope_scale = tk.StringVar(value="0.20")
        self.var_atlas_scale = tk.StringVar(value="3")
        self.var_upgrade_d32 = tk.BooleanVar(value=True)
        self.var_log_line = tk.StringVar(value="Ready.")

        self._badge_widgets: dict[str, tk.Label] = {}
        self._status_tooltips: dict[str, str] = {}
        self._tooltips: list[_Tooltip] = []
        self._wrap_targets: list[tuple[tk.Widget, int]] = []

        self._busy = False
        self._build_ui()
        self._editable_widgets = []
        pending = list(self.root.winfo_children())
        while pending:
            widget = pending.pop()
            pending.extend(widget.winfo_children())
            if isinstance(widget, (ttk.Entry, ttk.Combobox, ttk.Spinbox, ttk.Checkbutton,
                                   ttk.Radiobutton, tk.Entry, tk.Checkbutton, tk.Radiobutton, tk.Scale)):
                self._editable_widgets.append(widget)
        self.root.protocol("WM_DELETE_WINDOW", self._close_window)
        self.refresh_status(sync_fields=True, sync_profile=True)
        self._show_help("profile_universal")

        self.root.update_idletasks()
        screen_w = self.root.winfo_screenwidth()
        screen_h = self.root.winfo_screenheight()
        req_w = max(880, self.body_frame.winfo_reqwidth() + 8)
        req_h = self.body_frame.winfo_reqheight() + self.bottom_frame.winfo_reqheight() + 8
        init_w = min(req_w, max(760, screen_w - 40))
        init_h = min(req_h, max(540, screen_h - 110))
        self.root.geometry(f"{init_w}x{init_h}")
        self.root.minsize(min(780, screen_w - 40), min(520, screen_h - 120))
        self.root.bind("<Configure>", self._on_window_resize, add="+")
        self.root.after_idle(self._sync_scroll_region)

    def _add_tooltip(self, widget: tk.Widget, text: str | object) -> None:
        self._tooltips.append(_Tooltip(widget, text))

    def _bind_help(self, widget: tk.Widget, help_key: str) -> None:
        widget.bind("<Enter>", lambda _e, k=help_key: self._show_help(k), add="+")
        widget.bind("<FocusIn>", lambda _e, k=help_key: self._show_help(k), add="+")

    def _show_help(self, help_key: str) -> None:
        entry = OPTION_HELP.get(help_key)
        if entry is None:
            return
        title, changes, impact, files = entry
        self.var_help_title.set(title)
        self.var_help_changes.set(changes)
        self.var_help_impact.set(impact)
        self.var_help_files.set(files)

    def _set_badge(self, key: str, label: str, tone: str) -> None:
        widget = self._badge_widgets[key]
        palette = BADGE_STYLES[tone]
        widget.config(
            text=label,
            bg=palette["bg"],
            fg=palette["fg"],
            highlightbackground=palette["bd"],
        )

    def _sync_scroll_region(self, _event=None) -> None:
        if not hasattr(self, "scroll_canvas"):
            return
        self.scroll_canvas.configure(scrollregion=self.scroll_canvas.bbox("all"))
        req_h = self.body_frame.winfo_reqheight()
        vis_h = self.scroll_canvas.winfo_height()
        if vis_h > 1 and req_h > vis_h + 2:
            self.vbar.grid()
        else:
            self.vbar.grid_remove()
            self.scroll_canvas.yview_moveto(0.0)

    def _on_canvas_configure(self, event) -> None:
        self.scroll_canvas.itemconfigure(self._canvas_window_id, width=event.width)
        self._sync_scroll_region()

    def _on_mousewheel(self, event) -> None:
        if not self.vbar.winfo_ismapped():
            return
        delta = int(-1 * (event.delta / 120)) if event.delta else 0
        if delta:
            self.scroll_canvas.yview_scroll(delta, "units")

    def _on_window_resize(self, event=None) -> None:
        if event is not None and event.widget is not self.root:
            return
        width = max(760, self.root.winfo_width())
        for widget, reserve in self._wrap_targets:
            try:
                widget.config(wraplength=max(360, width - reserve))
            except tk.TclError:
                pass
        self._sync_scroll_region()

    def _toggle_tech_details(self) -> None:
        if self.var_show_tech.get():
            self.tech_frame.grid()
        else:
            self.tech_frame.grid_remove()
        self.root.update_idletasks()
        screen_h = self.root.winfo_screenheight()
        cur_w = max(self.root.winfo_width(), self.root.winfo_reqwidth())
        need_h = self.body_frame.winfo_reqheight() + self.bottom_frame.winfo_reqheight() + 8
        target_h = min(need_h, max(540, screen_h - 110))
        if abs(target_h - self.root.winfo_height()) > 4:
            self.root.geometry(f"{cur_w}x{target_h}")
        self.root.update_idletasks()
        self._sync_scroll_region()

    def _build_ui(self) -> None:
        # Row 0: Scrollable body container (auto-hides scrollbar when everything fits)
        body_wrap = ttk.Frame(self.root)
        body_wrap.grid(row=0, column=0, sticky="nsew")
        body_wrap.columnconfigure(0, weight=1)
        body_wrap.rowconfigure(0, weight=1)

        try:
            bg_color = ttk.Style(self.root).lookup("TFrame", "background") or self.root.cget("bg")
        except tk.TclError:
            bg_color = self.root.cget("bg")
        self.scroll_canvas = tk.Canvas(body_wrap, highlightthickness=0, bd=0, background=bg_color)
        self.scroll_canvas.grid(row=0, column=0, sticky="nsew")
        self.vbar = ttk.Scrollbar(body_wrap, orient="vertical", command=self.scroll_canvas.yview)
        self.vbar.grid(row=0, column=1, sticky="ns")
        self.scroll_canvas.configure(yscrollcommand=self.vbar.set)

        self.body_frame = ttk.Frame(self.scroll_canvas, padding=(12, 8, 12, 4))
        self.body_frame.columnconfigure(0, weight=1)
        self._canvas_window_id = self.scroll_canvas.create_window((0, 0), window=self.body_frame, anchor="nw")
        self.scroll_canvas.bind("<Configure>", self._on_canvas_configure, add="+")
        self.body_frame.bind("<Configure>", self._sync_scroll_region, add="+")
        self.root.bind_all("<MouseWheel>", self._on_mousewheel, add="+")
        self.vbar.grid_remove()

        main = self.body_frame

        # Client Path Row
        path_frame = ttk.Frame(main)
        path_frame.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        path_frame.columnconfigure(1, weight=1)
        ttk.Label(path_frame, text="WoT EU Folder:", font=("Segoe UI", 9, "bold")).grid(
            row=0, column=0, sticky="w"
        )
        entry_client = self.entry_client = ttk.Entry(path_frame, textvariable=self.var_client)
        entry_client.grid(row=0, column=1, padx=(8, 6), sticky="ew")
        entry_client.bind("<Return>", lambda _e: self.refresh_status(sync_fields=True, sync_profile=True))
        btn_browse = self.btn_browse = ttk.Button(path_frame, text="Browse...", command=self.on_browse, width=10)
        btn_browse.grid(row=0, column=2, sticky="e")
        self._bind_help(btn_browse, "browse")
        self._add_tooltip(btn_browse, "Choose your World of Tanks EU folder (contains win64\\WorldOfTanks.exe).")

        # Status Frame
        status_frame = ttk.LabelFrame(main, text="Current Installation Status", padding=(10, 4, 10, 5))
        status_frame.grid(row=1, column=0, sticky="ew", pady=(0, 6))
        status_frame.columnconfigure(2, weight=1)

        status_rows = (
            ("exe", "Game Executable", self.var_exe_status),
            ("proxy", "Direct3D Proxy", self.var_proxy_status),
            ("engine", "Engine config", self.var_engine_status),
            ("streaming", "4K Texture Streaming", self.var_streaming_status),
            ("mod", "Shadow Shaders", self.var_mod_status),
            ("water", "Shallow Water Effects", self.var_water_mod_status),
            ("visual", "Terrain Blending", self.var_visual_mod_status),
            ("bak", "Automatic Backup", self.var_bak_status),
        )
        for idx, (key, title, var) in enumerate(status_rows):
            lbl_name = ttk.Label(status_frame, text=f"{title}:", font=("Segoe UI", 9, "bold"))
            lbl_name.grid(row=idx, column=0, sticky="w", pady=0)

            badge = tk.Label(
                status_frame,
                text="—",
                font=("Segoe UI", 8, "bold"),
                width=12,
                anchor="center",
                padx=4,
                pady=0,
                highlightthickness=1,
                relief="flat",
            )
            badge.grid(row=idx, column=1, sticky="w", padx=(10, 8), pady=1)
            self._badge_widgets[key] = badge

            lbl_summary = tk.Label(
                status_frame,
                textvariable=var,
                font=("Segoe UI", 9),
                fg="#1f2937",
                anchor="w",
                justify="left",
            )
            lbl_summary.grid(row=idx, column=2, sticky="ew", pady=0)
            self._wrap_targets.append((lbl_summary, 300))

            tip_fn = lambda k=key: self._status_tooltips.get(k, "")
            for w in (lbl_name, badge, lbl_summary):
                self._add_tooltip(w, tip_fn)

        self.lbl_conflicts = tk.Label(
            status_frame,
            textvariable=self.var_conflicts,
            wraplength=760,
            justify="left",
            anchor="w",
            fg="#9a3412",
            bg="#fff7ed",
            padx=8,
            pady=3,
            highlightthickness=1,
            highlightbackground="#fdba74",
            font=("Segoe UI", 8),
        )
        self.lbl_conflicts.grid(row=8, column=0, columnspan=3, sticky="ew", pady=(3, 1))
        self.lbl_conflicts.grid_remove()
        self._wrap_targets.append((self.lbl_conflicts, 60))

        tech_toggle_row = ttk.Frame(status_frame)
        tech_toggle_row.grid(row=9, column=0, columnspan=3, sticky="ew", pady=(3, 0))
        tech_toggle_row.columnconfigure(1, weight=1)
        chk_tech = ttk.Checkbutton(
            tech_toggle_row,
            text="Show technical details",
            variable=self.var_show_tech,
            command=self._toggle_tech_details,
        )
        chk_tech.grid(row=0, column=0, sticky="w")
        self._bind_help(chk_tech, "tech_details")
        self._add_tooltip(chk_tech, "Reveal raw binary offsets, INI flags, XML metrics, and backup paths.")
        ttk.Label(
            tech_toggle_row,
            text="Hover any status row or option for details",
            foreground="#64748b",
            font=("Segoe UI", 8),
        ).grid(row=0, column=1, sticky="e")

        self.tech_frame = tk.Frame(
            status_frame,
            bg="#f8fafc",
            highlightthickness=1,
            highlightbackground="#cbd5e1",
            padx=6,
            pady=4,
        )
        self.tech_frame.grid(row=10, column=0, columnspan=3, sticky="ew", pady=(4, 1))
        self.tech_frame.columnconfigure(0, weight=1)
        self.txt_tech_details = tk.Text(
            self.tech_frame,
            height=6,
            font=("Consolas", 8),
            bg="#f8fafc",
            fg="#334155",
            bd=0,
            highlightthickness=0,
            wrap="word",
            state="disabled",
            cursor="arrow",
        )
        self.txt_tech_details.grid(row=0, column=0, sticky="ew")
        tech_scroll = ttk.Scrollbar(self.tech_frame, orient="vertical", command=self.txt_tech_details.yview)
        tech_scroll.grid(row=0, column=1, sticky="ns")
        self.txt_tech_details.configure(yscrollcommand=tech_scroll.set)
        self.tech_frame.grid_remove()

        # Profile Selector + Description Banner
        profile_card = tk.Frame(
            main,
            bg="#f8fafc",
            highlightthickness=1,
            highlightbackground="#cbd5e1",
            padx=10,
            pady=5,
        )
        profile_card.grid(row=2, column=0, sticky="ew", pady=(0, 6))
        profile_card.columnconfigure(2, weight=1)

        tk.Label(
            profile_card,
            text="Profile:",
            font=("Segoe UI", 9, "bold"),
            bg="#f8fafc",
            fg="#0f172a",
        ).grid(row=0, column=0, sticky="w")

        self.profile_selector = ttk.Combobox(
            profile_card,
            values=tuple(PROFILE_NAMES.values()),
            textvariable=self.var_profile,
            state="readonly",
            width=20,
        )
        self.profile_selector.grid(row=0, column=1, padx=(8, 8), sticky="w")
        self.profile_selector.bind("<<ComboboxSelected>>", self._update_profile_controls)
        self.profile_selector.bind("<Enter>", lambda _e: self._show_profile_help(), add="+")
        self.profile_selector.bind("<FocusIn>", lambda _e: self._show_profile_help(), add="+")

        self.lbl_profile_badge = tk.Label(
            profile_card,
            textvariable=self.var_profile_badge,
            font=("Segoe UI", 8, "bold"),
            padx=7,
            pady=1,
            highlightthickness=1,
        )
        self.lbl_profile_badge.grid(row=0, column=2, sticky="w")

        self.lbl_profile_desc = tk.Label(
            profile_card,
            textvariable=self.var_profile_desc,
            font=("Segoe UI", 8),
            bg="#f8fafc",
            fg="#334155",
            justify="left",
            anchor="w",
            wraplength=810,
        )
        self.lbl_profile_desc.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(3, 0))
        self._wrap_targets.append((self.lbl_profile_desc, 56))

        # Tabs
        self.tabs = ttk.Notebook(main)
        self.tabs.grid(row=3, column=0, sticky="ew", pady=(0, 6))
        options = ttk.Frame(self.tabs, padding=(10, 6, 10, 6))
        engine = ttk.Frame(self.tabs, padding=(10, 6, 10, 6))
        cfg_frame = ttk.Frame(self.tabs, padding=(10, 6, 10, 6))
        options.columnconfigure(0, weight=1)
        engine.columnconfigure(0, weight=1)
        cfg_frame.columnconfigure(2, weight=1)
        self.tabs.add(options, text="Visuals")
        self.tabs.add(engine, text="Engine")
        self.tabs.add(cfg_frame, text="Offline replay")
        self.tabs.enable_traversal()
        self.tabs.bind("<<NotebookTabChanged>>", lambda _e: self.root.after_idle(self._sync_scroll_region), add="+")

        # Visuals Tab
        self.optional_controls = []
        visual_items = (
            (
                "Shallow-water effects",
                "Adds Lesta water waves, wakes, and splashes to all tanks.",
                self.var_use_water_mod,
                "water",
                False,
            ),
            (
                "Terrain blending",
                "Uses the RU client's setting for how ground textures mix.",
                self.var_use_visual_mod,
                "visual",
                False,
            ),
        )
        row_cursor = 0
        for label, subtitle, variable, help_key, _ in visual_items:
            control = ttk.Checkbutton(options, text=label, variable=variable)
            control.grid(row=row_cursor, column=0, sticky="w", pady=(1, 0))
            sub_lbl = ttk.Label(options, text=subtitle, foreground="#57606a", font=("Segoe UI", 8))
            sub_lbl.grid(row=row_cursor + 1, column=0, sticky="w", padx=(20, 0), pady=(0, 2))
            self._wrap_targets.append((sub_lbl, 80))
            self._bind_help(control, help_key)
            self._bind_help(sub_lbl, help_key)
            self.optional_controls.append(control)
            row_cursor += 2

        self.universal_shadow_control = ttk.Checkbutton(
            options,
            text="Tune executable shadows (300 m dynamic, 50 m trees)",
            variable=self.var_universal_shadow_patch,
            command=self._update_shadow_quality_controls,
        )
        self.universal_shadow_control.grid(row=row_cursor, column=0, sticky="w", pady=(1, 0))
        sub_ushadow = ttk.Label(
            options,
            text="Extends tank shadow reach from 70 m to 300 m and tree shadows from 12 m to 50 m.",
            foreground="#57606a",
            font=("Segoe UI", 8),
        )
        sub_ushadow.grid(row=row_cursor + 1, column=0, sticky="w", padx=(20, 0), pady=(0, 2))
        self._wrap_targets.append((sub_ushadow, 80))
        self._bind_help(self.universal_shadow_control, "universal_shadow_patch")
        self._bind_help(sub_ushadow, "universal_shadow_patch")
        row_cursor += 2

        self.extended_shadow_detail_control = ttk.Checkbutton(
            options, text="Keep detailed shadows farther out", variable=self.var_extend_shadow_detail,
        )
        self.extended_shadow_detail_control.grid(row=row_cursor, column=0, sticky="w", pady=(1, 2))
        self._bind_help(self.extended_shadow_detail_control, "extend_shadow_detail")
        self._add_tooltip(self.extended_shadow_detail_control, "Keeps the camera target in the fine shadow cascade farther out when it fits.")
        row_cursor += 1

        atlas_row = ttk.Frame(options)
        atlas_row.grid(row=row_cursor, column=0, sticky="w", pady=(1, 0))
        self.universal_atlas_control = ttk.Checkbutton(
            atlas_row,
            text="D32 shadow atlas (Direct3D proxy)",
            variable=self.var_universal_atlas,
            command=self._update_shadow_quality_controls,
        )
        self.universal_atlas_control.grid(row=0, column=0, sticky="w")
        ttk.Label(atlas_row, text="Scale (×)").grid(row=0, column=1, padx=(12, 4))
        self.universal_atlas_combo = ttk.Combobox(
            atlas_row, state="readonly", width=3, values=tuple(str(scale) for scale in UNIVERSAL_ATLAS_SCALES),
            textvariable=self.var_universal_atlas_scale,
        )
        self.universal_atlas_combo.grid(row=0, column=2)
        sub_uatlas = ttk.Label(
            options,
            text="Main atlas memory at 2×, 3×, or 4× D32 is 96, 216, or 384 MiB per texture before driver overhead.",
            foreground="#57606a",
            font=("Segoe UI", 8),
        )
        sub_uatlas.grid(row=row_cursor + 1, column=0, sticky="w", padx=(20, 0), pady=(0, 1))
        self._wrap_targets.append((sub_uatlas, 80))
        self._bind_help(self.universal_atlas_control, "universal_atlas")
        self._bind_help(self.universal_atlas_combo, "universal_atlas")
        self._bind_help(sub_uatlas, "universal_atlas")

        # Engine Tab
        streaming_row = ttk.Frame(engine)
        streaming_row.grid(row=4, column=0, sticky="w", pady=(2, 0))
        lbl_strm = ttk.Label(streaming_row, text="4K texture streaming profile:", font=("Segoe UI", 9, "bold"))
        lbl_strm.grid(row=0, column=0, sticky="w", padx=(0, 8))
        self.streaming_combo = ttk.Combobox(
            streaming_row,
            values=tuple(STREAMING_LABELS.values()),
            textvariable=self.var_streaming_mode,
            state="readonly",
            width=26,
        )
        self.streaming_combo.grid(row=0, column=1, sticky="w")
        sub_strm = ttk.Label(
            engine,
            text="Sets the texture and geometry streaming budgets.",
            foreground="#57606a",
            font=("Segoe UI", 8),
        )
        sub_strm.grid(row=5, column=0, sticky="w", padx=(2, 0), pady=(2, 4))
        self._wrap_targets.append((sub_strm, 80))
        for w in (lbl_strm, self.streaming_combo, sub_strm):
            self._bind_help(w, "streaming_mode")

        # Offline Replay Tab
        ttk.Label(
            cfg_frame,
            text="Select the Replay Original profile above to enable these advanced offline replay & tuning controls.",
            foreground="#475569",
            font=("Segoe UI", 8),
        ).grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 4))

        toggles = [
            ("Apply Binary Patch (Caster VS Alignment + 300m Distance Unlock)", self.var_binary_patch, "binary_patch"),
            ("Patch WorldOfTanks.exe Directly on Disk (creates .bak backup)", self.var_patch_disk, "patch_disk"),
            ("Install dynamic-shadow shader package", self.var_use_wotmod, "use_wotmod"),
        ]
        for row_idx, (text, var, help_key) in enumerate(toggles, start=1):
            chk = ttk.Checkbutton(cfg_frame, text=text, variable=var)
            chk.grid(row=row_idx, column=0, columnspan=3, sticky="w", pady=1)
            self._bind_help(chk, help_key)

        rows = [
            ("Dynamic Shadow Distance (m):", self.var_dyn_dist, "(stock: 70.0 / 100m cap, recommended: 300.0)", "dyn_dist"),
            ("Tree Shadow Distance (m):", self.var_tree_dist, "(stock: 12.0)", "tree_dist"),
            ("Caster VS Bias Scale:", self.var_caster_scale, "(stock: 1.00, recommended: 0.20)", "caster_scale"),
            ("Cancel Hardcoded +0.0001 VS Bias:", self.var_fixed_cancel, "(stock: 0.0000, removes 60mm offset: 0.0001)", "fixed_cancel"),
            ("Rasterizer Slope Bias Scale:", self.var_slope_scale, "(stock: 1.00, recommended: 0.20)", "slope_scale"),
        ]
        base_row = 1 + len(toggles)
        for idx, (label, var, hint, help_key) in enumerate(rows, start=base_row):
            lbl = ttk.Label(cfg_frame, text=label)
            lbl.grid(row=idx, column=0, sticky="w", pady=1)
            ent = ttk.Entry(cfg_frame, textvariable=var, width=10)
            ent.grid(row=idx, column=1, sticky="w", padx=(8, 8), pady=1)
            hlbl = ttk.Label(cfg_frame, text=hint, foreground="#57606a", font=("Segoe UI", 8))
            hlbl.grid(row=idx, column=2, sticky="w", pady=1)
            for w in (lbl, ent, hlbl):
                self._bind_help(w, help_key)

        atlas_row = base_row + len(rows)
        lbl_atlas = ttk.Label(cfg_frame, text="Shadow Atlas Scale (1-4):")
        lbl_atlas.grid(row=atlas_row, column=0, sticky="w", pady=2)
        atlas_sub = ttk.Frame(cfg_frame)
        atlas_sub.grid(row=atlas_row, column=1, columnspan=2, sticky="w", padx=(8, 0), pady=2)
        spin_atlas = ttk.Spinbox(atlas_sub, from_=1, to=4, textvariable=self.var_atlas_scale, width=6)
        spin_atlas.grid(row=0, column=0, sticky="w")
        lbl_atlas_hint = ttk.Label(atlas_sub, text="(2× test, 3× original)", foreground="#57606a", font=("Segoe UI", 8))
        lbl_atlas_hint.grid(row=0, column=1, padx=(6, 12))
        chk_d32 = ttk.Checkbutton(atlas_sub, text="Upgrade to 32-bit D32_FLOAT", variable=self.var_upgrade_d32)
        chk_d32.grid(row=0, column=2, sticky="w")
        for w in (lbl_atlas, spin_atlas, lbl_atlas_hint):
            self._bind_help(w, "atlas_scale")
        self._bind_help(chk_d32, "upgrade_d32")

        # Interactive "What This Does" Option Details Card (Fixed height — never jumps layout)
        help_frame = ttk.LabelFrame(main, text="What This Does (Option Details)", padding=(10, 4, 10, 5))
        help_frame.grid(row=4, column=0, sticky="ew", pady=(0, 2))
        help_frame.columnconfigure(1, weight=1)

        tk.Label(
            help_frame,
            textvariable=self.var_help_title,
            font=("Segoe UI", 9, "bold"),
            fg="#0f172a",
            anchor="w",
        ).grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 2))

        ttk.Label(help_frame, text="In-game change:", font=("Segoe UI", 8, "bold"), foreground="#475569").grid(
            row=1, column=0, sticky="nw", padx=(0, 8)
        )
        lbl_h_changes = tk.Label(
            help_frame,
            textvariable=self.var_help_changes,
            font=("Segoe UI", 8),
            fg="#1e293b",
            anchor="nw",
            justify="left",
            height=2,
            wraplength=700,
        )
        lbl_h_changes.grid(row=1, column=1, sticky="ew")
        self._wrap_targets.append((lbl_h_changes, 160))

        ttk.Label(help_frame, text="FPS / VRAM impact:", font=("Segoe UI", 8, "bold"), foreground="#475569").grid(
            row=2, column=0, sticky="nw", padx=(0, 8)
        )
        lbl_h_impact = tk.Label(
            help_frame,
            textvariable=self.var_help_impact,
            font=("Segoe UI", 8, "bold"),
            fg="#137333",
            anchor="nw",
            justify="left",
            height=1,
            wraplength=700,
        )
        lbl_h_impact.grid(row=2, column=1, sticky="ew")
        self._wrap_targets.append((lbl_h_impact, 160))

        ttk.Label(help_frame, text="Files touched:", font=("Segoe UI", 8, "bold"), foreground="#475569").grid(
            row=3, column=0, sticky="nw", padx=(0, 8)
        )
        lbl_h_files = tk.Label(
            help_frame,
            textvariable=self.var_help_files,
            font=("Segoe UI", 8),
            fg="#475569",
            anchor="nw",
            justify="left",
            height=1,
            wraplength=700,
        )
        lbl_h_files.grid(row=3, column=1, sticky="ew")
        self._wrap_targets.append((lbl_h_files, 160))

        # Row 1: Pinned Action Bar + Footer (opaque frame always visible regardless of scroll/DPI)
        self.bottom_frame = tk.Frame(self.root, bg=bg_color, padx=12, pady=4)
        self.bottom_frame.grid(row=1, column=0, sticky="ew")
        self.bottom_frame.columnconfigure(0, weight=1)
        self.bottom_frame.lift()

        ttk.Separator(self.bottom_frame, orient="horizontal").grid(row=0, column=0, sticky="ew", pady=(0, 6))

        btn_frame = ttk.Frame(self.bottom_frame)
        btn_frame.grid(row=1, column=0, sticky="ew", pady=(0, 4))

        self.btn_enable = tk.Button(
            btn_frame,
            text="Apply Profile",
            command=self.on_enable,
            bg="#1e7e34",
            fg="white",
            activebackground="#155d27",
            activeforeground="white",
            font=("Segoe UI", 10, "bold"),
            padx=14,
            pady=4,
            relief="raised",
            cursor="hand2",
        )
        self.btn_enable.grid(row=0, column=0, padx=(0, 8))
        self._bind_help(self.btn_enable, "apply")
        self._add_tooltip(self.btn_enable, "Backup stock files if needed and apply the selected profile to disk.")

        self.btn_preview = ttk.Button(btn_frame, text="Preview Changes", command=lambda: self.on_enable(preview=True))
        self.btn_preview.grid(row=0, column=1, padx=(0, 8), ipady=3)
        self._add_tooltip(self.btn_preview, "Show the planned file changes and which texture rules will be used.")

        self.btn_recommended = tk.Button(
            btn_frame,
            text="Recommended Setup",
            command=self.on_recommended_setup,
            bg="#0b57d0",
            fg="white",
            activebackground="#0842a0",
            activeforeground="white",
            font=("Segoe UI", 9, "bold"),
            padx=12,
            pady=4,
            relief="raised",
            cursor="hand2",
        )
        self.btn_recommended.grid(row=0, column=2, padx=(0, 8))
        self._bind_help(self.btn_recommended, "recommended")
        self._add_tooltip(
            self.btn_recommended,
            "Stage the TankPort 2.0 sweet spot in the UI (preview only until you click Apply Profile).",
        )

        self.btn_restore = ttk.Button(btn_frame, text="Restore Previous", command=self.on_restore)
        self.btn_restore.grid(row=0, column=3, padx=(0, 8), ipady=3)
        self._bind_help(self.btn_restore, "restore")
        self._add_tooltip(self.btn_restore, "Roll back to the snapshot saved before your last profile change.")

        self.btn_refresh = ttk.Button(
            btn_frame,
            text="Refresh Status",
            command=lambda: self.refresh_status(sync_fields=True),
        )
        self.btn_refresh.grid(row=0, column=4, ipady=3)
        self._bind_help(self.btn_refresh, "refresh")
        self._add_tooltip(self.btn_refresh, "Re-read the WoT EU folder and refresh status indicators.")

        lbl_footer = ttk.Label(self.bottom_frame, textvariable=self.var_log_line, foreground="#334155", font=("Segoe UI", 8))
        lbl_footer.grid(row=2, column=0, sticky="ew", pady=(1, 0))
        self._wrap_targets.append((lbl_footer, 40))

        self.replay_controls = [
            widget for parent in (cfg_frame, atlas_sub) for widget in parent.winfo_children()
            if isinstance(widget, (ttk.Checkbutton, ttk.Entry, ttk.Spinbox))
        ]
        self._update_profile_controls()

    def _selected_profile_key(self) -> str:
        current = self.var_profile.get()
        return next((k for k, v in PROFILE_NAMES.items() if v == current), "universal")

    def _show_profile_help(self) -> None:
        self._show_help(f"profile_{self._selected_profile_key()}")

    def _update_profile_controls(self, event=None) -> None:
        profile = self.var_profile.get()
        key = self._selected_profile_key()
        badge_text, tone, desc = PROFILE_DESCRIPTIONS[key]
        palette = BADGE_STYLES[tone]
        self.var_profile_badge.set(badge_text)
        self.lbl_profile_badge.config(
            bg=palette["bg"],
            fg=palette["fg"],
            highlightbackground=palette["bd"],
        )
        self.var_profile_desc.set(desc)
        if event is not None:
            self._show_help(f"profile_{key}")

        for widget in self.replay_controls:
            widget.state(["!disabled"] if profile == PROFILE_NAMES["replay"] else ["disabled"])
        for widget in (*self.optional_controls, self.streaming_combo):
            widget.state(["disabled"] if profile == PROFILE_NAMES["stock"] else ["!disabled"])
        for widget in (self.universal_shadow_control, self.universal_atlas_control):
            widget.state(["!disabled"] if profile == PROFILE_NAMES["universal"] else ["disabled"])
        self._update_shadow_quality_controls()

    def _update_shadow_quality_controls(self) -> None:
        universal = self._selected_profile_key() == "universal"
        self.universal_atlas_combo.state(["!disabled"] if universal and self.var_universal_atlas.get() else ["disabled"])
        self.extended_shadow_detail_control.state(
            ["!disabled"] if universal and self.var_universal_shadow_patch.get() else ["disabled"]
        )

    def on_browse(self) -> None:
        current = self._current_client()
        initial = str(current) if current.is_dir() else None
        chosen = filedialog.askdirectory(
            parent=self.root,
            initialdir=initial,
            title="Select World of Tanks EU Client Folder",
        )
        if not chosen:
            return
        self.var_client.set(str(Path(chosen)))
        self.refresh_status(sync_fields=True, sync_profile=True)
        self.var_log_line.set(f"Loaded status for {chosen}")

    def on_recommended_setup(self) -> None:
        client = self._current_client()
        has_4k = has_4k_texture_mods(client)
        self.var_profile.set(PROFILE_NAMES["universal"])
        self.var_universal_atlas.set(True)
        self.var_universal_atlas_scale.set("3")
        self.var_universal_shadow_patch.set(True)
        self.var_use_water_mod.set(True)
        self.var_use_visual_mod.set(True)
        self.var_streaming_mode.set(STREAMING_LABELS["enthusiast" if has_4k else "stock"])
        self.var_binary_patch.set(True)
        self.var_patch_disk.set(True)
        self.var_use_wotmod.set(True)
        self.var_dyn_dist.set("300.0")
        self.var_tree_dist.set("12.0")
        self.var_caster_scale.set("0.20")
        self.var_fixed_cancel.set("0.0001")
        self.var_slope_scale.set("0.20")
        self.var_atlas_scale.set("3")
        self.var_upgrade_d32.set(True)
        self._update_profile_controls()
        self._show_help("recommended")
        strm_note = "Enthusiast (4K mods detected)" if has_4k else "Stock (no 4K mods detected)"
        self.var_log_line.set(
            f"Recommended TankPort 2.0 setup staged (4K streaming: {strm_note}). "
            "No files written yet — click Apply Profile to install."
        )

    def _current_client(self) -> Path:
        return Path(self.var_client.get().strip() or str(DEFAULT_CLIENT))

    def _read_fields(self, client: Path) -> ProxySettings:
        s = load_ini(client / "win64/eu_shadow_proxy.ini")
        if s.universal_atlas:
            s = ProxySettings()
        s.binary_patch = bool(self.var_binary_patch.get())
        s.patch_disk = bool(self.var_patch_disk.get())
        s.streaming_mode = STREAMING_FROM_LABEL.get(self.var_streaming_mode.get(), "stock")
        s.use_visual_mod = bool(self.var_use_visual_mod.get())
        s.use_wotmod = bool(self.var_use_wotmod.get())
        s.use_water_mod = bool(self.var_use_water_mod.get())
        s.dynamic_shadow_distance = _clamp_float(float(self.var_dyn_dist.get()), 70.0, 600.0)
        s.tree_shadow_distance = _clamp_float(float(self.var_tree_dist.get()), 12.0, 150.0)
        s.caster_bias_scale = _clamp_float(float(self.var_caster_scale.get()), 0.0, 2.0)
        s.caster_fixed_bias_cancel = _clamp_float(float(self.var_fixed_cancel.get()), 0.0, 0.01)
        s.slope_bias_scale = float(self.var_slope_scale.get())
        s.atlas_scale = _clamp_int(int(float(self.var_atlas_scale.get())), 1, 4)
        s.upgrade_depth32 = bool(self.var_upgrade_d32.get())
        return s

    def _close_window(self) -> None:
        if self._busy:
            self.var_log_line.set("Please wait for the current operation to finish.")
        else:
            self.root.destroy()

    def _run_background(self, task, complete, failure_title: str) -> None:
        if self._busy:
            return
        self._busy = True
        controls = list(dict.fromkeys((self.btn_enable, self.btn_preview, self.btn_recommended,
                                       self.btn_restore, self.btn_refresh, self.btn_browse,
                                       *self._editable_widgets)))
        previous = ["disabled" if (widget.instate(["disabled"]) if isinstance(widget, ttk.Widget)
                                   else str(widget.cget("state")) == "disabled") else "normal"
                    for widget in controls]
        for widget in controls:
            if isinstance(widget, ttk.Widget):
                widget.state(["disabled"])
            else:
                widget.configure(state="disabled")
        self.var_log_line.set("Working...")
        results = queue.Queue(maxsize=1)

        def run():
            try:
                results.put((True, task()))
            except Exception as exc:
                results.put((False, exc))

        def poll():
            try:
                success, value = results.get_nowait()
            except queue.Empty:
                self.root.after(50, poll)
                return
            self._busy = False
            for widget, state in zip(controls, previous):
                if isinstance(widget, ttk.Widget):
                    widget.state(["disabled" if state == "disabled" else "!disabled"])
                else:
                    widget.configure(state=state)
            if success:
                complete(value)
            else:
                self.var_log_line.set(f"Error: {value}")
                messagebox.showerror(failure_title, str(value))

        threading.Thread(target=run, daemon=False).start()
        self.root.after(50, poll)

    def refresh_status(self, *, sync_fields: bool = False, sync_profile: bool = False) -> None:
        client = self._current_client()
        self._run_background(lambda: collect_status(client),
                             lambda st: self._render_status(st, sync_fields=sync_fields, sync_profile=sync_profile),
                             "Status Failed")

    def _render_status(self, st, *, sync_fields: bool = False, sync_profile: bool = False) -> None:
        ini: ProxySettings = st["ini"]  # type: ignore[assignment]
        eng: dict[str, object] = st["engine_config"]  # type: ignore[assignment]
        strm: dict[str, object] = st["streaming_config"]  # type: ignore[assignment]

        # 1. Executable
        exe_state = str(st["exe_state"])
        if exe_state in ("PATCHED", "SHADOWS_ONLY", "CASTER_ONLY", "VISUALS_ONLY"):
            parts = []
            dyn = st.get("dynamic_dist")
            if dyn and float(dyn) > 70.0:  # type: ignore[arg-type]
                parts.append(f"{float(dyn):.0f} m tank shadows")  # type: ignore[arg-type]
            else:
                parts.append("stock shadow range")
            if exe_state in ("PATCHED", "CASTER_ONLY"):
                parts.append("aligned caster bias")
            if st["godrays_patched"]:
                parts.append("godrays from an earlier version (apply to remove)")
            if st["asm_patched"]:
                parts.append("static shadow map from an earlier version (apply to remove)")
            badge_lbl = "OPTIMIZED" if exe_state == "PATCHED" else "ACTIVE"
            self._set_badge("exe", badge_lbl, "green")
            self.var_exe_status.set("Active — " + ", ".join(parts))
            self._status_tooltips["exe"] = f"Executable state: {exe_state}\n{st['exe_details']}"
        elif exe_state == "STOCK":
            self._set_badge("exe", "STOCK", "gray")
            self.var_exe_status.set(f"Unmodified EU {MOD_DIRECTORY} executable (70 m shadows, stock lighting)")
            self._status_tooltips["exe"] = str(st["exe_details"])
        elif exe_state == "PARTIAL":
            self._set_badge("exe", "PARTIAL", "amber")
            self.var_exe_status.set("Partially patched executable — apply Universal or Restore Previous")
            self._status_tooltips["exe"] = str(st["exe_details"])
        else:
            self._set_badge("exe", exe_state, "red")
            msg = "WorldOfTanks.exe not found in win64\\ (check WoT EU Folder)" if exe_state == "MISSING" else str(st["exe_details"])
            self.var_exe_status.set(msg)
            self._status_tooltips["exe"] = str(st["exe_details"])

        # 2. Proxy d3d11.dll
        if st["dll_installed"] and not st["dll_recognized"]:
            self._set_badge("proxy", "CONFLICT", "red")
            self.var_proxy_status.set("Unrecognized win64\\d3d11.dll found (not installed by TankPort)")
            self._status_tooltips["proxy"] = "Another tool's d3d11.dll is present in win64\\."
        elif st["dll_installed"] and ini.enabled:
            d32_txt = "32-bit D32" if ini.upgrade_depth32 else "16-bit D16"
            feats = [f"{ini.atlas_scale}× {d32_txt} shadow atlas"]
            if ini.binary_patch:
                feats.append("in-memory patches")
            if st["dll_up_to_date"]:
                self._set_badge("proxy", f"{ini.atlas_scale}× {'D32' if ini.upgrade_depth32 else 'D16'} ON", "green")
                suffix = ""
            else:
                self._set_badge("proxy", "UPDATE", "amber")
                suffix = " (proxy DLL update available)"
            self.var_proxy_status.set("Enabled — " + ", ".join(feats) + suffix)
            self._status_tooltips["proxy"] = (
                f"Mode: {'Universal atlas' if ini.universal_atlas else 'Replay'}\n"
                f"AtlasScale={ini.atlas_scale}, D32={int(ini.upgrade_depth32)}, "
                f"BinaryPatch={int(ini.binary_patch)}"
            )
        elif st["dll_installed"]:
            self._set_badge("proxy", "PAUSED", "amber")
            self.var_proxy_status.set("Proxy DLL is installed, but disabled in eu_shadow_proxy.ini")
            self._status_tooltips["proxy"] = "Enabled=0 in win64\\eu_shadow_proxy.ini"
        else:
            self._set_badge("proxy", "OFF", "gray")
            if exe_state in ("STOCK", "SHADOWS_ONLY", "VISUALS_ONLY") and st["mod_installed"]:
                self.var_proxy_status.set("Off (Universal is running safely without the Direct3D proxy)")
            else:
                self.var_proxy_status.set("Optional D32 atlas proxy is off")
            self._status_tooltips["proxy"] = "win64\\d3d11.dll is not installed."

        # 3. Engine Config
        eng_state = str(eng["state"])
        precache_note = f" | Texture precache {eng['precache_mode']}" if eng.get("precache_mode") else ""
        if eng_state == "OPTIMIZED":
            self._set_badge("engine", "OUTDATED", "amber")
            self.var_engine_status.set(f"CPU tuning from an earlier version (apply a profile to remove it){precache_note}")
        elif eng_state == "STREAMING_ONLY":
            self._set_badge("engine", "4K TUNED", "green")
            self.var_engine_status.set(f"Stock CPU settings and 4K streaming tuning{precache_note}")
        elif eng_state == "STOCK":
            self._set_badge("engine", "STOCK", "gray")
            self.var_engine_status.set("Default World of Tanks CPU and I/O settings")
        elif eng_state == "CUSTOM":
            self._set_badge("engine", "CUSTOM", "amber")
            self.var_engine_status.set("Custom engine_config.xml values detected")
        else:
            self._set_badge("engine", "MISSING" if "Missing" in str(eng["details"]) else "ERROR", "red")
            self.var_engine_status.set("Could not inspect res\\engine_config.xml")
        self._status_tooltips["engine"] = f"{eng_state}: {eng['details']} (backup={eng['bak_exists']})"

        # 4. Streaming Config
        strm_state = str(strm["state"])
        if strm_state == "ENTHUSIAST":
            self._set_badge("streaming", "16 GB+ 4K", "green")
            self.var_streaming_status.set(f"Enthusiast budget | Streaming rate {strm['loadrate']}")
        elif strm_state == "MIDRANGE":
            self._set_badge("streaming", "8 GB 4K", "green")
            self.var_streaming_status.set(f"Midrange budget | Streaming rate {strm['loadrate']}")
        elif strm_state == "STOCK":
            if st.get("has_4k_mods"):
                self._set_badge("streaming", "NOTICE", "amber")
                self.var_streaming_status.set("Stock limits — 4K tank mods detected (Enthusiast profile recommended)")
            else:
                self._set_badge("streaming", "STOCK", "gray")
                self.var_streaming_status.set("Default texture streaming limits")
        elif strm_state == "CUSTOM":
            self._set_badge("streaming", "CUSTOM", "amber")
            self.var_streaming_status.set("Custom streaming_config.xml budgets detected")
        else:
            self._set_badge("streaming", "MISSING" if "Missing" in str(strm["details"]) else "ERROR", "red")
            self.var_streaming_status.set("Could not inspect res\\streaming_config.xml")
        self._status_tooltips["streaming"] = f"{strm_state}: {strm['details']} (backup={strm['bak_exists']}, 4k_mods={st['has_4k_mods']})"

        # 5. Shadow Shaders
        if st["mod_installed"]:
            outdated = bool(st["shader_reference_available"] and not st["mod_up_to_date"])
            self._set_badge("mod", "UPDATE" if outdated else "ACTIVE", "amber" if outdated else "green")
            sync_txt = " — rebuild available" if outdated else ""
            self.var_mod_status.set(f"{st['shader_variant']}{sync_txt}")
            self._status_tooltips["mod"] = f"Package: mods\\{MOD_DIRECTORY}\\{MOD_NAME} (up_to_date={st['mod_up_to_date']})"
        else:
            self._set_badge("mod", "OFF", "gray")
            self.var_mod_status.set("Not installed (using stock game shadow shaders)")
            self._status_tooltips["mod"] = f"Expected package: mods\\{MOD_DIRECTORY}\\{MOD_NAME}"

        # 6. Shallow Water Mod
        if st["water_mod_installed"]:
            up_to_date = bool(st["water_mod_up_to_date"])
            self._set_badge("water", "ACTIVE" if up_to_date else "UPDATE", "green" if up_to_date else "amber")
            sync_txt = "" if up_to_date else " (update available)"
            self.var_water_mod_status.set(f"Lesta shallow-water waves & splashes enabled for all tanks{sync_txt}")
            self._status_tooltips["water"] = f"Package: {WATER_MOD_REL_PATH} (up_to_date={up_to_date})"
        else:
            self._set_badge("water", "OFF", "gray")
            self.var_water_mod_status.set("Not installed (using stock water splash effects)")
            self._status_tooltips["water"] = f"Package: {WATER_MOD_REL_PATH}"

        # 7. Visual XML Mod
        if st["visual_mod_installed"]:
            variant = str(st["visual_variant"])
            if variant == "Unrecognized package":
                self._set_badge("visual", "ERROR", "red")
                self.var_visual_mod_status.set("Unrecognized visual optimizations package in mods folder")
            elif not st["visual_mod_up_to_date"]:
                self._set_badge("visual", "UPDATE", "amber")
                self.var_visual_mod_status.set(f"{variant} — update available")
            else:
                self._set_badge("visual", "ACTIVE", "green")
                self.var_visual_mod_status.set(f"Active — {variant}")
            self._status_tooltips["visual"] = f"Package: {VISUAL_MOD_REL_PATH} ({variant}, up_to_date={st['visual_mod_up_to_date']})"
        else:
            self._set_badge("visual", "OFF", "gray")
            self.var_visual_mod_status.set("Not installed (using stock terrain blending)")
            self._status_tooltips["visual"] = f"Package: {VISUAL_MOD_REL_PATH}"

        # 8. Backup & Recovery
        if st["bak_exists"] and st["previous_profile"]:
            self._set_badge("bak", "READY", "green")
            self.var_bak_status.set("Stock executable backup saved; one-click Restore Previous ready")
        elif st["bak_exists"]:
            self._set_badge("bak", "SAVED", "green")
            self.var_bak_status.set("Stock executable backup saved (win64\\WorldOfTanks.exe.bak)")
        else:
            self._set_badge("bak", "NONE YET", "gray")
            self.var_bak_status.set("Not yet created (auto-created automatically on first disk patch)")
        self._status_tooltips["bak"] = f"EXE backup: {st['bak_exists']}, Previous snapshot: {st['previous_profile']}, Pending: {st['pending_profile']}"

        # Technical Details Drawer
        if st["ini_exists"]:
            ini_line1 = (
                f"{'Universal atlas' if ini.universal_atlas else 'Replay'} | "
                f"Enabled={int(ini.enabled)}, BinaryPatch={int(ini.binary_patch)}, "
                f"AtlasScale={ini.atlas_scale}, D32={int(ini.upgrade_depth32)}, "
                f"DynDist={ini.dynamic_shadow_distance}, TreeDist={ini.tree_shadow_distance}"
            )
            ini_line2 = (
                f"        CasterScale={ini.caster_bias_scale}, FixedCancel={ini.caster_fixed_bias_cancel}, "
                f"SlopeScale={ini.slope_bias_scale}"
            )
            ini_block = f"INI:    {ini_line1}\n{ini_line2}"
        else:
            ini_block = "INI:    win64\\eu_shadow_proxy.ini not installed"
        tech_lines = [
            f"Client: {st['client']} | WoT Running: {st['wot_running']}",
            f"EXE:    {exe_state} — {st['exe_details']}",
            f"Proxy:  installed={st['dll_installed']}, recognized={st['dll_recognized']}, up_to_date={st['dll_up_to_date']}",
            ini_block,
            f"Engine: {eng_state} — {eng['details']} (bak={eng['bak_exists']})",
            f"Stream: {strm_state} — {strm['details']} (bak={strm['bak_exists']}, 4K={st['has_4k_mods']})",
            f"Mods:   Shader={st['shader_variant']} (ok={st['mod_up_to_date']}) | Water={st['water_mod_installed']} (ok={st['water_mod_up_to_date']})",
            f"Visual: {st['visual_variant']} (ok={st['visual_mod_up_to_date']})",
            f"Backup: exe_bak={st['bak_exists']}, previous_snapshot={st['previous_profile']}, pending={st['pending_profile']}",
        ]
        tech_text = "\n".join(tech_lines)
        self.var_tech_details.set(tech_text)
        self.txt_tech_details.configure(state="normal")
        self.txt_tech_details.delete("1.0", "end")
        self.txt_tech_details.insert("1.0", tech_text)
        self.txt_tech_details.configure(state="disabled")

        notices = list(st["conflicts"])
        if st["pending_profile"]:
            notices.append("Interrupted profile switch detected. Click Restore Previous to recover cleanly.")
        if st["wot_running"]:
            notices.append("World of Tanks is currently running — close the game before clicking Apply Profile or Restore Previous.")
        self.var_conflicts.set("\n".join(notices))
        if notices:
            self.lbl_conflicts.grid()
        else:
            self.lbl_conflicts.grid_remove()

        self.btn_restore.state(["!disabled"] if st["pending_profile"] or st["previous_profile"] else ["disabled"])
        if sync_profile:
            if st["dll_recognized"] and ini.enabled and not ini.universal_atlas:
                self.var_profile.set(PROFILE_NAMES["replay"])
            else:
                self.var_profile.set(PROFILE_NAMES["universal"])
            self._update_profile_controls()

        if sync_fields:
            universal_atlas_active = bool(st["dll_recognized"] and ini.enabled and ini.universal_atlas)
            self.var_universal_atlas.set(universal_atlas_active)
            atlas_scale = ini.atlas_scale if universal_atlas_active and ini.atlas_scale in UNIVERSAL_ATLAS_SCALES else 3
            self.var_universal_atlas_scale.set(str(atlas_scale))
            bool(st["dll_recognized"] and ini.enabled and not ini.universal_atlas)
            if ini.universal_atlas:
                ini = ProxySettings()
            self.var_binary_patch.set(ini.binary_patch)
            strm_mode = str(strm.get("mode", "stock"))
            if strm_mode in ("midrange", "enthusiast"):
                self.var_streaming_mode.set(STREAMING_LABELS[strm_mode])
            elif not st["mod_installed"] and not st["visual_mod_installed"] and exe_state == "STOCK" and st.get("has_4k_mods"):
                self.var_streaming_mode.set(STREAMING_LABELS["enthusiast"])
            else:
                self.var_streaming_mode.set(STREAMING_LABELS["stock"])
            if exe_state in ("SHADOWS_ONLY", "PATCHED"):
                self.var_universal_shadow_patch.set((st.get("dynamic_dist") or 70.0) > 70.0)
            elif st["mod_installed"] and exe_state in ("STOCK", "CASTER_ONLY", "VISUALS_ONLY"):
                self.var_universal_shadow_patch.set(False)
            else:
                self.var_universal_shadow_patch.set(True)
            self.var_extend_shadow_detail.set(bool(st["extended_shadow_detail"]))
            self._update_shadow_quality_controls()
            self.var_use_visual_mod.set(bool(st["visual_mod_installed"]))
            self.var_use_wotmod.set(bool(st["mod_installed"]))
            self.var_use_water_mod.set(bool(st["water_mod_installed"]))
            self.var_dyn_dist.set(f"{ini.dynamic_shadow_distance:.1f}")
            self.var_tree_dist.set(f"{ini.tree_shadow_distance:.1f}")
            self.var_caster_scale.set(f"{ini.caster_bias_scale:.2f}")
            self.var_fixed_cancel.set(f"{ini.caster_fixed_bias_cancel:.4f}")
            self.var_slope_scale.set(f"{ini.slope_bias_scale:.2f}")
            self.var_atlas_scale.set(str(ini.atlas_scale))
            self.var_upgrade_d32.set(ini.upgrade_depth32)

    def on_enable(self, *, preview: bool = False) -> None:
        client = self._current_client()
        try:
            profile = next(key for key, name in PROFILE_NAMES.items() if name == self.var_profile.get())
            if profile == "replay":
                settings = self._read_fields(client)
            else:
                streaming_mode = STREAMING_FROM_LABEL.get(self.var_streaming_mode.get(), "stock")
                settings = ProxySettings(
                    use_water_mod=self.var_use_water_mod.get(),
                    use_visual_mod=self.var_use_visual_mod.get(),
                    universal_shadow_patch=self.var_universal_shadow_patch.get(),
                    extend_shadow_detail=(
                        profile == "universal" and self.var_universal_shadow_patch.get()
                        and self.var_extend_shadow_detail.get()
                    ),
                    universal_atlas=self.var_universal_atlas.get(),
                    atlas_scale=int(self.var_universal_atlas_scale.get()),
                    streaming_mode=streaming_mode,
                )
        except Exception as exc:
            self.var_log_line.set(f"Error: {exc}")
            messagebox.showerror("Preview Failed" if preview else "Patch Failed", str(exc))
            return

        def complete(logs):
            if not preview:
                self.refresh_status(sync_fields=True)
                self.var_log_line.set(" | ".join(logs))
            messagebox.showinfo("Preview Changes" if preview else "Profile Applied", "\n".join(logs))

        self._run_background(lambda: apply_profile(client, profile, settings, preview=preview), complete,
                             "Preview Failed" if preview else "Patch Failed")

    def on_restore(self) -> None:
        client = self._current_client()

        def complete(logs):
            self.refresh_status(sync_fields=True, sync_profile=True)
            self.var_log_line.set(" | ".join(logs))
            messagebox.showinfo("Configuration Restored", "\n".join(logs))

        self._run_background(lambda: restore_previous(client), complete, "Restore Failed")

