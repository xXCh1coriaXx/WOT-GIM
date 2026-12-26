//! On-demand Python child worker runner (`python -m unified.worker <cmd>`) + thread-safe
//! `JobManager` with SSE broadcast & `Last-Event-ID` replay. Python is spawned ONLY for
//! heavy tasks and exits cleanly when finished so idle Python RAM is 0 MB.

use crate::error::{AppError, AppResult, ErrorCode};
use serde_json::{json, Value};
use std::collections::VecDeque;
use std::io::{BufRead, BufReader, Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{mpsc, Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

const SSE_HISTORY_CAP: usize = 256;
const SYNC_WORKER_TIMEOUT: Duration = Duration::from_secs(60);
const CANCEL_GRACE_PERIOD: Duration = Duration::from_secs(15);
const SHUTDOWN_GRACE_PERIOD: Duration = Duration::from_secs(2);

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
    has_plan: bool,
    jobs: Vec<JobRecord>,
    last_outcome: Option<Value>,
    active_stdin: Option<ChildStdin>,
    active_child_pid: Option<u32>,
    cancel_requested: bool,
}

struct SseHub {
    next_seq: u64,
    history: VecDeque<(u64, String)>,
    listeners: Vec<(Arc<()>, mpsc::SyncSender<Option<String>>)>,
}

impl SseHub {
    fn new() -> Self {
        Self {
            next_seq: 1,
            history: VecDeque::with_capacity(SSE_HISTORY_CAP),
            listeners: Vec::new(),
        }
    }
}

// Disconnecting a tray window must free its queue even if no more jobs run.
pub struct Subscription<'a> {
    hub: &'a Mutex<SseHub>,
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
        if let Ok(mut hub) = self.hub.lock() {
            hub.listeners.retain(|(id, _)| !Arc::ptr_eq(id, &self.id));
        }
    }
}

