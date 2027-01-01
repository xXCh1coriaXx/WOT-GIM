//! In-process multi-threaded loopback HTTP/1.1 + SSE micro-router bound strictly to 127.0.0.1.
//! 100% drop-in compatible with `unified/gui_static/` (`fetch()`, `EventSource("/api/events")`,
//! `<img src="/api/...">`, session tokens, ETag/304, gzip).

use flate2::write::GzEncoder;
use flate2::Compression;
use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};
use std::collections::HashMap;
use std::fs;
use std::io::{BufRead, BufReader, Read, Write};
use std::net::{TcpListener, TcpStream};
use std::path::{Component, Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
use wotgim_core::accounts::{
    acknowledge_account_discovery, applied_config_path, build_accounts_summary, build_isolated_delta_config,
    dismiss_automation_job, finish_prepared_jobs, load_applied_config, load_automation_state, mark_notifications_read,
    parse_account_identity, push_notification, read_automation_prefs, record_automation_job,
    record_delta_applied_tanks, recover_interrupted_automation_jobs, save_applied_config,
    select_active_account, snapshot_staleness, sync_snapshot_into_accounts,
    unix_now, update_automation_job,
};
use wotgim_core::config::{
    config_io_lock, config_revision, effective_camo_scale, effective_tank_am_scale,
    effective_tank_anm_scale, fixed_models_json, hex_lower, list_installed_models,
    load_canonical_config, load_canonical_config_result, merge_config_patch, normalize_tank_wotmod,
    save_config_atomic, save_edition_config, selected_camo_paths, tank_key_for, validate_and_normalize_config,
    ATTACHMENT_WOTMOD, CAMOS_WOTMOD, DEFAULT_AM_MODEL,
};
use wotgim_core::dds::{
    archive_dds_dims, cached_archive_png, decode_png_to_rgba, fitted_archive_dds_png,
    fitted_png_file, is_normal_preview_entry, FittedPng,
    render_archive_dds_png_with_texconv, render_rgba_preview_png,
};
use wotgim_core::error::AppError;
use wotgim_core::packed_xml::vehicle_facts;
use wotgim_core::paths::{
    detect_client_paths, edition_config, expand_env_vars, is_lite, load_gui_state, normcase, resolve_storage_paths,
    update_gui_state, valid_ui_tab,
};
use wotgim_core::pkg_index::{
    classify_tank_texture, clear_all_pkg_caches, game_art, is_camo_entry, is_hd_vehicle_pkg,
    map_icon, map_icon_absent, map_screen_icon, resolve_attachment_assets, resolve_tank_textures, scan_camo_catalog,
    scan_vehicle_catalog, vehicle_icon, vehicle_icon_big, CAMO_ENCODINGS,
};
use wotgim_core::replays::{
    launch_replay, list_and_enrich_replays, parse_wotreplay_metadata, replay_lab_dir,
};
use wotgim_core::status::{
    bootstrap_payload_result, clean_stale_version_packages, equipped_styles, get_unified_status,
    git_info_fast, invalidate_garage_cache, invalidate_status_files, invalidate_storage_usage_cache,
    is_client_patch_compatible, load_garage_snapshot_with_status, match_garage_snapshot,
    native_compute_info, renderdoc_ready, replay_studio_status, setup_assessment,
    stale_version_packages, storage_payload,
};
use wotgim_core::win32::{is_wot_running, open_folder_in_explorer};
use wotgim_core::worker::{run_worker_sync, run_worker_sync_with_stdin, JobManager};

pub const DESKTOP_ACTIVATE_PATH: &str = "/api/desktop/activate";
const COMPRESS_MIN_BYTES: usize = 1024;
const MAX_BODY_BYTES: usize = 2 * 1024 * 1024;
const MAX_CONCURRENT_CONNS: usize = 64;
const MAX_KEEPALIVE_REQUESTS: usize = 128;

struct ConnGuard(Arc<AtomicUsize>);
impl Drop for ConnGuard {
    fn drop(&mut self) {
        self.0.fetch_sub(1, Ordering::AcqRel);
    }
}

pub trait HostCallbacks: Send + Sync {
    fn activate_window(&self) -> bool;
    fn request_quit(&self);
    /// The user already confirmed in the page, so quit without the native prompts.
    fn quit_confirmed(&self) {
        self.request_quit();
    }
    fn hide_to_tray(&self) {}
    fn browse_folder(&self, initial_dir: &str, title: &str) -> String;
    fn browse_replay(&self, initial_dir: &str) -> String;
    fn notify(&self, _title: &str, _message: &str) {}
}

pub struct HeadlessCallbacks {
    quit: Arc<AtomicBool>,
}

impl HeadlessCallbacks {
    pub fn new(quit: Arc<AtomicBool>) -> Self {
        Self { quit }
    }
}

impl Default for HeadlessCallbacks {
    fn default() -> Self {
        Self {
            quit: Arc::new(AtomicBool::new(false)),
        }
    }
}

impl HostCallbacks for HeadlessCallbacks {
    fn activate_window(&self) -> bool {
        true
    }
    fn request_quit(&self) {
        self.quit.store(true, Ordering::Release);
    }
    fn browse_folder(&self, initial_dir: &str, title: &str) -> String {
        native_browse_folder(initial_dir, title)
    }
    fn browse_replay(&self, initial_dir: &str) -> String {
        native_browse_replay(initial_dir)
    }
}

pub fn native_browse_folder(initial_dir: &str, title: &str) -> String {
    let mut dlg = rfd::FileDialog::new().set_title(if title.is_empty() {
        "Select Folder"
    } else {
        title
    });
    if !initial_dir.is_empty() && Path::new(initial_dir).is_dir() {
        dlg = dlg.set_directory(initial_dir);
    }
    dlg.pick_folder()
        .map(|p| p.to_string_lossy().to_string())
        .unwrap_or_default()
}

pub fn native_browse_replay(initial_dir: &str) -> String {
    let mut dlg = rfd::FileDialog::new()
        .set_title("Select World of Tanks Replay")
        .add_filter("World of Tanks Replay", &["wotreplay"])
        .add_filter("All Files", &["*"]);
    if !initial_dir.is_empty() && Path::new(initial_dir).is_dir() {
        dlg = dlg.set_directory(initial_dir);
    }
    dlg.pick_file()
        .map(|p| p.to_string_lossy().to_string())
        .unwrap_or_default()
}

pub struct ServerState {
    pub port: u16,
    pub session_token: String,
    pub app_root: PathBuf,
    pub data_root: PathBuf,
    pub static_dir: PathBuf,
    pub config_path: PathBuf,
    pub job_mgr: JobManager,
    pub has_unsaved_edits: AtomicBool,
    pub shutting_down: AtomicBool,
    pub callbacks: Arc<dyn HostCallbacks>,
    pub compute_cache: Mutex<Option<Value>>,
    pub compute_probe_lock: Mutex<()>,
    pub setup_runtime_cache: Mutex<Option<(String, Instant, bool)>>,
    pub active_conns: Arc<AtomicUsize>,
}

fn generate_session_token() -> String {
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    let pid = std::process::id();
    let tid = format!("{:?}", thread::current().id());
    let mut h = Sha256::new();
    h.update(nanos.to_le_bytes());
    h.update(pid.to_le_bytes());
    h.update(tid.as_bytes());
    h.update(b"wot-gim-rust-session-v1");
    hex_lower(&h.finalize())
}

pub struct LoopbackServer {
    pub port: u16,
    pub state: Arc<ServerState>,
}

impl LoopbackServer {
    pub fn start(
        preferred_port: u16,
        app_root: PathBuf,
        data_root: PathBuf,
        config_path: PathBuf,
        job_mgr: JobManager,
        callbacks: Arc<dyn HostCallbacks>,
    ) -> Result<Self, String> {
        let mut listener = None;
        let mut bound_port = preferred_port;
        let max_port = preferred_port.saturating_add(20);
        for candidate in preferred_port..=max_port {
            if let Ok(l) = TcpListener::bind(("127.0.0.1", candidate)) {
                bound_port = l.local_addr().map(|a| a.port()).unwrap_or(candidate);
                listener = Some(l);
                break;
            }
        }
        let listener = listener.ok_or_else(|| {
            format!("Could not bind to 127.0.0.1 on ports {preferred_port}..={max_port}")
        })?;
        let _ = listener.set_nonblocking(false);

        let static_dir = app_root.join("unified").join("gui_static");
        recover_interrupted_automation_jobs(&data_root);
        wotgim_core::pkg_index::set_attachment_resolver(&app_root, &config_path);
        let state = Arc::new(ServerState {
            port: bound_port,
            session_token: generate_session_token(),
            app_root,
            data_root,
            static_dir,
            config_path,
            job_mgr,
            has_unsaved_edits: AtomicBool::new(false),
            shutting_down: AtomicBool::new(false),
            callbacks,
            compute_cache: Mutex::new(None),
            compute_probe_lock: Mutex::new(()),
            setup_runtime_cache: Mutex::new(None),
            active_conns: Arc::new(AtomicUsize::new(0)),
        });

        let accept_state = state.clone();
        thread::spawn(move || {
            for stream in listener.incoming() {
                if accept_state.shutting_down.load(Ordering::Acquire) {
                    break;
                }
                let Ok(mut stream) = stream else {
                    continue;
                };
                if accept_state.active_conns.load(Ordering::Acquire) >= MAX_CONCURRENT_CONNS {
                    let _ = stream.write_all(
                        b"HTTP/1.1 503 Service Unavailable\r\nConnection: close\r\nContent-Length: 0\r\n\r\n",
                    );
                    continue;
                }
                accept_state.active_conns.fetch_add(1, Ordering::AcqRel);
                let conn_state = accept_state.clone();
                let guard = ConnGuard(accept_state.active_conns.clone());
                let _ = thread::Builder::new().spawn(move || {
                    let _guard = guard;
                    handle_connection(stream, conn_state);
                });
            }
        });

        Ok(Self {
            port: bound_port,
            state,
        })
    }

    pub fn shutdown(&self) {
        self.state.shutting_down.store(true, Ordering::Release);
        self.state.job_mgr.close_streams();
        // Wake accept loop cleanly
        let _ = TcpStream::connect(("127.0.0.1", self.port));
    }
}

/// Send `POST /api/desktop/activate` to an existing instance listening on `port`.
pub fn send_desktop_activate(port: u16) -> bool {
    let Ok(mut stream) =
        TcpStream::connect_timeout(&std::net::SocketAddr::from(([127, 0, 0, 1], port)), Duration::from_secs(2))
    else {
        return false;
    };
    let _ = stream.set_read_timeout(Some(Duration::from_secs(2)));
    let _ = stream.set_write_timeout(Some(Duration::from_secs(2)));
    let req = format!(
        "POST {DESKTOP_ACTIVATE_PATH} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
    );
    if stream.write_all(req.as_bytes()).is_err() {
        return false;
    }
    let mut resp = String::new();
    let _ = stream.read_to_string(&mut resp);
    resp.starts_with("HTTP/1.1 200") || resp.starts_with("HTTP/1.0 200")
}

struct HttpRequest {
    method: String,
    path: String,
    query: HashMap<String, String>,
    headers: HashMap<String, String>,
    body: Vec<u8>,
}

fn handle_connection(stream: TcpStream, state: Arc<ServerState>) {
    let _ = stream.set_nodelay(true);
    let _ = stream.set_read_timeout(Some(Duration::from_secs(30)));
    let _ = stream.set_write_timeout(Some(Duration::from_secs(30)));
    let mut write_stream = match stream.try_clone() {
        Ok(s) => s,
        Err(_) => return,
    };
    let mut reader = BufReader::new(stream);

    for req_idx in 0..MAX_KEEPALIVE_REQUESTS {
        if state.shutting_down.load(Ordering::Acquire) {
            break;
        }
        let req = match read_http_request(&mut reader) {
            Ok(Some(r)) => r,
            Ok(None) => break,
            Err((code, msg)) => {
                send_json(&mut write_stream, code, &json!({"error": msg}), false, true);
                break;
            }
        };

        let conn_close = req
            .headers
            .get("connection")
            .map(|v| v.to_ascii_lowercase().contains("close"))
            .unwrap_or(false);
        let force_close = conn_close || req_idx + 1 == MAX_KEEPALIVE_REQUESTS;

        if req.method == "GET" && req.path == "/api/events" {
            if !valid_host(&req, state.port) {
                send_json(
                    &mut write_stream,
                    403,
                    &json!({"error": "Invalid host"}),
                    false,
                    true,
                );
                break;
            }
            let last_id = req
                .headers
                .get("last-event-id")
                .and_then(|v| v.trim().parse::<u64>().ok());
            handle_sse(&mut write_stream, &state, last_id);
            break;
        }

        let keep_open = dispatch_request(&req, &mut write_stream, &state, force_close);
        if force_close || !keep_open {
            break;
        }
    }
}

fn read_http_request(reader: &mut BufReader<TcpStream>) -> Result<Option<HttpRequest>, (u16, String)> {
    let mut req_line = String::new();
    match reader.read_line(&mut req_line) {
        Ok(0) => return Ok(None),
        Ok(_) => {}
        Err(_) => return Ok(None),
    }
    let trimmed = req_line.trim_end_matches(['\r', '\n']);
    if trimmed.is_empty() {
        return Ok(None);
    }
    let mut parts = trimmed.split_whitespace();
    let method = parts.next().unwrap_or("").to_ascii_uppercase();
    let raw_target = parts.next().unwrap_or("/");
    let (raw_path, raw_query) = match raw_target.split_once('?') {
        Some((p, q)) => (p, q),
        None => (raw_target, ""),
    };
    let path = percent_decode(raw_path, false);
    let query = parse_query_string(raw_query);

    let mut headers = HashMap::new();
    loop {
        let mut line = String::new();
        match reader.read_line(&mut line) {
            Ok(0) => break,
            Ok(_) => {}
            Err(_) => return Ok(None),
        }
        let t = line.trim_end_matches(['\r', '\n']);
        if t.is_empty() {
            break;
        }
        if let Some((k, v)) = t.split_once(':') {
            headers.insert(k.trim().to_ascii_lowercase(), v.trim().to_string());
        }
    }

    if headers.contains_key("transfer-encoding") {
        return Err((400, "Transfer-Encoding is not supported".into()));
    }
    let content_len = match headers.get("content-length") {
        None => 0usize,
        Some(s) => s
            .parse::<usize>()
            .map_err(|_| (400u16, "Invalid Content-Length".to_string()))?,
    };
    if content_len > MAX_BODY_BYTES {
        return Err((400, "Request body too large".into()));
    }
    let mut body = vec![0u8; content_len];
    if content_len > 0 {
        reader
            .read_exact(&mut body)
            .map_err(|_| (400u16, "Incomplete request body".to_string()))?;
    }

    Ok(Some(HttpRequest {
        method,
        path,
        query,
        headers,
        body,
    }))
}

fn percent_decode(s: &str, plus_as_space: bool) -> String {
    let bytes = s.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0;
    while i < bytes.len() {
        if bytes[i] == b'%' && i + 2 < bytes.len() {
            if let Ok(hex) = std::str::from_utf8(&bytes[i + 1..i + 3]) {
                if let Ok(val) = u8::from_str_radix(hex, 16) {
                    out.push(val);
                    i += 3;
                    continue;
                }
            }
        } else if plus_as_space && bytes[i] == b'+' {
            out.push(b' ');
            i += 1;
            continue;
        }
        out.push(bytes[i]);
        i += 1;
    }
    String::from_utf8_lossy(&out).into_owned()
}

fn parse_query_string(qs: &str) -> HashMap<String, String> {
    let mut map = HashMap::new();
    if qs.is_empty() {
        return map;
    }
    for pair in qs.split('&') {
        if pair.is_empty() {
            continue;
        }
        let (k, v) = match pair.split_once('=') {
            Some((k, v)) => (percent_decode(k, true), percent_decode(v, true)),
            None => (percent_decode(pair, true), String::new()),
        };
        map.entry(k).or_insert(v);
    }
    map
}

fn valid_host(req: &HttpRequest, port: u16) -> bool {
    let host = req
        .headers
        .get("host")
        .map(|s| s.to_ascii_lowercase())
        .unwrap_or_default();
    host == format!("127.0.0.1:{port}") || host == format!("localhost:{port}")
}

fn verify_mutating(req: &HttpRequest, state: &ServerState) -> Result<Value, (u16, String)> {
    let token = req
        .headers
        .get("x-session-token")
        .map(|s| s.as_str())
        .unwrap_or("");
    if !valid_host(req, state.port) || token != state.session_token {
        return Err((403, "Invalid local session".into()));
    }
    if let Some(origin) = req.headers.get("origin") {
        let port = state.port;
        if origin != &format!("http://127.0.0.1:{port}")
            && origin != &format!("http://localhost:{port}")
        {
            return Err((403, "Cross-origin request rejected".into()));
        }
    }
    if let Some(ct) = req.headers.get("content-type") {
        let media = ct.split(';').next().unwrap_or("").trim().to_ascii_lowercase();
        if matches!(
            media.as_str(),
            "text/plain" | "application/x-www-form-urlencoded" | "multipart/form-data"
        ) {
            return Err((415, "Unsupported Content-Type".into()));
        }
    }
    if req.body.is_empty() {
        return Ok(json!({}));
    }
    let val: Value =
        serde_json::from_slice(&req.body).map_err(|e| (400u16, format!("Invalid JSON: {e}")))?;
    if !val.is_object() {
        return Err((400, "Expected a JSON object".into()));
    }
    Ok(val)
}

fn accepts_gzip(req: &HttpRequest) -> bool {
    req.headers
        .get("accept-encoding")
        .map(|s| s.to_ascii_lowercase().contains("gzip"))
        .unwrap_or(false)
}

fn status_reason(code: u16) -> &'static str {
    match code {
        200 => "OK",
        202 => "Accepted",
        204 => "No Content",
        304 => "Not Modified",
        400 => "Bad Request",
        403 => "Forbidden",
        404 => "Not Found",
        409 => "Conflict",
        415 => "Unsupported Media Type",
        500 => "Internal Server Error",
        503 => "Service Unavailable",
        _ => "OK",
    }
}

