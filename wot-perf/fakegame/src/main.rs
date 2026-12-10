// A fake WorldOfTanks.exe for testing wotperf's replay runner. It speaks the bridge protocol (bridge.jsonl and the
// `quit` file in WOTPERF_RUN_DIR) and has a window, so that closing it with WM_CLOSE can be tested.
//
// FAKEGAME_MODE:
//   normal       loads, plays a short battle, ends, then waits to be told to quit
//   early        like normal, but reports that the replay file ran out before the end of the battle
//   never_loads  stays in "loading" forever
//   crash        exits with code 3 in the middle of the battle
//   error        reports an error from the bridge in the middle of the battle
//   ignore_quit  like normal, but ignores the `quit` file; closes only on WM_CLOSE
//   ignore_both  like normal, but ignores `quit` and WM_CLOSE
// FAKEGAME_WORK_US makes it draw real frames with Direct3D 11, each after computing for this long. Off by default.
// FAKEGAME_BATTLE_MS is the battle length (default 1500). FAKEGAME_MAX_MS is how long the fake lives at most
// (default 60000), so that a stuck test never leaves it running.
use std::{env, fs, io::Write, path::PathBuf, process, ptr, sync::atomic::{AtomicBool, Ordering}, thread, time::{Duration, Instant, SystemTime}};

type Handle = isize;

#[repr(C)]
struct WndClass {
    style: u32,
    proc: unsafe extern "system" fn(Handle, u32, usize, isize) -> isize,
    class_extra: i32,
    window_extra: i32,
    instance: Handle,
    icon: Handle,
    cursor: Handle,
    background: Handle,
    menu: *const u16,
    class_name: *const u16,
}

#[repr(C)]
struct Msg {
    window: Handle,
    message: u32,
    wparam: usize,
    lparam: isize,
    time: u32,
    x: i32,
    y: i32,
}

#[link(name = "user32")]
extern "system" {
    fn RegisterClassW(class: *const WndClass) -> u16;
    fn CreateWindowExW(ex: u32, class: *const u16, title: *const u16, style: u32, x: i32, y: i32, w: i32, h: i32,
        parent: Handle, menu: Handle, instance: Handle, param: *mut u8) -> Handle;
    fn PeekMessageW(msg: *mut Msg, window: Handle, min: u32, max: u32, remove: u32) -> i32;
    fn DispatchMessageW(msg: *const Msg) -> isize;
    fn DefWindowProcW(window: Handle, message: u32, wparam: usize, lparam: isize) -> isize;
}

#[link(name = "kernel32")]
extern "system" {
    fn LoadLibraryA(name: *const u8) -> Handle;
    fn GetProcAddress(module: Handle, name: *const u8) -> Option<unsafe extern "system" fn() -> isize>;
}

/// DXGI_SWAP_CHAIN_DESC
#[repr(C)]
struct SwapChainDesc {
    width: u32,
    height: u32,
    refresh_rate: [u32; 2],
    format: u32,
    scanlines: u32,
    scaling: u32,
    samples: [u32; 2],
    usage: u32,
    buffers: u32,
    window: Handle,
    windowed: i32,
    effect: u32,
    flags: u32,
}

type CreateDevice = unsafe extern "system" fn(usize, u32, usize, u32, usize, u32, u32, *const SwapChainDesc, *mut *mut *mut usize,
    *mut usize, usize, *mut usize) -> i32;
type Present = unsafe extern "system" fn(*mut *mut usize, u32, u32) -> i32;

/// Draws empty frames.
struct Screen(*mut *mut usize);

impl Screen {
    fn new(window: Handle) -> Self {
        let desc = SwapChainDesc { width: 200, height: 100, refresh_rate: [0, 1], format: 28, scanlines: 0, scaling: 0, samples: [1, 0],
            usage: 0x20, buffers: 2, window, windowed: 1, effect: 4, flags: 0 };
        let (mut chain, mut device, mut context) = (ptr::null_mut(), 0, 0);
        unsafe {
            let create = GetProcAddress(LoadLibraryA(b"d3d11.dll\0".as_ptr()), b"D3D11CreateDeviceAndSwapChain\0".as_ptr()).unwrap();
            let create: CreateDevice = std::mem::transmute(create);
            assert_eq!(create(0, 1, 0, 0, 0, 0, 7, &desc, &mut chain, &mut device, 0, &mut context), 0);
        }
        Screen(chain)
    }

    fn present(&self) {
        unsafe {
            let present: Present = std::mem::transmute(*(*self.0).add(8));
            present(self.0, 0, 0);
        }
    }
}

const WM_CLOSE: u32 = 0x10;
const WS_VISIBLE: u32 = 0x1000_0000;
const WS_OVERLAPPEDWINDOW: u32 = 0x00CF_0000;
const PM_REMOVE: u32 = 1;

static IGNORE_CLOSE: AtomicBool = AtomicBool::new(false);

unsafe extern "system" fn window_proc(window: Handle, message: u32, wparam: usize, lparam: isize) -> isize {
    if message == WM_CLOSE {
        if !IGNORE_CLOSE.load(Ordering::SeqCst) {
            process::exit(0);
        }
        return 0;
    }
    DefWindowProcW(window, message, wparam, lparam)
}

fn wide(text: &str) -> Vec<u16> {
    text.encode_utf16().chain([0]).collect()
}

fn unix_time() -> f64 {
    SystemTime::UNIX_EPOCH.elapsed().unwrap().as_secs_f64()
}

