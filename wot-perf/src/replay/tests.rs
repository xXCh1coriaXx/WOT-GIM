//! Runs the runner against fakegame/, a fake WorldOfTanks.exe, in a fake game folder in the temp folder.
//! The real game is never started and nothing under C:\Games is touched. Run with `cargo test replay`.
use super::*;
use std::{env, ffi::OsString, process::Command, sync::{Mutex, MutexGuard, OnceLock}, thread};

/// Tests share the named lock and the "is the game running" check, so they take turns.
static TURN: Mutex<()> = Mutex::new(());

const VERSION: &str = "v.2.4.2.1 #1011";
const BRIDGE: &str = "zzz_wotperf_bridge.wotmod";

fn fast() -> Limits {
    let secs = Duration::from_secs;
    Limits { to_battle: secs(10), after_battle_length: secs(5), unknown_battle: secs(10), quit: secs(2), close: secs(6) }
}

/// Builds the fake game once and returns the path of its exe.
fn fake_exe() -> &'static Path {
    static EXE: OnceLock<PathBuf> = OnceLock::new();
    EXE.get_or_init(|| {
        let project = Path::new(env!("CARGO_MANIFEST_DIR"));
        let status = Command::new(env!("CARGO"))
            .args(["build", "--release", "--offline", "--manifest-path", "fakegame/Cargo.toml"])
            .current_dir(project)
            .status()
            .expect("can't run cargo");
        assert!(status.success(), "building fakegame failed");
        project.join("fakegame/target/release/WorldOfTanks.exe")
    })
}

/// Like the real preferences.xml: exclusive fullscreen. The same tag name elsewhere must be left alone.
const PREFERENCES: &[u8] = b"<root>\r\n\t<other>\r\n\t\t<windowMode> 2 </windowMode>\r\n\t</other>\r\n\t<devicePreferences>\r\n\t\t<windowMode> 1 </windowMode>\r\n\t\t<borderlessWidth> 0 </borderlessWidth>\r\n\t\t<borderlessHeight> 0 </borderlessHeight>\r\n\t</devicePreferences>\r\n\t<name> caf\xe9 </name>\r\n</root>";

fn places(root: &Path) -> Places {
    Places { game_dir: root.join("game"), preferences: root.join("preferences.xml"), runs_dir: root.join("runs") }
}

struct Fixture {
    root: PathBuf,
    game: PathBuf,
    mods: PathBuf,
    replay: PathBuf,
    runs: PathBuf,
    turn: Option<MutexGuard<'static, ()>>,
}

fn replay_bytes(version: &str, duration: Option<f64>) -> Vec<u8> {
    let first = serde_json::json!({"clientVersionFromXml": version, "playerName": "nobody"}).to_string();
    let mut out = 0x1134_3212u32.to_le_bytes().to_vec();
    out.extend((if duration.is_some() { 2u32 } else { 1 }).to_le_bytes());
    out.extend((first.len() as u32).to_le_bytes());
    out.extend(first.as_bytes());
    if let Some(d) = duration {
        let second = serde_json::json!([{"common": {"duration": d}}]).to_string();
        out.extend((second.len() as u32).to_le_bytes());
        out.extend(second.as_bytes());
    }
    out
}