fn send_bytes(
    stream: &mut TcpStream,
    code: u16,
    content_type: &str,
    data: &[u8],
    cache_control: Option<&str>,
    etag: Option<&str>,
    try_gzip: bool,
    close: bool,
) -> bool {
    send_bytes_with(stream, code, content_type, data, cache_control, etag, "", try_gzip, close)
}

/// A reduced comparison image; the header carries the size of the texture it stands for.
fn send_fitted(stream: &mut TcpStream, image: &FittedPng, close: bool) -> bool {
    let size = format!("X-Full-Size: {}x{}\r\n", image.full.0, image.full.1);
    send_bytes_with(stream, 200, "image/png", &image.png, Some("private, max-age=300"), None, &size, false, close)
}

#[allow(clippy::too_many_arguments)]
fn send_bytes_with(
    stream: &mut TcpStream,
    code: u16,
    content_type: &str,
    data: &[u8],
    cache_control: Option<&str>,
    etag: Option<&str>,
    extra_headers: &str,
    try_gzip: bool,
    close: bool,
) -> bool {
    let base_mime = content_type.split(';').next().unwrap_or("").trim();
    let compressible = matches!(
        base_mime,
        "application/json"
            | "text/html"
            | "text/css"
            | "application/javascript"
            | "text/javascript"
            | "image/svg+xml"
    );
    let mut compressed = None;
    if try_gzip && compressible && data.len() >= COMPRESS_MIN_BYTES {
        let mut enc = GzEncoder::new(Vec::new(), Compression::fast());
        if enc.write_all(data).is_ok() {
            if let Ok(gz) = enc.finish() {
                if gz.len() < data.len() {
                    compressed = Some(gz);
                }
            }
        }
    }
    let payload: &[u8] = compressed.as_deref().unwrap_or(data);
    let mut hdr = format!(
        "HTTP/1.1 {code} {}\r\nContent-Type: {content_type}\r\nContent-Length: {}\r\nX-Frame-Options: DENY\r\nContent-Security-Policy: frame-ancestors 'none'\r\n",
        status_reason(code),
        payload.len()
    );
    hdr.push_str(extra_headers);
    if compressed.is_some() {
        hdr.push_str("Content-Encoding: gzip\r\n");
    }
    if compressible {
        hdr.push_str("Vary: Accept-Encoding\r\n");
    }
    if let Some(et) = etag {
        hdr.push_str(&format!("ETag: {et}\r\n"));
    }
    if let Some(cc) = cache_control {
        hdr.push_str(&format!("Cache-Control: {cc}\r\n"));
    } else if base_mime == "application/json" || base_mime == "image/png" {
        hdr.push_str("Cache-Control: no-store\r\n");
    }
    if close {
        hdr.push_str("Connection: close\r\n");
    } else {
        hdr.push_str("Connection: keep-alive\r\n");
    }
    hdr.push_str("\r\n");
    if stream.write_all(hdr.as_bytes()).is_err() {
        return false;
    }
    if !payload.is_empty() && stream.write_all(payload).is_err() {
        return false;
    }
    let _ = stream.flush();
    !close
}

fn send_json(stream: &mut TcpStream, code: u16, data: &Value, gzip: bool, close: bool) -> bool {
    let body = serde_json::to_vec(data).unwrap_or_else(|_| b"{}".to_vec());
    send_bytes(
        stream,
        code,
        "application/json; charset=utf-8",
        &body,
        None,
        None,
        gzip,
        close,
    )
}

fn send_error(stream: &mut TcpStream, err: &AppError, close: bool) -> bool {
    send_json(stream, err.http_status(), &err.to_json(), false, close)
}

fn handle_sse(stream: &mut TcpStream, state: &ServerState, last_id: Option<u64>) {
    let _ = stream.set_write_timeout(Some(Duration::from_secs(5)));
    let hdr = "HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nCache-Control: no-cache\r\nConnection: keep-alive\r\nX-Frame-Options: DENY\r\nContent-Security-Policy: frame-ancestors 'none'\r\n\r\n";
    if stream.write_all(hdr.as_bytes()).is_err() {
        return;
    }
    let rx = state.job_mgr.subscribe_since(last_id);
    let initial = format!("event: state\ndata: {}\n\n", state.job_mgr.state());
    if stream.write_all(initial.as_bytes()).is_err() || stream.flush().is_err() {
        return;
    }
    loop {
        if state.shutting_down.load(Ordering::Acquire) {
            break;
        }
        match rx.recv_timeout(Duration::from_secs(15)) {
            Ok(Some(msg)) => {
                if stream.write_all(msg.as_bytes()).is_err() || stream.flush().is_err() {
                    break;
                }
            }
            Ok(None) => break,
            Err(std::sync::mpsc::RecvTimeoutError::Timeout) => {
                if stream.write_all(b": ping\n\n").is_err() || stream.flush().is_err() {
                    break;
                }
            }
            Err(std::sync::mpsc::RecvTimeoutError::Disconnected) => break,
        }
    }
}

fn mime_for_path(path: &Path) -> &'static str {
    match path
        .extension()
        .and_then(|s| s.to_str())
        .map(|s| s.to_ascii_lowercase())
        .as_deref()
    {
        Some("html") => "text/html; charset=utf-8",
        Some("css") => "text/css; charset=utf-8",
        Some("js") | Some("mjs") => "application/javascript; charset=utf-8",
        Some("json") => "application/json; charset=utf-8",
        Some("png") => "image/png",
        Some("webp") => "image/webp",
        Some("svg") => "image/svg+xml",
        Some("ico") => "image/x-icon",
        Some("woff2") => "font/woff2",
        _ => "application/octet-stream",
    }
}

/// Names the page Lite and marks it before first paint; the style sheet and scripts key off
/// `data-edition`.
fn lite_index(html: &str) -> String {
    html.replacen("<html ", "<html data-edition=\"lite\" ", 1)
        .replace("WOT G.I.M", "WOT G.I.M Lite")
}

/// Garage and upscaling requests, which WOT G.I.M Lite does not ship the code for, and moving the
/// storage folder, which holds the full app's finished upscales too.
fn needs_full_edition(path: &str, payload: &Value) -> bool {
    match path {
        "/api/catalog" | "/api/tank-textures" | "/api/camo-textures" | "/api/texture-image"
        | "/api/preview" | "/api/garage" | "/api/accounts" | "/api/automation"
        | "/api/actions/cache-check" | "/api/maintenance/unused-cache"
        | "/api/maintenance/prune-unused-cache" | "/api/storage/tanks" | "/api/storage/tanks/clear"
        | "/api/storage/migrate" => true,
        "/api/actions/build" => !matches!(payload["target"].as_str(), None | Some("all" | "core" | "replay_studio")),
        "/api/setup/run" => matches!(payload["action"].as_str(), Some("tools" | "directml" | "models")),
        _ => path.starts_with("/api/accounts/") || path.starts_with("/api/automation/"),
    }
}

fn refuse_lite(stream: &mut TcpStream, close: bool) -> bool {
    send_json(stream, 404, &json!({"error": "WOT G.I.M Lite has no garage or texture upscaling"}), false, close)
}

fn serve_static(req: &HttpRequest, stream: &mut TcpStream, state: &ServerState, close: bool) -> bool {
    let mut clean = req.path.trim_start_matches('/');
    if let Some(rest) = clean.strip_prefix("static/") {
        clean = rest;
    }
    if clean.is_empty() {
        clean = "index.html";
    }
    // Joining an absolute path replaces the root, and opening `//host/share` signs in to that host.
    let relative = Path::new(clean).components().all(|c| matches!(c, Component::Normal(_)));
    if !relative || clean.contains("..") || clean.contains('\\') || clean.contains('\0') {
        return send_json(stream, 400, &json!({"error": "Invalid static path"}), false, close);
    }
    let Ok(root) = fs::canonicalize(&state.static_dir) else {
        return send_json(stream, 404, &json!({"error": "Static folder not found"}), false, close);
    };
    let Ok(full) = fs::canonicalize(root.join(clean)) else {
        return send_json(stream, 404, &json!({"error": "Not found"}), false, close);
    };
    if !full.starts_with(&root) || !full.is_file() {
        return send_json(stream, 404, &json!({"error": "Not found"}), false, close);
    }
    let Ok(meta) = fs::metadata(&full) else {
        return send_json(stream, 404, &json!({"error": "Not found"}), false, close);
    };
    let mtime = meta
        .modified()
        .ok()
        .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    let lite_page = clean == "index.html" && is_lite(&state.app_root);
    let etag = format!("\"{:x}-{:x}{}\"", meta.len(), mtime, if lite_page { "-lite" } else { "" });
    if let Some(inm) = req.headers.get("if-none-match") {
        if inm.split(',').any(|t| t.trim() == "*" || t.trim() == etag) {
            let hdr = format!(
                "HTTP/1.1 304 Not Modified\r\nETag: {etag}\r\nCache-Control: no-cache\r\nVary: Accept-Encoding\r\nX-Frame-Options: DENY\r\nContent-Security-Policy: frame-ancestors 'none'\r\nConnection: {}\r\n\r\n",
                if close { "close" } else { "keep-alive" }
            );
            let _ = stream.write_all(hdr.as_bytes());
            let _ = stream.flush();
            return !close;
        }
    }
    let Ok(mut bytes) = fs::read(&full) else {
        return send_json(stream, 500, &json!({"error": "Read failed"}), false, close);
    };
    if lite_page {
        bytes = lite_index(&String::from_utf8_lossy(&bytes)).into_bytes();
    }
    send_bytes(
        stream,
        200,
        mime_for_path(&full),
        &bytes,
        Some("no-cache"),
        Some(&etag),
        accepts_gzip(req),
        close,
    )
}

fn dispatch_request(
    req: &HttpRequest,
    stream: &mut TcpStream,
    state: &Arc<ServerState>,
    close: bool,
) -> bool {
    let gzip = accepts_gzip(req);
    if !valid_host(req, state.port) {
        return send_json(stream, 403, &json!({"error": "Invalid host"}), false, true);
    }

    // Local launcher activation skips session token (browsers always send Origin on POST).
    if req.method == "POST" && req.path == DESKTOP_ACTIVATE_PATH {
        if req.headers.contains_key("origin") {
            return send_json(
                stream,
                403,
                &json!({"error": "Activation is only accepted from a local launcher"}),
                false,
                true,
            );
        }
        return if state.callbacks.activate_window() {
            send_json(stream, 200, &json!({"ok": true}), false, true)
        } else {
            send_json(
                stream,
                409,
                &json!({"error": "The desktop window is closing"}),
                false,
                true,
            )
        };
    }

    match req.method.as_str() {
        "GET" if is_lite(&state.app_root) && needs_full_edition(&req.path, &Value::Null) => {
            refuse_lite(stream, close)
        }
        "GET" => handle_get(req, stream, state, gzip, close),
        "POST" | "PATCH" => match verify_mutating(req, state) {
            Ok(payload) if is_lite(&state.app_root) && needs_full_edition(&req.path, &payload) => {
                refuse_lite(stream, close)
            }
            Ok(payload) => handle_mutating(req, &payload, stream, state, gzip, close),
            Err((code, msg)) => send_json(stream, code, &json!({"error": msg}), false, true),
        },
        _ => send_json(stream, 404, &json!({"error": "Not found"}), false, close),
    }
}

/// The Python probe's DirectML answer replaces the DXGI-only placeholder; without a probe, report none.
fn apply_probed_compute(status: &mut Value, probed: Option<Value>) {
    let Some(obj) = status.as_object_mut() else { return };
    if let Some(compute) = probed {
        obj.insert("compute".into(), compute);
    } else if let Some(compute) = obj.get_mut("compute").and_then(Value::as_object_mut) {
        compute.remove("directml");
    }
}

/// The DirectML badge names the card and models in use, so a change to either needs a new probe.
fn drop_stale_compute_probe(state: &ServerState, before: &Value, after: &Value) {
    if ["gpu_id", "gpu_pinned", "upscale_mode"].iter().any(|k| before.get(k) != after.get(k)) {
        *state.compute_cache.lock().unwrap_or_else(|e| e.into_inner()) = None;
    }
}

fn developer_enabled(state: &ServerState) -> bool {
    load_canonical_config(&state.config_path)
        .is_ok_and(|cfg| cfg["ui"]["developer_mode"] == true)
}

// Only an explicitly configured local connector can supply private functionality.
// Never forward paths, diagnostics or subprocess errors to the web view.
fn engineering(state: &ServerState, request: &Value) -> Option<Value> {
    if std::env::var_os("WOT_GIM_ENGINEERING_CONNECTOR").is_none() || !developer_enabled(state) {
        return None;
    }
    let reply = run_worker_sync_with_stdin(
        &state.app_root, &state.config_path, &["engineering"], Some(request),
    ).ok()?;
    reply.get("data").cloned().filter(|_| developer_enabled(state))
}

fn accounts_payload(state: &ServerState, cfg: &Value, reconcile: bool) -> (Value, Vec<String>) {
    let (snap_opt, snap_status) = load_garage_snapshot_with_status();
    if reconcile {
        let res = sync_snapshot_into_accounts(&state.data_root, snap_opt.as_ref(), snap_status, cfg);
        let summary = build_accounts_summary(
            &state.data_root,
            cfg,
            &res.snapshot_status,
            &res.identity,
            res.stale,
            &res.stale_reason,
        );
        return (summary, res.newly_seen_dirs);
    }
    let identity = parse_account_identity(snap_opt.as_ref());
    let (stale, stale_reason) = snapshot_staleness(
        snap_opt.as_ref().and_then(|s| s.get("updated_at")),
        unix_now(),
    );
    let summary = build_accounts_summary(
        &state.data_root,
        cfg,
        snap_status,
        &identity,
        stale,
        &stale_reason,
    );
    (summary, Vec::new())
}

fn automation_payload(state: &ServerState, cfg: &Value) -> Value {
    let (mode, policy, notifications) = read_automation_prefs(cfg);
    let auto_st = load_automation_state(&state.data_root);
    let jobs = auto_st.get("jobs").cloned().unwrap_or_else(|| json!([]));
    let notifs = auto_st
        .get("notifications")
        .cloned()
        .unwrap_or_else(|| json!([]));
    let unread = notifs
        .as_array()
        .map(|arr| {
            arr.iter()
                .filter(|n| n.get("read").and_then(|v| v.as_bool()) != Some(true))
                .count()
        })
        .unwrap_or(0);
    let game_dir = cfg.get("game_dir").and_then(|v| v.as_str()).unwrap_or("");
    let client_ok = detect_client_paths(game_dir).valid;
    let client_compatible = client_ok && is_client_patch_compatible(game_dir, &state.app_root);
    let (snap_opt, snap_status) = load_garage_snapshot_with_status();
    let identity = parse_account_identity(snap_opt.as_ref());
    let (stale, stale_reason) = snapshot_staleness(
        snap_opt.as_ref().and_then(|s| s.get("updated_at")),
        unix_now(),
    );
    json!({
        "mode": mode,
        "new_vehicle_policy": policy,
        "notifications": notifications,
        "has_applied_baseline": load_applied_config(&state.data_root).is_some(),
        "game_running": is_wot_running(),
        "client_valid": client_ok,
        "client_compatible": client_compatible,
        "identity": identity,
        "snapshot_status": snap_status,
        "snapshot_stale": stale,
        "snapshot_stale_reason": stale_reason,
        "jobs": jobs,
        "notifications_list": notifs,
        "unread_notifications": unread,
        "active_job_running": state.job_mgr.is_running(),
    })
}

fn emit_notification(state: &ServerState, level: &str, title: &str, message: &str, enabled: bool) {
    if let Some(item) = push_notification(&state.data_root, level, title, message, enabled) {
        state.job_mgr.emit("notification", &item);
        state.callbacks.notify(title, message);
    }
}

/// Record what is in the game after an Apply. It installs every prepared vehicle, so their jobs no
/// longer wait for one. Lite installs no vehicles: the record has none, so automatic install in the
/// full app cannot bring old ones back, and prepared vehicles keep waiting.
fn record_applied(state: &ServerState, cfg: &Value) {
    let _ = save_applied_config(&state.data_root, &edition_config(cfg, &state.app_root));
    if is_lite(&state.app_root) {
        return;
    }
    for job in finish_prepared_jobs(&state.data_root) {
        state.job_mgr.emit("automation", &job);
    }
}

static DELTA_JOB_SEQ: AtomicU64 = AtomicU64::new(1);

fn safe_delta_token(raw: &str) -> String {
    let cleaned: String = raw
        .chars()
        .map(|c| if c.is_ascii_alphanumeric() || c == '-' || c == '_' { c } else { '_' })
        .take(64)
        .collect();
    if cleaned.is_empty() {
        format!("delta-{}", DELTA_JOB_SEQ.fetch_add(1, Ordering::Relaxed))
    } else {
        cleaned
    }
}

