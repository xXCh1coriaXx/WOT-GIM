//! Plays a replay while recording it: frame times all the time, and three deep traces.
use crate::{Result, analyze, etw, frames, replay::{self, Cancel, Event, win}, report, setup, symbols::Symbols};
use serde_json::json;
use std::{fs, io, path::{Path, PathBuf}, sync::{Arc, atomic::{AtomicBool, Ordering}}, thread::{self, JoinHandle}, time::Duration};

const TRACE_SECONDS: f64 = 20.0;
/// The end of a replay isn't normal play any more.
const DROP_LAST_SECONDS: f64 = 5.0;
/// Starting and saving a trace also costs time, so this much around each trace is left out of the frame times.
const MARGIN_SECONDS: f64 = 1.0;
/// Below this the numbers don't describe normal play.
const MIN_IN_FRONT: f64 = 0.98;

pub struct Options {
    pub replay: PathBuf,
    pub label: String,
    pub keep_trace: bool,
    pub places: replay::Places,
}

/// When the deep traces start, in seconds after the battle started: near the start, the middle and the end.
/// The same replay always gives the same moments.
fn plan(duration: Option<f64>) -> Vec<f64> {
    let usable = duration.unwrap_or(150.0) - DROP_LAST_SECONDS;
    let count = (usable / (2.0 * TRACE_SECONDS)).floor().clamp(0.0, 3.0);
    (0..count as u32).map(|i| (f64::from(i) + 0.5) / count * usable - TRACE_SECONDS / 2.0).collect()
}

struct Deep {
    file: PathBuf,
    start: i64,
    end: i64,
}

/// What the watcher thread saw during the battle.
struct Watched {
    traces: Vec<Deep>,
    in_front: f64,
}

/// Runs during the battle: makes the deep traces on time and checks that the game stays in front.
fn watch(pid: u32, battle: i64, plan: Vec<f64>, run_dir: PathBuf, stop: Arc<AtomicBool>) -> io::Result<Watched> {
    let second = win::qpc_frequency() as f64;
    let (mut traces, mut session) = (Vec::new(), None);
    let mut plan = plan.into_iter().enumerate().peekable();
    let (mut looks, mut front) = (0u32, 0u32);
    while !stop.load(Ordering::SeqCst) {
        thread::sleep(Duration::from_millis(50));
        looks += 1;
        front += u32::from(win::in_front(pid));
        let now = etw::now();
        if let Some((_, _, start)) = &session && (now - start) as f64 >= TRACE_SECONDS * second {
            let (running, file, start): (etw::record::Session, PathBuf, i64) = session.take().unwrap();
            let end = etw::now();
            running.stop()?;
            traces.push(Deep { file, start, end });
        }
        if let Some((i, _)) = plan.next_if(|(_, at)| session.is_none() && (now - battle) as f64 >= at * second) {
            let file = run_dir.join(format!("trace_{}.etl", i + 1));
            let start = etw::now();
            session = Some((etw::record::Session::start(&file)?, file, start));
        }
    }
    if let Some((running, file, _)) = session {
        drop(running); // the battle ended in the middle of it
        fs::remove_file(file)?;
    }
    Ok(Watched { traces, in_front: f64::from(front) / f64::from(looks.max(1)) })
}

/// Everything that records while the game runs. Dropping it stops all of it.
#[derive(Default)]
struct Recorder {
    pid: u32,
    run_dir: PathBuf,
    plan: Vec<f64>,
    frames: Option<frames::Recording>,
    stop: Arc<AtomicBool>,
    watcher: Option<JoinHandle<io::Result<Watched>>>,
    battle: (i64, i64),
    watched: Option<Watched>,
}

impl Recorder {
    fn prepare(&mut self) -> io::Result<()> {
        if self.frames.is_none() {
            win::bring_to_front(self.pid);
            self.frames = Some(frames::Recording::start(self.pid, &self.run_dir.join("frames.csv"))?);
        }
        Ok(())
    }

    fn on_event(&mut self, event: &Event) -> io::Result<()> {
        match event {
            Event::Loading { pid, run_dir } => (self.pid, self.run_dir) = (*pid, run_dir.clone()),
            Event::Countdown => self.prepare()?,
            Event::BattleStarted { qpc, .. } => {
                self.prepare()?;
                self.battle.0 = *qpc;
                let (pid, battle, plan, run_dir, stop) = (self.pid, *qpc, self.plan.clone(), self.run_dir.clone(), self.stop.clone());
                self.watcher = Some(thread::spawn(move || watch(pid, battle, plan, run_dir, stop)));
            }
            Event::BattleEnded { qpc, .. } => {
                self.battle.1 = *qpc;
                self.stop.store(true, Ordering::SeqCst);
                let watcher = self.watcher.take().ok_or_else(|| io::Error::other("The battle ended before it started"))?;
                self.watched = Some(watcher.join().map_err(|_| io::Error::other("Recording failed"))??);
                self.frames.take().map_or(Ok(()), frames::Recording::stop)?;
            }
        }
        Ok(())
    }
}

impl Drop for Recorder {
    fn drop(&mut self) {
        self.stop.store(true, Ordering::SeqCst);
        if let Some(watcher) = self.watcher.take() {
            let _ = watcher.join();
        }
    }
}

