//! Plays a replay in the real game from start to end, then closes the game and leaves its folder as it was.
//!
//! A small mod (the bridge) is added to the game's mods folder for the run. It reports the arena period and the replay
//! clock in `bridge.jsonl` inside the run folder, and quits the game when a file named `quit` appears there.
mod bridge;
pub mod input;
#[cfg(test)]
mod tests;
pub mod win;
mod window;

use std::{
    collections::BTreeMap, fmt, fs, io, path::{Path, PathBuf}, sync::{Arc, atomic::{AtomicBool, Ordering}},
    time::{Duration, Instant, SystemTime},
};

pub type Result<T> = std::result::Result<T, Error>;

#[derive(Debug, PartialEq)]
pub enum Kind {
    Cancelled,
    /// The game ignored every request to close. It is never killed.
    StillRunning,
    Failed,
}

pub struct Error {
    pub kind: Kind,
    pub message: String,
    /// Files in the mods folder that differ from before the run, if any.
    pub mods_changed: Vec<String>,
}

impl Error {
    fn new(kind: Kind, message: impl Into<String>) -> Self {
        Error { kind, message: message.into(), mods_changed: Vec::new() }
    }
}

impl From<String> for Error {
    fn from(message: String) -> Self {
        Error::new(Kind::Failed, message)
    }
}

impl From<&str> for Error {
    fn from(message: &str) -> Self {
        Error::new(Kind::Failed, message)
    }
}

impl From<io::Error> for Error {
    fn from(error: io::Error) -> Self {
        Error::new(Kind::Failed, error.to_string())
    }
}

impl fmt::Display for Error {
    fn fmt(&self, f: &mut fmt::Formatter) -> fmt::Result {
        write!(f, "{}", self.message)?;
        if !self.mods_changed.is_empty() {
            write!(f, "\nThe mods folder is not the same as before the run:\n  {}", self.mods_changed.join("\n  "))?;
        }
        Ok(())
    }
}

// Printed by `fn main() -> Result`, which shows errors with Debug.
impl fmt::Debug for Error {
    fn fmt(&self, f: &mut fmt::Formatter) -> fmt::Result {
        fmt::Display::fmt(self, f)
    }
}

impl std::error::Error for Error {}

/// Lets another thread, or Ctrl+C, ask for a run to stop. The game is still closed and cleaned up properly.
#[derive(Clone, Default)]
pub struct Cancel(Arc<AtomicBool>);

impl Cancel {
    pub fn cancel(&self) {
        self.0.store(true, Ordering::SeqCst);
    }

    pub fn is_cancelled(&self) -> bool {
        self.0.load(Ordering::SeqCst)
    }
}

/// How long each step may take. Tests make these short; the command line has no options for them.
pub(crate) struct Limits {
    pub to_battle: Duration,
    /// On top of the battle length from the replay.
    pub after_battle_length: Duration,
    /// When the replay doesn't say how long the battle is.
    pub unknown_battle: Duration,
    /// How long the game gets to quit by itself before its windows are asked to close.
    pub quit: Duration,
    /// The whole closing, including `quit`.
    pub close: Duration,
}

impl Default for Limits {
    fn default() -> Self {
        let secs = Duration::from_secs;
        Limits { to_battle: secs(300), after_battle_length: secs(90), unknown_battle: secs(1200), quit: secs(20), close: secs(60) }
    }
}

#[derive(Clone)]
pub struct Places {
    pub game_dir: PathBuf,
    /// The game's saved settings.
    pub preferences: PathBuf,
    /// One folder per run goes in here.
    pub runs_dir: PathBuf,
}

impl Default for Places {
    fn default() -> Self {
        let preferences = PathBuf::from(std::env::var_os("APPDATA").unwrap_or_default()).join(r"Wargaming.net\WorldOfTanks\preferences.xml");
        let home = crate::home::Home::find();
        Places { game_dir: home.game_dir, preferences, runs_dir: home.dir.join("runs") }
    }
}

pub struct Options {
    pub replay: PathBuf,
    pub places: Places,
    /// Added to the run folder's name.
    pub label: String,
    pub(crate) limits: Limits,
}

impl Options {
    pub fn new(replay: PathBuf) -> Self {
        Options { replay, places: Places::default(), label: String::new(), limits: Limits::default() }
    }
}