fn start_or_pause_delta_job(
    state: &Arc<ServerState>,
    cfg: &Value,
    requested_mode: &str,
    tank_keys: Vec<String>,
    existing_job_id: Option<String>,
) -> Value {
    let (_cfg_mode, _policy, notifications) = read_automation_prefs(cfg);
    let mode = match requested_mode {
        "auto" => "auto",
        _ => "prepare",
    };
    let kind = if mode == "auto" {
        "auto_install"
    } else {
        "prepare"
    };
    let clean_keys: Vec<String> = tank_keys
        .into_iter()
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .collect();
    let labels: Vec<String> = clean_keys
        .iter()
        .map(|k| {
            cfg.get("tanks")
                .and_then(|v| v.as_array())
                .and_then(|arr| {
                    arr.iter().find(|t| {
                        t.as_object()
                            .map(|o| tank_key_for(o) == *k)
                            .unwrap_or(false)
                    })
                })
                .and_then(|t| t.get("display_name").and_then(|v| v.as_str()))
                .unwrap_or(k.as_str())
                .to_string()
        })
        .collect();
    let job_id = existing_job_id.unwrap_or_else(|| {
        let mut hasher = Sha256::new();
        hasher.update(clean_keys.join("\n").as_bytes());
        let digest = hex_lower(&hasher.finalize());
        let seq = DELTA_JOB_SEQ.fetch_add(1, Ordering::Relaxed);
        format!("auto-{}-{}-{}", unix_now(), &digest[..8], seq)
    });

    let pause = |code: &str, reason: &str| -> Value {
        let mut m = Map::new();
        m.insert("id".into(), json!(job_id));
        m.insert("kind".into(), json!(kind));
        m.insert("mode".into(), json!(mode));
        m.insert("status".into(), json!("paused"));
        m.insert("target_tanks".into(), json!(clean_keys));
        m.insert("labels".into(), json!(labels));
        m.insert("percent".into(), json!(0));
        m.insert("reason_code".into(), json!(code));
        m.insert("reason".into(), json!(reason));
        m.insert("error".into(), Value::Null);
        let saved = record_automation_job(&state.data_root, m).unwrap_or_else(|_| json!({}));
        state.job_mgr.emit("automation", &saved);
        saved
    };

    if clean_keys.is_empty() {
        return pause("no_targets", "Paused: no eligible vehicles to process.");
    }
    let (snap_opt, snap_status) = load_garage_snapshot_with_status();
    let identity = parse_account_identity(snap_opt.as_ref());
    if snap_status != "ok" || !identity.reliable {
        return pause(
            "identity_unreliable",
            "Paused: reliable World of Tanks EU account identity is required.",
        );
    }
    let (stale, stale_reason) = snapshot_staleness(
        snap_opt.as_ref().and_then(|s| s.get("updated_at")),
        unix_now(),
    );
    if stale {
        return pause("snapshot_stale", &format!("Paused: {stale_reason}"));
    }
    let game_dir = cfg.get("game_dir").and_then(|v| v.as_str()).unwrap_or("");
    if !detect_client_paths(game_dir).valid {
        return pause("client_invalid", "Paused: World of Tanks game folder is not valid.");
    }
    if mode == "auto" {
        if is_wot_running() {
            return pause(
                "game_running",
                "Paused: close World of Tanks, then choose Retry.",
            );
        }
        if !is_client_patch_compatible(game_dir, &state.app_root) {
            return pause(
                "client_incompatible",
                "Paused: game client version is not compatible with automatic installation.",
            );
        }
        let mods_dir = detect_client_paths(game_dir).mods_dir;
        let health = wotgim_core::install_health::install_health(game_dir, &mods_dir);
        if health["game_updated"] == true {
            return pause(
                "game_updated",
                "Paused: the game was updated since the last Apply. Apply to game first.",
            );
        }
        if health
            .get("problems")
            .and_then(|v| v.as_array())
            .is_some_and(|p| p.iter().any(|x| x.as_str().unwrap_or("").to_ascii_lowercase().contains("interrupted")))
        {
            return pause(
                "install_interrupted",
                "Paused: a previous install was interrupted. Apply manually to recover.",
            );
        }
    }
    if state.job_mgr.is_running() {
        return pause(
            "job_busy",
            "Paused: another job was running. Choose Retry when it finishes.",
        );
    }

    // Build isolated config strictly from last applied baseline + eligible delta tanks.
    let isolated_cfg = match build_isolated_delta_config(&state.data_root, cfg, &clean_keys) {
        Ok(c) => c,
        Err(reason) => return pause("missing_applied_baseline", &format!("Paused: {reason}")),
    };
    let safe_id = safe_delta_token(&job_id);
    let tmp_cfg_path = state
        .data_root
        .join(format!(".delta-{safe_id}.json"));
    if let Err(e) = save_config_atomic(&tmp_cfg_path, &isolated_cfg) {
        return pause("isolation_failed", &format!("Paused: could not isolate config: {e}"));
    }

    let mut rec = Map::new();
    rec.insert("id".into(), json!(job_id));
    rec.insert("kind".into(), json!(kind));
    rec.insert("mode".into(), json!(mode));
    rec.insert("status".into(), json!("running"));
    rec.insert("target_tanks".into(), json!(clean_keys));
    rec.insert("labels".into(), json!(labels));
    rec.insert("percent".into(), json!(0));
    rec.insert("reason_code".into(), Value::Null);
    rec.insert("reason".into(), Value::Null);
    rec.insert("error".into(), Value::Null);
    let saved_rec = record_automation_job(&state.data_root, rec).unwrap_or_else(|_| json!({}));
    state.job_mgr.emit("automation", &saved_rec);

    let mut args = vec![if mode == "auto" {
        "apply-delta".to_string()
    } else {
        "prepare-delta".to_string()
    }];
    for k in &clean_keys {
        args.push("--tank".to_string());
        args.push(k.clone());
    }
    let job_label = if mode == "auto" {
        format!("Auto-install {}", labels.join(", "))
    } else {
        format!("Prepare {}", labels.join(", "))
    };
    let hook_state = state.clone();
    let hook_job_id = job_id.clone();
    let hook_tmp = tmp_cfg_path.clone();
    let hook_keys = clean_keys.clone();
    let hook_labels = labels.clone();
    let hook_iso = isolated_cfg;
    let is_auto = mode == "auto";
    let started = state.job_mgr.start_worker_job_with_hook(
        job_label,
        Some(if is_auto {
            "auto_delta".to_string()
        } else {
            "prepare_delta".to_string()
        }),
        tmp_cfg_path.clone(),
        args,
        Some(Arc::new(move |ok: bool, cancelled: bool, msg: &str| {
            let _ = fs::remove_file(&hook_tmp);
            if ok && is_auto {
                let _ = record_delta_applied_tanks(&hook_state.data_root, &hook_iso, &hook_keys);
            }
            let updated = update_automation_job(&hook_state.data_root, &hook_job_id, |obj| {
                if ok {
                    obj.insert(
                        "status".into(),
                        json!(if is_auto { "done" } else { "ready_to_apply" }),
                    );
                    obj.insert("percent".into(), json!(100));
                    obj.insert("reason_code".into(), Value::Null);
                    obj.insert(
                        "reason".into(),
                        json!(if is_auto {
                            "Installed automatically from last applied settings."
                        } else {
                            "Prepared in the background. Apply to game when ready."
                        }),
                    );
                    obj.insert("error".into(), Value::Null);
                } else if cancelled {
                    obj.insert("status".into(), json!("paused"));
                    obj.insert("reason_code".into(), json!("cancelled"));
                    obj.insert("reason".into(), json!("Paused: cancelled by user. Retry to continue."));
                    obj.insert("error".into(), Value::Null);
                } else {
                    obj.insert("status".into(), json!("failed"));
                    obj.insert("reason_code".into(), json!("worker_error"));
                    obj.insert("reason".into(), json!(msg));
                    obj.insert("error".into(), json!(msg));
                }
            });
            if let Some(u) = updated {
                hook_state.job_mgr.emit("automation", &u);
            }
            let names = hook_labels.join(", ");
            if ok {
                let title = if is_auto {
                    "Automatic install finished"
                } else {
                    "Background preparation ready"
                };
                let body = if is_auto {
                    format!("{names} installed using last applied settings.")
                } else {
                    format!("{names} prepared in the background. Apply when ready.")
                };
                emit_notification(&hook_state, "ok", title, &body, notifications);
            } else if !cancelled {
                emit_notification(
                    &hook_state,
                    "err",
                    "Background job needs attention",
                    &format!("{names}: {msg}"),
                    notifications,
                );
            }
        })),
    );
    if !started {
        let _ = fs::remove_file(&tmp_cfg_path);
        return pause(
            "job_busy",
            "Paused: another job was running. Choose Retry when it finishes.",
        );
    }
    saved_rec
}