/// From the environment, or from a file `NAME.txt` next to the exe: an elevated wotperf doesn't pass its environment on.
fn number(name: &str, default: u64) -> u64 {
    let file = env::current_exe().unwrap().with_file_name(format!("{name}.txt"));
    env::var(name).or_else(|_| fs::read_to_string(file).map(|t| t.trim().to_string())).ok().and_then(|v| v.parse().ok()).unwrap_or(default)
}

struct Bridge(PathBuf);

impl Bridge {
    fn publish(&self, json: &str) {
        let mut file = fs::OpenOptions::new().append(true).create(true).open(self.0.join("bridge.jsonl")).unwrap();
        writeln!(file, "{json}").unwrap();
    }
}

fn main() {
    let mode = env::var("FAKEGAME_MODE").unwrap_or_else(|_| "normal".into());
    let battle_ms = number("FAKEGAME_BATTLE_MS", 1500);
    let max = Duration::from_millis(number("FAKEGAME_MAX_MS", 60_000));
    let exe_dir = env::current_exe().unwrap().parent().unwrap().to_path_buf();
    // So that a test can find and stop this process, and only this one.
    fs::write(exe_dir.join("fake.pid"), process::id().to_string()).unwrap();

    IGNORE_CLOSE.store(mode == "ignore_both", Ordering::SeqCst);
    let class = wide("FakeWorldOfTanks");
    let title = wide("Fake World of Tanks");
    let window = unsafe {
        let class_def = WndClass { style: 0, proc: window_proc, class_extra: 0, window_extra: 0, instance: 0, icon: 0, cursor: 0,
            background: 0, menu: ptr::null(), class_name: class.as_ptr() };
        RegisterClassW(&class_def);
        // Visible, because wotperf only closes visible windows, but far off screen.
        CreateWindowExW(0, class.as_ptr(), title.as_ptr(), WS_OVERLAPPEDWINDOW | WS_VISIBLE, -3000, -3000, 200, 100, 0, 0, 0, ptr::null_mut())
    };
    let work = Duration::from_micros(number("FAKEGAME_WORK_US", 0));
    let screen = (!work.is_zero()).then(|| Screen::new(window));

    // Like the real game, which saves the window mode it was started with.
    let preferences = exe_dir.join("../../preferences.xml");
    if let (Some(at), Ok(old)) = (env::args().position(|a| a == "-borderless"), fs::read(&preferences)) {
        assert_eq!(env::args().nth(at + 1).as_deref(), Some("1"));
        let part = old.windows(19).position(|w| w == b"<devicePreferences>").unwrap();
        let (mut new, text) = (old[..part].to_vec(), String::from_utf8_lossy(&old[part..]).into_owned());
        let end = text.find("</devicePreferences>").unwrap();
        new.extend(text[..end].replace("> 1 <", "> 2 <").replace("> 0 <", "> 1440 <").bytes());
        new.extend(&old[part + end..]);
        fs::write(&preferences, new).unwrap();
    }

    let bridge = env::var_os("WOTPERF_RUN_DIR").map(|dir| Bridge(dir.into()));
    // What the runner promises the game: started as `win64\WorldOfTanks.exe <replay>`, with the variable set.
    let replay = env::args().nth(1).filter(|a| a.ends_with(".wotreplay") && fs::metadata(a).is_ok());
    let in_win64 = env::current_dir().ok().and_then(|d| d.file_name().map(|n| n == "win64")) == Some(true);
    let mut problem = None;
    if replay.is_none() {
        problem = Some("no replay file given");
    } else if !in_win64 {
        problem = Some("not started in win64");
    }
    if let (Some(bridge), Some(problem)) = (&bridge, problem) {
        bridge.publish(&format!(r#"{{"state":"error","message":"fake game: {problem}"}}"#));
    }

    let start = Instant::now();
    let mut stage = 0;
    loop {
        unsafe {
            let mut msg: Msg = std::mem::zeroed();
            while PeekMessageW(&mut msg, 0, 0, 0, PM_REMOVE) != 0 {
                DispatchMessageW(&msg);
            }
        }
        let t = start.elapsed().as_millis() as u64;
        if t > max.as_millis() as u64 {
            process::exit(0);
        }
        if let Some(bridge) = bridge.as_ref().filter(|_| problem.is_none()) {
            if !matches!(mode.as_str(), "ignore_quit" | "ignore_both") && bridge.0.join("quit").exists() {
                process::exit(0);
            }
            let now = |state: &str, how: &str, time: f64| {
                format!(r#"{{"state":"{state}","time":{},"replay_time":{time},"how":"{how}"}}"#, unix_time())
            };
            let battle = 800 + battle_ms;
            match stage {
                0 => bridge.publish(r#"{"state":"loading"}"#),
                1 if t >= 400 && mode != "never_loads" => bridge.publish(r#"{"state":"countdown"}"#),
                2 if t >= 800 => bridge.publish(&now("battle", "", 0.0)),
                3 if mode == "crash" && t >= 800 + battle_ms / 2 => process::exit(3),
                3 if mode == "error" && t >= 800 + battle_ms / 2 => {
                    bridge.publish(r#"{"state":"error","message":"fake game: planned error"}"#)
                }
                3 if t >= battle => {
                    let how = if mode == "early" { "replay_ended" } else { "afterbattle" };
                    bridge.publish(&now("ended", how, battle_ms as f64 / 1000.0));
                }
                _ => {
                    if let Some(screen) = &screen {
                        let started = Instant::now();
                        while started.elapsed() < work {}
                        screen.present();
                        thread::sleep(Duration::from_millis(3));
                    } else {
                        thread::sleep(Duration::from_millis(20));
                    }
                    continue;
                }
            }
            stage += 1;
        }
        thread::sleep(Duration::from_millis(20));
    }
}