impl Fixture {
    /// A fake game folder like the real one, with a few dummy mods and a replay for the same version.
    fn new(name: &str) -> Fixture {
        let turn = TURN.lock().unwrap_or_else(|e| e.into_inner());
        assert!(!win::game_running().unwrap(), "A WorldOfTanks.exe is running. Close it before running these tests.");
        let root = env::temp_dir().join(format!("wotperf-test-{name}"));
        let _ = fs::remove_dir_all(&root);
        let (game, runs) = (root.join("game"), root.join("runs"));
        let mods = game.join("mods").join("2.4.2.1");
        fs::create_dir_all(game.join("win64")).unwrap();
        fs::create_dir_all(mods.join("sub")).unwrap();
        fs::copy(fake_exe(), game.join("win64").join("WorldOfTanks.exe")).unwrap();
        fs::write(game.join("version.xml"), format!("<version.xml>\n\t<appname>\t#menu:login/version\t</appname>\n\t<version> {VERSION} </version>\n</version.xml>")).unwrap();
        fs::write(game.join("paths.xml"), r#"<root><Paths><Path cacheSubdirs="true">./res_mods/2.4.2.1</Path><Path mask="*.wotmod" mode="recursive" root="res">./mods/2.4.2.1</Path><Packages><Package>./res/a.pkg</Package></Packages><Path>./res</Path></Paths></root>"#).unwrap();
        fs::write(mods.join("a.wotmod"), b"first dummy mod").unwrap();
        fs::write(mods.join("b.wotmod"), vec![7; 5000]).unwrap();
        fs::write(mods.join("sub").join("c.wotmod"), b"third").unwrap();
        fs::write(root.join("preferences.xml"), PREFERENCES).unwrap();
        let replay = root.join("battle.wotreplay");
        fs::write(&replay, replay_bytes(&format!("World\u{a0}of\u{a0}Tanks {VERSION}"), Some(1.0))).unwrap();
        Fixture { root, game, mods, replay, runs, turn: Some(turn) }
    }

    fn options(&self) -> Options {
        let mut options = Options::new(self.replay.clone());
        options.places = places(&self.root);
        options.limits = fast();
        options
    }

    fn listing(&self) -> Listing {
        listing(&self.mods).unwrap()
    }

    /// The bridge and its temp file are gone, nothing else in the mods folder changed, and no game is left.
    fn assert_clean(&self, before: &Listing) {
        wait_for_exit();
        assert_eq!(&self.listing(), before, "mods folder changed");
        assert!(!self.mods.join(BRIDGE).exists());
        assert!(fs::read(self.root.join("preferences.xml")).unwrap() == PREFERENCES, "the window mode was not put back");
        assert!(!self.runs.join("window_settings_before_run.txt").exists());
        assert!(!self.mods.join(format!("{BRIDGE}.tmp")).exists());
    }

    /// Plays the fake game in a mode and returns what the runner said and the events it sent.
    fn play(&self, mode: &str, options: &Options, cancel: &Cancel) -> (Result<Outcome>, Vec<Event>) {
        // Safe here: the tests take turns, and the variable is read only when the game is started.
        unsafe { env::set_var("FAKEGAME_MODE", mode) };
        let mut events = Vec::new();
        let result = run(options, cancel, &mut |event| {
            events.push(event.clone());
            if let (Event::BattleStarted { .. }, Some(hook)) = (event, &*HOOK.lock().unwrap()) {
                hook();
            }
            Ok(())
        });
        assert!(env::var_os("WOTPERF_RUN_DIR").is_none(), "the variable leaked into wotperf itself");
        (result, events)
    }
}

/// Something a test wants to do when the battle starts (cancel, change the mods folder).
type Hook = Box<dyn Fn() + Send>;
static HOOK: Mutex<Option<Hook>> = Mutex::new(None);

impl Drop for Fixture {
    fn drop(&mut self) {
        *HOOK.lock().unwrap() = None;
        let _ = fs::remove_dir_all(&self.root);
        drop(self.turn.take());
    }
}

/// Waits until no game is running any more.
fn wait_for_exit() {
    let start = Instant::now();
    while win::game_running().unwrap() {
        assert!(start.elapsed() < Duration::from_secs(15), "the fake game is still running");
        thread::sleep(Duration::from_millis(50));
    }
}

fn failed(result: Result<Outcome>) -> Error {
    match result {
        Ok(outcome) => panic!("expected an error, got {outcome:?}"),
        Err(error) => error,
    }
}

#[test]
fn normal_run() {
    let fx = Fixture::new("normal");
    let before = fx.listing();
    let (result, events) = fx.play("normal", &fx.options(), &Cancel::default());
    let outcome = result.unwrap();
    assert!(matches!(events[..], [Event::Loading { .. }, Event::Countdown, Event::BattleStarted { .. }, Event::BattleEnded { finished: true, .. }]), "{events:?}");
    assert!(outcome.finished);
    assert!((outcome.replay_seconds - 1.5).abs() < 0.01);
    assert!((outcome.battle.as_secs_f64() - 1.5).abs() < 0.5, "{:?}", outcome.battle);
    assert!(outcome.mods_changed.is_empty());
    let mut files: Vec<_> = fs::read_dir(&outcome.run_dir).unwrap().map(|f| f.unwrap().file_name()).collect();
    files.sort();
    assert_eq!(files, [OsString::from("bridge.jsonl"), OsString::from("quit")]);
    fx.assert_clean(&before);
}

#[test]
fn replay_ends_early() {
    let fx = Fixture::new("early");
    let before = fx.listing();
    let (result, events) = fx.play("early", &fx.options(), &Cancel::default());
    assert!(!result.unwrap().finished);
    assert!(matches!(events[3], Event::BattleEnded { finished: false, .. }));
    fx.assert_clean(&before);
}

#[test]
fn never_loads() {
    let fx = Fixture::new("never");
    let before = fx.listing();
    let mut options = fx.options();
    options.limits.to_battle = Duration::from_secs(2);
    let (result, events) = fx.play("never_loads", &options, &Cancel::default());
    let error = failed(result);
    assert_eq!(error.kind, Kind::Failed);
    assert!(error.message.contains("didn't start within 2 seconds"), "{error}");
    assert!(matches!(events[..], [Event::Loading { .. }]));
    fx.assert_clean(&before);
}

#[test]
fn crash_in_battle() {
    let fx = Fixture::new("crash");
    let before = fx.listing();
    let (result, events) = fx.play("crash", &fx.options(), &Cancel::default());
    let error = failed(result);
    assert!(error.message.contains("closed by itself") && error.message.contains("0x3"), "{error}");
    assert!(error.mods_changed.is_empty());
    assert!(matches!(events[..], [Event::Loading { .. }, Event::Countdown, Event::BattleStarted { .. }]));
    fx.assert_clean(&before);
}

#[test]
fn bridge_reports_an_error() {
    let fx = Fixture::new("error");
    let before = fx.listing();
    let (result, _) = fx.play("error", &fx.options(), &Cancel::default());
    assert!(failed(result).message.contains("planned error"));
    fx.assert_clean(&before);
}

#[test]
fn ignores_quit_but_obeys_window_close() {
    let fx = Fixture::new("ignore-quit");
    let before = fx.listing();
    let mut options = fx.options();
    options.limits.quit = Duration::from_secs(1);
    let (result, _) = fx.play("ignore_quit", &options, &Cancel::default());
    let outcome = result.unwrap();
    assert!(outcome.closing >= Duration::from_secs(1), "{:?}", outcome.closing);
    fx.assert_clean(&before);
}

#[test]
fn ignores_everything_is_left_running_then_recovered() {
    let fx = Fixture::new("ignore-both");
    let before = fx.listing();
    let mut options = fx.options();
    options.limits.quit = Duration::from_secs(1);
    options.limits.close = Duration::from_secs(3);
    unsafe { env::set_var("FAKEGAME_MAX_MS", "9000") };
    let (result, _) = fx.play("ignore_both", &options, &Cancel::default());
    unsafe { env::remove_var("FAKEGAME_MAX_MS") };
    let error = failed(result);
    assert_eq!(error.kind, Kind::StillRunning);
    assert!(error.message.contains("close the game yourself") && error.message.contains("next time wotperf starts"));
    assert!(win::game_running().unwrap(), "the game must not be killed");
    assert!(fx.mods.join(BRIDGE).exists(), "the bridge stays while the game runs");
    assert!(!recover(&places(&fx.root)), "recovery must wait for the game to end");
    wait_for_exit();
    assert!(recover(&places(&fx.root)));
    fx.assert_clean(&before);
    assert!(!recover(&places(&fx.root)), "nothing left to recover");
}

#[test]
fn cancel_in_battle() {
    let fx = Fixture::new("cancel");
    let before = fx.listing();
    let cancel = Cancel::default();
    let also = cancel.clone();
    *HOOK.lock().unwrap() = Some(Box::new(move || also.cancel()));
    unsafe { env::set_var("FAKEGAME_BATTLE_MS", "8000") };
    let (result, events) = fx.play("normal", &fx.options(), &cancel);
    unsafe { env::remove_var("FAKEGAME_BATTLE_MS") };
    assert_eq!(failed(result).kind, Kind::Cancelled);
    assert!(matches!(events[..], [Event::Loading { .. }, Event::Countdown, Event::BattleStarted { .. }]));
    fx.assert_clean(&before);
}

#[test]
fn cancelled_before_the_game_starts() {
    let fx = Fixture::new("cancel-early");
    let before = fx.listing();
    let cancel = Cancel::default();
    cancel.cancel();
    let (result, events) = fx.play("normal", &fx.options(), &cancel);
    assert_eq!(failed(result).kind, Kind::Cancelled);
    assert!(events.is_empty());
    fx.assert_clean(&before);
}

#[test]
fn a_panic_still_closes_the_game_and_cleans_up() {
    let fx = Fixture::new("panic");
    let before = fx.listing();
    unsafe { env::set_var("FAKEGAME_MODE", "normal") };
    let options = fx.options();
    let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
        run(&options, &Cancel::default(), &mut |event| {
            if matches!(event, Event::BattleStarted { .. }) {
                panic!("planned panic in the event handler");
            }
            Ok(())
        })
    }));
    assert!(result.is_err());
    fx.assert_clean(&before);
}