fn handle_get(
    req: &HttpRequest,
    stream: &mut TcpStream,
    state: &ServerState,
    gzip: bool,
    close: bool,
) -> bool {
    let q = |k: &str| req.query.get(k).map(|s| s.as_str()).unwrap_or("");
    match req.path.as_str() {
        "/api/session" => send_json(stream, 200, &json!({"token": state.session_token}), false, close),

        "/api/engineering" => send_json(stream, 200, &json!({
            "connected": engineering(state, &json!({"op":"status"})).is_some(),
            "configured": std::env::var_os("WOT_GIM_ENGINEERING_CONNECTOR").is_some_and(|p| !p.is_empty())
                && developer_enabled(state)
        }), false, close),
        "/api/inspector" | "/api/inspector/picture" if !developer_enabled(state) =>
            send_json(stream, 404, &json!({"error":"Developer mode is off"}), false, close),

        "/api/bootstrap" => {
            let rescan = q("rescan") == "1";
            if rescan {
                invalidate_garage_cache();
            }
            let job_st = state.job_mgr.state();
            match bootstrap_payload_result(&state.config_path, &state.app_root, &state.data_root, &job_st, rescan) {
                Ok(body) => send_json(stream, 200, &body, gzip, close),
                Err(err) => send_error(stream, &err, close),
            }
        }

        "/api/status" => {
            let cfg = match load_canonical_config_result(&state.config_path) {
                Ok(c) => c,
                Err(err) => return send_error(stream, &err, close),
            };
            let paths = resolve_storage_paths(&cfg, &state.data_root);
            let game_dir = cfg.get("game_dir").and_then(|v| v.as_str()).unwrap_or("");
            if q("rescan") == "1" {
                clear_all_pkg_caches();
                invalidate_garage_cache();
                invalidate_status_files();
            }
            let include_diag = q("diagnostics") != "0";
            let mut st = get_unified_status(game_dir, &paths.out_dir, &cfg, &state.app_root, include_diag);
            let job_st = state.job_mgr.state();
            if include_diag {
                let probed = state.compute_cache.lock().unwrap_or_else(|e| e.into_inner()).clone();
                apply_probed_compute(&mut st, probed);
            }
            if let Some(o) = st.as_object_mut() {
                o.insert("job_running".into(), job_st["running"].clone());
                o.insert("jobs".into(), job_st["jobs"].clone());
                o.insert("job_revision".into(), job_st["revision"].clone());
                o.insert("config_revision".into(), Value::String(config_revision(&cfg)));
            }
            send_json(stream, 200, &st, gzip, close)
        }

        "/api/config" => match load_canonical_config_result(&state.config_path) {
            Ok(cfg) => send_json(
                stream,
                200,
                &json!({
                    "config": cfg,
                    "revision": config_revision(&cfg),
                    "available_models": list_installed_models(&state.app_root),
                    "fixed_models": fixed_models_json(),
                }),
                gzip,
                close,
            ),
            Err(err) => send_error(stream, &err, close),
        },

        "/api/ui-state" => {
            let st = load_gui_state();
            let tab = st
                .get("tab")
                .and_then(|v| v.as_str())
                .filter(|t| valid_ui_tab(t))
                .map(|s| Value::String(s.to_string()))
                .unwrap_or(Value::Null);
            let mut reply = Map::new();
            reply.insert("tab".into(), tab);
            reply.insert("release_seen".into(), json!(st.get("release_seen").and_then(Value::as_str) == Some(env!("CARGO_PKG_VERSION"))));
            for key in ["interface_mode", "welcome_done", "declined_customization"] {
                if let Some(value) = st.get(key) {
                    reply.insert(key.into(), value.clone());
                }
            }
            if let Some(audio) = st.get("audio").and_then(Value::as_object) {
                let mut filtered = Map::new();
                for k in ["muted", "ambience", "ambience_volume"] {
                    if let Some(v) = audio.get(k) {
                        filtered.insert(k.into(), v.clone());
                    }
                }
                reply.insert("audio".into(), Value::Object(filtered));
            }
            if let Some(favs) = st.get("favorite_vehicles").and_then(Value::as_array) {
                let clean: Vec<Value> = favs
                    .iter()
                    .filter_map(Value::as_str)
                    .filter(|s| !s.is_empty() && s.len() <= 96)
                    .take(500)
                    .map(|s| Value::String(s.to_string()))
                    .collect();
                reply.insert("favorite_vehicles".into(), Value::Array(clean));
            }
            if let Some(sec) = st
                .get("settings_section")
                .and_then(|v| v.as_str())
                .filter(|s| valid_ui_tab(s))
            {
                reply.insert("settings_section".into(), Value::String(sec.to_string()));
            }
            send_json(stream, 200, &Value::Object(reply), false, close)
        }

        "/api/game-running" => send_json(stream, 200, &json!({"running": is_wot_running()}), false, close),

        "/api/setup" => match load_canonical_config(&state.config_path) {
            Ok(cfg) => {
                let rescan = q("rescan") == "1";
                if rescan {
                    *state.compute_cache.lock().unwrap_or_else(|e| e.into_inner()) = None;
                    *state.setup_runtime_cache.lock().unwrap_or_else(|e| e.into_inner()) = None;
                }
                let mode = cfg.get("upscale_mode").and_then(|v| v.as_str()).unwrap_or("ai").to_string();
                let runtime_ok = if mode == "fast" || is_lite(&state.app_root) {
                    true
                } else {
                    const SETUP_RUNTIME_TTL: Duration = Duration::from_secs(60);
                    let cached = {
                        let g = state.setup_runtime_cache.lock().unwrap_or_else(|e| e.into_inner());
                        g.as_ref().and_then(|(m, at, ok)| {
                            if m == &mode && at.elapsed() < SETUP_RUNTIME_TTL { Some(*ok) } else { None }
                        })
                    };
                    if let Some(ok) = cached {
                        ok
                    } else {
                        let ok = run_worker_sync(&state.app_root, &state.config_path, &["probe-compute", "--runtime-only"])
                            .is_ok_and(|v| v["data"]["installed"] == true);
                        *state.setup_runtime_cache.lock().unwrap_or_else(|e| e.into_inner()) = Some((mode, Instant::now(), ok));
                        ok
                    }
                };
                send_json(stream, 200, &setup_assessment(&cfg, &state.app_root, &state.data_root, runtime_ok), gzip, close)
            }
            Err(err) => send_json(stream, 500, &json!({"error": format!("Could not check this PC: {err}")}), false, close),
        },

        "/api/diagnostics" => {
            let cached = {
                let g = state.compute_cache.lock().unwrap_or_else(|e| e.into_inner());
                g.clone()
            };
            let compute = if let Some(hit) = cached {
                hit
            } else {
                let _probe_guard = state
                    .compute_probe_lock
                    .lock()
                    .unwrap_or_else(|e| e.into_inner());
                let cached_again = {
                    let g = state.compute_cache.lock().unwrap_or_else(|e| e.into_inner());
                    g.clone()
                };
                if let Some(hit) = cached_again {
                    hit
                } else {
                    let probed = run_worker_sync(&state.app_root, &state.config_path, &["probe-compute"])
                        .ok()
                        .and_then(|v| v.get("data").cloned())
                        .filter(|v| v.is_object() && v.get("total_cores").is_some());
                    if let Some(c) = probed {
                        let mut g = state.compute_cache.lock().unwrap_or_else(|e| e.into_inner());
                        *g = Some(c.clone());
                        c
                    } else {
                        // Do not permanently cache fallback when Python probe failed
                        native_compute_info(&state.app_root)
                    }
                }
            };
            send_json(
                stream,
                200,
                &json!({
                    "compute": compute,
                    "git": git_info_fast(&state.app_root),
                }),
                gzip,
                close,
            )
        }

        "/api/catalog" => {
            let cfg = match load_canonical_config(&state.config_path) {
                Ok(c) => c,
                Err(err) => return send_json(stream, 400, &json!({"error": err}), false, close),
            };
            let game_dir = cfg.get("game_dir").and_then(|v| v.as_str()).unwrap_or("");
            let q_str = q("q").trim().to_ascii_lowercase();
            let nation = q("nation").trim().to_ascii_lowercase();
            let tier_opt = q("tier").trim().parse::<u32>().ok();
            let rescan = q("rescan") == "1";
            let vehicles = scan_vehicle_catalog(game_dir, rescan);
            let filtered: Vec<_> = vehicles
                .into_iter()
                .filter(|v| {
                    if !nation.is_empty() && v.nation.to_ascii_lowercase() != nation {
                        return false;
                    }
                    if let Some(t) = tier_opt {
                        if v.tier != t {
                            return false;
                        }
                    }
                    if !q_str.is_empty() {
                        let hay = format!("{} {}", v.display_name, v.vehicle_dir).to_ascii_lowercase();
                        if !hay.contains(&q_str) {
                            return false;
                        }
                    }
                    true
                })
                .collect();
            let total = filtered.len();
            send_json(stream, 200, &json!({"vehicles": filtered, "total": total}), gzip, close)
        }

        "/api/tank-textures" => handle_tank_textures(req, stream, state, gzip, close),
        "/api/camo-textures" => handle_camo_textures(req, stream, state, gzip, close),

        "/api/garage" => {
            let cfg = match load_canonical_config(&state.config_path) {
                Ok(c) => c,
                Err(err) => return send_json(stream, 400, &json!({"error": err}), false, close),
            };
            if q("rescan") == "1" {
                invalidate_garage_cache();
            }
            let game_dir = cfg.get("game_dir").and_then(|v| v.as_str()).unwrap_or("");
            send_json(stream, 200, &match_garage_snapshot(game_dir), gzip, close)
        }

        "/api/accounts" => {
            let cfg = match load_canonical_config(&state.config_path) {
                Ok(c) => c,
                Err(err) => return send_json(stream, 400, &json!({"error": err}), false, close),
            };
            // Read-only: storing a new vehicle as seen here would hide it from the sync route's policy.
            let (summary, _) = accounts_payload(state, &cfg, false);
            send_json(stream, 200, &summary, gzip, close)
        }

        "/api/automation" => {
            let cfg = match load_canonical_config(&state.config_path) {
                Ok(c) => c,
                Err(err) => return send_json(stream, 400, &json!({"error": err}), false, close),
            };
            send_json(stream, 200, &automation_payload(state, &cfg), gzip, close)
        }

        "/api/vehicle-facts" => {
            let cfg = match load_canonical_config(&state.config_path) {
                Ok(c) => c,
                Err(err) => return send_json(stream, 400, &json!({"error": err}), false, close),
            };
            let game_dir = cfg.get("game_dir").and_then(|v| v.as_str()).unwrap_or("");
            let facts = vehicle_facts(game_dir);
            send_json(stream, 200, &serde_json::to_value(facts).unwrap_or_else(|_| json!({})), gzip, close)
        }

        "/api/vehicle-icon" => {
            let Ok(cfg) = load_canonical_config(&state.config_path) else {
                return send_json(stream, 404, &json!({"error": "Tank picture unavailable"}), false, close);
            };
            let game_dir = cfg.get("game_dir").and_then(|v| v.as_str()).unwrap_or("");
            let find = if q("size") == "big" { vehicle_icon_big } else { vehicle_icon };
            if let Some((pkg, entry)) = find(game_dir, q("vehicle")) {
                if let Ok(png) = cached_archive_png(&pkg, &entry) {
                    return send_bytes(stream, 200, "image/png", &png, Some("private, max-age=300"), None, false, close);
                }
            }
            send_json(stream, 404, &json!({"error": "Tank picture unavailable"}), false, close)
        }

        "/api/map-icon" => {
            let Ok(cfg) = load_canonical_config(&state.config_path) else {
                return send_json(stream, 404, &json!({"error": "Map preview unavailable"}), false, close);
            };
            let game_dir = cfg.get("game_dir").and_then(|v| v.as_str()).unwrap_or("");
            if q("size") == "screen" {
                if let Some((pkg, entry)) = map_screen_icon(game_dir, q("map")) {
                    let texconv = state.app_root.join("tools").join("texconv.exe");
                    let cache_key = format!("{pkg}|{entry}");
                    static MAP_SCREEN_MEM: std::sync::OnceLock<Mutex<HashMap<String, Vec<u8>>>> =
                        std::sync::OnceLock::new();
                    let mem = MAP_SCREEN_MEM.get_or_init(|| Mutex::new(HashMap::new()));
                    if let Ok(g) = mem.lock() {
                        if let Some(hit) = g.get(&cache_key) {
                            return send_bytes(stream, 200, "image/png", hit, Some("private, max-age=3600"), None, false, close);
                        }
                    }
                    if let Ok(png) = render_archive_dds_png_with_texconv(
                        0,
                        &pkg,
                        &entry,
                        false,
                        false,
                        &[],
                        Some(&texconv),
                    ) {
                        if let Ok(mut g) = mem.lock() {
                            if g.len() > 24 {
                                g.clear();
                            }
                            g.insert(cache_key, png.clone());
                        }
                        return send_bytes(stream, 200, "image/png", &png, Some("private, max-age=3600"), None, false, close);
                    }
                }
            }
            if let Some((pkg, entry)) = map_icon(game_dir, q("map")) {
                if let Ok(png) = cached_archive_png(&pkg, &entry) {
                    return send_bytes(stream, 200, "image/png", &png, Some("private, max-age=3600"), None, false, close);
                }
            }
            if map_icon_absent(game_dir, q("map")) {
                return send_bytes(stream, 204, "image/png", &[], None, None, false, close);
            }
            send_json(stream, 404, &json!({"error": "Map preview unavailable"}), false, close)
        }

        "/api/game-art" => {
            let Ok(cfg) = load_canonical_config(&state.config_path) else {
                return send_json(stream, 404, &json!({"error": "Picture unavailable"}), false, close);
            };
            let game_dir = cfg.get("game_dir").and_then(|v| v.as_str()).unwrap_or("");
            if let Some((pkg, entry)) = game_art(game_dir, q("kind"), q("name")) {
                if let Ok(png) = cached_archive_png(&pkg, &entry) {
                    return send_bytes(stream, 200, "image/png", &png, Some("private, max-age=3600"), None, false, close);
                }
            }
            send_json(stream, 404, &json!({"error": "Picture unavailable"}), false, close)
        }

        "/api/game-audio" => {
            let kind = q("kind");
            let stems: &[&str] = match kind {
                "ambience" => &["garage_ambience.flac", "garage_ambience.mp3", "garage_ambience.ogg", "garage_ambience.wav"],
                _ => return send_json(stream, 404, &json!({"error": "Unknown audio kind"}), false, close),
            };
            let mut candidates: Vec<PathBuf> = Vec::new();
            let local_audio = wotgim_core::paths::local_appdata_wotgim().join("audio");
            // The player's own files win over music that came with the installer.
            for dir in [state.data_root.join("audio"), local_audio, state.app_root.join("audio")] {
                for stem in stems {
                    candidates.push(dir.join(stem));
                }
            }
            // The sounds are optional: having none is not an error.
            let Some(found) = candidates.into_iter().find(|p| p.is_file()) else {
                return send_bytes(stream, 204, "audio/wav", &[], Some("no-store"), None, false, close);
            };
            if let Ok(bytes) = fs::read(&found) {
                let mime = match found.extension().and_then(|e| e.to_str()).unwrap_or("").to_ascii_lowercase().as_str() {
                    "flac" => "audio/flac",
                    "mp3" => "audio/mpeg",
                    "ogg" => "audio/ogg",
                    _ => "audio/wav",
                };
                return send_bytes(stream, 200, mime, &bytes, Some("private, max-age=3600"), None, false, close);
            }
            send_json(stream, 404, &json!({"error": "Audio asset unavailable"}), false, close)
        }

        "/api/texture-image" => handle_texture_image(req, stream, state, close),
        "/api/preview" => handle_preview(req, stream, state, close),

        "/api/replay-lab" => {
            let cfg = match load_canonical_config(&state.config_path) {
                Ok(c) => c,
                Err(err) => return send_json(stream, 400, &json!({"error": err}), false, close),
            };
            let paths = resolve_storage_paths(&cfg, &state.data_root);
            let game_dir = cfg.get("game_dir").and_then(|v| v.as_str()).unwrap_or("");
            let info = detect_client_paths(game_dir);
            let limit: usize = if q("limit").is_empty() {
                0
            } else {
                match q("limit").parse::<usize>() {
                    Ok(v) => v,
                    Err(_) => return send_json(stream, 400, &json!({"error": "limit must be 0 or more"}), false, close),
                }
            };
            let offset: usize = q("offset").parse::<usize>().unwrap_or(0);
            let listed = list_and_enrich_replays(game_dir, limit, offset);
            let studio = replay_studio_status(game_dir, &paths.out_dir, &cfg, &state.app_root);
            let replays_dir = if game_dir.is_empty() {
                String::new()
            } else {
                Path::new(game_dir).join("replays").to_string_lossy().to_string()
            };
            send_json(
                stream,
                200,
                &json!({
                    "enabled": studio["enabled"],
                    "studio": studio,
                    "replays_dir": replays_dir,
                    "client_replays": listed.replays,
                    "total": listed.total,
                    "client_version": if info.valid { info.version } else { String::new() },
                    "wot_running": is_wot_running(),
                }),
                gzip,
                close,
            )
        }

        "/api/storage" => match load_canonical_config(&state.config_path) {
            Ok(cfg) => {
                if q("rescan") == "1" {
                    invalidate_storage_usage_cache();
                }
                let usage = q("usage") != "0";
                let game_dirs = q("game_dirs") == "1";
                let body = storage_payload(&cfg, &state.data_root, usage, game_dirs);
                send_json(stream, 200, &body, gzip, close)
            }
            Err(err) => send_json(stream, 500, &json!({"error": err}), false, close),
        },

        "/api/maintenance/stale-versions" => match load_canonical_config(&state.config_path) {
            Ok(cfg) => {
                let game_dir = cfg.get("game_dir").and_then(|v| v.as_str()).unwrap_or("");
                send_json(stream, 200, &json!({"groups": stale_version_packages(game_dir)}), gzip, close)
            }
            Err(err) => send_json(stream, 500, &json!({"error": err}), false, close),
        },

        "/api/maintenance/unused-cache" => {
            match run_worker_sync(&state.app_root, &state.config_path, &["cache-report"]) {
                Ok(res) => send_json(stream, 200, &res["data"], gzip, close),
                Err(err) => send_error(stream, &err, close),
            }
        }

        "/api/storage/tanks" => {
            match run_worker_sync(&state.app_root, &state.config_path, &["storage-tanks"]) {
                Ok(res) => send_json(stream, 200, &res["data"], gzip, close),
                Err(err) => send_error(stream, &err, close),
            }
        }

        "/api/inspector/picture" => {
            let name = q("name").trim();
            let valid_name = !name.is_empty()
                && !name.contains("..")
                && !name.contains('/')
                && !name.contains('\\')
                && !name.contains(':')
                && !name.contains('\0');
            if !valid_name {
                return send_json(stream, 404, &json!({"error": "Invalid picture name"}), false, close);
            }
            if name.to_ascii_lowercase().ends_with(".png") {
                let cap_dir = capture_folder_for_state(state);
                let full = cap_dir.join(name);
                match fs::read(&full) {
                    Ok(png) => send_bytes(stream, 200, "image/png", &png, Some("no-store"), None, false, close),
                    Err(_) => send_json(stream, 404, &json!({"error": "Picture not found"}), false, close),
                }
            } else if name.to_ascii_lowercase().ends_with(".rdc") {
                match run_worker_sync(
                    &state.app_root,
                    &state.config_path,
                    &["inspector-picture", "--name", name],
                ) {
                    Ok(res) => {
                        if let Some(b64) = res.get("data").and_then(|d| d.get("png_b64")).and_then(|v| v.as_str()) {
                            if let Some(png) = decode_base64_simple(b64) {
                                return send_bytes(stream, 200, "image/png", &png, Some("no-store"), None, false, close);
                            }
                        }
                        send_json(stream, 404, &json!({"error": "Picture not found"}), false, close)
                    }
                    Err(err) => send_error(stream, &err, close),
                }
            } else {
                send_json(stream, 404, &json!({"error": "Invalid picture name"}), false, close)
            }
        }

        "/api/inspector" => {
            let body = inspector_status_native(state);
            send_json(stream, 200, &body, gzip, close)
        }

        p if p == "/"
            || matches!(p, "/index.html" | "/styles.css" | "/app.js" | "/comparison.js" | "/favicon.ico")
            || p.starts_with("/static/")
            || p.starts_with("/js/")
            || p.starts_with("/css/") =>
        {
            serve_static(req, stream, state, close)
        }

        _ => send_json(stream, 404, &json!({"error": "Not found"}), false, close),
    }
}

fn handle_tank_textures(
    req: &HttpRequest,
    stream: &mut TcpStream,
    state: &ServerState,
    gzip: bool,
    close: bool,
) -> bool {
    let q = |k: &str| req.query.get(k).map(|s| s.as_str()).unwrap_or("").trim();
    let cfg = match load_canonical_config(&state.config_path) {
        Ok(c) => c,
        Err(err) => return send_json(stream, 400, &json!({"error": err}), false, close),
    };
    let paths = resolve_storage_paths(&cfg, &state.data_root);
    let nation = q("nation");
    let vehicle_dir = q("vehicle_dir");
    if nation.is_empty() || vehicle_dir.is_empty() {
        return send_json(stream, 400, &json!({"error": "nation and vehicle_dir are required"}), false, close);
    }
    let include_chassis = matches!(q("include_chassis"), "1" | "true" | "True");

    let empty_map = Map::new();
    let tank = cfg
        .get("tanks")
        .and_then(|v| v.as_array())
        .and_then(|arr| {
            arr.iter().find_map(|t| {
                let m = t.as_object()?;
                if m.get("nation").and_then(|v| v.as_str()) == Some(nation)
                    && m.get("vehicle_dir").and_then(|v| v.as_str()) == Some(vehicle_dir)
                {
                    Some(m)
                } else {
                    None
                }
            })
        })
        .unwrap_or(&empty_map);

    let am_override = tank.get("am_scale").and_then(|v| v.as_i64()).filter(|&n| n == 2 || n == 4);
    let anm_override = tank.get("anm_scale").and_then(|v| v.as_i64()).filter(|&n| n == 1 || n == 2 || n == 4);
    let mut am_scale = effective_tank_am_scale(tank, &cfg) as u32;
    let mut anm_scale = effective_tank_anm_scale(tank, &cfg) as u32;
    if matches!(q("am_scale"), "2" | "4") {
        am_scale = q("am_scale").parse().unwrap_or(am_scale);
    }
    if matches!(q("anm_scale"), "1" | "2" | "4") {
        anm_scale = q("anm_scale").parse().unwrap_or(anm_scale);
    }
    let include_skins_chassis: Vec<String> = if req.query.contains_key("include_skins_chassis") {
        q("include_skins_chassis")
            .split(',')
            .map(|s| s.trim().to_string())
            .filter(|s| !s.is_empty())
            .collect()
    } else {
        tank.get("include_skins_chassis")
            .and_then(|v| v.as_array())
            .map(|a| a.iter().filter_map(|v| v.as_str().map(|s| s.to_string())).collect())
            .unwrap_or_default()
    };

    let game_dir = cfg.get("game_dir").and_then(|v| v.as_str()).unwrap_or("");
    let raw_tex = resolve_tank_textures(
        game_dir,
        nation,
        vehicle_dir,
        include_chassis,
        &include_skins_chassis,
        &equipped_styles().remove(vehicle_dir).unwrap_or_default(),
        am_scale,
        anm_scale,
        true,
    );

    let built_dims = tank
        .get("key")
        .and_then(|v| v.as_str())
        .and_then(|k| normalize_tank_wotmod(k, tank.get("wotmod").and_then(|v| v.as_str())).ok())
        .map(|w| archive_dds_dims(&Path::new(&paths.out_dir).join(w)))
        .unwrap_or_default();

    let mut cached_pngs: HashMap<String, String> = HashMap::new();
    if let Ok(rd) = fs::read_dir(&paths.cache_dir) {
        for e in rd.flatten() {
            let n = e.file_name().to_string_lossy().to_string();
            let low = n.to_ascii_lowercase();
            if low.ends_with(".png") {
                cached_pngs.insert(low, n);
            }
        }
    }

    let mut skin_dirs: std::collections::BTreeSet<String> =
        include_skins_chassis.iter().cloned().collect();
    let mut items = Vec::with_capacity(raw_tex.len());
    for t in raw_tex {
        let skipped = t.tex_type == "ANM" && anm_scale == 1;
        let entry = format!("vehicles/{nation}/{vehicle_dir}/{}_hd.dds", t.rel_base);
        let (part_id, part_label, skin_name) = classify_tank_texture(&t.rel_base);
        if let Some(ref sn) = skin_name {
            skin_dirs.insert(sn.clone());
        }
        let base_name = Path::new(&t.rel_base)
            .file_name()
            .and_then(|s| s.to_str())
            .unwrap_or(&t.rel_base)
            .to_string();
        let entry_key = format!("res/{entry}").to_ascii_lowercase();
        let built = !skipped && built_dims.get(&entry_key) == Some(&(t.tw, t.th));
        let cache_file = find_cache_file(&cached_pngs, nation, vehicle_dir, &t.rel_base, t.tw, t.th)
            .map(|orig| Value::String(orig.clone()))
            .unwrap_or(Value::Null);
        items.push(json!({
            "rel_base": t.rel_base,
            "name": base_name,
            "pkg": t.pkg,
            "entry": entry,
            "vw": t.vw, "vh": t.vh, "tw": t.tw, "th": t.th,
            "fourcc": t.fourcc,
            "tex_type": t.tex_type,
            "skipped": skipped,
            "part": part_id,
            "part_label": part_label,
            "skin": skin_name,
            "cache_file": cache_file,
            "built": built,
        }));
    }

    for v in scan_vehicle_catalog(game_dir, false) {
        if v.nation == nation && v.vehicle_dir == vehicle_dir {
            for s in v.skin_dirs {
                skin_dirs.insert(s);
            }
            break;
        }
    }

    send_json(
        stream,
        200,
        &json!({
            "textures": items,
            "skin_dirs": skin_dirs.into_iter().collect::<Vec<_>>(),
            "include_skins_chassis": include_skins_chassis,
            "am_scale": am_scale,
            "anm_scale": anm_scale,
            "am_scale_override": am_override,
            "anm_scale_override": anm_override,
        }),
        gzip,
        close,
    )
}