/// Traces of runs that never got a report are of no use any more, and they are big.
fn remove_old_traces(runs: &Path) {
    for run in fs::read_dir(runs).into_iter().flatten().flatten().map(|d| d.path()).filter(|d| !d.join("report.md").exists()) {
        for i in 1..=3 {
            let _ = fs::remove_file(run.join(format!("trace_{i}.etl")));
        }
    }
}

/// The label becomes part of a folder name.
pub fn check_label(label: &str) -> std::result::Result<(), String> {
    if !(1..=40).contains(&label.len()) || !label.bytes().all(|b| b.is_ascii_alphanumeric() || b"-_".contains(&b)) {
        return Err("The label must be 1 to 40 letters, digits, - or _.".into());
    }
    Ok(())
}

/// One run. Returns its folder, and why it can't be compared, if so. `say` gets every new step.
pub fn record(options: &Options, cancel: &Cancel, say: &dyn Fn(&str)) -> Result<(PathBuf, Vec<String>)> {
    if !win::is_elevated() {
        return Err("Recording needs admin rights. Start wotperf as admin.".into());
    }
    check_label(&options.label)?;
    frames::presentmon()?;
    let mut run = replay::Options::new(options.replay.clone());
    run.label = options.label.clone();
    run.places = options.places.clone();
    remove_old_traces(&run.places.runs_dir);
    let duration = replay::input::read_replay(&options.replay)?.duration;
    let setup = setup::describe(&run.places, &options.replay)?;

    let mut recorder = Recorder::default();
    recorder.plan = plan(duration);
    let outcome = replay::run(&run, cancel, &mut |event| {
        match event {
            Event::Loading { .. } => say("Game started, loading the replay"),
            Event::Countdown => say("Countdown"),
            Event::BattleStarted { .. } => say("Battle started, recording"),
            Event::BattleEnded { .. } => say("Battle ended, closing the game"),
        }
        Ok(recorder.on_event(event)?)
    })?;
    let watched = recorder.watched.take().ok_or("Nothing was recorded")?;
    say("Game closed, analyzing");

    let second = win::qpc_frequency() as f64;
    let (all, present_mode) = frames::read(&outcome.run_dir.join("frames.csv"))?;
    let last = recorder.battle.1 - (DROP_LAST_SECONDS * second) as i64;
    let battle: Vec<_> = all.into_iter().filter(|f| f.start >= recorder.battle.0 && f.start < last).collect();

    let mut problems = Vec::new();
    if !outcome.finished {
        problems.push("The replay ended before the battle did.".to_string());
    }
    if watched.in_front < MIN_IN_FRONT {
        problems.push(format!("The game's window was in front only {:.0}% of the battle.", watched.in_front * 100.0));
    }
    if watched.traces.len() < recorder.plan.len() || watched.traces.is_empty() {
        problems.push(format!("Only {} of {} deep traces were made.", watched.traces.len(), recorder.plan.len()));
    }
    if !outcome.mods_changed.is_empty() {
        problems.push(format!("The mods folder changed during the run: {}", outcome.mods_changed.join(", ")));
    }

    let mut deep = Vec::new();
    let mut notes = Vec::new();
    for trace in &watched.traces {
        let data = etw::read::read(&trace.file, "WorldOfTanks.exe")?;
        if data.events_lost > 0 {
            problems.push(format!("Windows lost {} trace events.", data.events_lost));
        }
        let (first, last) = analyze::extent(&data).ok_or("A deep trace is empty")?;
        let spans = report::spans(&battle, first, last, second);
        let mut symbols = Symbols::new(&data, crate::home::Home::find().dir.join("symbols"));
        deep.push((analyze::analyze(&data, &mut symbols, &spans).ok_or("A deep trace has no CPU samples")?, spans));
        notes.extend(symbols.notes);
        if !options.keep_trace {
            fs::remove_file(&trace.file)?;
        }
    }
    notes.sort();
    notes.dedup();

    // The FPS numbers come only from the time without deep traces.
    let margin = (MARGIN_SECONDS * second) as i64;
    let quiet: Vec<_> = battle.iter().copied()
        .filter(|f| !watched.traces.iter().any(|t| f.start > t.start - margin && f.start < t.end + margin)).collect();
    let meta = json!({
        "label": options.label,
        "replay": options.replay.file_name().map(|n| n.to_string_lossy()),
        "setup": setup,
        "battle_seconds": outcome.replay_seconds,
        "deep_traces_at_seconds": watched.traces.iter().map(|t| (t.start - recorder.battle.0) as f64 / second).collect::<Vec<_>>(),
        "window_in_front": watched.in_front,
        "present_mode": present_mode,
        "wotperf_version": env!("CARGO_PKG_VERSION"),
    });
    report::write(&outcome.run_dir, &meta, &problems, &notes, &quiet, &deep)?;
    Ok((outcome.run_dir, problems))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn deep_traces_are_spread_over_the_battle() {
        let at = plan(Some(264.4));
        assert_eq!(at.len(), 3);
        assert!(at[0] > 20.0 && at[2] + TRACE_SECONDS < 264.4 - DROP_LAST_SECONDS);
        assert!(at.windows(2).all(|w| w[1] - w[0] > TRACE_SECONDS + 10.0));
        assert_eq!(plan(Some(60.0)).len(), 1);
        assert!(plan(Some(30.0)).is_empty());
        assert_eq!(plan(None).len(), 3);
    }
}