#[derive(Debug, Clone, PartialEq)]
pub enum Event {
    /// The game was started.
    Loading { pid: u32, run_dir: PathBuf },
    /// The map is loaded and the countdown runs. Skipped when the replay starts in the middle of a battle.
    Countdown,
    /// The countdown ended. `qpc` is the system clock (QueryPerformanceCounter) at the moment `replay_time` was read,
    /// good to a few milliseconds.
    BattleStarted { qpc: i64, replay_time: f64 },
    /// `finished` is false if the replay file ran out before the game's own end of battle.
    BattleEnded { qpc: i64, replay_time: f64, finished: bool },
}

#[derive(Debug)]
pub struct Outcome {
    pub run_dir: PathBuf,
    /// From starting the game to the start of the battle.
    pub to_battle: Duration,
    /// Battle start to end, by the system clock.
    pub battle: Duration,
    /// The same, by the replay's own clock.
    pub replay_seconds: f64,
    pub finished: bool,
    /// From asking the game to quit until it was gone.
    pub closing: Duration,
    /// Files in the mods folder that differ from before the run. Normally empty.
    pub mods_changed: Vec<String>,
}

/// Name, size and time of everything in the mods folder, to see afterwards that nothing changed.
type Listing = BTreeMap<String, (u64, Option<SystemTime>)>;

fn list(dir: &Path, prefix: &str, into: &mut Listing) -> io::Result<()> {
    for item in fs::read_dir(dir)? {
        let item = item?;
        let name = format!("{prefix}{}", item.file_name().to_string_lossy());
        let meta = item.metadata()?;
        if meta.is_dir() {
            into.insert(name.clone(), (0, None));
            list(&item.path(), &format!("{name}/"), into)?;
        } else {
            into.insert(name, (meta.len(), meta.modified().ok()));
        }
    }
    Ok(())
}

fn listing(mods: &Path) -> Result<Listing> {
    let mut all = Listing::new();
    list(mods, "", &mut all).map_err(|e| format!("Can't read the mods folder {}: {e}", mods.display()))?;
    Ok(all)
}

fn differences(before: &Listing, after: &Listing) -> Vec<String> {
    let mut out = Vec::new();
    for (name, info) in before {
        match after.get(name) {
            None => out.push(format!("removed: {name}")),
            Some(now) if now != info => out.push(format!("changed: {name}")),
            _ => {}
        }
    }
    out.extend(after.keys().filter(|name| !before.contains_key(*name)).map(|name| format!("added: {name}")));
    out
}

fn make_run_dir(runs: &Path, label: &str) -> Result<PathBuf> {
    let runs = std::path::absolute(runs)?;
    fs::create_dir_all(&runs).map_err(|e| format!("Can't create {}: {e}", runs.display()))?;
    let label = if label.is_empty() { String::new() } else { format!("_{label}") };
    let stamp = format!("{}{label}", win::local_timestamp());
    for n in 1.. {
        let dir = runs.join(if n == 1 { stamp.clone() } else { format!("{stamp}_{n}") });
        match fs::create_dir(&dir) {
            Ok(()) => return Ok(dir),
            Err(e) if e.kind() == io::ErrorKind::AlreadyExists => {}
            Err(e) => return Err(format!("Can't create {}: {e}", dir.display()).into()),
        }
    }
    unreachable!()
}

/// Removes a bridge or temp file left behind by a wotperf that was killed, and puts the window mode back. Does nothing while the game or another
/// wotperf replay is running. Returns true if it cleaned up something. Meant to run at every start of wotperf.
pub fn recover(places: &Places) -> bool {
    let Ok(Some(_lock)) = win::Lock::take() else { return false };
    crate::etw::record::stop_leftover();
    let Ok(mods) = input::mods_dir(&places.game_dir) else { return false };
    if win::game_running().unwrap_or(true) {
        return false;
    }
    let window = window::restore(&places.preferences, &places.runs_dir).unwrap_or(false);
    bridge::remove(&mods).unwrap_or(false) || window
}

/// Whatever happens (an early return, a panic), this closes the game if it still runs and removes the bridge.
struct Guard<'a> {
    places: &'a Places,
    mods: PathBuf,
    run_dir: PathBuf,
    limits: &'a Limits,
    game: Option<win::Process>,
    done: bool,
}