fn handle_camo_textures(
    req: &HttpRequest,
    stream: &mut TcpStream,
    state: &ServerState,
    gzip: bool,
    close: bool,
) -> bool {
    let cfg = match load_canonical_config(&state.config_path) {
        Ok(c) => c,
        Err(err) => return send_json(stream, 400, &json!({"error": err}), false, close),
    };
    let paths = resolve_storage_paths(&cfg, &state.data_root);
    let selected: std::collections::HashSet<String> = selected_camo_paths(&cfg).into_iter().collect();
    let scale = effective_camo_scale(&cfg) as u32;
    let scale_override = cfg.get("camo_scale").and_then(|v| v.as_i64()).filter(|&n| n == 2 || n == 4);
    let game_dir = cfg.get("game_dir").and_then(|v| v.as_str()).unwrap_or("");
    let rescan = req.query.get("rescan").map(|s| s == "1").unwrap_or(false);
    let catalog = scan_camo_catalog(game_dir, rescan);
    let built_dims = archive_dds_dims(&Path::new(&paths.out_dir).join(CAMOS_WOTMOD));

    let mut cached_names = std::collections::HashSet::new();
    if let Ok(rd) = fs::read_dir(&paths.cache_dir) {
        for e in rd.flatten() {
            let n = e.file_name().to_string_lossy().to_string();
            if n.ends_with(".png") {
                cached_names.insert(n);
            }
        }
    }

    let mut list: Vec<_> = catalog.values().collect();
    list.sort_by(|a, b| {
        a.name
            .to_ascii_lowercase()
            .cmp(&b.name.to_ascii_lowercase())
            .then_with(|| a.entry.cmp(&b.entry))
    });

    let am_model = cfg
        .get("am_model")
        .and_then(|v| v.as_str())
        .unwrap_or(DEFAULT_AM_MODEL);
    let mut items = Vec::with_capacity(list.len());
    for item in list {
        let tw = item.width * scale;
        let th = item.height * scale;
        let model = if item.texture_type == "CAMO_MASK" {
            wotgim_core::config::DEFAULT_MASK_MODEL
        } else {
            am_model
        };
        let cname = format!("{}_{}_{}x{}.png", item.cache_key, model, tw, th);
        let legacy_cname = format!("{}_{}x{}.png", item.cache_key, tw, th);
        let built = item
            .output_entries()
            .iter()
            .all(|e| built_dims.contains_key(&format!("res/{e}").to_ascii_lowercase()))
            && built_dims.get(&format!("res/{}", item.source).to_ascii_lowercase()) == Some(&(tw, th));
        let found_cache = if cached_names.contains(&cname) {
            Value::String(cname)
        } else if cached_names.contains(&legacy_cname) {
            Value::String(legacy_cname)
        } else {
            Value::Null
        };
        items.push(json!({
            "entry": item.entry,
            "name": item.name,
            "pkg": Path::new(&item.package).file_name().and_then(|s| s.to_str()).unwrap_or(""),
            "aliases": item.aliases,
            "nation": item.nation,
            "vw": item.width,
            "vh": item.height,
            "tw": tw,
            "th": th,
            "fourcc": item.encoding,
            "tex_type": item.texture_type,
            "supported": CAMO_ENCODINGS.contains(&item.encoding.as_str()),
            "built": built,
            "cache_file": found_cache,
            "selected": selected.contains(&item.entry),
        }));
    }
    let mut missing: Vec<String> = selected
        .into_iter()
        .filter(|e| !catalog.contains_key(e))
        .collect();
    missing.sort();
    send_json(
        stream,
        200,
        &json!({
            "textures": items,
            "missing": missing,
            "scale": scale,
            "scale_override": scale_override,
        }),
        gzip,
        close,
    )
}

fn handle_texture_image(
    req: &HttpRequest,
    stream: &mut TcpStream,
    state: &ServerState,
    close: bool,
) -> bool {
    let q = |k: &str| req.query.get(k).map(|s| s.as_str()).unwrap_or("");
    let Ok(cfg) = load_canonical_config(&state.config_path) else {
        return send_json(stream, 400, &json!({"error": "Invalid config"}), false, close);
    };
    let paths = resolve_storage_paths(&cfg, &state.data_root);
    let game_dir = cfg.get("game_dir").and_then(|v| v.as_str()).unwrap_or("");
    let entry_raw = q("entry");
    let variant = q("variant");
    let attach_str = q("attachment").trim();
    let thumb = q("thumb") == "1";

    let parts: Vec<&str> = entry_raw.split('/').collect();
    let is_camo = is_camo_entry(entry_raw);
    let is_tank = parts.len() >= 4
        && parts[0] == "vehicles"
        && !parts.iter().any(|p| p.is_empty() || *p == "." || *p == "..")
        && !entry_raw.contains('\\')
        && !entry_raw.contains('\0')
        && (entry_raw.ends_with("_AM_hd.dds") || entry_raw.ends_with("_ANM_hd.dds"));
    let is_att = !attach_str.is_empty() && attach_str.len() <= 10 && attach_str.bytes().all(|b| b.is_ascii_digit());

    if !matches!(variant, "vanilla" | "built") || !(is_camo || is_tank || is_att) {
        return send_json(stream, 400, &json!({"error": "Invalid texture selection"}), false, close);
    }

    let mut palette: Vec<[u8; 4]> = Vec::new();
    let (archive_path, target_entry): (String, String) = if is_att {
        let id: i64 = attach_str.parse().unwrap_or(0);
        let map = resolve_attachment_assets(game_dir, &[id]);
        let Some(rec) = map
            .get(&id)
            .and_then(|a| a.textures.iter().find(|t| t.entry == entry_raw))
        else {
            return send_json(stream, 404, &json!({"error": "Attachment texture not found"}), false, close);
        };
        if variant == "vanilla" {
            (rec.package.clone(), rec.entry.clone())
        } else {
            (
                Path::new(&paths.out_dir).join(ATTACHMENT_WOTMOD).to_string_lossy().to_string(),
                format!("res/{}", rec.entry),
            )
        }
    } else if is_camo {
        let catalog = scan_camo_catalog(game_dir, false);
        let Some(camo) = catalog.get(entry_raw) else {
            return send_json(stream, 404, &json!({"error": "This camouflage texture isn't in the game files"}), false, close);
        };
        palette = camo.palette.clone();
        if variant == "vanilla" {
            (camo.package.clone(), camo.source.clone())
        } else {
            (
                Path::new(&paths.out_dir).join(CAMOS_WOTMOD).to_string_lossy().to_string(),
                format!("res/{}", camo.source),
            )
        }
    } else if variant == "vanilla" {
        let pkg_name = q("pkg");
        let info = detect_client_paths(game_dir);
        let found = info.packages.into_iter().find(|p| {
            Path::new(p)
                .file_name()
                .and_then(|s| s.to_str())
                .map(|n| n == pkg_name && is_hd_vehicle_pkg(n))
                .unwrap_or(false)
        });
        let Some(pkg) = found else {
            return send_json(stream, 404, &json!({"error": "Texture archive not found"}), false, close);
        };
        (pkg, entry_raw.to_string())
    } else {
        let tank = cfg
            .get("tanks")
            .and_then(|v| v.as_array())
            .and_then(|arr| {
                arr.iter().find_map(|t| {
                    let m = t.as_object()?;
                    if m.get("nation").and_then(|v| v.as_str()) == Some(parts[1])
                        && m.get("vehicle_dir").and_then(|v| v.as_str()) == Some(parts[2])
                    {
                        Some(m)
                    } else {
                        None
                    }
                })
            });
        let Some(wname) = tank.and_then(|t| {
            let k = tank_key_for(t);
            normalize_tank_wotmod(&k, t.get("wotmod").and_then(|v| v.as_str())).ok()
        }) else {
            return send_json(stream, 404, &json!({"error": "Texture archive not found"}), false, close);
        };
        (
            Path::new(&paths.out_dir).join(wname).to_string_lossy().to_string(),
            format!("res/{entry_raw}"),
        )
    };

    let is_normal = is_normal_preview_entry(&target_entry);
    let mip = match q("mip") {
        "" => 0,
        v => match v.parse::<u32>() {
            Ok(level) if level <= 13 => level,
            _ => return send_json(stream, 400, &json!({"error":"Invalid mip"}), false, close),
        },
    };
    let texconv = state.app_root.join("tools").join("texconv.exe");
    let shown = if q("fit") == "1" {
        fitted_archive_dds_png(mip, &archive_path, &target_entry, is_normal, &palette, Some(&texconv))
            .map(|image| send_fitted(stream, &image, close))
    } else {
        render_archive_dds_png_with_texconv(
            mip,
            &archive_path,
            &target_entry,
            thumb,
            is_normal,
            &palette,
            Some(&texconv),
        )
        .map(|png| send_bytes(stream, 200, "image/png", &png, Some("private, max-age=300"), None, false, close))
    };
    match shown {
        Ok(open) => open,
        Err(err) if err.contains("not found") || err.contains("No such file") => {
            send_json(stream, 404, &json!({"error": err}), false, close)
        }
        Err(err) => send_json(stream, 500, &json!({"error": format!("Couldn't show this texture: {err}")}), false, close),
    }
}

fn handle_preview(
    req: &HttpRequest,
    stream: &mut TcpStream,
    state: &ServerState,
    close: bool,
) -> bool {
    let q = |k: &str| req.query.get(k).map(|s| s.as_str()).unwrap_or("").trim();
    let cfg = load_canonical_config(&state.config_path).unwrap_or_else(|_| json!({}));
    let paths = resolve_storage_paths(&cfg, &state.data_root);
    let fname = q("file");
    if !fname.to_ascii_lowercase().ends_with(".png")
        || fname.contains("..")
        || fname.contains('/')
        || fname.contains('\\')
        || fname.contains(':')
        || fname.contains('\0')
    {
        return send_json(stream, 400, &json!({"error": "Invalid preview filename"}), false, close);
    }
    let root_dir = if q("scope").eq_ignore_ascii_case("attachments") {
        &paths.attachment_cache_dir
    } else {
        &paths.cache_dir
    };
    let full = Path::new(root_dir).join(fname);
    if !full.is_file() {
        return send_json(stream, 404, &json!({"error": "Preview file not found"}), false, close);
    }
    let (Ok(real_root), Ok(real_full)) = (fs::canonicalize(root_dir), fs::canonicalize(&full)) else {
        return send_json(stream, 404, &json!({"error": "Preview file not found"}), false, close);
    };
    let root_norm = normcase(&real_root.to_string_lossy());
    let full_norm = normcase(&real_full.to_string_lossy());
    if !(full_norm == root_norm || full_norm.starts_with(&format!("{root_norm}\\")) || full_norm.starts_with(&format!("{root_norm}/"))) {
        return send_json(stream, 400, &json!({"error": "Invalid preview filename"}), false, close);
    }

    let camo_entry = q("entry");
    let mut palette: Vec<[u8; 4]> = Vec::new();
    if !camo_entry.is_empty() && is_camo_entry(camo_entry) {
        let game_dir = cfg.get("game_dir").and_then(|v| v.as_str()).unwrap_or("");
        if let Some(camo) = scan_camo_catalog(game_dir, false).get(camo_entry) {
            palette = camo.palette.clone();
        }
    }

    if q("fit") == "1" {
        return match fitted_png_file(&full, &palette) {
            Ok(image) => send_fitted(stream, &image, close),
            Err(err) => send_json(stream, 500, &json!({"error": format!("Couldn't show this preview: {err}")}), false, close),
        };
    }
    let Ok(raw) = fs::read(&full) else {
        return send_json(stream, 404, &json!({"error": "Preview file not found"}), false, close);
    };
    if q("full") == "1" && palette.is_empty() {
        return send_bytes(stream, 200, "image/png", &raw, Some("private, max-age=300"), None, false, close);
    }
    match decode_png_to_rgba(&raw)
        .and_then(|rgba| render_rgba_preview_png(&rgba, q("full") != "1", false, &palette))
    {
        Ok(png) => send_bytes(stream, 200, "image/png", &png, Some("private, max-age=300"), None, false, close),
        Err(err) => send_json(stream, 500, &json!({"error": format!("Couldn't show this preview: {err}")}), false, close),
    }
}

