#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod http_server;

use crate::http_server::{
    native_browse_folder, native_browse_replay, send_desktop_activate, HeadlessCallbacks,
    HostCallbacks, LoopbackServer, ServerState,
};
use serde_json::json;
use sha2::{Digest, Sha256};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};
use tao::dpi::{LogicalPosition, LogicalSize};
use tao::event::{Event, WindowEvent};
use tao::event_loop::{ControlFlow, EventLoopBuilder, EventLoopProxy};
use tao::window::{Icon as TaoIcon, Window, WindowBuilder};
use tray_icon::menu::{Menu, MenuEvent, MenuId, MenuItem};
use tray_icon::{Icon as TrayIconImg, MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use wotgim_core::config::{hex_lower, load_canonical_config};
use wotgim_core::packed_xml::vehicle_facts;
use wotgim_core::paths::{
    is_lite, load_window_placement, normcase, normalize_ui_prefs_value, resolve_app_root,
    resolve_data_root, resolve_storage_paths, save_window_placement, WindowPlacement,
};
use wotgim_core::pkg_index::{clear_all_pkg_caches, scan_vehicle_catalog};
use wotgim_core::replays::list_and_enrich_replays;
use wotgim_core::status::{bootstrap_payload, get_unified_status, match_garage_snapshot};
use wotgim_core::win32::{
    allow_any_foreground_window, confirm_yes_no_warning, current_process_memory,
    get_window_placement, hardware_gpus, is_wot_running, set_window_placement, show_window,
    SingleInstanceGuard,
};
use wotgim_core::worker::JobManager;
use wry::WebViewBuilder;

static APP_TITLE: std::sync::OnceLock<&str> = std::sync::OnceLock::new();
const DEFAULT_PORT: u16 = 8742;
const CLOSE_JOB_PROMPT: &str =
    "A build or verification job is still running. Cancel it and close WOT G.I.M?";
const CLOSE_DIRTY_PROMPT: &str =
    "You have unsaved configuration changes. Discard them and close WOT G.I.M?";

#[derive(Debug, Clone)]
enum UserEvent {
    ActivateWindow,
    RequestQuit,
    QuitConfirmed,
    HideToTray,
    TrayClick,
    ReleaseHidden(u64),
    MenuAction(MenuId),
    Notify(String, String),
    WebViewFailed,
}

struct CliArgs {
    port: u16,
    config_path: Option<PathBuf>,
    headless: bool,
    bench: bool,
}

fn parse_cli() -> CliArgs {
    let mut port = DEFAULT_PORT;
    let mut config_path = None;
    let mut headless = false;
    let mut bench = false;
    let args: Vec<String> = std::env::args().skip(1).collect();
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--port" => {
                if let Some(p) = args.get(i + 1).and_then(|s| s.parse::<u16>().ok()) {
                    port = p;
                    i += 1;
                }
            }
            "--config" => {
                if let Some(c) = args.get(i + 1) {
                    config_path = Some(PathBuf::from(c));
                    i += 1;
                }
            }
            "--headless" | "--no-window" => headless = true,
            "--tray" => {}
            "--bench" => bench = true,
            _ => {}
        }
        i += 1;
    }
    CliArgs {
        port,
        config_path,
        headless,
        bench,
    }
}

struct DesktopCallbacks {
    proxy: EventLoopProxy<UserEvent>,
    closing: Arc<AtomicBool>,
}

impl HostCallbacks for DesktopCallbacks {
    fn activate_window(&self) -> bool {
        if self.closing.load(Ordering::Acquire) {
            return false;
        }
        self.proxy.send_event(UserEvent::ActivateWindow).is_ok()
    }

    fn request_quit(&self) {
        let _ = self.proxy.send_event(UserEvent::RequestQuit);
    }

    fn quit_confirmed(&self) {
        let _ = self.proxy.send_event(UserEvent::QuitConfirmed);
    }

    fn hide_to_tray(&self) {
        let _ = self.proxy.send_event(UserEvent::HideToTray);
    }