impl Guard<'_> {
    /// Asks the game to quit, then its windows to close. Never kills it. Returns how long it took.
    fn close_game(&self) -> Result<Duration> {
        let Some(game) = &self.game else { return Ok(Duration::ZERO) };
        if game.wait(Duration::ZERO) {
            return Ok(Duration::ZERO);
        }
        let started = Instant::now();
        let _ = fs::write(self.run_dir.join("quit"), b"");
        if !game.wait(self.limits.quit) {
            game.close_windows();
            if !game.wait(self.limits.close.saturating_sub(started.elapsed())) {
                return Err(Error::new(Kind::StillRunning, "World of Tanks is still running: it ignored the request to quit and \
                    to close its window. wotperf never force-closes it, so please close the game yourself. \
                    The wotperf helper mod is removed, and your window mode put back, the next time wotperf starts."));
            }
        }
        Ok(started.elapsed())
    }

    /// Closes the game, then removes the bridge and puts the window mode back once the game is gone.
    fn finish(&mut self) -> Result<Duration> {
        self.done = true;
        let closing = self.close_game()?;
        let window = window::restore(&self.places.preferences, &self.places.runs_dir);
        bridge::remove(&self.mods)?;
        window?;
        Ok(closing)
    }
}

impl Drop for Guard<'_> {
    fn drop(&mut self) {
        if !self.done {
            let _ = self.finish();
        }
    }
}

#[derive(Clone, Copy)]
struct Battle {
    qpc: i64,
    replay_time: f64,
    seen: Instant,
}

#[derive(Clone, Copy)]
struct Ended {
    qpc: i64,
    replay_time: f64,
    finished: bool,
}

/// Called as things happen. An error ends the run.
pub type OnEvent<'a> = &'a mut dyn FnMut(&Event) -> Result<()>;

/// What the bridge has reported so far.
#[derive(Default)]
struct Watch {
    /// How much of bridge.jsonl is handled already.
    read: usize,
    state: String,
    battle: Option<Battle>,
    ended: Option<Ended>,
}

impl Watch {
    /// Handles the finished lines that were added to bridge.jsonl since the last look.
    fn poll(&mut self, run_dir: &Path, on_event: OnEvent) -> Result<()> {
        let Ok(bytes) = fs::read(run_dir.join("bridge.jsonl")) else { return Ok(()) };
        while let Some(len) = bytes.get(self.read..).and_then(|new| new.iter().position(|&b| b == b'\n')) {
            let line = &bytes[self.read..self.read + len];
            self.read += len + 1;
            self.handle(&serde_json::from_slice(line).unwrap_or_default(), on_event)?;
        }
        Ok(())
    }

    fn handle(&mut self, json: &serde_json::Value, on_event: OnEvent) -> Result<()> {
        let state = json["state"].as_str().unwrap_or("");
        match (state, json["time"].as_f64().map(win::qpc_at), json["replay_time"].as_f64()) {
            ("battle", Some(qpc), Some(replay_time)) => {
                self.battle = Some(Battle { qpc, replay_time, seen: Instant::now() });
                on_event(&Event::BattleStarted { qpc, replay_time })?;
            }
            ("ended", Some(qpc), Some(replay_time)) => {
                if self.battle.is_none() {
                    return Err("The replay ended before the battle began.".into());
                }
                let finished = json["how"].as_str() == Some("afterbattle");
                self.ended = Some(Ended { qpc, replay_time, finished });
                on_event(&Event::BattleEnded { qpc, replay_time, finished })?;
            }
            ("error", ..) => {
                let what = json["message"].as_str().unwrap_or("no details");
                return Err(format!("The wotperf helper mod inside the game reported a problem: {what}").into());
            }
            ("countdown", ..) => on_event(&Event::Countdown)?,
            ("loading", ..) => {}
            _ => return Err("The wotperf helper mod in the game wrote something wotperf doesn't understand.".into()),
        }
        self.state = state.to_string();
        Ok(())
    }
}