fn handle_mutating(
    req: &HttpRequest,
    payload: &Value,
    stream: &mut TcpStream,
    state: &Arc<ServerState>,
    gzip: bool,
    close: bool,
) -> bool {
    match (req.method.as_str(), req.path.as_str()) {
        ("POST", "/api/developer-mode") => {
            // Save only this desktop preference. Never flush a player's pending edits.
            let Some(enabled) = payload["enabled"].as_bool() else {
                return send_json(stream, 400, &json!({"error":"Expected a boolean"}), false, close);
            };
            let _guard = config_io_lock().lock().unwrap_or_else(|e| e.into_inner());
            let mut cfg = match load_canonical_config_result(&state.config_path) {
                Ok(cfg) => cfg,
                Err(err) => return send_error(stream, &err, close),
            };
            let previous = config_revision(&cfg);
            if state.config_path.is_file() {
                // Canonicalization also fills graphics defaults. Preserve the file's actual keys.
                let raw = fs::read_to_string(&state.config_path).ok()
                    .and_then(|s| serde_json::from_str::<Value>(s.trim_start_matches('\u{feff}')).ok());
                let Some(raw) = raw.filter(Value::is_object) else {
                    return send_json(stream, 400, &json!({"error":"Cannot read preferences"}), false, close);
                };
                cfg = raw;
            }
            if !cfg["ui"].is_null() && !cfg["ui"].is_object() {
                return send_json(stream, 400, &json!({"error":"Invalid UI preferences"}), false, close);
            }
            if enabled {
                cfg["ui"]["developer_mode"] = json!(true);
            } else {
                if let Some(ui) = cfg["ui"].as_object_mut() {
                    ui.remove("developer_mode");
                    for key in ["capture", "replayF10", "replay_f10", "f10_capture"] {
                        ui.remove(key);
                    }
                }
                wotgim_core::paths::clear_developer_gui_state();
            }
            if let Err(e) = save_config_atomic(&state.config_path, &cfg) {
                return send_json(stream, 400, &json!({"error":e}), false, close);
            }
            let saved = load_canonical_config(&state.config_path).unwrap_or(cfg);
            send_json(stream, 200, &json!({
                "enabled":enabled, "previous":previous, "revision":config_revision(&saved)
            }), false, close)
        }
        ("POST", "/api/engineering") => {
            match engineering(state, &json!({"op":"request","body":payload})) {
                Some(data) => send_json(stream, 200, &data, gzip, close),
                None => send_json(stream, 404, &json!({"error":"Unavailable"}), false, close),
            }
        }
        ("POST", "/api/inspector") if !developer_enabled(state) =>
            send_json(stream, 404, &json!({"error":"Developer mode is off"}), false, close),
        ("POST", "/api/setup/run") if payload["action"] == "renderdoc" && !developer_enabled(state) =>
            send_json(stream, 404, &json!({"error":"Developer mode is off"}), false, close),
        ("PATCH", "/api/config") => {
            let _lock = config_io_lock().lock().unwrap_or_else(|e| e.into_inner());
            let disk = match load_canonical_config(&state.config_path) {
                Ok(d) => d,
                Err(e) => return send_json(stream, 400, &json!({"error": e}), false, close),
            };
            let disk_rev = config_revision(&disk);
            let mut merged = match merge_config_patch(&disk, payload) {
                Ok(m) => m,
                Err(e) => return send_json(stream, 400, &json!({"error": e}), false, close),
            };
            if !merged.conflicts.is_empty() {
                return send_json(
                    stream,
                    409,
                    &json!({
                        "error": "Some settings were changed outside WOT G.I.M",
                        "code": "config_conflict",
                        "conflicts": merged.conflicts,
                        "server_config": disk,
                        "server_revision": disk_rev,
                    }),
                    gzip,
                    close,
                );
            }
            if let Err(e) = validate_and_normalize_config(&mut merged.candidate, &disk) {
                return send_json(stream, 400, &json!({"error": e}), false, close);
            }
            if let Err(e) = save_edition_config(&state.config_path, &merged.candidate, &state.app_root) {
                return send_json(stream, 400, &json!({"error": e}), false, close);
            }
            let saved = load_canonical_config(&state.config_path).unwrap_or(merged.candidate);
            drop_stale_compute_probe(state, &disk, &saved);
            if saved["ui"]["developer_mode"] != true && payload["patch"]["ui"].get("developer_mode").is_some() {
                wotgim_core::paths::clear_developer_gui_state();
            }
            send_json(
                stream,
                200,
                &json!({
                    "config": saved,
                    "revision": config_revision(&saved),
                    "merged": merged.diverged,
                    "available_models": list_installed_models(&state.app_root),
                    "fixed_models": fixed_models_json(),
                }),
                gzip,
                close,
            )
        }

        ("POST", "/api/config") => {
            let _lock = config_io_lock().lock().unwrap_or_else(|e| e.into_inner());
            let current = match load_canonical_config(&state.config_path) {
                Ok(c) => c,
                Err(e) => return send_json(stream, 400, &json!({"error": e}), false, close),
            };
            let req_rev = payload.get("revision").and_then(|v| v.as_str()).unwrap_or("");
            if req_rev != config_revision(&current) {
                return send_json(
                    stream,
                    409,
                    &json!({"error": "Your settings changed somewhere else. Reload them and try again."}),
                    false,
                    close,
                );
            }
            let mut cfg_data = match payload.get("config") {
                Some(v) => v.clone(),
                None => return send_json(stream, 400, &json!({"error": "config is required"}), false, close),
            };
            if let Err(e) = validate_and_normalize_config(&mut cfg_data, &current) {
                return send_json(stream, 400, &json!({"error": e}), false, close);
            }
            if let Err(e) = save_edition_config(&state.config_path, &cfg_data, &state.app_root) {
                return send_json(stream, 400, &json!({"error": e}), false, close);
            }
            let saved = load_canonical_config(&state.config_path).unwrap_or(cfg_data);
            drop_stale_compute_probe(state, &current, &saved);
            send_json(
                stream,
                200,
                &json!({
                    "config": saved,
                    "revision": config_revision(&saved),
                    "available_models": list_installed_models(&state.app_root),
                    "fixed_models": fixed_models_json(),
                }),
                gzip,
                close,
            )
        }

        ("POST", "/api/sync-plan") => {
            let disk = match load_canonical_config(&state.config_path) {
                Ok(d) => d,
                Err(e) => return send_json(stream, 400, &json!({"error": e}), false, close),
            };
            let mut merged = match merge_config_patch(&disk, payload) {
                Ok(m) => m,
                Err(e) => return send_json(stream, 400, &json!({"error": e}), false, close),
            };
            if !merged.conflicts.is_empty() {
                return send_json(
                    stream,
                    409,
                    &json!({"error": "Settings changed on disk. Save your changes again to resolve the conflict."}),
                    false,
                    close,
                );
            }
            if let Err(e) = validate_and_normalize_config(&mut merged.candidate, &disk) {
                return send_json(stream, 400, &json!({"error": e}), false, close);
            }
            let paths = resolve_storage_paths(&merged.candidate, &state.data_root);
            let game_dir = merged
                .candidate
                .get("game_dir")
                .and_then(|v| v.as_str())
                .unwrap_or("");
            let st = get_unified_status(game_dir, &paths.out_dir, &merged.candidate, &state.app_root, false);
            send_json(stream, 200, &json!({"plan": st["sync_plan"]}), gzip, close)
        }

        ("POST", "/api/ui-state") => {
            let Some(obj) = payload.as_object() else {
                return send_json(stream, 400, &json!({"error": "Invalid ui-state data"}), false, close);
            };
            if !obj.contains_key("release_seen") && !obj.contains_key("tab") && !obj.contains_key("dirty") && !obj.contains_key("settings_section")
                && !obj.contains_key("interface_mode") && !obj.contains_key("welcome_done") && !obj.contains_key("audio")
                && !obj.contains_key("favorite_vehicles") && !obj.contains_key("declined_customization") {
                return send_json(stream, 400, &json!({"error": "Invalid ui-state data"}), false, close);
            }
            let mut changes = Map::new();
            if let Some(seen) = obj.get("release_seen") {
                if seen != &Value::Bool(true) {
                    return send_json(stream, 400, &json!({"error": "Invalid release flag"}), false, close);
                }
                changes.insert("release_seen".into(), json!(env!("CARGO_PKG_VERSION")));
            }
            if let Some(t) = obj.get("tab") {
                let Some(ts) = t.as_str().filter(|s| valid_ui_tab(s)) else {
                    return send_json(stream, 400, &json!({"error": "Invalid tab"}), false, close);
                };
                changes.insert("tab".into(), Value::String(ts.to_string()));
            }
            if let Some(mode) = obj.get("interface_mode") {
                if !matches!(mode.as_str(), Some("simple" | "advanced")) {
                    return send_json(stream, 400, &json!({"error": "Invalid interface mode"}), false, close);
                }
                changes.insert("interface_mode".into(), mode.clone());
            }
            if obj.get("welcome_done") == Some(&Value::Bool(true)) {
                changes.insert("welcome_done".into(), Value::Bool(true));
            }
            if let Some(audio) = obj.get("audio") {
                let Some(ao) = audio.as_object() else {
                    return send_json(stream, 400, &json!({"error": "Invalid audio preferences"}), false, close);
                };
                // Merge partial audio updates into existing gui_state.audio so omitted keys stay intact.
                let mut norm = load_gui_state()
                    .get("audio")
                    .and_then(|v| v.as_object())
                    .cloned()
                    .unwrap_or_default();
                norm.retain(|k, _| matches!(k.as_str(), "muted" | "ambience" | "ambience_volume"));
                for k in ["muted", "ambience"] {
                    if let Some(v) = ao.get(k) {
                        let Some(b) = v.as_bool() else {
                            return send_json(stream, 400, &json!({"error": format!("Invalid audio.{k}")}), false, close);
                        };
                        norm.insert(k.into(), Value::Bool(b));
                    }
                }
                for k in ["ambience_volume"] {
                    if let Some(v) = ao.get(k) {
                        let Some(f) = v.as_f64().filter(|x| x.is_finite() && (0.0..=1.0).contains(x)) else {
                            return send_json(stream, 400, &json!({"error": format!("Invalid audio.{k}")}), false, close);
                        };
                        norm.insert(k.into(), json!((f * 100.0).round() / 100.0));
                    }
                }
                changes.insert("audio".into(), Value::Object(norm));
            }
            if let Some(favs) = obj.get("favorite_vehicles") {
                let Some(arr) = favs.as_array() else {
                    return send_json(stream, 400, &json!({"error": "Invalid favorite_vehicles"}), false, close);
                };
                if arr.len() > 500 {
                    return send_json(stream, 400, &json!({"error": "Too many favorite vehicles (max 500)"}), false, close);
                }
                let mut seen = std::collections::HashSet::new();
                let mut clean: Vec<Value> = Vec::with_capacity(arr.len());
                for item in arr {
                    let Some(raw) = item.as_str() else {
                        return send_json(stream, 400, &json!({"error": "Invalid favorite vehicle entry"}), false, close);
                    };
                    let trimmed = raw.trim();
                    if trimmed.is_empty()
                        || trimmed.len() > 96
                        || !trimmed.chars().all(|c| c.is_ascii_alphanumeric() || matches!(c, '_' | '.' | ':' | '-'))
                    {
                        return send_json(stream, 400, &json!({"error": "Invalid favorite vehicle entry"}), false, close);
                    }
                    if seen.insert(trimmed.to_ascii_lowercase()) {
                        clean.push(Value::String(trimmed.to_string()));
                    }
                }
                changes.insert("favorite_vehicles".into(), Value::Array(clean));
            }
            if let Some(declined) = obj.get("declined_customization") {
                let valid = declined.as_array().is_some_and(|items| {
                    items.len() <= 5000
                        && items.iter().all(|v| {
                            v.as_str().is_some_and(|s| !s.is_empty() && s.len() <= 260 && !s.chars().any(char::is_control))
                        })
                });
                if !valid {
                    return send_json(stream, 400, &json!({"error": "Invalid declined_customization"}), false, close);
                }
                changes.insert("declined_customization".into(), declined.clone());
            }
            if let Some(sec) = obj.get("settings_section") {
                let Some(ss) = sec.as_str().filter(|s| valid_ui_tab(s)) else {
                    return send_json(stream, 400, &json!({"error": "Invalid settings section"}), false, close);
                };
                changes.insert("settings_section".into(), Value::String(ss.to_string()));
            }
            if let Some(d) = obj.get("dirty") {
                let Some(b) = d.as_bool() else {
                    return send_json(stream, 400, &json!({"error": "Invalid dirty flag"}), false, close);
                };
                state.has_unsaved_edits.store(b, Ordering::Release);
            }
            if !changes.is_empty() {
                update_gui_state(changes);
            }
            send_json(stream, 200, &json!({"ok": true}), false, close)
        }

        ("POST", "/api/actions/apply-core") => {
            let cfg_snap = load_canonical_config(&state.config_path).ok();
            if let Some(ref cfg) = cfg_snap {
                let paths = resolve_storage_paths(cfg, &state.data_root);
                let game_dir = cfg.get("game_dir").and_then(|v| v.as_str()).unwrap_or("");
                let st = get_unified_status(game_dir, &paths.out_dir, cfg, &state.app_root, false);
                let total = st["sync_plan"]["total_actions"].as_u64().unwrap_or(1);
                let force = payload.get("force").and_then(|v| v.as_bool()).unwrap_or(false);
                if total == 0 && !force {
                    record_applied(state, cfg);
                    return send_json(stream, 200, &json!({"ok": true, "already_synced": true}), false, close);
                }
            }
            let mut args = vec!["apply-core".to_string()];
            if let Some(b) = payload.get("apply_native").and_then(|v| v.as_bool()) {
                args.push(if b { "--apply-native" } else { "--no-apply-native" }.to_string());
            }
            let hook_state = state.clone();
            let hook_cfg = cfg_snap.clone();
            let notify_on = cfg_snap
                .as_ref()
                .map(|c| read_automation_prefs(c).2)
                .unwrap_or(true);
            if state.job_mgr.start_worker_job_with_hook(
                "Apply to game".to_string(),
                Some("apply".to_string()),
                state.config_path.clone(),
                args,
                Some(Arc::new(move |ok: bool, cancelled: bool, msg: &str| {
                    if ok {
                        if let Some(ref c) = hook_cfg {
                            record_applied(&hook_state, c);
                        }
                        emit_notification(&hook_state, "ok", "Apply finished", "Your changes are now in World of Tanks.", notify_on);
                    } else if !cancelled {
                        emit_notification(&hook_state, "err", "Apply failed", msg, notify_on);
                    }
                })),
            ) {
                send_json(stream, 202, &json!({"ok": true, "started": "apply"}), false, close)
            } else {
                send_json(stream, 409, &json!({"error": "Another job is already running"}), false, close)
            }
        }

        ("POST", "/api/accounts/sync") => {
            invalidate_garage_cache();
            let lock = config_io_lock().lock().unwrap_or_else(|e| e.into_inner());
            let cfg = match load_canonical_config(&state.config_path) {
                Ok(c) => c,
                Err(err) => return send_json(stream, 400, &json!({"error": err}), false, close),
            };
            let (mut summary, newly_seen) = accounts_payload(state, &cfg, true);
            let (auto_mode, policy, _notifs) = read_automation_prefs(&cfg);
            let mut auto_job = Value::Null;
            let mut updated_cfg = None;
            let mut added_keys = Vec::new();
            if !newly_seen.is_empty() && policy != "ask" {
                // The snapshot's account, which is not always the one selected in the app.
                let snapshot_id = summary["identity"]["account_id"]
                    .as_str()
                    .unwrap_or("")
                    .to_string();
                let choice = if policy == "enable" { "enable" } else { "skip" };
                if let Ok(ack) = acknowledge_account_discovery(
                    &state.data_root,
                    &snapshot_id,
                    choice,
                    Some(&newly_seen),
                    &cfg,
                    &state.config_path,
                ) {
                    updated_cfg = ack.updated_config;
                    if policy == "enable" {
                        added_keys = ack.added_tank_keys;
                    }
                    let cfg_for_sum = updated_cfg.as_ref().unwrap_or(&cfg);
                    summary = accounts_payload(state, cfg_for_sum, false).0;
                }
            }
            drop(lock);
            if !added_keys.is_empty() && auto_mode != "manual" {
                let target_cfg = updated_cfg.as_ref().unwrap_or(&cfg);
                auto_job = start_or_pause_delta_job(state, target_cfg, &auto_mode, added_keys, None);
            }
            send_json(
                stream,
                200,
                &json!({
                    "ok": true,
                    "accounts": summary,
                    "newly_seen": newly_seen,
                    "automation_job": auto_job,
                    "config": updated_cfg,
                    "revision": updated_cfg.as_ref().map(config_revision),
                }),
                gzip,
                close,
            )
        }

        ("POST", "/api/accounts/select") => {
            let aid = payload.get("account_id").and_then(|v| v.as_str()).unwrap_or("");
            if let Err(e) = select_active_account(&state.data_root, aid) {
                return send_json(stream, 400, &json!({"error": e}), false, close);
            }
            let cfg = match load_canonical_config(&state.config_path) {
                Ok(c) => c,
                Err(err) => return send_json(stream, 400, &json!({"error": err}), false, close),
            };
            let (summary, _) = accounts_payload(state, &cfg, false);
            // Switching accounts changes ownership view ONLY; never triggers a rebuild.
            send_json(stream, 200, &json!({"ok": true, "accounts": summary}), gzip, close)
        }

        ("POST", "/api/accounts/discovery") => {
            let (cfg, ack) = {
                let _lock = config_io_lock().lock().unwrap_or_else(|e| e.into_inner());
                let cfg = match load_canonical_config(&state.config_path) {
                    Ok(c) => c,
                    Err(err) => return send_json(stream, 400, &json!({"error": err}), false, close),
                };
                let aid = payload.get("account_id").and_then(|v| v.as_str()).unwrap_or("");
                let choice = payload.get("choice").and_then(|v| v.as_str()).unwrap_or("");
                let filter_dirs: Option<Vec<String>> = payload
                    .get("vehicle_dirs")
                    .and_then(|v| v.as_array())
                    .map(|arr| {
                        arr.iter()
                            .filter_map(|x| x.as_str().map(|s| s.to_string()))
                            .collect()
                    });
                let ack = match acknowledge_account_discovery(
                    &state.data_root,
                    aid,
                    choice,
                    filter_dirs.as_deref(),
                    &cfg,
                    &state.config_path,
                ) {
                    Ok(a) => a,
                    Err(e) => return send_json(stream, 400, &json!({"error": e}), false, close),
                };
                (cfg, ack)
            };
            let next_cfg = ack.updated_config.clone().unwrap_or_else(|| cfg.clone());
            let (auto_mode, _, _) = read_automation_prefs(&next_cfg);
            let mut auto_job = Value::Null;
            if ack.choice == "enable" && !ack.added_tank_keys.is_empty() && auto_mode != "manual" {
                auto_job = start_or_pause_delta_job(
                    state,
                    &next_cfg,
                    &auto_mode,
                    ack.added_tank_keys.clone(),
                    None,
                );
            }
            let (summary, _) = accounts_payload(state, &next_cfg, false);
            send_json(
                stream,
                200,
                &json!({
                    "ok": true,
                    "choice": ack.choice,
                    "added_tank_keys": ack.added_tank_keys,
                    "added_labels": ack.added_labels,
                    "accounts": summary,
                    "automation_job": auto_job,
                    "config": ack.updated_config,
                    "revision": ack.updated_config.as_ref().map(config_revision),
                }),
                gzip,
                close,
            )
        }

        ("POST", "/api/automation/run") => {
            let cfg = match load_canonical_config(&state.config_path) {
                Ok(c) => c,
                Err(err) => return send_json(stream, 400, &json!({"error": err}), false, close),
            };
            let keys: Vec<String> = payload
                .get("tank_keys")
                .and_then(|v| v.as_array())
                .map(|arr| {
                    arr.iter()
                        .filter_map(|v| v.as_str().map(|s| s.to_string()))
                        .collect()
                })
                .unwrap_or_default();
            let req_mode = payload
                .get("mode")
                .and_then(|v| v.as_str())
                .unwrap_or_else(|| {
                    match read_automation_prefs(&cfg).0.as_str() {
                        "auto" => "auto",
                        _ => "prepare",
                    }
                });
            let job = start_or_pause_delta_job(state, &cfg, req_mode, keys, None);
            send_json(stream, 200, &json!({"ok": true, "job": job, "automation": automation_payload(state, &cfg)}), gzip, close)
        }

        ("POST", "/api/automation/retry") => {
            let id = payload.get("id").and_then(|v| v.as_str()).unwrap_or("");
            let cfg = match load_canonical_config(&state.config_path) {
                Ok(c) => c,
                Err(err) => return send_json(stream, 400, &json!({"error": err}), false, close),
            };
            let auto_st = load_automation_state(&state.data_root);
            let found = auto_st["jobs"]
                .as_array()
                .and_then(|arr| arr.iter().find(|j| j.get("id").and_then(|v| v.as_str()) == Some(id)));
            let Some(job_val) = found else {
                return send_json(stream, 404, &json!({"error": "Background job not found."}), false, close);
            };
            let keys: Vec<String> = job_val["target_tanks"]
                .as_array()
                .map(|arr| {
                    arr.iter()
                        .filter_map(|v| v.as_str().map(|s| s.to_string()))
                        .collect()
                })
                .unwrap_or_default();
            let mode = job_val.get("mode").and_then(|v| v.as_str()).unwrap_or("prepare");
            let job = start_or_pause_delta_job(state, &cfg, mode, keys, Some(id.to_string()));
            send_json(stream, 200, &json!({"ok": true, "job": job, "automation": automation_payload(state, &cfg)}), gzip, close)
        }

        ("POST", "/api/automation/dismiss") => {
            let id = payload.get("id").and_then(|v| v.as_str()).unwrap_or("");
            let removed = dismiss_automation_job(&state.data_root, id);
            send_json(stream, 200, &json!({"ok": removed}), gzip, close)
        }

        ("POST", "/api/automation/notifications/read") => {
            if let Err(e) = mark_notifications_read(&state.data_root) {
                return send_json(stream, 400, &json!({"error": e}), false, close);
            }
            send_json(stream, 200, &json!({"ok": true}), false, close)
        }

        ("POST", "/api/actions/build") => {
            let target = payload
                .get("target")
                .and_then(|v| v.as_str())
                .unwrap_or("all")
                .trim()
                .to_string();
            if target.is_empty() || target.starts_with('-') {
                return send_json(stream, 400, &json!({"error": "Invalid build target"}), false, close);
            }
            let mut args = vec!["build".to_string(), "--target".to_string(), target.clone()];
            if let Some(m) = payload.get("mark").and_then(|v| v.as_bool()) {
                args.push(if m { "--mark" } else { "--no-mark" }.to_string());
            }
            let label = match target.as_str() {
                "all" => "Rebuild All".to_string(),
                "core" => "Graphics pack".to_string(),
                "camos" => "Camouflages".to_string(),
                "attachments" => "3D Attachments".to_string(),
                "replay_studio" => "Camera Studio".to_string(),
                other => format!("Build ({other})"),
            };
            if state.job_mgr.start_worker_job(
                label,
                Some(target.clone()),
                state.config_path.clone(),
                args,
            ) {
                send_json(stream, 202, &json!({"ok": true, "started": format!("build:{target}")}), false, close)
            } else {
                send_json(stream, 409, &json!({"error": "Another job is already running"}), false, close)
            }
        }

        ("POST", "/api/actions/verify") => {
            if state.job_mgr.start_worker_job(
                "Verify installation".to_string(),
                Some("verify".to_string()),
                state.config_path.clone(),
                vec!["verify".to_string()],
            ) {
                send_json(stream, 202, &json!({"ok": true, "started": "verify"}), false, close)
            } else {
                send_json(stream, 409, &json!({"error": "Another job is already running"}), false, close)
            }
        }

        ("POST", "/api/actions/cache-check") => {
            if state.job_mgr.start_worker_job(
                "Checking the texture cache".to_string(),
                Some("cache-check".to_string()),
                state.config_path.clone(),
                vec!["cache-check".to_string(), "--quarantine".to_string()],
            ) {
                send_json(stream, 202, &json!({"ok": true, "started": "cache-check"}), false, close)
            } else {
                send_json(stream, 409, &json!({"error": "Another job is already running"}), false, close)
            }
        }

        ("POST", "/api/actions/stock") => {
            let hook_state = state.clone();
            if state.job_mgr.start_worker_job_with_hook(
                "Removing everything".to_string(),
                Some("stock".to_string()),
                state.config_path.clone(),
                vec!["stock".to_string()],
                Some(Arc::new(move |ok: bool, _cancelled: bool, _msg: &str| {
                    if ok {
                        // Without a baseline, automatic install waits for the next Apply.
                        let _ = fs::remove_file(applied_config_path(&hook_state.data_root));
                    }
                })),
            ) {
                send_json(stream, 202, &json!({"ok": true, "started": "stock"}), false, close)
            } else {
                send_json(stream, 409, &json!({"error": "Another job is already running"}), false, close)
            }
        }

        ("POST", "/api/actions/cancel") => {
            if state.job_mgr.cancel() {
                send_json(stream, 200, &json!({"ok": true}), false, close)
            } else {
                send_json(stream, 409, &json!({"error": "There is no active job to cancel"}), false, close)
            }
        }

        ("POST", "/api/setup/run") => {
            let action = payload.get("action").and_then(|v| v.as_str()).unwrap_or("");
            if !matches!(action, "tools" | "directml" | "models" | "renderdoc") {
                return send_json(stream, 400, &json!({"error": "Unknown setup step"}), false, close);
            }
            if state.job_mgr.start_worker_job(
                match action {
                    "tools" => "Installing the texture converter",
                    "directml" => "Installing AI upscaling",
                    "models" => "Downloading the AI models",
                    _ => "Installing RenderDoc",
                }
                .to_string(),
                Some(format!("setup:{action}")),
                state.config_path.clone(),
                vec!["setup-run".to_string(), "--action".to_string(), action.to_string()],
            ) {
                // Setup changes installed runtimes/models, so invalidate cached probes.
                *state.compute_cache.lock().unwrap_or_else(|e| e.into_inner()) = None;
                *state.setup_runtime_cache.lock().unwrap_or_else(|e| e.into_inner()) = None;
                send_json(stream, 202, &json!({"ok": true}), false, close)
            } else {
                send_json(stream, 409, &json!({"error": "Another job is already running"}), false, close)
            }
        }

        ("POST", "/api/storage/migrate") => {
            let Some(paths_obj) = payload.get("paths") else {
                return send_json(stream, 400, &json!({"error": "paths object is required"}), false, close);
            };
            let move_files = payload.get("move_files").and_then(|v| v.as_bool()).unwrap_or(true);
            if !move_files {
                let _lock = config_io_lock().lock().unwrap_or_else(|e| e.into_inner());
                let current = match load_canonical_config(&state.config_path) {
                    Ok(c) => c,
                    Err(e) => return send_json(stream, 400, &json!({"error": e}), false, close),
                };
                let mut cfg_data = current.clone();
                if let Some(obj) = cfg_data.as_object_mut() {
                    obj.insert("paths".into(), paths_obj.clone());
                }
                if let Err(e) = validate_and_normalize_config(&mut cfg_data, &current) {
                    return send_json(stream, 400, &json!({"error": e}), false, close);
                }
                if let Err(e) = save_config_atomic(&state.config_path, &cfg_data) {
                    return send_json(stream, 400, &json!({"error": e}), false, close);
                }
                let saved = load_canonical_config(&state.config_path).unwrap_or(cfg_data);
                let rev = config_revision(&saved);
                return send_json(stream, 200, &json!({"ok": true, "config": saved, "revision": rev}), gzip, close);
            }
            let paths_json = serde_json::to_string(paths_obj).unwrap_or_else(|_| "{}".to_string());
            let args = vec![
                "migrate".to_string(),
                "--paths-json".to_string(),
                paths_json,
            ];
            if state.job_mgr.start_worker_job(
                "Moving your files".to_string(),
                Some("storage:migrate".to_string()),
                state.config_path.clone(),
                args,
            ) {
                send_json(stream, 202, &json!({"ok": true, "started": "storage:migrate"}), false, close)
            } else {
                send_json(stream, 409, &json!({"error": "Another job is already running"}), false, close)
            }
        }

        ("POST", "/api/replay-lab/launch") => {
            let cfg = match load_canonical_config(&state.config_path) {
                Ok(c) => c,
                Err(e) => return send_json(stream, 400, &json!({"error": e}), false, close),
            };
            let game_dir = cfg.get("game_dir").and_then(|v| v.as_str()).unwrap_or("");
            let replay_path = payload.get("replay_path").and_then(|v| v.as_str()).unwrap_or("").trim();
            if replay_path.is_empty() {
                return send_json(stream, 400, &json!({"error": "replay_path is required"}), false, close);
            }
            match launch_replay(game_dir, replay_path) {
                Ok(res) => send_json(stream, 200, &res, false, close),
                Err((code, msg)) => send_json(stream, code, &json!({"error": msg}), false, close),
            }
        }

        ("POST", "/api/replay-lab/browse-replay") => {
            let initial_dir = payload.get("initial_dir").and_then(|v| v.as_str()).unwrap_or("").trim();
            let chosen = state.callbacks.browse_replay(initial_dir);
            if chosen.is_empty() {
                send_json(stream, 200, &json!({"cancelled": true, "path": ""}), false, close)
            } else {
                let meta = parse_wotreplay_metadata(Path::new(&chosen));
                send_json(
                    stream,
                    200,
                    &json!({"cancelled": false, "path": chosen, "metadata": meta}),
                    false,
                    close,
                )
            }
        }

        ("POST", "/api/maintenance/clean-stale-versions") => {
            let cfg = match load_canonical_config(&state.config_path) {
                Ok(c) => c,
                Err(e) => return send_json(stream, 400, &json!({"error": e}), false, close),
            };
            let game_dir = cfg.get("game_dir").and_then(|v| v.as_str()).unwrap_or("");
            let requested = std::env::var_os("WOT_GIM_TEST_GAME_CLOSED").is_some();
            // cfg!(test): compiled out of every real build.
            if !cfg!(test) && !game_closed_override(requested, game_dir) && is_wot_running() {
                return send_json(
                    stream,
                    409,
                    &json!({"error": "Close World of Tanks first, then try again."}),
                    false,
                    close,
                );
            }
            if state.job_mgr.is_running() {
                return send_json(stream, 409, &json!({"error": "Another job is already running"}), false, close);
            }
            match clean_stale_version_packages(game_dir) {
                Ok(res) => send_json(stream, 200, &res, gzip, close),
                Err(err) => send_json(stream, 500, &json!({"error": err}), false, close),
            }
        }

        ("POST", "/api/maintenance/prune-unused-cache") => {
            if state.job_mgr.is_running() {
                return send_json(stream, 409, &json!({"error": "Another job is already running"}), false, close);
            }
            let result = run_worker_sync(&state.app_root, &state.config_path, &["prune-cache"]);
            invalidate_storage_usage_cache();
            match result {
                Ok(res) => send_json(stream, 200, &res["data"], gzip, close),
                Err(err) => send_error(stream, &err, close),
            }
        }

        ("POST", "/api/storage/tanks/clear") => {
            let tank_key = match payload.get("tank").and_then(|v| v.as_str()).map(str::trim).filter(|s| !s.is_empty()) {
                Some(k) => k,
                None => return send_json(stream, 400, &json!({"error": "tank is required"}), false, close),
            };
            if tank_key.starts_with('-') {
                return send_json(stream, 400, &json!({"error": "Invalid tank key"}), false, close);
            }
            if state.job_mgr.is_running() {
                return send_json(stream, 409, &json!({"error": "Another job is already running"}), false, close);
            }
            match run_worker_sync(
                &state.app_root,
                &state.config_path,
                &["clear-tank-cache", "--tank", tank_key],
            ) {
                Ok(res) => {
                    invalidate_storage_usage_cache();
                    send_json(stream, 200, &res["data"], gzip, close)
                }
                Err(err) => send_error(stream, &err, close),
            }
        }

        ("POST", "/api/diagnostics/export") => {
            // Pass only the outcome category, never worker messages or player data.
            let jobs = state.job_mgr.state();
            let result = if jobs["running"] == true {
                "running"
            } else if jobs["last_outcome"]["cancelled"] == true {
                "cancelled"
            } else {
                match jobs["last_outcome"]["ok"].as_bool() {
                    Some(true) => "succeeded",
                    Some(false) => "failed",
                    None => "unknown",
                }
            };
            match run_worker_sync(&state.app_root, &state.config_path, &["diagnostics-export", "--last-job", result]) {
                Ok(res) => send_json(stream, 200, &res["data"], gzip, close),
                Err(err) => send_error(stream, &err, close),
            }
        }

        ("POST", "/api/inspector") => {
            match run_worker_sync_with_stdin(
                &state.app_root,
                &state.config_path,
                &["inspector-action"],
                Some(&payload),
            ) {
                Ok(res) => send_json(stream, 200, &res["data"], gzip, close),
                Err(err) => send_error(stream, &err, close),
            }
        }

        ("POST", "/api/browse-folder") => {
            let initial_dir = payload.get("initial_dir").and_then(|v| v.as_str()).unwrap_or("").trim();
            let title = payload.get("title").and_then(|v| v.as_str()).unwrap_or("Select Folder").trim();
            let selected = state.callbacks.browse_folder(initial_dir, title);
            send_json(
                stream,
                200,
                &json!({"ok": true, "path": selected, "cancelled": selected.is_empty()}),
                false,
                close,
            )
        }

        ("POST", "/api/open-folder") => {
            let raw_folder = payload.get("path").and_then(|v| v.as_str()).unwrap_or("").trim();
            if raw_folder.is_empty() {
                return send_json(stream, 400, &json!({"error": "Folder path is required"}), false, close);
            }
            let expanded = expand_env_vars(raw_folder);
            let target = PathBuf::from(&expanded);
            if !target.is_dir() {
                return send_json(
                    stream,
                    400,
                    &json!({"error": format!("That folder doesn't exist yet: {}", target.display())}),
                    false,
                    close,
                );
            }
            let real_target = fs::canonicalize(&target).unwrap_or(target);
            if !is_allowed_open_folder(state, &real_target) {
                return send_json(
                    stream,
                    403,
                    &json!({"error": "That folder is outside WOT G.I.M and game directories"}),
                    false,
                    close,
                );
            }
            match open_folder_in_explorer(&real_target) {
                Ok(()) => send_json(stream, 200, &json!({"ok": true}), false, close),
                Err(err) => send_json(stream, 500, &json!({"error": format!("Could not open folder: {err}")}), false, close),
            }
        }

        ("POST", "/api/restart") => {
            if state.job_mgr.is_running() {
                return send_json(
                    stream,
                    409,
                    &json!({"error": "Wait for the running job to finish, or cancel it, before reloading"}),
                    false,
                    close,
                );
            }
            clear_all_pkg_caches();
            send_json(stream, 200, &json!({"ok": true, "reloaded": true}), false, close)
        }

        ("POST", "/api/shutdown") => {
            let ok = send_json(stream, 200, &json!({"ok": true}), false, true);
            let cb = state.callbacks.clone();
            let confirmed = payload.get("confirmed").and_then(Value::as_bool) == Some(true);
            thread::spawn(move || {
                if confirmed {
                    cb.quit_confirmed();
                } else {
                    cb.request_quit();
                }
            });
            ok
        }

        ("POST", "/api/window/tray") => {
            state.callbacks.hide_to_tray();
            send_json(stream, 200, &json!({"ok": true}), false, close)
        }

        _ => send_json(stream, 404, &json!({"error": "Not found"}), false, close),
    }
}

