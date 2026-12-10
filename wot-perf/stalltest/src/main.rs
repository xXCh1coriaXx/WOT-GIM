// Fake game with known stall causes, for checking the ETW profiler against ground truth.
use std::fs;
use std::hint::black_box;
use std::os::raw::c_void;
use std::sync::atomic::{AtomicBool, AtomicIsize, AtomicU32, Ordering::SeqCst};
use std::thread;

#[link(name = "kernel32")]
extern "system" {
    fn QueryPerformanceCounter(count: *mut i64) -> i32;
    fn QueryPerformanceFrequency(freq: *mut i64) -> i32;
    fn GetCurrentThread() -> isize;
    fn GetCurrentThreadId() -> u32;
    fn SetThreadDescription(thread: isize, desc: *const u16) -> i32;
    fn CreateEventW(attr: *mut c_void, manual: i32, initial: i32, name: *const u16) -> isize;
    fn SetEvent(event: isize) -> i32;
    fn WaitForSingleObject(handle: isize, ms: u32) -> u32;
    fn Sleep(ms: u32);
    fn AcquireSRWLockExclusive(lock: *mut isize);
    fn ReleaseSRWLockExclusive(lock: *mut isize);
}

const INFINITE: u32 = 0xFFFF_FFFF;
const CAUSES: [&str; 4] = ["stall_compute", "stall_lock", "stall_worker", "stall_sleep"];

// The kind of Windows lock C++ games use. Rust's own Mutex waits in another way.
static LOCK: AtomicIsize = AtomicIsize::new(0);
static HOLDER_READY: AtomicBool = AtomicBool::new(false);
static HEAVY: AtomicBool = AtomicBool::new(false);
static EV_WORK: AtomicIsize = AtomicIsize::new(0); // main -> worker
static EV_WORK_DONE: AtomicIsize = AtomicIsize::new(0); // worker -> main
static EV_LOCK: AtomicIsize = AtomicIsize::new(0); // main -> lock-holder
static WORKER_TID: AtomicU32 = AtomicU32::new(0);
static HOLDER_TID: AtomicU32 = AtomicU32::new(0);

fn qpc() -> i64 {
    let mut v = 0i64;
    unsafe { QueryPerformanceCounter(&mut v) };
    v
}

fn qpf() -> i64 {
    let mut v = 0i64;
    unsafe { QueryPerformanceFrequency(&mut v) };
    v
}

fn name_current_thread(name: &str) {
    let w: Vec<u16> = name.encode_utf16().chain(std::iter::once(0)).collect();
    unsafe { SetThreadDescription(GetCurrentThread(), w.as_ptr()) };
}

fn new_event() -> isize {
    unsafe { CreateEventW(std::ptr::null_mut(), 0, 0, std::ptr::null()) }
}

#[inline(never)]
fn busy(iters: u64) -> u64 {
    let mut x = 0x9E37_79B9_7F4A_7C15u64;
    for i in 0..iters {
        x = black_box(x.wrapping_mul(6364136223846793005).wrapping_add(i));
    }
    x
}

/// Spins on the CPU for 20 ms of wall time.
#[inline(never)]
fn spin_20ms() -> u64 {
    let end = qpc() + qpf() / 50;
    let mut acc = 0u64;
    while qpc() < end {
        acc = acc.wrapping_add(busy(20_000));
    }
    acc
}

#[inline(never)]
#[no_mangle]
pub extern "C" fn stall_compute() -> u64 {
    black_box(spin_20ms()).wrapping_add(1)
}

#[inline(never)]
#[no_mangle]
pub extern "C" fn stall_lock() -> u64 {
    // Ask the holder to take the lock, and wait until it really owns it.
    HOLDER_READY.store(false, SeqCst);
    unsafe { SetEvent(EV_LOCK.load(SeqCst)) };
    while !HOLDER_READY.load(SeqCst) {
        thread::yield_now();
    }
    unsafe {
        AcquireSRWLockExclusive(LOCK.as_ptr());
        ReleaseSRWLockExclusive(LOCK.as_ptr());
    }
    2
}

#[inline(never)]
#[no_mangle]
pub extern "C" fn worker_heavy() -> u64 {
    spin_20ms().wrapping_add(1)
}

#[inline(never)]
#[no_mangle]
pub extern "C" fn stall_worker() -> u64 {
    HEAVY.store(true, SeqCst);
    unsafe {
        SetEvent(EV_WORK.load(SeqCst));
        WaitForSingleObject(EV_WORK_DONE.load(SeqCst), INFINITE);
    }
    3
}

#[inline(never)]
#[no_mangle]
pub extern "C" fn stall_sleep() -> u64 {
    unsafe { Sleep(20) };
    4
}

fn calibrate() -> u64 {
    // Returns iterations of busy() that take about 4 ms.
    let freq = qpf() as f64;
    let mut iters = 1_000_000u64;
    for _ in 0..3 {
        let t = qpc();
        black_box(busy(iters));
        let ms = (qpc() - t) as f64 * 1000.0 / freq;
        iters = ((iters as f64) * 4.0 / ms.max(1e-6)) as u64;
    }
    iters
}

