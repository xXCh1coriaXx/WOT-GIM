//! The one recording that can run at a time. The window and the command line both use this.
use crate::{record, replay::{self, Cancel, Places}};
use serde_json::{Value, json};
use std::{fs, path::{Path, PathBuf}, sync::{Arc, Mutex, MutexGuard}, thread, time::Instant};

pub const MAX_RUNS: u64 = 10;

#[derive(Clone)]
pub enum End {
    Done,
    Cancelled,
    Failed(String),
}

#[derive(Clone)]
pub struct Job {
    id: u64,
    pub label: String,
    pub run: u64,
    pub runs: u64,
    pub step: String,
    /// When this run started.
    pub since: Instant,
    cancel: Cancel,
    pub reports: Vec<PathBuf>,
    /// Runs that can't be compared, and why.
    unusable: Vec<String>,
    pub end: Option<End>,
}

struct Inner {
    places: Places,
    /// Only the window can set this, so commands can't play a file nobody picked.
    replay: Option<PathBuf>,
    job: Option<Job>,
    changed: Box<dyn Fn() + Send>,
}

#[derive(Clone)]
pub struct Jobs(Arc<Mutex<Inner>>);

fn settings(places: &Places) -> PathBuf {
    places.runs_dir.join("window.json")
}

impl Jobs {
    pub fn new(places: Places) -> Self {
        let saved = fs::read(settings(&places)).ok().and_then(|b| serde_json::from_slice::<Value>(&b).ok());
        let replay = saved.and_then(|s| s["replay"].as_str().map(PathBuf::from)).filter(|r| r.is_file());
        Jobs(Arc::new(Mutex::new(Inner { places, replay, job: None, changed: Box::new(|| {}) })))
    }