fn capture_folder_for_state(state: &ServerState) -> PathBuf {
    let cfg = load_canonical_config(&state.config_path).unwrap_or_else(|_| json!({}));
    let paths = resolve_storage_paths(&cfg, &state.data_root);
    let base = if !paths.storage_root.is_empty() {
        PathBuf::from(&paths.storage_root)
    } else {
        state.data_root.clone()
    };
    base.join("frame_captures")
}

fn inspector_status_native(state: &ServerState) -> Value {
    let cfg = load_canonical_config(&state.config_path).unwrap_or_else(|_| json!({}));
    let game_dir = cfg.get("game_dir").and_then(|v| v.as_str()).unwrap_or("");
    let cap_dir = capture_folder_for_state(state);
    let renderdoc_ready = renderdoc_ready(&state.app_root);

    let mut captures: Vec<(f64, Value)> = Vec::new();
    if let Ok(rd) = fs::read_dir(&cap_dir) {
        for entry in rd.flatten() {
            let p = entry.path();
            let is_rdc = p
                .extension()
                .and_then(|s| s.to_str())
                .map(|s| s.eq_ignore_ascii_case("rdc"))
                .unwrap_or(false);
            if !is_rdc || !p.is_file() {
                continue;
            }
            let Ok(meta) = fs::metadata(&p) else { continue };
            let saved = meta
                .modified()
                .ok()
                .and_then(|t| t.duration_since(std::time::UNIX_EPOCH).ok())
                .map(|d| d.as_secs_f64())
                .unwrap_or(0.0);
            let sidecar = p.with_extension("json");
            let about: Value = fs::read_to_string(&sidecar)
                .ok()
                .and_then(|raw| serde_json::from_str(&raw).ok())
                .filter(|v: &Value| v.is_object())
                .unwrap_or_else(|| json!({}));
            let name = p
                .file_name()
                .and_then(|s| s.to_str())
                .unwrap_or("")
                .to_string();
            captures.push((
                saved,
                json!({
                    "name": name,
                    "path": p.to_string_lossy(),
                    "bytes": meta.len(),
                    "saved": saved,
                    "replay": about.get("replay").and_then(|v| v.as_str()).unwrap_or(""),
                    "mods": about.get("mods").cloned().unwrap_or(Value::Null),
                }),
            ));
        }
    }
    captures.sort_by(|a, b| b.0.partial_cmp(&a.0).unwrap_or(std::cmp::Ordering::Equal));
    let captures_json: Vec<Value> = captures.into_iter().take(50).map(|(_, v)| v).collect();

    let mut capture_state = json!({"state": "off", "message": ""});
    if !game_dir.is_empty() {
        let ver = detect_client_paths(game_dir).version;
        let versioned = Path::new(game_dir)
            .join(".shadow-port")
            .join(&ver)
            .join("replay-capture.json");
        let manifest_ver = fs::read_to_string(state.app_root.join("client_manifest.json"))
            .ok()
            .and_then(|raw_m| serde_json::from_str::<Value>(&raw_m).ok())
            .and_then(|m| m.get("MOD_DIRECTORY").and_then(|v| v.as_str()).map(|s| s.to_string()))
            .unwrap_or_default();
        let manifest_versioned = Path::new(game_dir)
            .join(".shadow-port")
            .join(&manifest_ver)
            .join("replay-capture.json");
        let legacy = Path::new(game_dir)
            .join(".shadow-port")
            .join("replay-capture.json");
        let status_file = if versioned.is_file() {
            versioned
        } else if !manifest_ver.is_empty() && manifest_versioned.is_file() {
            manifest_versioned
        } else {
            legacy
        };
        if let Ok(raw) = fs::read_to_string(&status_file) {
            if let Ok(saved) = serde_json::from_str::<Value>(&raw) {
                if matches!(
                    saved.get("state").and_then(|v| v.as_str()),
                    Some("starting" | "ready" | "finished" | "error")
                ) {
                    capture_state = saved;
                }
            }
        }
    }

    let listed = list_and_enrich_replays(game_dir, 50, 0);
    let replays: Vec<Value> = listed
        .replays
        .into_iter()
        .filter(|r| r.valid)
        .map(|r| {
            let label = if r.map_display_name.is_empty() {
                r.filename.clone()
            } else {
                r.map_display_name
            };
            json!({"name": r.filename, "label": label})
        })
        .collect();

    json!({
        "available": renderdoc_ready,
        "renderdoc": renderdoc_ready,
        "replays": replays,
        "captures": captures_json,
        "capture": capture_state,
        "running": matches!(capture_state.get("state").and_then(|v| v.as_str()), Some("starting" | "ready")),
    })
}

fn decode_base64_simple(input: &str) -> Option<Vec<u8>> {
    let val = |b: u8| -> Option<u8> {
        match b {
            b'A'..=b'Z' => Some(b - b'A'),
            b'a'..=b'z' => Some(b - b'a' + 26),
            b'0'..=b'9' => Some(b - b'0' + 52),
            b'+' => Some(62),
            b'/' => Some(63),
            _ => None,
        }
    };
    let clean: Vec<u8> = input.bytes().filter(|b| !b.is_ascii_whitespace()).collect();
    if clean.len() % 4 != 0 {
        return None;
    }
    let mut out = Vec::with_capacity(clean.len() * 3 / 4);
    for chunk in clean.chunks_exact(4) {
        let a = val(chunk[0])?;
        let b = val(chunk[1])?;
        out.push((a << 2) | (b >> 4));
        if chunk[2] != b'=' {
            let c = val(chunk[2])?;
            out.push((b << 4) | (c >> 2));
            if chunk[3] != b'=' {
                let d = val(chunk[3])?;
                out.push((c << 6) | d);
            }
        }
    }
    Some(out)
}

/// Enforce the same allowed-roots boundary as `unified/web/handler.py:_is_allowed_open_folder`.
fn is_allowed_open_folder(state: &ServerState, real_target: &Path) -> bool {
    let target_key = normcase(&real_target.to_string_lossy());
    if target_key.is_empty() {
        return false;
    }
    let cfg = load_canonical_config(&state.config_path).unwrap_or_else(|_| json!({}));
    let paths = resolve_storage_paths(&cfg, &state.data_root);
    let mut roots: Vec<PathBuf> = vec![
        state.app_root.clone(),
        state.data_root.clone(),
        replay_lab_dir(),
        capture_folder_for_state(state),
    ];
    if let Some(gd) = cfg.get("game_dir").and_then(|v| v.as_str()) {
        if !gd.trim().is_empty() {
            roots.push(PathBuf::from(gd));
        }
    }
    for p in [
        &paths.storage_root,
        &paths.cache_dir,
        &paths.attachment_cache_dir,
        &paths.out_dir,
    ] {
        if !p.trim().is_empty() {
            roots.push(PathBuf::from(p));
        }
    }
    for root in roots {
        let canonical = fs::canonicalize(&root).unwrap_or(root);
        let rkey = normcase(&canonical.to_string_lossy());
        if rkey.is_empty() {
            continue;
        }
        if target_key == rkey || target_key.starts_with(&format!("{rkey}\\")) {
            return true;
        }
    }
    false
}