    fn browse_folder(&self, initial_dir: &str, title: &str) -> String {
        native_browse_folder(initial_dir, title)
    }

    fn browse_replay(&self, initial_dir: &str) -> String {
        native_browse_replay(initial_dir)
    }

    fn notify(&self, title: &str, message: &str) {
        let _ = self
            .proxy
            .send_event(UserEvent::Notify(title.to_string(), message.to_string()));
    }
}

struct ActiveWindow {
    window: Window,
    webview: wry::WebView,
    minimized: bool,
}

impl ActiveWindow {
    fn sync_minimized(&mut self) {
        use webview2_com::Microsoft::Web::WebView2::Win32::{
            ICoreWebView2_19, COREWEBVIEW2_MEMORY_USAGE_TARGET_LEVEL_LOW,
            COREWEBVIEW2_MEMORY_USAGE_TARGET_LEVEL_NORMAL,
        };
        use windows_core::Interface;
        use wry::WebViewExtWindows;

        let minimized = self.window.is_minimized();
        if self.minimized == minimized {
            return;
        }
        self.minimized = minimized;
        let _ = self.webview.set_visible(!minimized);
        // Keep the document alive. Older runtimes can still hide the controller.
        // SAFETY: this runs on the owning UI thread with a live controller.
        unsafe {
            if let Ok(view) = self.webview.controller().CoreWebView2()
                .and_then(|view| view.cast::<ICoreWebView2_19>())
            {
                let level = if minimized {
                    COREWEBVIEW2_MEMORY_USAGE_TARGET_LEVEL_LOW
                } else {
                    COREWEBVIEW2_MEMORY_USAGE_TARGET_LEVEL_NORMAL
                };
                let _ = view.SetMemoryUsageTargetLevel(level);
            }
        }
    }
}

/// Generate a crisp 32x32 RGBA shield/tank badge icon (used for both window & tray).
fn build_app_icon_rgba() -> (Vec<u8>, u32, u32) {
    let size = 32u32;
    let mut rgba = vec![0u8; (size * size * 4) as usize];
    for y in 0..size {
        for x in 0..size {
            let idx = ((y * size + x) * 4) as usize;
            let dx = x as f32 - 15.5;
            let dy = y as f32 - 15.5;
            let r = (dx * dx + dy * dy).sqrt();
            if r <= 14.5 {
                // Dark slate circle with amber-gold inner ring and "G" accent
                let ring = (12.0..=14.2).contains(&r);
                let center_mark = (x >= 10 && x <= 21 && y >= 13 && y <= 18)
                    || (x >= 14 && x <= 25 && y >= 10 && y <= 13);
                if ring || center_mark {
                    rgba[idx..idx + 4].copy_from_slice(&[245, 166, 35, 255]);
                } else {
                    rgba[idx..idx + 4].copy_from_slice(&[24, 28, 36, 255]);
                }
            } else {
                rgba[idx..idx + 4].copy_from_slice(&[0, 0, 0, 0]);
            }
        }
    }
    (rgba, size, size)
}

fn read_ui_prefs(config_path: &Path) -> (bool, bool) {
    let cfg = load_canonical_config(config_path).unwrap_or_else(|_| json!({}));
    let ui = normalize_ui_prefs_value(cfg.get("ui"));
    let min_tray = ui
        .get("minimize_to_tray")
        .and_then(|v| v.as_bool())
        .unwrap_or(false);
    let remember = ui
        .get("remember_window")
        .and_then(|v| v.as_bool())
        .unwrap_or(true);
    (min_tray, remember)
}

#[cfg(windows)]
fn window_hwnd(window: &Window) -> isize {
    use tao::platform::windows::WindowExtWindows;
    window.hwnd()
}

#[cfg(not(windows))]
fn window_hwnd(_window: &Window) -> isize {
    0
}