fn ms(start: i64, end: i64, freq: i64) -> f64 {
    (end - start) as f64 * 1000.0 / freq as f64
}

fn main() {
    let mut secs = 10.0f64;
    let mut out = "truth.csv".to_string();
    let mut no_stalls = false;
    let mut args = std::env::args().skip(1);
    while let Some(a) = args.next() {
        match a.as_str() {
            "--seconds" => secs = args.next().expect("--seconds needs a value").parse().expect("bad seconds"),
            "--out" => out = args.next().expect("--out needs a value"),
            "--no-stalls" => no_stalls = true,
            _ => {
                eprintln!("usage: stalltest [--seconds N] [--out truth.csv] [--no-stalls]");
                std::process::exit(2);
            }
        }
    }

    name_current_thread("main");
    let freq = qpf();
    let iters4 = calibrate();
    let iters1 = iters4 / 4;

    let work = new_event();
    let done = new_event();
    let lock_ev = new_event();
    EV_WORK.store(work, SeqCst);
    EV_WORK_DONE.store(done, SeqCst);
    EV_LOCK.store(lock_ev, SeqCst);

    thread::Builder::new()
        .name("worker".into())
        .spawn(move || {
            name_current_thread("worker");
            WORKER_TID.store(unsafe { GetCurrentThreadId() }, SeqCst);
            loop {
                unsafe { WaitForSingleObject(work, INFINITE) };
                if HEAVY.swap(false, SeqCst) {
                    black_box(worker_heavy());
                } else {
                    black_box(busy(iters1));
                }
                unsafe { SetEvent(done) };
            }
        })
        .unwrap();

    thread::Builder::new()
        .name("lock-holder".into())
        .spawn(move || {
            name_current_thread("lock-holder");
            HOLDER_TID.store(unsafe { GetCurrentThreadId() }, SeqCst);
            loop {
                unsafe { WaitForSingleObject(lock_ev, INFINITE) };
                unsafe { AcquireSRWLockExclusive(LOCK.as_ptr()) };
                HOLDER_READY.store(true, SeqCst);
                unsafe { Sleep(20) };
                unsafe { ReleaseSRWLockExclusive(LOCK.as_ptr()) };
            }
        })
        .unwrap();

    // Let both helper threads reach their wait before timing starts.
    thread::sleep(std::time::Duration::from_millis(50));

    let deadline = qpc() + (secs * freq as f64) as i64;
    let mut rows: Vec<(u64, i64, i64, &'static str)> = Vec::new();
    let mut frame = 0u64;
    while qpc() < deadline {
        frame += 1;
        let fs = qpc();
        black_box(busy(iters4));
        unsafe {
            SetEvent(work);
            WaitForSingleObject(done, INFINITE);
        }
        let cause = if !no_stalls && frame % 20 == 0 {
            CAUSES[((frame / 20 - 1) % 4) as usize]
        } else {
            "none"
        };
        match cause {
            "stall_compute" => black_box(stall_compute()),
            "stall_lock" => black_box(stall_lock()),
            "stall_worker" => black_box(stall_worker()),
            "stall_sleep" => black_box(stall_sleep()),
            _ => 0,
        };
        let fe = qpc();
        rows.push((frame, fs, fe, cause));
    }

    let mut csv = String::from("frame,start_qpc,end_qpc,cause\n");
    for r in &rows {
        csv.push_str(&format!("{},{},{},{}\n", r.0, r.1, r.2, r.3));
    }
    fs::write(&out, csv).expect("cannot write truth csv");

    let mut normal: Vec<f64> = rows.iter().filter(|r| r.3 == "none").map(|r| ms(r.1, r.2, freq)).collect();
    normal.sort_by(|a, b| a.partial_cmp(b).unwrap());
    let n = normal.len();
    let median = if n == 0 { 0.0 } else if n % 2 == 1 { normal[n / 2] } else { (normal[n / 2 - 1] + normal[n / 2]) / 2.0 };
    let mean = if n == 0 { 0.0 } else { normal.iter().sum::<f64>() / n as f64 };

    let mut causes = Vec::new();
    for name in CAUSES {
        let v: Vec<f64> = rows.iter().filter(|r| r.3 == name).map(|r| ms(r.1, r.2, freq)).collect();
        let m = if v.is_empty() { 0.0 } else { v.iter().sum::<f64>() / v.len() as f64 };
        causes.push(format!("\"{}\":{{\"count\":{},\"mean_ms\":{:.3}}}", name, v.len(), m));
    }

    println!(
        "{{\"pid\":{},\"main_tid\":{},\"worker_tid\":{},\"lock_holder_tid\":{},\"qpc_freq\":{},\"frames\":{},\"normal_median_ms\":{:.3},\"normal_mean_ms\":{:.3},\"causes\":{{{}}}}}",
        std::process::id(),
        unsafe { GetCurrentThreadId() },
        WORKER_TID.load(SeqCst),
        HOLDER_TID.load(SeqCst),
        freq,
        rows.len(),
        median,
        mean,
        causes.join(",")
    );
}