/// The upscaled PNG already cached for this texture ("Sharpened before").
fn find_cache_file<'a>(
    cached_pngs: &'a HashMap<String, String>,
    nation: &str,
    vehicle_dir: &str,
    rel_base: &str,
    tw: u32,
    th: u32,
) -> Option<&'a String> {
    // tank_packer.py tank_cache_path() names files by a hash of the package member.
    let suffix = format!("_{tw}x{th}.png");
    ["_hd.dds", ".dds"].iter().find_map(|ext| {
        let member = format!("vehicles/{nation}/{vehicle_dir}/{rel_base}{ext}").to_lowercase();
        let id = &hex_lower(&Sha256::digest(member.as_bytes()))[..16];
        cached_pngs
            .iter()
            .find(|(low, _)| low.starts_with(id) && low.ends_with(&suffix))
            .map(|(_, orig)| orig)
    })
}

/// Lets tests clean a scratch game folder while the real game runs.
/// It needs both the test variable and a game folder inside the temp directory, so a
/// real install cannot be cleaned while the game runs.
fn game_closed_override(requested: bool, game_dir: &str) -> bool {
    requested
        && matches!(
            (fs::canonicalize(game_dir), fs::canonicalize(std::env::temp_dir())),
            (Ok(dir), Ok(temp)) if dir.starts_with(&temp)
        )
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::{BufRead, BufReader, Read, Write};
    use std::net::TcpStream;

    #[test]
    fn lite_page_is_marked_and_named() {
        let page = include_str!("../../../../unified/gui_static/index.html");
        let lite = lite_index(page);
        assert!(!page.contains("data-edition"));
        assert!(!page.contains("WOT G.I.M Lite"), "the host adds Lite itself");
        assert!(lite.contains("<html data-edition=\"lite\" lang="));
        assert!(lite.contains("<title>WOT G.I.M Lite"));
    }

    #[test]
    fn lite_refuses_only_garage_and_upscaling_requests() {
        let none = Value::Null;
        for path in ["/api/garage", "/api/catalog", "/api/accounts/sync", "/api/automation", "/api/storage/tanks", "/api/storage/migrate"] {
            assert!(needs_full_edition(path, &none), "{path}");
        }
        for path in ["/api/bootstrap", "/api/config", "/api/actions/apply-core", "/api/actions/build", "/api/setup"] {
            assert!(!needs_full_edition(path, &none), "{path}");
        }
        assert!(needs_full_edition("/api/actions/build", &json!({"target": "camos"})));
        assert!(!needs_full_edition("/api/actions/build", &json!({"target": "core"})));
        assert!(needs_full_edition("/api/setup/run", &json!({"action": "directml"})));
        assert!(!needs_full_edition("/api/setup/run", &json!({"action": "renderdoc"})));
    }

    #[test]
    fn sharpened_before_matches_the_hash_named_cache_file() {
        // Name written by textures/scripts/tank_packer.py tank_cache_path().
        let member = "vehicles/german/G04_PzVI_Tiger_I/Tiger_I_AM_hd.dds";
        let id = hex_lower(&Sha256::digest(member.to_lowercase().as_bytes()))[..16].to_string();
        let name = format!("{id}_{}_realesrgan_2048x1024.png", "0".repeat(20));
        let cached = HashMap::from([(name.to_ascii_lowercase(), name.clone())]);
        let find = |rel: &str, tw| find_cache_file(&cached, "german", "G04_PzVI_Tiger_I", rel, tw, 1024);
        assert_eq!(find("Tiger_I_AM", 2048), Some(&name));
        assert_eq!(find("Tiger_I_AM", 4096), None);
        assert_eq!(find("Tiger_I_ANM", 2048), None);
    }

    #[test]
    fn game_closed_override_only_covers_scratch_folders() {
        let scratch = std::env::temp_dir().join(format!("wotgim-gc-{}", std::process::id()));
        fs::create_dir_all(&scratch).unwrap();
        let dir = scratch.to_string_lossy().to_string();
        let allowed = game_closed_override(true, &dir);
        let unrequested = game_closed_override(false, &dir);
        fs::remove_dir_all(&scratch).unwrap();
        assert!(allowed);
        assert!(!unrequested);
        assert!(!game_closed_override(true, env!("CARGO_MANIFEST_DIR")));
        assert!(!game_closed_override(true, ""));
    }

    #[test]
    fn quit_and_tray_requests_reach_the_host() {
        #[derive(Default)]
        struct Recorder {
            calls: std::sync::Mutex<Vec<&'static str>>,
        }
        impl HostCallbacks for Recorder {
            fn activate_window(&self) -> bool {
                true
            }
            fn request_quit(&self) {
                self.calls.lock().unwrap().push("ask");
            }
            fn quit_confirmed(&self) {
                self.calls.lock().unwrap().push("confirmed");
            }
            fn hide_to_tray(&self) {
                self.calls.lock().unwrap().push("tray");
            }
            fn browse_folder(&self, _: &str, _: &str) -> String {
                String::new()
            }
            fn browse_replay(&self, _: &str) -> String {
                String::new()
            }
        }
        let tmp = std::env::temp_dir().join(format!("wotgim-quit-{}", std::process::id()));
        fs::create_dir_all(&tmp).unwrap();
        let cfg_path = tmp.join("config.json");
        fs::write(&cfg_path, r#"{"game_dir":"","tanks":[]}"#).unwrap();
        let recorder = Arc::new(Recorder::default());
        let srv = LoopbackServer::start(18771, tmp.clone(), tmp.clone(), cfg_path, JobManager::new(tmp.clone()), recorder.clone()).unwrap();
        let port = srv.port;
        let session = http_roundtrip(port, &format!("GET /api/session HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n"));
        let token = serde_json::from_str::<Value>(session.split("\r\n\r\n").nth(1).unwrap()).unwrap()["token"].as_str().unwrap().to_string();
        let post = |path: &str, body: &str| {
            let reply = http_roundtrip(port, &format!(
                "POST {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nX-Session-Token: {token}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
                body.len()
            ));
            assert!(reply.starts_with("HTTP/1.1 200"), "{path}: {reply}");
        };
        let wait_for = |count: usize| {
            for _ in 0..50 {
                if recorder.calls.lock().unwrap().len() >= count {
                    break;
                }
                thread::sleep(Duration::from_millis(20));
            }
        };
        post("/api/shutdown", "{}");
        wait_for(1);
        post("/api/shutdown", r#"{"confirmed":true}"#);
        wait_for(2);
        post("/api/window/tray", "{}");
        wait_for(3);
        assert_eq!(*recorder.calls.lock().unwrap(), ["ask", "confirmed", "tray"]);
        srv.shutdown();
        let _ = fs::remove_dir_all(&tmp);
    }

    #[test]
    fn lite_apply_records_no_tanks_and_leaves_prepared_ones_waiting() {
        let tmp = std::env::temp_dir().join(format!("wotgim_applied_{}", std::process::id()));
        fs::create_dir_all(&tmp).unwrap();
        fs::write(
            tmp.join("automation_state.json"),
            r#"{"version": 1, "jobs": [{"id": "a", "status": "ready_to_apply"}], "notifications": []}"#,
        )
        .unwrap();
        let cfg = json!({"game_dir": "C:\\WoT", "tanks": [{"key": "a_tank"}], "shadows": {"cpu_opt": true}});
        let srv = LoopbackServer::start(
            18790,
            tmp.clone(),
            tmp.clone(),
            tmp.join("config.json"),
            JobManager::new(tmp.clone()),
            Arc::new(HeadlessCallbacks::new(Arc::new(AtomicBool::new(false)))),
        )
        .unwrap();
        let apply = || {
            record_applied(&srv.state, &cfg);
            let applied = load_applied_config(&tmp).unwrap();
            assert_eq!(applied["shadows"], cfg["shadows"]);
            let job = load_automation_state(&tmp)["jobs"][0]["status"].clone();
            (applied["tanks"].as_array().unwrap().len(), job)
        };
        fs::write(tmp.join("EDITION"), "lite").unwrap();
        let lite = apply();
        fs::remove_file(tmp.join("EDITION")).unwrap();
        let full = apply();
        srv.shutdown();
        let _ = fs::remove_dir_all(&tmp);
        assert_eq!(lite, (0, json!("ready_to_apply")));
        assert_eq!(full, (1, json!("done")));
    }

    #[test]
    fn gallery_webp_mime_type() {
        assert_eq!(mime_for_path(Path::new("gallery.webp")), "image/webp");
    }

    fn http_roundtrip(port: u16, raw_req: &str) -> String {
        let mut s = TcpStream::connect(("127.0.0.1", port)).unwrap();
        s.set_read_timeout(Some(Duration::from_secs(5))).unwrap();
        s.write_all(raw_req.as_bytes()).unwrap();
        let mut buf = String::new();
        let _ = s.read_to_string(&mut buf);
        buf
    }

    #[test]
    fn loopback_server_handles_bootstrap_config_patch_sse_and_activate() {
        let tmp = std::env::temp_dir().join(format!("wotgim_http_test_{}", std::process::id()));
        let _ = fs::remove_dir_all(&tmp);
        fs::create_dir_all(tmp.join("unified").join("gui_static")).unwrap();
        fs::write(
            tmp.join("unified").join("gui_static").join("index.html"),
            "<!doctype html><title>WOT G.I.M</title>",
        )
        .unwrap();
        let cfg_path = tmp.join("config.json");
        fs::write(
            &cfg_path,
            r#"{"game_dir":"","profile":"enthusiast","tanks":[],"shadows":{"dynamic_shadows":true,"cpu_opt":true}}"#,
        )
        .unwrap();

        let quit_flag = Arc::new(AtomicBool::new(false));
        let job_mgr = JobManager::new(tmp.clone());
        let srv = LoopbackServer::start(
            18742,
            tmp.clone(),
            tmp.clone(),
            cfg_path.clone(),
            job_mgr,
            Arc::new(HeadlessCallbacks::new(quit_flag.clone())),
        )
        .unwrap();
        let port = srv.port;

        // 1. Session token
        let sess_resp = http_roundtrip(
            port,
            &format!("GET /api/session HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n"),
        );
        assert!(sess_resp.starts_with("HTTP/1.1 200 OK"));
        assert!(sess_resp.contains("X-Frame-Options: DENY"));
        assert!(sess_resp.contains("Content-Security-Policy: frame-ancestors 'none'"));
        let sess_body: Value = serde_json::from_str(sess_resp.split("\r\n\r\n").nth(1).unwrap()).unwrap();
        let token = sess_body["token"].as_str().unwrap().to_string();
        assert!(!token.is_empty());

        // 2. Bootstrap schema parity
        let boot_resp = http_roundtrip(
            port,
            &format!("GET /api/bootstrap HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n"),
        );
        assert!(boot_resp.starts_with("HTTP/1.1 200 OK"));
        let boot: Value = serde_json::from_str(boot_resp.split("\r\n\r\n").nth(1).unwrap()).unwrap();
        for key in [
            "config",
            "revision",
            "status",
            "ui_state",
            "garage_summary",
            "game_running",
            "available_models",
            "fixed_models",
        ] {
            assert!(boot.get(key).is_some(), "missing bootstrap key {key}");
        }
        let rev = boot["revision"].as_str().unwrap().to_string();

        // 3. PATCH /api/config rejected without token (403)
        let unauth = http_roundtrip(
            port,
            &format!(
                "PATCH /api/config HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nContent-Type: application/json\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{{}}"
            ),
        );
        assert!(unauth.starts_with("HTTP/1.1 403"));

        // 4. PATCH /api/config succeeds with token
        let patch_body = serde_json::to_string(&json!({
            "base_revision": rev,
            "base": boot["config"],
            "patch": {"profile": "midrange"}
        }))
        .unwrap();
        let patched = http_roundtrip(
            port,
            &format!(
                "PATCH /api/config HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nX-Session-Token: {token}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{patch_body}",
                patch_body.len()
            ),
        );
        assert!(patched.starts_with("HTTP/1.1 200 OK"), "unexpected PATCH response: {patched}");
        let pjson: Value = serde_json::from_str(patched.split("\r\n\r\n").nth(1).unwrap()).unwrap();
        assert_eq!(pjson["config"]["profile"], "midrange");
        assert_ne!(pjson["revision"].as_str().unwrap(), rev);

        // 5. Desktop activate rejects browser Origin, accepts local launcher
        let bad_act = http_roundtrip(
            port,
            &format!(
                "POST {DESKTOP_ACTIVATE_PATH} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nOrigin: http://evil.example\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
            ),
        );
        assert!(bad_act.starts_with("HTTP/1.1 403"));
        assert!(send_desktop_activate(port));

        // 6. Static asset + ETag / 304
        let idx = http_roundtrip(
            port,
            &format!("GET / HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n"),
        );
        assert!(idx.starts_with("HTTP/1.1 200 OK"));
        let etag = idx
            .lines()
            .find_map(|l| l.strip_prefix("ETag: "))
            .unwrap()
            .trim();
        let not_mod = http_roundtrip(
            port,
            &format!("GET / HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nIf-None-Match: {etag}\r\nConnection: close\r\n\r\n"),
        );
        assert!(not_mod.starts_with("HTTP/1.1 304"));

        // 7. SSE initial state frame
        let mut sse = TcpStream::connect(("127.0.0.1", port)).unwrap();
        sse.set_read_timeout(Some(Duration::from_secs(3))).unwrap();
        sse.write_all(
            format!("GET /api/events HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n\r\n").as_bytes(),
        )
        .unwrap();
        let mut reader = BufReader::new(sse);
        let mut header_end = false;
        let mut got_event = false;
        for _ in 0..20 {
            let mut line = String::new();
            if reader.read_line(&mut line).unwrap_or(0) == 0 {
                break;
            }
            if line == "\r\n" {
                header_end = true;
            } else if header_end && line.starts_with("event: state") {
                got_event = true;
                break;
            }
        }
        assert!(got_event, "expected initial SSE event: state");

        // 8. Security: POST /api/open-folder rejects paths outside allowed roots (403)
        let outside = std::env::temp_dir();
        let open_body = serde_json::to_string(&json!({"path": outside.to_string_lossy()})).unwrap();
        let open_resp = http_roundtrip(
            port,
            &format!(
                "POST /api/open-folder HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nX-Session-Token: {token}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{open_body}",
                open_body.len()
            ),
        );
        assert!(open_resp.starts_with("HTTP/1.1 403"), "expected 403 for outside folder, got: {open_resp}");

        // 9. Diagnostics compute schema matches settings.js
        let diag_resp = http_roundtrip(
            port,
            &format!("GET /api/diagnostics HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n"),
        );
        assert!(diag_resp.starts_with("HTTP/1.1 200 OK"));
        let diag: Value = serde_json::from_str(diag_resp.split("\r\n\r\n").nth(1).unwrap()).unwrap();
        for key in ["hybrid", "e_cores", "total_cores", "directml"] {
            assert!(diag["compute"].get(key).is_some(), "missing compute.{key}");
        }

        // 10. Maintenance clean-stale-versions returns 200 with removed list
        let stale_resp = http_roundtrip(
            port,
            &format!(
                "POST /api/maintenance/clean-stale-versions HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nX-Session-Token: {token}\r\nContent-Type: application/json\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{{}}"
            ),
        );
        assert!(stale_resp.starts_with("HTTP/1.1 200"), "expected 200 for clean-stale-versions, got: {stale_resp}");
        let stale_body: Value = serde_json::from_str(stale_resp.split("\r\n\r\n").nth(1).unwrap()).unwrap();
        assert!(stale_body["removed"].is_array());

        // 12. GET /api/setup returns full UI schema (items, version, streaming_profile, data_dir)
        let setup_resp = http_roundtrip(
            port,
            &format!("GET /api/setup HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n"),
        );
        assert!(setup_resp.starts_with("HTTP/1.1 200 OK"));
        let setup_body: Value = serde_json::from_str(setup_resp.split("\r\n\r\n").nth(1).unwrap()).unwrap();
        assert!(setup_body["items"].is_array());
        assert!(setup_body["streaming_profile"].is_string());
        assert!(setup_body["data_dir"].is_string());
        assert!(setup_body["version"].is_string());

        // A normal session cannot list saved frames or read their thumbnails.
        for path in ["/api/inspector", "/api/inspector/picture?name=x.png"] {
            let resp = http_roundtrip(port, &format!(
                "GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n"));
            assert!(resp.starts_with("HTTP/1.1 404"));
        }

        // A static path must stay relative: an absolute one is refused before the disk or
        // network is touched, or a web page could make the app sign in to another computer.
        for path in ["/static///127.0.0.1/no-such-share/x.png", "/static/C:/x.js", "/static/C:x.js"] {
            let resp = http_roundtrip(port, &format!(
                "GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n"));
            assert!(resp.starts_with("HTTP/1.1 400"), "expected 400 for {path}, got: {resp}");
        }

        // 14. POST /api/actions/build rejects option-like targets
        let bad_build_body = r#"{"target":"--help"}"#;
        let bad_build_resp = http_roundtrip(
            port,
            &format!(
                "POST /api/actions/build HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nX-Session-Token: {token}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{bad_build_body}",
                bad_build_body.len()
            ),
        );
        assert!(bad_build_resp.starts_with("HTTP/1.1 400"), "expected 400 for flag target, got: {bad_build_resp}");

        // 15. POST /api/shutdown triggers HeadlessCallbacks quit flag
        let shut_resp = http_roundtrip(
            port,
            &format!(
                "POST /api/shutdown HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nX-Session-Token: {token}\r\nContent-Type: application/json\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{{}}"
            ),
        );
        assert!(shut_resp.starts_with("HTTP/1.1 200"));
        for _ in 0..20 {
            if quit_flag.load(Ordering::Acquire) {
                break;
            }
            thread::sleep(Duration::from_millis(20));
        }
        assert!(quit_flag.load(Ordering::Acquire), "expected shutdown to set quit_flag");

        srv.shutdown();
        let _ = fs::remove_dir_all(&tmp);
    }
}