    fn inner(&self) -> MutexGuard<'_, Inner> {
        self.0.lock().unwrap_or_else(|e| e.into_inner())
    }

    /// Called from other threads whenever there is something new to show.
    pub fn on_change(&self, changed: impl Fn() + Send + 'static) {
        self.inner().changed = Box::new(changed);
    }

    pub fn places(&self) -> Places {
        self.inner().places.clone()
    }

    pub fn replay(&self) -> Option<PathBuf> {
        self.inner().replay.clone()
    }

    pub fn pick_replay(&self, file: &Path) -> crate::Result<()> {
        replay::input::read_replay(file)?;
        let mut inner = self.inner();
        inner.replay = Some(file.into());
        fs::create_dir_all(&inner.places.runs_dir)?;
        fs::write(settings(&inner.places), json!({"replay": file}).to_string())?;
        Ok(())
    }

    #[cfg(test)]
    pub fn set_replay_for_test(&self, file: &Path) {
        self.inner().replay = Some(file.into());
    }

    pub fn job(&self) -> Option<Job> {
        self.inner().job.clone()
    }

    pub fn is_recording(&self) -> bool {
        self.inner().job.as_ref().is_some_and(|j| j.end.is_none())
    }

    pub fn cancel(&self) -> bool {
        match &self.inner().job {
            Some(job) if job.end.is_none() => job.cancel.cancel(),
            _ => return false,
        }
        true
    }

    /// Starts recording in the background. Returns the job's number.
    pub fn start(&self, label: &str, runs: u64, keep_trace: bool) -> Result<u64, String> {
        record::check_label(label)?;
        if !(1..=MAX_RUNS).contains(&runs) {
            return Err(format!("The number of runs must be from 1 to {MAX_RUNS}."));
        }
        let mut inner = self.inner();
        if inner.job.as_ref().is_some_and(|j| j.end.is_none()) {
            return Err("A recording is already going.".into());
        }
        let replay = inner.replay.clone().ok_or("No replay is picked yet. Pick one in the WoT Perf window.")?;
        let id = inner.job.as_ref().map_or(1, |j| j.id + 1);
        let cancel = Cancel::default();
        inner.job = Some(Job {
            id, label: label.into(), run: 1, runs, step: "Starting".into(), since: Instant::now(), cancel: cancel.clone(),
            reports: Vec::new(), unusable: Vec::new(), end: None,
        });
        let options = record::Options { replay, label: label.into(), keep_trace, places: inner.places.clone() };
        drop(inner);
        let jobs = self.clone();
        thread::spawn(move || {
            // A panic must not leave a job that never ends.
            let end = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| jobs.work(&options, runs, &cancel)))
                .unwrap_or_else(|_| End::Failed("WoT Perf had an internal error during the recording.".into()));
            jobs.update(|job| job.end = Some(end));
        });
        Ok(id)
    }

    fn update(&self, change: impl FnOnce(&mut Job)) {
        let mut inner = self.inner();
        if let Some(job) = &mut inner.job {
            change(job);
        }
        (inner.changed)();
    }

    fn work(&self, options: &record::Options, runs: u64, cancel: &Cancel) -> End {
        for run in 1..=runs {
            self.update(|job| (job.run, job.since) = (run, Instant::now()));
            match record::record(options, cancel, &|step| self.update(|job| job.step = step.into())) {
                Ok((folder, problems)) => self.update(|job| {
                    if !problems.is_empty() {
                        job.unusable.push(format!("{}: {}", folder.file_name().unwrap_or_default().to_string_lossy(), problems.join(" ")));
                    }
                    job.reports.push(folder.join("report.md"));
                }),
                Err(error) => {
                    let cancelled = error.downcast_ref::<replay::Error>().is_some_and(|e| e.kind == replay::Kind::Cancelled && e.mods_changed.is_empty());
                    return if cancelled { End::Cancelled } else { End::Failed(error.to_string()) };
                }
            }
            if cancel.is_cancelled() {
                return End::Cancelled; // during the analysis: that run is complete, but no more follow
            }
        }
        End::Done
    }

    /// For the command line.
    pub fn status(&self) -> Value {
        let inner = self.inner();
        let replay = inner.replay.as_ref().and_then(|r| r.file_name()).map(|n| n.to_string_lossy());
        let Some(job) = &inner.job else {
            return json!({"state": "idle", "replay": replay, "game_dir": inner.places.game_dir, "runs_dir": inner.places.runs_dir});
        };
        let (state, error) = match &job.end {
            None => ("recording", None),
            Some(End::Done) => ("done", None),
            Some(End::Cancelled) => ("cancelled", None),
            Some(End::Failed(error)) => ("failed", Some(error)),
        };
        json!({
            "state": state, "job": job.id, "label": job.label, "run": job.run, "runs": job.runs, "step": job.step,
            "seconds": if job.end.is_none() { json!(job.since.elapsed().as_secs()) } else { Value::Null },
            "reports": job.reports, "unusable_runs": job.unusable, "error": error, "replay": replay,
            "game_dir": inner.places.game_dir, "runs_dir": inner.places.runs_dir,
        })
    }

    /// Answers a request from the command line. Anything else than these three is refused.
    pub fn answer(&self, request: &Value) -> Value {
        match request["command"].as_str() {
            Some("status") => self.status(),
            Some("cancel") => json!({"cancelled": self.cancel()}),
            Some("record") => {
                let runs = request["runs"].as_u64().unwrap_or(1);
                match self.start(request["label"].as_str().unwrap_or(""), runs, request["keep_trace"] == true) {
                    Ok(id) => json!({"job": id}),
                    Err(error) => json!({"error": error}),
                }
            }
            _ => json!({"error": "Unknown command"}),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn refuses_what_it_should() {
        let root = std::env::temp_dir().join("wotperf-test-jobs");
        let _ = fs::remove_dir_all(&root);
        fs::create_dir_all(&root).unwrap();
        let places = Places { game_dir: root.join("game"), preferences: root.join("p.xml"), runs_dir: root.join("runs") };
        let jobs = Jobs::new(places.clone());
        let error = |request: Value| jobs.answer(&request)["error"].as_str().unwrap_or("").to_string();
        assert!(error(json!({"command": "record", "label": "x"})).contains("No replay is picked"));
        assert!(error(json!({"command": "record", "label": r"..\x"})).contains("label"));
        assert!(error(json!({"command": "record", "label": "x", "runs": 99})).contains("runs"));
        assert_eq!(error(json!({"command": "record", "label": "x", "replay": "C:\\a.wotreplay"})), "No replay is picked yet. Pick one in the WoT Perf window.");
        assert_eq!(error(json!({"command": "delete"})), "Unknown command");
        assert_eq!(jobs.answer(&json!({"command": "cancel"}))["cancelled"], false);
        assert_eq!(jobs.status()["state"], "idle");
        fs::write(root.join("no.wotreplay"), b"not a replay").unwrap();
        assert!(jobs.pick_replay(&root.join("no.wotreplay")).is_err());
        assert!(Jobs::new(places).replay().is_none());
        fs::remove_dir_all(&root).unwrap();
    }
}