#[derive(Clone)]
pub struct JobManager {
    inner: Arc<Mutex<InnerState>>,
    hub: Arc<Mutex<SseHub>>,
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
                has_plan: false,
                jobs: Vec::new(),
                last_outcome: None,
                active_stdin: None,
                active_child_pid: None,
                cancel_requested: false,
            })),
            hub: Arc::new(Mutex::new(SseHub::new())),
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

    pub fn tray_summary(&self) -> Option<String> {
        let g = self.inner.lock().ok()?;
        if !g.running {
            return None;
        }
        let job = g
            .jobs
            .iter()
            .find(|j| j.status == "running")
            .or_else(|| g.jobs.first())?;
        if job.percent > 0 {
            Some(format!("{} ({}%)", job.label, job.percent))
        } else {
            Some(format!("{}…", job.label))
        }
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
        self.subscribe_since(None)
    }

    pub fn subscribe_since(&self, last_id: Option<u64>) -> Subscription<'_> {
        let (tx, receiver) = mpsc::sync_channel(256);
        let id = Arc::new(());
        if let Ok(mut hub) = self.hub.lock() {
            if self.streams_closed.load(Ordering::Acquire) {
                let _ = tx.try_send(None);
            } else {
                if let Some(since) = last_id {
                    for (seq, frame) in &hub.history {
                        if *seq > since {
                            let _ = tx.try_send(Some(frame.clone()));
                        }
                    }
                }
                hub.listeners.push((id.clone(), tx));
            }
        }
        Subscription {
            hub: &self.hub,
            id,
            receiver,
        }
    }

    pub fn emit(&self, event: &str, payload: &Value) {
        if let Ok(mut hub) = self.hub.lock() {
            let seq = hub.next_seq;
            hub.next_seq += 1;
            let msg = format!("id: {seq}\nevent: {event}\ndata: {payload}\n\n");
            if hub.history.len() >= SSE_HISTORY_CAP {
                hub.history.pop_front();
            }
            hub.history.push_back((seq, msg.clone()));
            hub.listeners.retain(|(_, tx)| match tx.try_send(Some(msg.clone())) {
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
        if let Ok(mut hub) = self.hub.lock() {
            for (_, tx) in hub.listeners.drain(..) {
                let _ = tx.try_send(None);
            }
        }
    }

    pub fn close_admission(&self) {
        if let Ok(mut g) = self.inner.lock() {
            g.closing = true;
        }
        let _ = self.cancel_with_grace(SHUTDOWN_GRACE_PERIOD);
    }

    pub fn cancel(&self) -> bool {
        self.cancel_with_grace(CANCEL_GRACE_PERIOD)
    }

    fn cancel_with_grace(&self, grace: Duration) -> bool {
        let (snap, pid_to_watch) = {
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
            let snap = json!({
                "jobs": g.jobs.iter().map(JobRecord::to_json).collect::<Vec<_>>(),
                "revision": g.revision,
            });
            (snap, g.active_child_pid)
        };
        if let Some(pid) = pid_to_watch {
            let inner = self.inner.clone();
            thread::spawn(move || {
                thread::sleep(grace);
                let still_same = inner
                    .lock()
                    .map(|g| g.running && g.cancel_requested && g.active_child_pid == Some(pid))
                    .unwrap_or(false);
                if still_same {
                    kill_process_by_pid(pid);
                }
            });
        }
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
        self.start_worker_job_with_hook(label, target, config_path, worker_args, None)
    }

    pub fn start_worker_job_with_hook(
        &self,
        label: String,
        target: Option<String>,
        config_path: PathBuf,
        worker_args: Vec<String>,
        on_finish: Option<Arc<dyn Fn(bool, bool, &str) + Send + Sync>>,
    ) -> bool {
        let (job_id, queue_snap) = {
            let mut g = self.inner.lock().unwrap_or_else(|e| e.into_inner());
            if g.running || g.closing {
                return false;
            }
            g.running = true;
            g.cancel_requested = false;
            g.has_plan = false;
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
            let outcome = match std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
                mgr.run_worker_thread_result(job_id, label, config_path, worker_args)
            })) {
                Ok(res) => res,
                Err(_) => (false, false, "Worker thread panicked.".to_string()),
            };
            if let Some(hook) = on_finish {
                hook(outcome.0, outcome.1, &outcome.2);
            }
        });
        true
    }

    fn apply_plan_event(&self, ev: &Value) {
        let Some(arr) = ev.get("jobs").and_then(|v| v.as_array()) else {
            return;
        };
        if arr.is_empty() {
            return;
        }
        let snap = {
            let mut g = self.inner.lock().unwrap_or_else(|e| e.into_inner());
            let mut next_jobs = Vec::with_capacity(arr.len());
            for item in arr {
                let id = item.get("id").and_then(|v| v.as_u64()).unwrap_or_else(|| {
                    g.next_id += 1;
                    g.next_id
                });
                let label = item
                    .get("label")
                    .and_then(|v| v.as_str())
                    .unwrap_or("Task")
                    .to_string();
                let target = item
                    .get("target")
                    .and_then(|v| v.as_str())
                    .map(|s| s.to_string());
                let status = item
                    .get("status")
                    .and_then(|v| v.as_str())
                    .unwrap_or("queued")
                    .to_string();
                let percent = item.get("percent").and_then(|v| v.as_i64()).unwrap_or(0);
                let detail = item
                    .get("detail")
                    .and_then(|v| v.as_str())
                    .unwrap_or("Queued")
                    .to_string();
                let tank = item
                    .get("tank")
                    .and_then(|v| v.as_str())
                    .map(|s| s.to_string());
                next_jobs.push(JobRecord {
                    id,
                    label,
                    target,
                    status,
                    percent,
                    detail,
                    tank,
                });
            }
            g.has_plan = true;
            g.jobs = next_jobs;
            g.revision += 1;
            json!({
                "jobs": g.jobs.iter().map(JobRecord::to_json).collect::<Vec<_>>(),
                "revision": g.revision,
            })
        };
        self.emit("queue", &snap);
    }

    fn apply_subjob_event(&self, ev: &Value) {
        let sub_id = ev.get("id").and_then(|v| v.as_u64());
        let sub_target = ev.get("target").and_then(|v| v.as_str());
        let status = ev.get("status").and_then(|v| v.as_str()).unwrap_or("running");
        let detail = ev.get("detail").and_then(|v| v.as_str()).unwrap_or("");
        let percent = ev.get("percent").and_then(|v| v.as_i64());

        let snap = {
            let mut g = self.inner.lock().unwrap_or_else(|e| e.into_inner());
            let found = g.jobs.iter_mut().find(|j| {
                sub_id.map(|id| j.id == id).unwrap_or(false)
                    || (sub_id.is_none()
                        && sub_target.is_some()
                        && j.target.as_deref() == sub_target)
            });
            if let Some(job) = found {
                job.status = status.to_string();
                if !detail.is_empty() {
                    job.detail = detail.to_string();
                }
                if let Some(p) = percent {
                    job.percent = p.clamp(0, 100);
                } else if status == "done" {
                    job.percent = 100;
                }
            }
            g.revision += 1;
            json!({
                "jobs": g.jobs.iter().map(JobRecord::to_json).collect::<Vec<_>>(),
                "revision": g.revision,
            })
        };
        self.emit("queue", &snap);
    }

    fn run_worker_thread_result(
        &self,
        job_id: u64,
        label: String,
        config_path: PathBuf,
        worker_args: Vec<String>,
    ) -> (bool, bool, String) {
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
                return (false, false, format!("Could not start Python worker ({python}): {err}"));
            }
        };

        let child_pid = child.id();
        let stdin = child.stdin.take();
        {
            let mut g = self.inner.lock().unwrap_or_else(|e| e.into_inner());
            g.active_stdin = stdin;
            g.active_child_pid = Some(child_pid);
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
        let mut final_error: Option<(String, bool, Option<String>)> = None;

        if let Some(out_pipe) = child.stdout.take() {
            let reader = BufReader::new(out_pipe);
            for line in reader.lines().map_while(Result::ok) {
                let trimmed = line.trim();
                if trimmed.is_empty() {
                    continue;
                }
                match serde_json::from_str::<Value>(trimmed) {
                    Ok(ev) => match ev.get("event").and_then(|v| v.as_str()) {
                        Some("plan") => self.apply_plan_event(&ev),
                        Some("subjob") => self.apply_subjob_event(&ev),
                        Some("progress") => {
                            let pct = ev
                                .get("percent")
                                .and_then(|v| v.as_i64())
                                .unwrap_or(0)
                                .clamp(0, 100);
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
                            let ev_job_id = ev.get("job_id").and_then(|v| v.as_u64());
                            let (prog_ev, snap) = {
                                let mut g = self.inner.lock().unwrap_or_else(|e| e.into_inner());
                                let mut job_target = ev
                                    .get("target")
                                    .and_then(|v| v.as_str())
                                    .map(|s| s.to_string());
                                let idx = ev_job_id
                                    .and_then(|id| g.jobs.iter().position(|j| j.id == id))
                                    .or_else(|| {
                                        if g.has_plan {
                                            None
                                        } else {
                                            g.jobs.iter().position(|j| j.id == job_id)
                                        }
                                    })
                                    .or_else(|| {
                                        job_target.as_deref().and_then(|t| {
                                            g.jobs.iter().position(|j| j.target.as_deref() == Some(t))
                                        })
                                    })
                                    .or_else(|| g.jobs.iter().position(|j| j.status == "running"));
                                let matched_id = if let Some(job) = idx.and_then(|i| g.jobs.get_mut(i)) {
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
                                    job.id
                                } else {
                                    ev_job_id.unwrap_or(job_id)
                                };
                                g.revision += 1;
                                let rev = g.revision;
                                let prog = json!({
                                    "job_id": matched_id,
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
                            let code = ev.get("code").and_then(|v| v.as_str()).map(str::to_string);
                            final_error = Some((msg, cancelled, code));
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

        if let Ok(mut g) = self.inner.lock() {
            g.active_stdin = None;
            g.active_child_pid = None;
        }

        if let Some((err_msg, cancelled, code)) = final_error {
            // The code stays in the outcome so the window can suggest a next step.
            let detail = code.map(|c| json!({ "code": c }));
            self.finish_job(job_id, false, cancelled, &err_msg, detail);
            (false, cancelled, err_msg)
        } else if exit_code == 2 {
            let msg = "Cancelled".to_string();
            self.finish_job(job_id, false, true, &msg, None);
            (false, true, msg)
        } else if exit_code != 0 {
            let msg = format!("{label} exited with code {exit_code}");
            self.finish_job(job_id, false, false, &msg, None);
            (false, false, msg)
        } else if let Some(res) = final_result {
            let ok = res.get("ok").and_then(|v| v.as_bool()).unwrap_or(true);
            let msg = res
                .get("message")
                .and_then(|v| v.as_str())
                .unwrap_or(&label)
                .to_string();
            self.finish_job(job_id, ok, false, &msg, Some(res));
            (ok, false, msg)
        } else {
            let msg = format!("{label} exited without a result");
            self.finish_job(job_id, false, false, &msg, None);
            (false, false, msg)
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
        crate::status::invalidate_storage_usage_cache();
        let mut outcome_map = serde_json::Map::new();
        if let Some(Value::Object(res_obj)) = result_payload {
            for (k, v) in res_obj {
                if k != "event" && k != "v" {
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
            let has_plan = g.has_plan;
            for job in g.jobs.iter_mut() {
                let should_update = if has_plan {
                    job.status == "running"
                } else {
                    job.id == job_id
                };
                if should_update {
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
                }
                if !has_plan && job.id == job_id {
                    job_target = job.target.clone();
                    job_label = job.label.clone();
                }
            }
            if job_label.is_empty() {
                if let Some(first) = g.jobs.first() {
                    job_target = first.target.clone();
                    job_label = first.label.clone();
                }
            }
            g.running = false;
            g.active_stdin = None;
            g.active_child_pid = None;
            g.revision += 1;
            let rev = g.revision;
            outcome_map.insert("revision".into(), Value::from(rev));
            if let Some(ref t) = job_target {
                outcome_map
                    .entry("target".to_string())
                    .or_insert_with(|| Value::String(t.clone()));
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

fn kill_process_by_pid(pid: u32) {
    #[cfg(windows)]
    {
        use windows_sys::Win32::Foundation::CloseHandle;
        use windows_sys::Win32::System::Threading::{
            OpenProcess, TerminateProcess, PROCESS_TERMINATE,
        };
        unsafe {
            let handle = OpenProcess(PROCESS_TERMINATE, 0, pid);
            if !handle.is_null() {
                let _ = TerminateProcess(handle, 2);
                CloseHandle(handle);
            }
        }
    }
    #[cfg(not(windows))]
    {
        let _ = pid;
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

/// Run a short-lived synchronous `python -m unified.worker <args...>` command with optional
/// JSON on stdin and return the parsed `result` JSON event (or structured `AppError`).
pub fn run_worker_sync_with_stdin(
    app_root: &Path,
    config_path: &Path,
    args: &[&str],
    stdin_payload: Option<&Value>,
) -> AppResult<Value> {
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
        .stdin(if stdin_payload.is_some() {
            Stdio::piped()
        } else {
            Stdio::null()
        })
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());

    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        cmd.creation_flags(CREATE_NO_WINDOW);
    }

    run_command_with_timeout(cmd, stdin_payload, SYNC_WORKER_TIMEOUT)
}

fn kill_process_tree(child: &mut Child) {
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        let _ = Command::new("taskkill")
            .args(["/PID", &child.id().to_string(), "/T", "/F"])
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .creation_flags(CREATE_NO_WINDOW)
            .status();
    }
    let _ = child.kill();
    let _ = child.wait();
}

fn run_command_with_timeout(
    mut cmd: Command,
    stdin_payload: Option<&Value>,
    timeout: Duration,
) -> AppResult<Value> {
    let mut child = cmd
        .spawn()
        .map_err(|e| AppError::worker(format!("Failed to launch worker: {e}")))?;

    let mut stdout_pipe = child.stdout.take();
    let mut stderr_pipe = child.stderr.take();
    // Write stdin on a dedicated thread so large payloads cannot deadlock stdout/stderr pipes.
    let stdin_handle = stdin_payload.and_then(|payload| {
        let mut stdin = child.stdin.take()?;
        let bytes = serde_json::to_vec(payload).unwrap_or_else(|_| b"{}".to_vec());
        Some(thread::spawn(move || {
            let _ = stdin.write_all(&bytes);
        }))
    });
    let stdout_handle = thread::spawn(move || {
        let mut buf = Vec::new();
        if let Some(ref mut out) = stdout_pipe {
            let _ = out.read_to_end(&mut buf);
        }
        buf
    });
    let stderr_handle = thread::spawn(move || {
        let mut buf = Vec::new();
        if let Some(ref mut err) = stderr_pipe {
            let _ = err.read_to_end(&mut buf);
        }
        buf
    });

    let deadline = Instant::now() + timeout;
    let status = loop {
        match child.try_wait() {
            Ok(Some(st)) => break st,
            Ok(None) if Instant::now() < deadline => thread::sleep(Duration::from_millis(25)),
            Ok(None) => {
                // Kill entire process tree and reap; detach pipe threads as a final safeguard.
                kill_process_tree(&mut child);
                drop(stdout_handle);
                drop(stderr_handle);
                drop(stdin_handle);
                return Err(AppError::worker(format!(
                    "Worker timed out after {}s",
                    timeout.as_secs()
                )));
            }
            Err(e) => {
                kill_process_tree(&mut child);
                drop(stdout_handle);
                drop(stderr_handle);
                drop(stdin_handle);
                return Err(AppError::worker(format!("Worker wait failed: {e}")));
            }
        }
    };

    if let Some(h) = stdin_handle {
        let _ = h.join();
    }
    let stdout_bytes = stdout_handle.join().unwrap_or_default();
    let stderr_bytes = stderr_handle.join().unwrap_or_default();

    let stdout = String::from_utf8_lossy(&stdout_bytes);
    let stderr = String::from_utf8_lossy(&stderr_bytes);
    let mut last_result: Option<Value> = None;
    let mut last_error: Option<AppError> = None;
    for line in stdout.lines() {
        let trimmed = line.trim();
        if trimmed.is_empty() {
            continue;
        }
        if let Ok(ev) = serde_json::from_str::<Value>(trimmed) {
            match ev.get("event").and_then(|v| v.as_str()) {
                Some("result") => last_result = Some(ev),
                Some("error") => {
                    let msg = ev
                        .get("message")
                        .and_then(|v| v.as_str())
                        .unwrap_or("Worker failed")
                        .to_string();
                    let code = ev
                        .get("code")
                        .and_then(|v| v.as_str())
                        .map(ErrorCode::from_wire)
                        .unwrap_or(ErrorCode::WorkerError);
                    let mut err = AppError::new(code, msg);
                    if let Some(details) = ev.get("details") {
                        err = err.with_details(details.clone());
                    }
                    last_error = Some(err);
                }
                _ => {}
            }
        }
    }
    if let Some(err) = last_error {
        return Err(err);
    }
    if status.success() {
        return last_result.ok_or_else(|| AppError::worker("Worker exited without a result"));
    }
    Err(AppError::worker(format!(
        "Worker exited with status {:?}: {}",
        status.code(),
        stderr.trim()
    )))
}

pub fn run_worker_sync(app_root: &Path, config_path: &Path, args: &[&str]) -> AppResult<Value> {
    run_worker_sync_with_stdin(app_root, config_path, args, None)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn worker_fixture(case: &str, body: &str) -> PathBuf {
        let root = std::env::temp_dir().join(format!(
            "wotgim_worker_{case}_{}_{}", std::process::id(),
            std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_nanos()
        ));
        std::fs::create_dir(&root).unwrap();
        let package = root.join("unified");
        std::fs::create_dir(&package).unwrap();
        std::fs::write(package.join("__init__.py"), "").unwrap();
        std::fs::write(package.join("worker.py"), body).unwrap();
        root
    }

    #[test]
    fn sync_worker_rejects_late_failure() {
        for (case, tail) in [
            ("exit", "raise SystemExit(7)"),
            ("error", r#"print('{"event":"error","message":"write failed"}')"#),
        ] {
            let body = format!("print('{{\"event\":\"result\",\"ok\":true}}')\n{tail}");
            let root = worker_fixture(case, &body);
            let result = run_worker_sync(&root, &root.join("config.json"), &[]);
            std::fs::remove_dir_all(&root).unwrap();
            let err = result.unwrap_err();
            if case == "error" {
                assert_eq!(err.message, "write failed");
            } else {
                assert!(err.message.contains('7'));
            }
        }
    }

    #[test]
    fn background_worker_needs_clean_exit_and_result() {
        for (case, script, success, cancelled) in [
            ("good", r#"print('{"event":"result","ok":true}')"#, true, false),
            ("empty", "print('incomplete')", false, false),
            ("crash", r#"print('{"event":"result","ok":true}');raise SystemExit(7)"#, false, false),
            ("cancel", r#"print('{"event":"result","ok":true}');raise SystemExit(2)"#, false, true),
        ] {
            let root = worker_fixture(case, script);
            let mgr = JobManager::new(root.clone());
            let outcome = mgr.run_worker_thread_result(1, case.into(), root.join("config.json"), vec![]);
            std::fs::remove_dir_all(&root).unwrap();
            assert_eq!((outcome.0, outcome.1), (success, cancelled), "{case}");
            assert_eq!(mgr.state()["last_outcome"]["ok"], success);
        }
    }

    #[test]
    fn sync_worker_kills_on_timeout_and_avoids_stdin_deadlock() {
        let mut py = find_python_executable(Path::new("."));
        if py == "python" {
            let repo_root = Path::new(env!("CARGO_MANIFEST_DIR"))
                .join("..")
                .join("..")
                .join("..");
            py = find_python_executable(&repo_root);
        }
        let mut sleep_cmd = Command::new(&py);
        sleep_cmd
            .args(["-c", "import time; time.sleep(30)"])
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        let start = Instant::now();
        let err = run_command_with_timeout(sleep_cmd, None, Duration::from_millis(300)).unwrap_err();
        assert!(err.message.contains("timed out"), "unexpected error: {}", err.message);
        assert!(start.elapsed() < Duration::from_secs(5), "timeout took too long: {:?}", start.elapsed());

        let big = json!({"blob": "x".repeat(200_000)});
        let mut echo_cmd = Command::new(&py);
        echo_cmd
            .args(["-c", "import json, sys; print(json.dumps({'event':'result','len':len(sys.stdin.read())}))"])
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        let res = run_command_with_timeout(echo_cmd, Some(&big), Duration::from_secs(5)).unwrap();
        assert!(res["len"].as_u64().unwrap() > 200_000);
    }

    #[test]
    fn idle_disconnect_removes_only_its_queue() {
        let mgr = JobManager::new(PathBuf::from("."));
        let live = mgr.subscribe();
        for _ in 0..20 {
            drop(mgr.subscribe());
        }
        assert_eq!(mgr.hub.lock().unwrap().listeners.len(), 1);
        mgr.close_streams();
        assert_eq!(live.recv().unwrap(), None);
        assert_eq!(mgr.subscribe().recv().unwrap(), None);
    }

    #[test]
    fn job_manager_initial_state_and_sse_replay() {
        let mgr = JobManager::new(PathBuf::from("."));
        assert!(!mgr.is_running());
        let st = mgr.state();
        assert_eq!(st["running"], false);
        assert_eq!(st["revision"], 0);

        let rx = mgr.subscribe();
        mgr.emit("log", &json!({"line": "hello", "level": "info"}));
        mgr.emit("log", &json!({"line": "world", "level": "info"}));
        let msg1 = rx.recv().unwrap().unwrap();
        assert!(msg1.starts_with("id: 1\nevent: log\n"));
        assert!(msg1.contains("hello"));

        let replayed = mgr.subscribe_since(Some(1));
        let missed = replayed.recv().unwrap().unwrap();
        assert!(missed.starts_with("id: 2\nevent: log\n"));
        assert!(missed.contains("world"));
    }

    #[test]
    fn plan_and_subjob_events_update_jobs_list() {
        let mgr = JobManager::new(PathBuf::from("."));
        mgr.apply_plan_event(&json!({
            "jobs": [
                {"id": 1, "label": "Core", "target": "core", "status": "queued"},
                {"id": 2, "label": "Tank A", "target": "tank_a", "status": "queued"}
            ]
        }));
        let st = mgr.state();
        assert_eq!(st["jobs"].as_array().unwrap().len(), 2);
        mgr.apply_subjob_event(&json!({"id": 2, "status": "done", "detail": "Built"}));
        let st2 = mgr.state();
        assert_eq!(st2["jobs"][1]["status"], "done");
        assert_eq!(st2["jobs"][1]["percent"], 100);
    }

    #[test]
    fn finish_job_does_not_overwrite_completed_subjob_on_id_collision() {
        let mgr = JobManager::new(PathBuf::from("."));
        mgr.apply_plan_event(&json!({
            "jobs": [
                {"id": 1, "label": "Core", "target": "core", "status": "queued"},
                {"id": 2, "label": "Pz Kpfw 55", "target": "pz_kpfw_55", "status": "queued"},
                {"id": 3, "label": "SFAC 105", "target": "sfac_105", "status": "queued"},
                {"id": 4, "label": "Camos", "target": "camos", "status": "queued"}
            ]
        }));
        mgr.apply_subjob_event(&json!({"id": 1, "status": "done", "detail": "Done"}));
        mgr.apply_subjob_event(&json!({"id": 2, "status": "done", "detail": "Done"}));
        mgr.apply_subjob_event(&json!({"id": 3, "status": "running", "detail": "Running..."}));

        // Parent job_id=2 collides with subjob id=2 ("Pz Kpfw 55", already done).
        mgr.finish_job(
            2,
            false,
            false,
            "Apply to game exited with code -1073741819",
            None,
        );
        let st = mgr.state();
        let jobs = st["jobs"].as_array().unwrap();
        assert_eq!(jobs[0]["status"], "done");
        assert_eq!(jobs[1]["status"], "done");
        assert_eq!(jobs[1]["detail"], "Done");
        assert_eq!(jobs[2]["status"], "error");
        assert_eq!(
            jobs[2]["detail"],
            "Apply to game exited with code -1073741819"
        );
        assert_eq!(jobs[3]["status"], "queued");
    }

    #[test]
    fn finish_job_updates_single_planned_subjob_and_unplanned_job() {
        let mgr = JobManager::new(PathBuf::from("."));
        mgr.apply_plan_event(&json!({
            "jobs": [
                {"id": 1, "label": "Camos", "target": "camos", "status": "running"}
            ]
        }));
        mgr.finish_job(5, false, false, "crashed", None);
        let st = mgr.state();
        assert_eq!(st["jobs"][0]["status"], "error");
        assert_eq!(st["jobs"][0]["detail"], "crashed");

        // Unplanned single job: has_plan is false and job id matches parent job_id.
        let mgr2 = JobManager::new(PathBuf::from("."));
        {
            let mut g = mgr2.inner.lock().unwrap();
            g.running = true;
            g.has_plan = false;
            g.jobs = vec![JobRecord {
                id: 5,
                label: "Verify".to_string(),
                target: Some("verify".to_string()),
                status: "running".to_string(),
                percent: 0,
                detail: "Running...".to_string(),
                tank: None,
            }];
        }
        mgr2.finish_job(5, false, false, "failed", None);
        let st2 = mgr2.state();
        assert_eq!(st2["jobs"][0]["status"], "error");
        assert_eq!(st2["jobs"][0]["detail"], "failed");
    }
}
