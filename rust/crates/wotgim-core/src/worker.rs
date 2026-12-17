//! On-demand Python child worker runner (`python -m unified.worker <cmd>`) + thread-safe
//! `JobManager` with SSE broadcast. Python is spawned ONLY for heavy tasks (`apply-core`,
//! `build`, `verify`, `stock`, `setup-run`, `migrate`, `fsr-replay`, `probe-compute`) and
//! exits cleanly when finished so idle Python RAM is literally 0 MB.

use serde_json::{json, Value};
use std::io::{BufRead, BufReader, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{mpsc, Arc, Mutex};
use std::thread;

#[derive(Debug, Clone)]
pub struct JobRecord {
    pub id: u64,
    pub label: String,
    pub target: Option<String>,
    pub status: String,
    pub percent: i64,
    pub detail: String,
    pub tank: Option<String>,
}

impl JobRecord {
    pub fn to_json(&self) -> Value {
        json!({
            "id": self.id,
            "label": self.label,
            "target": self.target,
            "status": self.status,
            "percent": self.percent,
            "detail": self.detail,
            "tank": self.tank,
        })
    }
}

struct InnerState {
    running: bool,
    closing: bool,
    next_id: u64,
    revision: u64,
    jobs: Vec<JobRecord>,
    last_outcome: Option<Value>,
    active_stdin: Option<ChildStdin>,
    cancel_requested: bool,
}

type Listeners = Mutex<Vec<(Arc<()>, mpsc::SyncSender<Option<String>>)>>;

// Disconnecting a tray window must free its queue even if no more jobs run.
pub struct Subscription<'a> {
    listeners: &'a Listeners,
    id: Arc<()>,
    receiver: mpsc::Receiver<Option<String>>,
}

impl std::ops::Deref for Subscription<'_> {
    type Target = mpsc::Receiver<Option<String>>;
    fn deref(&self) -> &Self::Target {
        &self.receiver
    }
}

impl Drop for Subscription<'_> {
    fn drop(&mut self) {
        if let Ok(mut listeners) = self.listeners.lock() {
            listeners.retain(|(id, _)| !Arc::ptr_eq(id, &self.id));
        }
    }
}

#[derive(Clone)]
pub struct JobManager {
    inner: Arc<Mutex<InnerState>>,
    subscribers: Arc<Listeners>,
    streams_closed: Arc<AtomicBool>,
    app_root: PathBuf,
}

impl JobManager {
    pub fn new(app_root: PathBuf) -> Self {
        Self {
            inner: Arc::new(Mutex::new(InnerState {
                running: false,
                closing: false,
                next_id: 1,
                revision: 0,
                jobs: Vec::new(),
                last_outcome: None,
                active_stdin: None,
                cancel_requested: false,
            })),
            subscribers: Arc::new(Mutex::new(Vec::new())),
            streams_closed: Arc::new(AtomicBool::new(false)),
            app_root,
        }
    }

    pub fn app_root(&self) -> &Path {
        &self.app_root
    }

    pub fn is_running(&self) -> bool {
        self.inner.lock().map(|g| g.running).unwrap_or(false)
    }

    pub fn state(&self) -> Value {
        let g = self.inner.lock().unwrap_or_else(|e| e.into_inner());
        json!({
            "jobs": g.jobs.iter().map(JobRecord::to_json).collect::<Vec<_>>(),
            "running": g.running,
            "last_outcome": g.last_outcome,
            "revision": g.revision,
        })
    }