fn capture_and_save_placement(window: &Window) {
    if window.is_minimized() {
        return;
    }
    if let Some(p) = get_window_placement(window_hwnd(window)) {
        save_window_placement(&p);
        return;
    }
    let maximized = window.is_maximized();
    let scale = window.scale_factor().max(1.0);
    let size = window.inner_size().to_logical::<u32>(scale);
    let pos = window
        .outer_position()
        .map(|p| p.to_logical::<i32>(scale))
        .unwrap_or(LogicalPosition::new(100, 80));
    if size.width >= 300 && size.height >= 200 {
        save_window_placement(&WindowPlacement {
            x: pos.x,
            y: pos.y,
            width: size.width,
            height: size.height,
            maximized,
            physical_outer: false,
        });
    }
}

fn attach_process_failed_handler(webview: &wry::WebView, proxy: &EventLoopProxy<UserEvent>) {
    #[cfg(windows)]
    {
        use webview2_com::ProcessFailedEventHandler;
        use wry::WebViewExtWindows;
        let tx = proxy.clone();
        if let Ok(core) = unsafe { webview.controller().CoreWebView2() } {
            let handler = ProcessFailedEventHandler::create(Box::new(move |_, _| {
                let _ = tx.send_event(UserEvent::WebViewFailed);
                Ok(())
            }));
            unsafe {
                let _ = core.add_ProcessFailed(&handler, std::ptr::null_mut());
            }
        }
    }
    #[cfg(not(windows))]
    let _ = (webview, proxy);
}

fn create_webview_window(
    target: &tao::event_loop::EventLoopWindowTarget<UserEvent>,
    url: &str,
    remember_window: bool,
    icon_rgba: &(Vec<u8>, u32, u32),
    proxy: &EventLoopProxy<UserEvent>,
) -> Result<ActiveWindow, String> {
    let mut wb = WindowBuilder::new()
        .with_title(app_title())
        .with_visible(false)
        .with_inner_size(LogicalSize::new(1280.0, 820.0))
        .with_min_inner_size(LogicalSize::new(900.0, 620.0));

    if let Ok(icon) = TaoIcon::from_rgba(icon_rgba.0.clone(), icon_rgba.1, icon_rgba.2) {
        wb = wb.with_window_icon(Some(icon));
    }

    let placement = if remember_window {
        load_window_placement()
    } else {
        None
    };
    let mut maximized = false;
    if let Some(ref p) = placement {
        maximized = p.maximized;
        if !p.physical_outer {
            wb = wb
                .with_inner_size(LogicalSize::new(p.width as f64, p.height as f64))
                .with_position(LogicalPosition::new(p.x as f64, p.y as f64));
        }
    }

    let window = wb.build(target).map_err(|e| e.to_string())?;
    if let Some(ref p) = placement {
        if p.physical_outer {
            let _ = set_window_placement(window_hwnd(&window), p);
        }
    }

    let webview = WebViewBuilder::new()
        .with_background_color((23, 23, 23, 255))
        .with_new_window_req_handler(|req_url| {
            if req_url.starts_with("https://") {
                let _ = wotgim_core::win32::open_external_url(&req_url);
            }
            false
        })
        .with_navigation_handler(|nav_url| {
            if nav_url.starts_with("https://") {
                let _ = wotgim_core::win32::open_external_url(&nav_url);
                return false;
            }
            true
        })
        .with_url(url)
        .build(&window)
        .map_err(|e| format!("Failed to initialize WebView2: {e}"))?;

    attach_process_failed_handler(&webview, proxy);

    #[cfg(windows)]
    show_window(window_hwnd(&window), maximized);
    #[cfg(not(windows))]
    if maximized {
        window.set_maximized(true);
    }
    // tao must also know the window is visible: otherwise it ignores hide requests and hides the window
    // when it is restored from minimized.
    window.set_visible(true);

    Ok(ActiveWindow { window, webview, minimized: false })
}

fn workspace_digest(config_path: &Path) -> String {
    let norm = normcase(&config_path.to_string_lossy());
    let mut h = Sha256::new();
    h.update(norm.as_bytes());
    hex_lower(&h.finalize())
}

fn port_file_path(digest: &str) -> PathBuf {
    std::env::temp_dir().join(format!("wot-gim-rust-{digest}.port"))
}