/// Follows the game until the battle has ended.
fn follow(
    game: &win::Process, run_dir: &Path, started: Instant, battle_length: Option<f64>, limits: &Limits, cancel: &Cancel,
    on_event: OnEvent,
) -> Result<(Battle, Ended)> {
    let mut watch = Watch::default();
    loop {
        if cancel.is_cancelled() {
            return Err(Error::new(Kind::Cancelled, "Cancelled."));
        }
        let exited = game.wait(Duration::from_millis(100));
        watch.poll(run_dir, on_event)?; // also after an exit: the game may have written `ended` just before
        if let (Some(battle), Some(ended)) = (&watch.battle, &watch.ended) {
            return Ok((*battle, *ended));
        }
        if exited {
            return Err(format!("World of Tanks closed by itself before the battle ended (exit code {:#x}).", game.exit_code()).into());
        }
        match &watch.battle {
            None if started.elapsed() > limits.to_battle => {
                let why = if watch.state.is_empty() { "The wotperf helper mod never reported in, so it may not have loaded." } else { "The game was still loading." };
                return Err(format!("The battle didn't start within {} seconds. {why}", limits.to_battle.as_secs()).into());
            }
            Some(battle) => {
                let allowed = battle_length.map_or(limits.unknown_battle, |s| Duration::from_secs_f64(s) + limits.after_battle_length);
                if battle.seen.elapsed() > allowed {
                    return Err(format!("The battle didn't end within {} seconds.", allowed.as_secs()).into());
                }
            }
            None => {}
        }
    }
}

/// Plays the replay and follows it until it ends, then closes the game. `on_event` is called as things happen.
pub fn run(options: &Options, cancel: &Cancel, on_event: OnEvent) -> Result<Outcome> {
    let places = &options.places;
    let game_dir = &places.game_dir;
    let win64 = game_dir.join("win64");
    let exe = win64.join("WorldOfTanks.exe");
    if !exe.is_file() {
        return Err(format!("{} not found. Is {} the game folder?", exe.display(), game_dir.display()).into());
    }
    let replay_file = std::path::absolute(&options.replay)?;
    if replay_file.to_string_lossy().contains('"') {
        return Err("The replay path must not contain a quotation mark.".into());
    }
    let replay = input::read_replay(&replay_file)?;
    let installed = input::game_version(game_dir)?;
    if replay.version != installed {
        return Err(format!("The replay was recorded with game version {} but {installed} is installed, so it can't be played.", replay.version).into());
    }
    let mods = input::mods_dir(game_dir)?;

    let Some(_lock) = win::Lock::take()? else {
        return Err("Another wotperf replay run is already going.".into());
    };
    if win::game_running()? {
        return Err("World of Tanks is already running. Close it first.".into());
    }
    // Leftovers of a run that was killed.
    bridge::remove(&mods)?;
    window::restore(&places.preferences, &places.runs_dir)?;
    let before = listing(&mods)?;
    let run_dir = make_run_dir(&places.runs_dir, &options.label)?;
    let mut guard = Guard { places, mods: mods.clone(), run_dir: run_dir.clone(), limits: &options.limits, game: None, done: false };
    window::save(&places.preferences, &places.runs_dir)?;
    bridge::install(&mods)?;
    if cancel.is_cancelled() {
        return Err(Error::new(Kind::Cancelled, "Cancelled."));
    }

    let started = Instant::now();
    let var = ("WOTPERF_RUN_DIR", run_dir.as_os_str());
    guard.game = Some(win::Process::start(&exe, &replay_file, &win64, var).map_err(|e| format!("Can't start the game: {e}"))?);
    let game = guard.game.as_ref().unwrap();
    let followed = on_event(&Event::Loading { pid: game.id, run_dir: run_dir.clone() })
        .and_then(|()| follow(game, &run_dir, started, replay.duration, &options.limits, cancel, on_event));

    let closed = guard.finish();
    let result = match (followed, closed) {
        (Ok(f), Ok(closing)) => Ok((f, closing)),
        (Err(e), Ok(_)) => Err(e),
        (Ok(_), Err(c)) => Err(c),
        (Err(e), Err(c)) => Err(Error::new(c.kind, format!("{}\n(Before that: {})", c.message, e.message))),
    };
    let mut changes = Vec::new();
    if !matches!(&result, Err(e) if e.kind == Kind::StillRunning) {
        changes = listing(&mods).map_or_else(|e| vec![e.message], |after| differences(&before, &after));
    }
    match result {
        Ok(((battle, ended), closing)) => Ok(Outcome {
            run_dir,
            to_battle: battle.seen.duration_since(started),
            battle: Duration::from_secs_f64((ended.qpc - battle.qpc) as f64 / win::qpc_frequency() as f64),
            replay_seconds: ended.replay_time - battle.replay_time,
            finished: ended.finished,
            closing,
            mods_changed: changes,
        }),
        Err(mut e) => {
            e.mods_changed = changes;
            Err(e)
        }
    }
}