    pub fn subscribe(&self) -> Subscription<'_> {
        let (tx, receiver) = mpsc::sync_channel(256);
        let id = Arc::new(());
        if let Ok(mut subs) = self.subscribers.lock() {
            if self.streams_closed.load(Ordering::Acquire) {
                let _ = tx.try_send(None);
            } else {
                subs.push((id.clone(), tx));
            }
        }
        Subscription { listeners: &self.subscribers, id, receiver }
    }

    pub fn emit(&self, event: &str, payload: &Value) {
        let msg = format!("event: {event}\ndata: {payload}\n\n");
        if let Ok(mut subs) = self.subscribers.lock() {
            subs.retain(|(_, tx)| match tx.try_send(Some(msg.clone())) {
                Ok(()) => true,
                Err(mpsc::TrySendError::Full(_)) => {
                    let _ = tx.try_send(None);
                    false
                }
                Err(mpsc::TrySendError::Disconnected(_)) => false,
            });
        }
    }

    pub fn close_streams(&self) {
        self.streams_closed.store(true, Ordering::Release);
        if let Ok(mut subs) = self.subscribers.lock() {
            for (_, tx) in subs.drain(..) {
                let _ = tx.try_send(None);
            }
        }
    }

    pub fn close_admission(&self) {
        if let Ok(mut g) = self.inner.lock() {
            g.closing = true;
        }
        let _ = self.cancel();
    }

    pub fn cancel(&self) -> bool {
        let snap = {
            let mut g = self.inner.lock().unwrap_or_else(|e| e.into_inner());
            if !g.running {
                return false;
            }
            g.cancel_requested = true;
            if let Some(ref mut stdin) = g.active_stdin {
                let _ = writeln!(stdin, r#"{{"cmd":"cancel"}}"#);
                let _ = stdin.flush();
            }
            g.revision += 1;
            json!({
                "jobs": g.jobs.iter().map(JobRecord::to_json).collect::<Vec<_>>(),
                "revision": g.revision,
            })
        };
        self.emit(
            "log",
            &json!({"line": "[CANCEL] Cancellation requested...", "level": "warn"}),
        );
        self.emit("queue", &snap);
        true
    }

    /// Spawn `python -m unified.worker --config <cfg> <args...>` asynchronously and stream
    /// JSON-lines events to all SSE subscribers. Returns `false` if another job is running.
    pub fn start_worker_job(
        &self,
        label: String,
        target: Option<String>,
        config_path: PathBuf,
        worker_args: Vec<String>,
    ) -> bool {
        let (job_id, queue_snap) = {
            let mut g = self.inner.lock().unwrap_or_else(|e| e.into_inner());
            if g.running || g.closing {
                return false;
            }
            g.running = true;
            g.cancel_requested = false;
            g.last_outcome = None;
            let id = g.next_id;
            g.next_id += 1;
            g.jobs = vec![JobRecord {
                id,
                label: label.clone(),
                target: target.clone(),
                status: "running".to_string(),
                percent: 0,
                detail: "Starting worker...".to_string(),
                tank: None,
            }];
            g.revision += 1;
            let snap = json!({
                "jobs": g.jobs.iter().map(JobRecord::to_json).collect::<Vec<_>>(),
                "revision": g.revision,
            });
            (id, snap)
        };

        self.emit("queue", &queue_snap);
        let mgr = self.clone();
        thread::spawn(move || {
            mgr.run_worker_thread(job_id, label, config_path, worker_args);
        });
        true
    }

    fn run_worker_thread(
        &self,
        job_id: u64,
        label: String,
        config_path: PathBuf,
        worker_args: Vec<String>,
    ) {
        let python = find_python_executable(&self.app_root);
        let mut cmd = Command::new(&python);
        cmd.arg("-u")
            .arg("-m")
            .arg("unified.worker")
            .arg("--config")
            .arg(&config_path)
            .args(&worker_args)
            .current_dir(&self.app_root)
            .env("PYTHONUNBUFFERED", "1")
            .env("PYTHONIOENCODING", "utf-8")
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());

        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            const CREATE_NO_WINDOW: u32 = 0x0800_0000;
            cmd.creation_flags(CREATE_NO_WINDOW);
        }

        let mut child: Child = match cmd.spawn() {
            Ok(c) => c,
            Err(err) => {
                self.finish_job(
                    job_id,
                    false,
                    false,
                    &format!("Could not start Python worker ({python}): {err}"),
                    None,
                );
                return;
            }
        };

        let stdin = child.stdin.take();
        {
            let mut g = self.inner.lock().unwrap_or_else(|e| e.into_inner());
            g.active_stdin = stdin;
            if g.cancel_requested {
                if let Some(ref mut s) = g.active_stdin {
                    let _ = writeln!(s, r#"{{"cmd":"cancel"}}"#);
                    let _ = s.flush();
                }
            }
        }

        // Drain stderr on a helper thread so pipes never deadlock.
        let stderr_mgr = self.clone();
        let stderr_handle = child.stderr.take().map(|err_pipe| {
            thread::spawn(move || {
                let reader = BufReader::new(err_pipe);
                for line in reader.lines().map_while(Result::ok) {
                    let trimmed = line.trim_end();
                    if !trimmed.is_empty() {
                        stderr_mgr.emit("log", &json!({"line": trimmed, "level": "warn"}));
                    }
                }
            })
        });

        let mut final_result: Option<Value> = None;
        let mut final_error: Option<(String, bool)> = None;

        if let Some(out_pipe) = child.stdout.take() {
            let reader = BufReader::new(out_pipe);
            for line in reader.lines().map_while(Result::ok) {
                let trimmed = line.trim();
                if trimmed.is_empty() {
                    continue;
                }
                match serde_json::from_str::<Value>(trimmed) {
                    Ok(ev) => match ev.get("event").and_then(|v| v.as_str()) {
                        Some("progress") => {
                            let pct = ev.get("percent").and_then(|v| v.as_i64()).unwrap_or(0).clamp(0, 100);
                            let msg = ev
                                .get("message")
                                .and_then(|v| v.as_str())
                                .filter(|s| !s.is_empty())
                                .unwrap_or(&label)
                                .to_string();
                            let tank = ev
                                .get("tank")
                                .and_then(|v| v.as_str())
                                .map(|s| s.to_string());
                            let current = ev.get("current").and_then(|v| v.as_i64()).unwrap_or(0);
                            let total = ev.get("total").and_then(|v| v.as_i64()).unwrap_or(0);
                            let stage = ev
                                .get("stage")
                                .and_then(|v| v.as_str())
                                .filter(|s| !s.is_empty())
                                .unwrap_or(&label)
                                .to_string();
                            let (prog_ev, snap) = {
                                let mut g = self.inner.lock().unwrap_or_else(|e| e.into_inner());
                                let mut job_target = ev
                                    .get("target")
                                    .and_then(|v| v.as_str())
                                    .map(|s| s.to_string());
                                if let Some(job) = g.jobs.iter_mut().find(|j| j.id == job_id) {
                                    job.percent = pct;
                                    if !msg.is_empty() {
                                        job.detail = msg.clone();
                                    }
                                    if tank.is_some() {
                                        job.tank = tank.clone();
                                    }
                                    if job_target.is_none() {
                                        job_target = job.target.clone();
                                    }
                                }
                                g.revision += 1;
                                let rev = g.revision;
                                let prog = json!({
                                    "job_id": job_id,
                                    "revision": rev,
                                    "target": job_target,
                                    "current": current,
                                    "total": total,
                                    "percent": pct,
                                    "tank": tank,
                                    "stage": stage,
                                    "label": msg,
                                    "message": msg,
                                });
                                let snap = json!({
                                    "jobs": g.jobs.iter().map(JobRecord::to_json).collect::<Vec<_>>(),
                                    "revision": rev,
                                });
                                (prog, snap)
                            };
                            self.emit("progress", &prog_ev);
                            self.emit("queue", &snap);
                        }
                        Some("log") => {
                            self.emit("log", &ev);
                        }
                        Some("result") => {
                            final_result = Some(ev);
                        }
                        Some("error") => {
                            let msg = ev
                                .get("message")
                                .and_then(|v| v.as_str())
                                .unwrap_or("Worker failed")
                                .to_string();
                            let cancelled = ev
                                .get("cancelled")
                                .and_then(|v| v.as_bool())
                                .unwrap_or(false)
                                || ev.get("code").and_then(|v| v.as_str()) == Some("cancelled");
                            final_error = Some((msg, cancelled));
                        }
                        _ => {
                            self.emit("log", &json!({"line": trimmed, "level": "info"}));
                        }
                    },
                    Err(_) => {
                        self.emit("log", &json!({"line": trimmed, "level": "info"}));
                    }
                }
            }
        }

        if let Some(h) = stderr_handle {
            let _ = h.join();
        }
        let status = child.wait().ok();
        let exit_code = status.and_then(|s| s.code()).unwrap_or(1);

        // Drop active stdin handle cleanly
        if let Ok(mut g) = self.inner.lock() {
            g.active_stdin = None;
        }

        if let Some((err_msg, cancelled)) = final_error {
            self.finish_job(job_id, false, cancelled, &err_msg, None);
        } else if let Some(res) = final_result {
            let ok = res.get("ok").and_then(|v| v.as_bool()).unwrap_or(exit_code == 0);
            let msg = res
                .get("message")
                .and_then(|v| v.as_str())
                .unwrap_or(&label)
                .to_string();
            self.finish_job(job_id, ok, false, &msg, Some(res));
        } else if exit_code == 2 {
            self.finish_job(job_id, false, true, "Cancelled", None);
        } else if exit_code == 0 {
            self.finish_job(job_id, true, false, &format!("{label} finished"), None);
        } else {
            self.finish_job(
                job_id,
                false,
                false,
                &format!("{label} exited with code {exit_code}"),
                None,
            );
        }
    }

    fn finish_job(
        &self,
        job_id: u64,
        ok: bool,
        cancelled: bool,
        message: &str,
        result_payload: Option<Value>,
    ) {
        let mut outcome_map = serde_json::Map::new();
        if let Some(Value::Object(res_obj)) = result_payload {
            for (k, v) in res_obj {
                if k != "event" {
                    outcome_map.insert(k, v);
                }
            }
        }
        outcome_map.insert("ok".into(), Value::Bool(ok));
        outcome_map.insert("cancelled".into(), Value::Bool(cancelled));
        outcome_map.insert("message".into(), Value::String(message.to_string()));

        let (snap, job_done_ev, outcome) = {
            let mut g = self.inner.lock().unwrap_or_else(|e| e.into_inner());
            let mut job_target: Option<String> = None;
            let mut job_label = String::new();
            if let Some(job) = g.jobs.iter_mut().find(|j| j.id == job_id) {
                job.status = if cancelled {
                    "cancelled".to_string()
                } else if ok {
                    "done".to_string()
                } else {
                    "error".to_string()
                };
                if ok {
                    job.percent = 100;
                }
                job.detail = message.to_string();
                job_target = job.target.clone();
                job_label = job.label.clone();
            }
            g.running = false;
            g.active_stdin = None;
            g.revision += 1;
            let rev = g.revision;
            outcome_map.insert("revision".into(), Value::from(rev));
            if let Some(ref t) = job_target {
                outcome_map.entry("target".to_string()).or_insert_with(|| Value::String(t.clone()));
            }
            let outcome = Value::Object(outcome_map);
            g.last_outcome = Some(outcome.clone());
            let snap = json!({
                "jobs": g.jobs.iter().map(JobRecord::to_json).collect::<Vec<_>>(),
                "revision": rev,
            });
            let job_done = json!({
                "job_id": job_id,
                "label": job_label,
                "target": job_target,
                "ok": ok,
                "cancelled": cancelled,
                "message": message,
                "revision": rev,
            });
            (snap, job_done, outcome)
        };
        self.emit("queue", &snap);
        self.emit("job_done", &job_done_ev);
        self.emit("done", &outcome);
    }
}