fn run_readonly_benchmarks(app_root: &Path, data_root: &Path, config_path: &Path) {
    let cfg = load_canonical_config(config_path).unwrap_or_else(|_| json!({}));
    let paths = resolve_storage_paths(&cfg, data_root);
    let game_dir = cfg.get("game_dir").and_then(|v| v.as_str()).unwrap_or("");
    let job_state = json!({"jobs": [], "running": false, "revision": 0});

    // Clear caches first to measure true cold performance
    clear_all_pkg_caches();

    let t0 = Instant::now();
    let wot_running = is_wot_running();
    let wot_ms = t0.elapsed().as_secs_f64() * 1000.0;

    let t_dx = Instant::now();
    let gpus = hardware_gpus();
    let dxgi_ms = t_dx.elapsed().as_secs_f64() * 1000.0;

    let t_boot_cold = Instant::now();
    let boot = bootstrap_payload(config_path, app_root, data_root, &job_state, false).ok();
    let boot_cold_ms = t_boot_cold.elapsed().as_secs_f64() * 1000.0;

    let t_boot_warm = Instant::now();
    let _ = bootstrap_payload(config_path, app_root, data_root, &job_state, false);
    let boot_warm_ms = t_boot_warm.elapsed().as_secs_f64() * 1000.0;

    let t_status = Instant::now();
    let _ = get_unified_status(game_dir, &paths.out_dir, &cfg, app_root, false);
    let status_warm_ms = t_status.elapsed().as_secs_f64() * 1000.0;

    let t_cat_cold = Instant::now();
    let cat = scan_vehicle_catalog(game_dir, true);
    let cat_cold_ms = t_cat_cold.elapsed().as_secs_f64() * 1000.0;

    let t_cat_warm = Instant::now();
    let _ = scan_vehicle_catalog(game_dir, false);
    let cat_warm_ms = t_cat_warm.elapsed().as_secs_f64() * 1000.0;

    let t_facts_cold = Instant::now();
    let facts = vehicle_facts(game_dir);
    let facts_cold_ms = t_facts_cold.elapsed().as_secs_f64() * 1000.0;

    let t_facts_warm = Instant::now();
    let _ = vehicle_facts(game_dir);
    let facts_warm_ms = t_facts_warm.elapsed().as_secs_f64() * 1000.0;

    let t_rep_cold = Instant::now();
    let rep = list_and_enrich_replays(game_dir, 0, 0);
    let rep_cold_ms = t_rep_cold.elapsed().as_secs_f64() * 1000.0;

    let t_rep_warm = Instant::now();
    let _ = list_and_enrich_replays(game_dir, 0, 0);
    let rep_warm_ms = t_rep_warm.elapsed().as_secs_f64() * 1000.0;

    let mem = current_process_memory();
    let report = json!({
        "config_path": config_path.to_string_lossy(),
        "game_dir": game_dir,
        "client_valid": boot.as_ref().and_then(|b| b["status"]["client"]["valid"].as_bool()).unwrap_or(false),
        "wot_running": wot_running,
        "wot_check_ms": (wot_ms * 100.0).round() / 100.0,
        "dxgi_gpu_count": gpus.len(),
        "dxgi_ms": (dxgi_ms * 100.0).round() / 100.0,
        "bootstrap_cold_ms": (boot_cold_ms * 100.0).round() / 100.0,
        "bootstrap_warm_ms": (boot_warm_ms * 100.0).round() / 100.0,
        "status_warm_ms": (status_warm_ms * 100.0).round() / 100.0,
        "catalog_count": cat.len(),
        "catalog_cold_ms": (cat_cold_ms * 100.0).round() / 100.0,
        "catalog_warm_ms": (cat_warm_ms * 100.0).round() / 100.0,
        "vehicle_facts_count": facts.len(),
        "vehicle_facts_cold_ms": (facts_cold_ms * 100.0).round() / 100.0,
        "vehicle_facts_warm_ms": (facts_warm_ms * 100.0).round() / 100.0,
        "replays_count": rep.total,
        "replays_cold_ms": (rep_cold_ms * 100.0).round() / 100.0,
        "replays_warm_ms": (rep_warm_ms * 100.0).round() / 100.0,
        "working_set_mb": ((mem.working_set_bytes as f64 / (1024.0 * 1024.0)) * 100.0).round() / 100.0,
        "private_mb": ((mem.private_bytes as f64 / (1024.0 * 1024.0)) * 100.0).round() / 100.0,
    });
    println!("{}", serde_json::to_string_pretty(&report).unwrap());
}