#[test]
fn changes_in_the_mods_folder_are_reported_not_fixed() {
    let fx = Fixture::new("mods-changed");
    let mods = fx.mods.clone();
    *HOOK.lock().unwrap() = Some(Box::new(move || {
        fs::write(mods.join("new.wotmod"), b"x").unwrap();
        fs::write(mods.join("a.wotmod"), b"changed").unwrap();
        fs::remove_file(mods.join("sub").join("c.wotmod")).unwrap();
    }));
    let (result, _) = fx.play("normal", &fx.options(), &Cancel::default());
    let mut changes = result.unwrap().mods_changed;
    changes.sort();
    assert_eq!(changes, ["added: new.wotmod", "changed: a.wotmod", "removed: sub/c.wotmod"]);
    assert!(fx.mods.join("new.wotmod").exists());
    assert!(!fx.mods.join(BRIDGE).exists());
}

#[test]
fn wrong_game_version_is_refused() {
    let fx = Fixture::new("version");
    let before = fx.listing();
    fs::write(&fx.replay, replay_bytes("World\u{a0}of\u{a0}Tanks v.2.4.2.0 #999", Some(1.0))).unwrap();
    let (result, events) = fx.play("normal", &fx.options(), &Cancel::default());
    let error = failed(result);
    assert!(error.message.contains("v.2.4.2.0 #999") && error.message.contains(VERSION), "{error}");
    assert!(events.is_empty() && !fx.runs.exists(), "the game must not be started");
    fx.assert_clean(&before);
}