/// Find the best Python executable (bundled venv/runtime first, then PATH `python`).
pub fn find_python_executable(app_root: &Path) -> String {
    if let Ok(env_py) = std::env::var("WOT_GIM_PYTHON") {
        if !env_py.trim().is_empty() {
            return env_py;
        }
    }
    let candidates = [
        app_root.join("python").join("python.exe"),
        app_root.join(".venv").join("Scripts").join("python.exe"),
        app_root.join("venv").join("Scripts").join("python.exe"),
    ];
    for c in candidates {
        if c.is_file() {
            return c.to_string_lossy().to_string();
        }
    }
    "python".to_string()
}

/// Run a short-lived synchronous `python -m unified.worker <args...>` command and return the
/// parsed `result` JSON event (Python exits immediately after).
pub fn run_worker_sync(app_root: &Path, config_path: &Path, args: &[&str]) -> Result<Value, String> {
    let python = find_python_executable(app_root);
    let mut cmd = Command::new(&python);
    cmd.arg("-u")
        .arg("-m")
        .arg("unified.worker")
        .arg("--config")
        .arg(config_path)
        .args(args)
        .current_dir(app_root)
        .env("PYTHONIOENCODING", "utf-8")
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());

    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        cmd.creation_flags(CREATE_NO_WINDOW);
    }

    let output = cmd.output().map_err(|e| format!("Failed to launch worker: {e}"))?;
    let stdout = String::from_utf8_lossy(&output.stdout);
    let mut last_result: Option<Value> = None;
    let mut last_error: Option<String> = None;
    for line in stdout.lines() {
        let trimmed = line.trim();
        if trimmed.is_empty() {
            continue;
        }
        if let Ok(ev) = serde_json::from_str::<Value>(trimmed) {
            match ev.get("event").and_then(|v| v.as_str()) {
                Some("result") => last_result = Some(ev),
                Some("error") => {
                    last_error = ev
                        .get("message")
                        .and_then(|v| v.as_str())
                        .map(|s| s.to_string());
                }
                _ => {}
            }
        }
    }
    if let Some(res) = last_result {
        return Ok(res);
    }
    if let Some(err) = last_error {
        return Err(err);
    }
    Err(format!(
        "Worker exited with status {:?}: {}",
        output.status.code(),
        String::from_utf8_lossy(&output.stderr).trim()
    ))
}