fn app_title() -> &'static str {
    APP_TITLE.get().copied().unwrap_or("WOT G.I.M — WoT 3.0")
}

/// Hides the window behind the tray icon, keeping jobs running; an idle, clean page is released.
fn hide_to_tray(
    a: &ActiveWindow,
    tray: &tray_icon::TrayIcon,
    server_state: &ServerState,
    remember: bool,
    job_active: bool,
    visibility_epoch: &mut u64,
    proxy: &EventLoopProxy<UserEvent>,
) {
    let tip = server_state
        .job_mgr
        .tray_summary()
        .map(|s| format!("{} — {s}", app_title()))
        .unwrap_or_else(|| app_title().to_string());
    let truncated: String = tip.chars().take(120).collect();
    let _ = tray.set_tooltip(Some(truncated));
    if remember {
        capture_and_save_placement(&a.window);
    }
    // Hide first so no edit can race the acknowledgement.
    a.window.set_visible(false);
    // The page then reports itself hidden, so it stops the background music.
    let _ = a.webview.set_visible(false);
    *visibility_epoch += 1;
    let epoch = *visibility_epoch;
    let sender = proxy.clone();
    if !job_active {
        let _ = a.webview.evaluate_script_with_callback(
            "!document.dispatchEvent(new Event('gim-can-release',{cancelable:true}))",
            move |result| {
                if result == "true" {
                    let _ = sender.send_event(UserEvent::ReleaseHidden(epoch));
                }
            },
        );
    }
}