#[test]
fn invalid_replays_are_refused() {
    let fx = Fixture::new("invalid");
    let before = fx.listing();
    let mut bad_magic = replay_bytes(VERSION, None);
    bad_magic[0] ^= 1;
    let mut huge_block = replay_bytes(VERSION, None);
    huge_block[8..12].copy_from_slice(&u32::MAX.to_le_bytes());
    for (name, bytes) in [("empty", vec![]), ("magic", bad_magic), ("huge", huge_block), ("cut", replay_bytes(VERSION, None)[..30].to_vec())] {
        fs::write(&fx.replay, bytes).unwrap();
        let (result, events) = fx.play("normal", &fx.options(), &Cancel::default());
        assert!(failed(result).message.contains("not a World of Tanks replay"), "{name}");
        assert!(events.is_empty());
    }
    fs::remove_file(&fx.replay).unwrap();
    assert!(failed(fx.play("normal", &fx.options(), &Cancel::default()).0).message.contains("Can't open the replay"));
    fx.assert_clean(&before);
}

#[test]
fn replay_without_a_length_is_fine() {
    let fx = Fixture::new("no-length");
    let before = fx.listing();
    fs::write(&fx.replay, replay_bytes(&format!("World\u{a0}of\u{a0}Tanks {VERSION}"), None)).unwrap();
    assert!(fx.play("normal", &fx.options(), &Cancel::default()).0.is_ok());
    fx.assert_clean(&before);
}