/// Run a short-lived Python snippet on demand with a JSON object on stdin and a single JSON
/// object on stdout, exiting immediately so Python uses 0 MB RAM when idle.
pub fn run_python_json_helper(
    app_root: &Path,
    py_code: &str,
    stdin_payload: &Value,
) -> Result<(u16, Value), String> {
    let python = find_python_executable(app_root);
    let mut cmd = Command::new(&python);
    cmd.arg("-c")
        .arg(py_code)
        .current_dir(app_root)
        .env("PYTHONIOENCODING", "utf-8")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());

    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        cmd.creation_flags(CREATE_NO_WINDOW);
    }

    let mut child = cmd
        .spawn()
        .map_err(|e| format!("Failed to launch Python helper ({python}): {e}"))?;
    if let Some(mut stdin) = child.stdin.take() {
        let bytes = serde_json::to_vec(stdin_payload).unwrap_or_else(|_| b"{}".to_vec());
        let _ = stdin.write_all(&bytes);
    }
    let output = child
        .wait_with_output()
        .map_err(|e| format!("Python helper failed: {e}"))?;
    let stdout = String::from_utf8_lossy(&output.stdout);
    for line in stdout.lines().rev() {
        let trimmed = line.trim();
        if trimmed.is_empty() {
            continue;
        }
        if let Ok(parsed) = serde_json::from_str::<Value>(trimmed) {
            let status = parsed
                .get("_status")
                .and_then(|v| v.as_u64())
                .map(|n| n as u16)
                .unwrap_or(if output.status.success() { 200 } else { 500 });
            let body = parsed.get("_body").cloned().unwrap_or(parsed);
            return Ok((status, body));
        }
    }
    Err(format!(
        "Python helper returned no JSON (exit {:?}): {}",
        output.status.code(),
        String::from_utf8_lossy(&output.stderr).trim()
    ))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn idle_disconnect_removes_only_its_queue() {
        let mgr = JobManager::new(PathBuf::from("."));
        let live = mgr.subscribe();
        for _ in 0..20 {
            drop(mgr.subscribe());
        }
        assert_eq!(mgr.subscribers.lock().unwrap().len(), 1);
        mgr.close_streams();
        assert_eq!(live.recv().unwrap(), None);
        assert_eq!(mgr.subscribe().recv().unwrap(), None);
    }

    #[test]
    fn job_manager_initial_state_and_sse_broadcast() {
        let mgr = JobManager::new(PathBuf::from("."));
        assert!(!mgr.is_running());
        let st = mgr.state();
        assert_eq!(st["running"], false);
        assert_eq!(st["revision"], 0);

        let rx = mgr.subscribe();
        mgr.emit("log", &json!({"line": "hello", "level": "info"}));
        let msg = rx.recv().unwrap().unwrap();
        assert!(msg.starts_with("event: log\n"));
        assert!(msg.contains("hello"));
    }
}