fn main() {
    for arg in std::env::args().skip(1) {
        if arg == "--help" || arg == "-h" {
            println!("wot-gim {} (native Rust + WebView2 host)", env!("CARGO_PKG_VERSION"));
            println!("Options: --port <N> --config <path> --headless --bench --version");
            return;
        }
        if arg == "--version" || arg == "-V" {
            println!("wot-gim {}", env!("CARGO_PKG_VERSION"));
            return;
        }
    }
    let cli = parse_cli();
    let app_root = resolve_app_root();
    let data_root = resolve_data_root(&app_root);
    if is_lite(&app_root) {
        let _ = APP_TITLE.set("WOT G.I.M Lite — WoT 3.0");
        // Window and welcome state stay apart from the full app's, which Lite can sit next to.
        if std::env::var_os("WOT_GIM_GUI_STATE_PATH").is_none() {
            std::env::set_var("WOT_GIM_GUI_STATE_PATH", data_root.join("gui_state.json"));
        }
    }
    let config_path = cli
        .config_path
        .unwrap_or_else(|| data_root.join("config.json"));

    if cli.bench {
        run_readonly_benchmarks(&app_root, &data_root, &config_path);
        return;
    }

    let job_mgr = JobManager::new(app_root.clone());

    if cli.headless {
        let quit_flag = Arc::new(AtomicBool::new(false));
        let server = match LoopbackServer::start(
            cli.port,
            app_root,
            data_root,
            config_path,
            job_mgr,
            Arc::new(HeadlessCallbacks::new(quit_flag.clone())),
        ) {
            Ok(s) => s,
            Err(err) => {
                eprintln!("[WOT-GIM] Failed to start server: {err}");
                std::process::exit(1);
            }
        };
        use std::io::Write;
        println!("http://127.0.0.1:{}/", server.port);
        let _ = std::io::stdout().flush();
        while !quit_flag.load(Ordering::Acquire) {
            std::thread::sleep(std::time::Duration::from_millis(200));
        }
        server.shutdown();
        return;
    }

    let digest = workspace_digest(&config_path);
    let port_file = port_file_path(&digest);

    // Single-instance check via Windows Named Mutex
    let mutex_name = format!("Local\\WotGimHost_{}", &digest[..16]);
    let _instance_guard = match SingleInstanceGuard::acquire(&mutex_name) {
        Ok(Some(guard)) => Some(guard),
        Ok(None) => {
            // Activate existing instance and exit cleanly!
            allow_any_foreground_window();
            if let Ok(port_txt) = fs::read_to_string(&port_file) {
                if let Ok(existing_port) = port_txt.trim().parse::<u16>() {
                    let _ = send_desktop_activate(existing_port);
                }
            }
            return;
        }
        Err(err) => {
            eprintln!("[WOT-GIM] Mutex warning: {err}");
            // Proceed anyway if mutex could not be created
            None
        }
    };

    // Native Desktop WebView2 + System Tray Host
    let event_loop = EventLoopBuilder::<UserEvent>::with_user_event().build();
    let proxy = event_loop.create_proxy();
    let closing = Arc::new(AtomicBool::new(false));

    let callbacks = Arc::new(DesktopCallbacks {
        proxy: proxy.clone(),
        closing: closing.clone(),
    });

    let server = match LoopbackServer::start(
        cli.port,
        app_root.clone(),
        data_root.clone(),
        config_path.clone(),
        job_mgr,
        callbacks,
    ) {
        Ok(s) => s,
        Err(err) => {
            eprintln!("[WOT-GIM] Failed to start loopback server: {err}");
            return;
        }
    };
    let _ = fs::write(&port_file, server.port.to_string());
    let app_url = format!("http://127.0.0.1:{}/", server.port);

    // Pre-warm startup caches concurrently while WebView2 & tray initialize.
    {
        let warm_app = app_root;
        let warm_data = data_root;
        let warm_cfg = config_path.clone();
        std::thread::spawn(move || {
            let job_state = json!({"jobs": [], "running": false, "revision": 0});
            let _ = bootstrap_payload(&warm_cfg, &warm_app, &warm_data, &job_state, false);
            if let Ok(cfg) = load_canonical_config(&warm_cfg) {
                let game_dir = cfg.get("game_dir").and_then(|v| v.as_str()).unwrap_or("");
                if !game_dir.is_empty() {
                    let _ = vehicle_facts(game_dir);
                    let _ = match_garage_snapshot(game_dir);
                }
            }
        });
    }

    // System Tray Icon + Menu
    let icon_rgba = build_app_icon_rgba();
    let menu = Menu::new();
    let app_name = app_title().split(" — ").next().unwrap_or_default();
    let item_open = MenuItem::new(format!("Open {app_name}"), true, None);
    let item_quit = MenuItem::new(format!("Quit {app_name}"), true, None);
    let open_id = item_open.id().clone();
    let quit_id = item_quit.id().clone();
    let _ = menu.append(&item_open);
    let _ = menu.append(&item_quit);

    let tray_icon_img = TrayIconImg::from_rgba(icon_rgba.0.clone(), icon_rgba.1, icon_rgba.2).ok();
    let _tray = tray_icon_img.and_then(|img| {
        TrayIconBuilder::new()
            .with_menu(Box::new(menu))
            .with_tooltip(app_title())
            .with_icon(img)
            .build()
            .ok()
    });
    let tray_enabled = _tray.is_some();

    let click_proxy = proxy.clone();
    TrayIconEvent::set_event_handler(Some(move |ev: TrayIconEvent| {
        if let TrayIconEvent::Click {
            button: MouseButton::Left,
            button_state: MouseButtonState::Up,
            ..
        }
        | TrayIconEvent::DoubleClick {
            button: MouseButton::Left,
            ..
        } = ev
        {
            let _ = click_proxy.send_event(UserEvent::TrayClick);
        }
    }));

    let menu_proxy = proxy.clone();
    MenuEvent::set_event_handler(Some(move |ev: MenuEvent| {
        let _ = menu_proxy.send_event(UserEvent::MenuAction(ev.id));
    }));

    let (_, remember_initial) = read_ui_prefs(&config_path);
    let mut active_window: Option<ActiveWindow> =
        create_webview_window(&event_loop, &app_url, remember_initial, &icon_rgba, &proxy).ok();

    let mut visibility_epoch = 0u64;
    let mut window_created_at = Instant::now();
    let mut placement_dirty = false;
    let mut placement_dirty_since = Instant::now();
    let page_asked = Arc::new(AtomicBool::new(false));
    let mut webview_recoveries = 0u8;
    let mut last_recovery_at = Instant::now();
    let server_state = server.state.clone();
    let port_file_cleanup = port_file.clone();

    event_loop.run(move |event, target, control_flow| {
        *control_flow = ControlFlow::Wait;

        let try_quit = |active: &mut Option<ActiveWindow>, cf: &mut ControlFlow, ask: bool| {
            // Dropping a hung page answers its pending close request, which asks to quit once more.
            if closing.load(Ordering::Acquire) {
                *cf = ControlFlow::Exit;
                return;
            }
            let hwnd = active.as_ref().map(|a| window_hwnd(&a.window)).unwrap_or(0);
            if ask
                && server_state.job_mgr.is_running()
                && !confirm_yes_no_warning(hwnd, app_title(), CLOSE_JOB_PROMPT)
            {
                return;
            }
            if ask
                && server_state.has_unsaved_edits.load(Ordering::Acquire)
                && !confirm_yes_no_warning(hwnd, app_title(), CLOSE_DIRTY_PROMPT)
            {
                return;
            }
            closing.store(true, Ordering::Release);
            let (_, remember) = read_ui_prefs(&config_path);
            if remember {
                if let Some(ref a) = active {
                    capture_and_save_placement(&a.window);
                }
            }
            *active = None;
            server_state.job_mgr.close_admission();
            server.shutdown();
            let _ = fs::remove_file(&port_file_cleanup);
            *cf = ControlFlow::Exit;
        };

        let mut show_or_recreate = |active: &mut Option<ActiveWindow>, created_at: &mut Instant| {
            visibility_epoch += 1;
            if let Some(ref a) = active {
                a.window.set_minimized(false);
                a.window.set_visible(true);
                let _ = a.webview.set_visible(true);
                a.window.set_focus();
            } else {
                let (_, remember) = read_ui_prefs(&config_path);
                if let Ok(created) =
                    create_webview_window(target, &app_url, remember, &icon_rgba, &proxy)
                {
                    created.window.set_focus();
                    *active = Some(created);
                    *created_at = Instant::now();
                }
            }
        };

        match event {
            Event::UserEvent(UserEvent::ActivateWindow) | Event::UserEvent(UserEvent::TrayClick) => {
                show_or_recreate(&mut active_window, &mut window_created_at);
            }
            Event::UserEvent(UserEvent::WebViewFailed) => {
                if last_recovery_at.elapsed() >= Duration::from_secs(30) {
                    webview_recoveries = 0;
                }
                if webview_recoveries < 3 {
                    webview_recoveries += 1;
                    last_recovery_at = Instant::now();
                    if let Some(ref a) = active_window {
                        let (_, remember) = read_ui_prefs(&config_path);
                        if remember {
                            capture_and_save_placement(&a.window);
                        }
                    }
                    active_window = None;
                    show_or_recreate(&mut active_window, &mut window_created_at);
                }
            }
            Event::UserEvent(UserEvent::ReleaseHidden(epoch)) => {
                if epoch == visibility_epoch {
                    active_window = None;
                }
            }
            Event::UserEvent(UserEvent::Notify(title, message)) => {
                if let Some(ref tray) = _tray {
                    let tip = format!("{} — {title}: {message}", app_title());
                    let truncated: String = tip.chars().take(120).collect();
                    let _ = tray.set_tooltip(Some(truncated));
                }
            }
            Event::UserEvent(UserEvent::RequestQuit) => {
                placement_dirty = false;
                try_quit(&mut active_window, control_flow, true);
            }
            Event::UserEvent(UserEvent::QuitConfirmed) => {
                placement_dirty = false;
                try_quit(&mut active_window, control_flow, false);
            }
            Event::UserEvent(UserEvent::HideToTray) => {
                if let (Some(tray), Some(a)) = (&_tray, &active_window) {
                    let job_active = server_state.job_mgr.is_running();
                    let remember = read_ui_prefs(&config_path).1;
                    hide_to_tray(a, tray, &server_state, remember, job_active, &mut visibility_epoch, &proxy);
                }
            }
            Event::UserEvent(UserEvent::MenuAction(id)) => {
                if id == open_id {
                    show_or_recreate(&mut active_window, &mut window_created_at);
                } else if id == quit_id {
                    placement_dirty = false;
                    try_quit(&mut active_window, control_flow, true);
                }
            }
            Event::WindowEvent {
                event: WindowEvent::Moved(_),
                ..
            } => {
                if let Some(active) = &active_window {
                    if window_created_at.elapsed() >= Duration::from_millis(600)
                        && !active.window.is_minimized()
                    {
                        placement_dirty = true;
                        placement_dirty_since = Instant::now();
                    }
                }
            }
            Event::WindowEvent {
                event: WindowEvent::Resized(_),
                ..
            } => {
                if let Some(active) = &mut active_window {
                    active.sync_minimized();
                    if window_created_at.elapsed() >= Duration::from_millis(600)
                        && !active.window.is_minimized()
                    {
                        placement_dirty = true;
                        placement_dirty_since = Instant::now();
                    }
                }
            }
            Event::MainEventsCleared => {
                if placement_dirty && placement_dirty_since.elapsed() >= Duration::from_millis(400) {
                    placement_dirty = false;
                    let (_, remember) = read_ui_prefs(&config_path);
                    if remember {
                        if let Some(ref a) = active_window {
                            capture_and_save_placement(&a.window);
                        }
                    }
                }
            }
            Event::WindowEvent {
                event: WindowEvent::CloseRequested,
                ..
            } => {
                placement_dirty = false;
                let (min_tray, remember) = read_ui_prefs(&config_path);
                let job_active = server_state.job_mgr.is_running();
                if tray_enabled && (min_tray || job_active) {
                    if let (Some(tray), Some(a)) = (&_tray, &active_window) {
                        hide_to_tray(a, tray, &server_state, remember, job_active, &mut visibility_epoch, &proxy);
                    }
                } else {
                    // Let the page ask in its own style. The native prompts remain the fallback: when the page
                    // does not take the event, and when it never answered the previous close (it is hung).
                    let dirty = server_state.has_unsaved_edits.load(Ordering::Acquire);
                    let mut asked = false;
                    if (job_active || dirty) && !page_asked.swap(true, Ordering::AcqRel) {
                        if let Some(a) = active_window.as_mut() {
                            // A dialog in a minimized window would be invisible: restore it first.
                            a.window.set_minimized(false);
                            a.sync_minimized();
                            a.window.set_focus();
                            let script = format!(
                                "!document.dispatchEvent(new CustomEvent('gim-close-request',{{cancelable:true,detail:{{tray:{tray_enabled},job:{job_active},dirty:{dirty}}}}}))"
                            );
                            let answered = page_asked.clone();
                            let sender = proxy.clone();
                            asked = a
                                .webview
                                .evaluate_script_with_callback(&script, move |result| {
                                    answered.store(false, Ordering::Release);
                                    if result != "true" {
                                        let _ = sender.send_event(UserEvent::RequestQuit);
                                    }
                                })
                                .is_ok();
                        }
                    }
                    if !asked {
                        page_asked.store(false, Ordering::Release);
                        try_quit(&mut active_window, control_flow, true);
                    }
                }
            }
            _ => {}
        }

        if placement_dirty && *control_flow != ControlFlow::Exit {
            *control_flow = ControlFlow::WaitUntil(placement_dirty_since + Duration::from_millis(400));
        }
    });
}