#[test]
fn mods_folder_outside_the_game_is_refused() {
    let fx = Fixture::new("outside");
    fs::create_dir_all(fx.root.join("elsewhere")).unwrap();
    for path in ["../elsewhere", fx.root.join("elsewhere").to_str().unwrap(), ".", "./missing"] {
        fs::write(fx.game.join("paths.xml"), format!(r#"<root><Paths><Path mask="*.wotmod" mode="recursive">{path}</Path></Paths></root>"#)).unwrap();
        let (result, events) = fx.play("normal", &fx.options(), &Cancel::default());
        assert!(failed(result).message.contains("mods folder"), "{path}");
        assert!(events.is_empty());
    }
    assert!(fs::read_dir(fx.root.join("elsewhere")).unwrap().next().is_none());
}

#[test]
fn foreign_file_with_our_name_is_kept() {
    let fx = Fixture::new("foreign");
    let before_all = fx.listing();
    for content in [b"somebody else's mod".to_vec(), vec![0; 2 << 20], tiny_zip("local.someone.else")] {
        fs::write(fx.mods.join(BRIDGE), &content).unwrap();
        let (result, events) = fx.play("normal", &fx.options(), &Cancel::default());
        assert!(failed(result).message.contains("not made by wotperf"));
        assert!(events.is_empty());
        assert_eq!(fs::read(fx.mods.join(BRIDGE)).unwrap(), content, "must be left alone");
        assert!(!fx.mods.join(format!("{BRIDGE}.tmp")).exists());
        assert!(!recover(&places(&fx.root)), "recovery must not remove it either");
        assert_eq!(fs::read(fx.mods.join(BRIDGE)).unwrap(), content);
    }
    fs::remove_file(fx.mods.join(BRIDGE)).unwrap();
    fx.assert_clean(&before_all);
}

#[test]
fn an_older_build_of_ours_is_replaced_and_removed() {
    let fx = Fixture::new("older");
    let before = fx.listing();
    fs::write(fx.mods.join(BRIDGE), tiny_zip(bridge::ID)).unwrap();
    let (result, _) = fx.play("normal", &fx.options(), &Cancel::default());
    assert!(result.unwrap().mods_changed.is_empty(), "the old file was removed before the listing, not reported");
    fx.assert_clean(&before);
}

#[test]
fn game_already_running_is_refused() {
    let fx = Fixture::new("running");
    let before = fx.listing();
    unsafe { env::set_var("FAKEGAME_MAX_MS", "5000") };
    let mut other = Command::new(fx.game.join("win64").join("WorldOfTanks.exe")).current_dir(fx.game.join("win64")).spawn().unwrap();
    unsafe { env::remove_var("FAKEGAME_MAX_MS") };
    let (result, events) = fx.play("normal", &fx.options(), &Cancel::default());
    assert!(failed(result).message.contains("already running"));
    assert!(events.is_empty());
    other.kill().unwrap();
    other.wait().unwrap();
    fx.assert_clean(&before);
}

#[test]
fn only_one_run_at_a_time() {
    let fx = Fixture::new("one-at-a-time");
    let before = fx.listing();
    let lock = win::Lock::take().unwrap().expect("nobody else holds the lock");
    assert!(win::Lock::take().unwrap().is_none());
    let (result, events) = fx.play("normal", &fx.options(), &Cancel::default());
    assert!(failed(result).message.contains("Another wotperf"));
    assert!(events.is_empty());
    drop(lock);
    assert!(win::Lock::take().unwrap().is_some(), "released again");
    fx.assert_clean(&before);
}

#[test]
fn recovery_removes_only_our_leftovers() {
    let fx = Fixture::new("recover");
    let before = fx.listing();
    assert!(!recover(&places(&fx.root)));
    bridge::install(&fx.mods).unwrap();
    fs::write(fx.mods.join(format!("{BRIDGE}.tmp")), b"half").unwrap();
    assert!(recover(&places(&fx.root)));
    fx.assert_clean(&before);
    fs::write(fx.mods.join(format!("{BRIDGE}.tmp")), b"half").unwrap();
    assert!(recover(&places(&fx.root)), "a temp file alone is removed too");
    fx.assert_clean(&before);
    assert!(!recover(&places(&fx.root.join("no such game"))));
}

#[test]
fn killed_wotperf_leaves_a_bridge_that_the_next_start_removes() {
    let fx = Fixture::new("killed");
    let before = fx.listing();
    // The test program itself plays wotperf in a child process, which is then killed without any chance to clean up.
    let mut child = Command::new(env::current_exe().unwrap())
        .args(["replay::tests::wotperf_child", "--exact", "--nocapture"])
        .env("WOTPERF_TEST_CHILD", &fx.root)
        .env("FAKEGAME_MODE", "normal")
        .env("FAKEGAME_BATTLE_MS", "20000")
        .env("FAKEGAME_MAX_MS", "40000")
        .spawn()
        .unwrap();
    let started = Instant::now();
    let in_battle = || {
        let dirs = fs::read_dir(&fx.runs).into_iter().flatten().flatten();
        dirs.filter_map(|d| fs::read_to_string(d.path().join("bridge.jsonl")).ok()).any(|json| json.contains("\"battle\""))
    };
    while !in_battle() {
        assert!(started.elapsed() < Duration::from_secs(30), "the child never got into battle");
        thread::sleep(Duration::from_millis(100));
    }
    child.kill().unwrap();
    child.wait().unwrap();

    assert!(fx.mods.join(BRIDGE).exists(), "the killed run left the bridge behind");
    assert!(win::game_running().unwrap(), "the fake game is still running");
    assert!(!recover(&places(&fx.root)), "no clean-up while the game runs");
    assert!(fx.mods.join(BRIDGE).exists());
    let pid: u32 = fs::read_to_string(fx.game.join("win64").join("fake.pid")).unwrap().trim().parse().unwrap();
    kill_fake(pid);
    wait_for_exit();
    assert!(recover(&places(&fx.root)));
    fx.assert_clean(&before);
}

#[test]
fn a_window_mode_picked_by_the_user_since_is_kept() {
    let fx = Fixture::new("window-mode");
    let (file, runs) = (fx.root.join("preferences.xml"), fx.root.clone());
    window::save(&file, &runs).unwrap();
    let windowed = String::from_utf8_lossy(PREFERENCES).replace("> 1 <", "> 0 <");
    fs::write(&file, &windowed).unwrap();
    assert!(!window::restore(&file, &runs).unwrap());
    assert_eq!(fs::read_to_string(&file).unwrap(), windowed);
    assert!(!window::restore(&file, &runs).unwrap(), "nothing noted any more");
    window::save(&fx.root.join("no such file"), &runs).unwrap();
}

/// Not a test: the child process of the test above.
#[test]
fn wotperf_child() {
    let Some(root) = env::var_os("WOTPERF_TEST_CHILD").map(PathBuf::from) else { return };
    let mut options = Options::new(root.join("battle.wotreplay"));
    options.places = places(&root);
    options.limits = fast();
    let _ = run(&options, &Cancel::default(), &mut |_| Ok(()));
}

/// Stops the fake game, found by the pid it wrote. Only ever used on our own fake.
fn kill_fake(pid: u32) {
    use windows_sys::Win32::{Foundation::CloseHandle, System::Threading::{OpenProcess, PROCESS_TERMINATE, TerminateProcess}};
    unsafe {
        let handle = OpenProcess(PROCESS_TERMINATE, 0, pid);
        assert!(!handle.is_null());
        TerminateProcess(handle, 1);
        CloseHandle(handle);
    }
}

/// A stored zip with only a meta.xml, like a .wotmod, with the given id.
fn tiny_zip(id: &str) -> Vec<u8> {
    let xml = format!("<root><id>{id}</id></root>");
    let (name, size) = ("meta.xml", xml.len() as u32);
    let mut zip = Vec::new();
    zip.extend(b"PK\x03\x04");
    zip.extend([20, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0]);
    zip.extend(size.to_le_bytes());
    zip.extend(size.to_le_bytes());
    zip.extend((name.len() as u16).to_le_bytes());
    zip.extend([0, 0]);
    zip.extend(name.as_bytes());
    zip.extend(xml.as_bytes());
    let central = zip.len() as u32;
    zip.extend(b"PK\x01\x02");
    zip.extend([20, 0, 20, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0]);
    zip.extend(size.to_le_bytes());
    zip.extend(size.to_le_bytes());
    zip.extend((name.len() as u16).to_le_bytes());
    zip.extend([0; 12]);
    zip.extend(0u32.to_le_bytes());
    zip.extend(name.as_bytes());
    let central_size = zip.len() as u32 - central;
    zip.extend(b"PK\x05\x06");
    zip.extend([0, 0, 0, 0, 1, 0, 1, 0]);
    zip.extend(central_size.to_le_bytes());
    zip.extend(central.to_le_bytes());
    zip.extend([0, 0]);
    zip
}

#[test]
fn the_embedded_bridge_is_recognised_as_ours() {
    assert_eq!(bridge::meta_id(bridge::BRIDGE).as_deref(), Some(bridge::ID));
    assert_eq!(bridge::meta_id(&tiny_zip("local.wotperf.bridge")).as_deref(), Some(bridge::ID));
    assert_eq!(bridge::meta_id(b"PK\x05\x06 garbage"), None);
    assert_eq!(bridge::meta_id(b""), None);
}
