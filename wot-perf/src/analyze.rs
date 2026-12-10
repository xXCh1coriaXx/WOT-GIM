//! Explains where the game's main thread spent its time.
use crate::{etw::read::{STATE_WAITING, Sample, StackId, Trace}, symbols::{Frame, Owner, Symbols}};
use std::collections::{BTreeMap, HashMap};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub enum Cause {
    Computing,
    Limiter,
    /// Inside TBB itself: spinning for workers or handing out tasks.
    TaskLibrary,
    Lock,
    /// Another game thread had to finish something first.
    Thread,
    Gpu,
    Disk,
    Sleep,
    /// Ready to run, but every core was taken or Windows hadn't started it yet.
    NoCore,
    /// Gave up its turn while spinning.
    Yield,
    OtherWait,
    /// The cost of the trace itself.
    Tracing,
}

impl Cause {
    pub fn text(self) -> &'static str {
        match self {
            Cause::Computing => "Computing",
            Cause::Limiter => "RivaTuner FPS limiter",
            Cause::TaskLibrary => "Inside TBB (spinning for workers or handing out tasks)",
            Cause::Lock => "Waiting for a lock",
            Cause::Thread => "Waiting for another game thread",
            Cause::Gpu => "Waiting for the GPU or display",
            Cause::Disk => "Waiting for the disk",
            Cause::Sleep => "Sleeping on a timer",
            Cause::NoCore => "Ready, waiting for a CPU core",
            Cause::Yield => "Gave up its turn while spinning",
            Cause::OtherWait => "Other wait",
            Cause::Tracing => "Cost of this trace",
        }
    }
}

/// Time with the same cause at the same place.
#[derive(Debug)]
pub struct Group {
    pub cause: Cause,
    pub ms: f64,
    /// The part of `ms` that fell into slow frames.
    pub slow_ms: f64,
    /// Samples when computing, waits otherwise.
    pub count: usize,
    /// The function responsible, then its callers.
    pub place: Vec<(String, Owner)>,
    /// Who ended the waits, with their share of the time in ms.
    pub wakers: Vec<(String, f64)>,
    /// What the waking game thread was running during the waits, in ms. The rest of the time it wasn't running.
    pub meanwhile: Vec<(String, f64)>,
}

/// One frame on the trace's clock.
#[derive(Debug, Clone, Copy)]
pub struct Span {
    pub start: i64,
    pub end: i64,
    pub slow: bool,
}

pub struct Report {
    pub main_tid: u32,
    pub seconds: f64,
    pub causes: BTreeMap<Cause, f64>,
    /// CPU time of every game thread in ms, busiest first.
    pub threads: Vec<(u32, String, f64)>,
    /// Where functions start in their file, for functions seen in this trace.
    pub addresses: HashMap<String, u32>,
    pub groups: Vec<Group>,
    /// Function, owner, ms in itself or anything it called.
    pub inclusive: Vec<(String, Owner, f64)>,
}

const LOCKS: &[&str] = &[
    "RtlAcquireSRWLockExclusive", "RtlAcquireSRWLockShared", "RtlEnterCriticalSection", "RtlpEnterCriticalSectionContended",
    "RtlpWaitOnCriticalSection", "_Mtx_lock", "mtx_do_lock",
];
const SLEEPS: &[&str] = &["NtDelayExecution", "ZwDelayExecution"];
const YIELDS: &[&str] = &["NtYieldExecution", "ZwYieldExecution", "SwitchToThread"];
const PAGE_FAULTS: &[&str] = &["MmAccessFault", "KiPageFault", "MiIssueHardFault"];
const GPU_MODULES: &[&str] = &["dxgi.dll", "d3d11.dll", "dxgkrnl.sys", "dxgmms2.sys", "dxgmms1.sys"];
const DISK_MODULES: &[&str] = &["storport.sys", "ntfs.sys", "stornvme.sys", "classpnp.sys", "fltmgr.sys"];

fn is_system(frame: &Frame) -> bool {
    matches!(frame.owner, Owner::Kernel | Owner::Windows | Owner::GraphicsDriver)
}

/// The innermost frame that isn't Windows, the driver or the C++ runtime.
fn culprit(stack: &[Frame]) -> Option<usize> {
    stack.iter().position(|f| !is_system(f))
}

fn touches(stack: &[Frame], modules: &[&str]) -> bool {
    stack.iter().any(|f| f.owner == Owner::GraphicsDriver && modules == GPU_MODULES || modules.contains(&&*f.module))
}

pub fn running_cause(stack: &[Frame]) -> Cause {
    let kernel = stack.iter().take_while(|f| f.owner == Owner::Kernel);
    if kernel.filter_map(|f| f.name.as_ref()).any(|n| n.starts_with("Etwp") || n.contains("WalkFrameChain")) {
        return Cause::Tracing;
    }
    match culprit(stack).map(|i| stack[i].owner) {
        Some(Owner::Limiter) => Cause::Limiter,
        Some(Owner::TaskLibrary) => Cause::TaskLibrary,
        _ => Cause::Computing,
    }
}

/// `waker` is the stack that ended the wait, and `by_game` says if a game thread did it.
pub fn waiting_cause(stack: &[Frame], waiting: bool, waker: &[Frame], by_game: bool) -> Cause {
    let calls = |names: &[&str]| stack.iter().any(|f| f.is(names));
    // Only what happened below the responsible function counts. Callers say nothing about the wait.
    let below = &stack[..culprit(stack).unwrap_or(stack.len())];
    let from_user_code = waker.iter().any(|f| f.owner != Owner::Kernel);
    if running_cause(stack) == Cause::Limiter {
        Cause::Limiter
    } else if calls(YIELDS) {
        Cause::Yield
    } else if !waiting {
        Cause::NoCore
    } else if calls(SLEEPS) {
        Cause::Sleep
    } else if touches(waker, DISK_MODULES) || calls(PAGE_FAULTS) {
        Cause::Disk
    } else if touches(below, GPU_MODULES) || touches(waker, GPU_MODULES) && !from_user_code {
        Cause::Gpu
    } else if calls(LOCKS) {
        Cause::Lock
    } else if by_game && from_user_code {
        Cause::Thread
    } else {
        Cause::OtherWait
    }
}

/// The responsible function and its callers, without Windows in between. Runs of frames inside
/// RivaTuner, TBB or Python count as one: their inner functions aren't ours to change.
fn place(cause: Cause, stack: &[Frame]) -> Vec<(String, Owner)> {
    if cause == Cause::Tracing {
        return vec![("Windows event tracing".into(), Owner::Kernel)];
    }
    let Some(first) = culprit(stack) else {
        let top = stack.iter().find(|f| f.owner != Owner::Kernel).or(stack.first());
        return vec![top.map_or(("no call stack".into(), Owner::Other), |f| (f.label(), f.owner))];
    };
    let mut frames: Vec<&Frame> = stack[first..].iter().filter(|f| !is_system(f)).collect();
    frames.dedup_by(|a, b| a.owner == b.owner && matches!(a.owner, Owner::Limiter | Owner::TaskLibrary | Owner::Script));
    let mut names: Vec<(String, Owner)> = frames.into_iter().map(|f| (match f.owner {
        Owner::Limiter | Owner::TaskLibrary => f.module.to_string(),
        _ => f.label(),
    }, f.owner)).collect();
    names.dedup();
    names.truncate(40);
    names
}

/// A place in one line: the function and its nearest callers.
pub fn line(place: &[(String, Owner)]) -> String {
    place.iter().take(6).map(|p| p.0.as_str()).collect::<Vec<_>>().join(" < ")
}

pub fn busiest_thread(trace: &Trace) -> Option<u32> {
    let mut counts: HashMap<u32, usize> = HashMap::new();
    for s in &trace.samples {
        *counts.entry(s.tid).or_default() += 1;
    }
    counts.into_iter().max_by_key(|c| c.1).map(|c| c.0)
}

#[derive(Default)]
struct Tally {
    ms: f64,
    slow_ms: f64,
    count: usize,
    wakers: HashMap<String, f64>,
    meanwhile: HashMap<String, f64>,
}

/// The first and last moment of a trace.
pub fn extent(trace: &Trace) -> Option<(i64, i64)> {
    Some((trace.switches.iter().map(|s| s.time).min()?, trace.switches.iter().map(|s| s.time).max()?))
}

/// `spans` are the game's frames in time order. They are only used to tell slow frames from the rest.
pub fn analyze(trace: &Trace, symbols: &mut Symbols, spans: &[Span]) -> Option<Report> {
    let main_tid = busiest_thread(trace)?;
    let ms = |ticks: i64| ticks as f64 * 1000.0 / trace.frequency as f64;
    let mut stacks: HashMap<StackId, Vec<Frame>> = HashMap::new();
    let slow = |time: i64| {
        let i = spans.partition_point(|s| s.start <= time);
        i > 0 && spans[i - 1].slow && time < spans[i - 1].end
    };
    let mut frames = |id: StackId| stacks.entry(id)
        .or_insert_with(|| trace.stacks[id as usize].iter().map(|&a| symbols.frame(a)).collect()).clone();

    let mut tallies: HashMap<(Cause, Vec<(String, Owner)>), Tally> = HashMap::new();
    let mut add = |cause, stack: &[Frame], time: i64, ms: f64, waker: Option<String>, meanwhile: Vec<String>| {
        let tally = tallies.entry((cause, place(cause, stack))).or_default();
        tally.ms += ms;
        tally.slow_ms += if slow(time) { ms } else { 0.0 };
        tally.count += 1;
        if let Some(waker) = waker {
            *tally.wakers.entry(waker).or_default() += ms;
        }
        for place in meanwhile {
            *tally.meanwhile.entry(place).or_default() += 1.0; // one sample is one millisecond
        }
    };

    // Waits: from leaving the CPU to being woken, then until it really runs again.
    let mut running: HashMap<u32, Vec<&Sample>> = HashMap::new();
    for s in &trace.samples {
        running.entry(s.tid).or_default().push(s);
    }
    let readies: Vec<_> = trace.readies.iter().filter(|r| r.tid == main_tid).collect();
    let mut left = None;
    let (mut off, mut first, mut last) = (0, i64::MAX, 0);
    for s in &trace.switches {
        (first, last) = (first.min(s.time), last.max(s.time));
        if s.old_tid == main_tid {
            left = Some(s);
        }
        if s.new_tid == main_tid && let Some(out) = left.take() {
            off += s.time - out.time;
            let stack = frames(s.stack);
            let waiting = out.old_state == STATE_WAITING;
            let next = readies.get(readies.partition_point(|r| r.time < out.time)).filter(|r| waiting && r.time <= s.time);
            let woken = next.map_or(if waiting { s.time } else { out.time }, |r| r.time);
            let waker = next.map(|r| frames(r.stack)).unwrap_or_default();
            let by_game = next.is_some_and(|r| trace.threads.contains_key(&r.by_tid));
            let cause = waiting_cause(&stack, waiting, &waker, by_game);
            let name = next.map(|r| waker_name(trace, r.by_tid, &waker));
            if waiting {
                let mut meanwhile = Vec::new();
                if let Some(samples) = next.filter(|_| by_game).and_then(|r| running.get(&r.by_tid)) {
                    let start = samples.partition_point(|x| x.time < out.time);
                    for sample in samples[start..].iter().take_while(|x| x.time < woken) {
                        let stack = frames(sample.stack);
                        meanwhile.push(line(&place(running_cause(&stack), &stack)));
                    }
                }
                add(cause, &stack, out.time, ms(woken - out.time), name, meanwhile);
                add(Cause::NoCore, &stack, woken, ms(s.time - woken), None, Vec::new());
            } else {
                add(cause, &stack, out.time, ms(s.time - out.time), None, Vec::new());
            }
        }
    }

    // Computing: each sample stands for an equal part of the time on the CPU.
    let samples: Vec<_> = trace.samples.iter().filter(|s| s.tid == main_tid).collect();
    let total = last - first;
    let each = ms(total - off) / samples.len().max(1) as f64;
    let mut inclusive: HashMap<String, (Owner, f64)> = HashMap::new();
    for s in &samples {
        let stack = frames(s.stack);
        let cause = running_cause(&stack);
        add(cause, &stack, s.time, each, None, Vec::new());
        if !matches!(cause, Cause::Limiter | Cause::Tracing) {
            let mut seen: Vec<(String, Owner)> = stack.iter().filter(|f| !is_system(f)).map(|f| (f.label(), f.owner)).collect();
            seen.sort_by(|a, b| a.0.cmp(&b.0));
            seen.dedup_by(|a, b| a.0 == b.0);
            for (name, owner) in seen {
                inclusive.entry(name).or_insert((owner, 0.0)).1 += each;
            }
        }
    }

    let mut causes = BTreeMap::new();
    let mut groups: Vec<Group> = tallies.into_iter().map(|((cause, place), tally)| {
        *causes.entry(cause).or_default() += tally.ms;
        let ranked = |map: HashMap<String, f64>| {
            let mut rows: Vec<_> = map.into_iter().collect();
            rows.sort_by(|a, b| b.1.total_cmp(&a.1));
            rows
        };
        Group {
            cause, ms: tally.ms, slow_ms: tally.slow_ms, count: tally.count, place,
            wakers: ranked(tally.wakers), meanwhile: ranked(tally.meanwhile),
        }
    }).collect();
    groups.sort_by(|a, b| b.ms.total_cmp(&a.ms));
    let mut inclusive: Vec<_> = inclusive.into_iter().map(|(name, (owner, ms))| (name, owner, ms)).collect();
    inclusive.sort_by(|a, b| b.2.total_cmp(&a.2));
    let mut threads: Vec<_> = running.iter()
        .map(|(tid, samples)| (*tid, trace.threads.get(tid).map_or(String::new(), |t| t.name.clone()), samples.len() as f64 * each))
        .collect();
    threads.sort_by(|a, b| b.2.total_cmp(&a.2));
    let addresses = stacks.values().flatten().filter(|f| !is_system(f)).map(|f| (f.label(), f.start)).collect();
    Some(Report { main_tid, seconds: ms(total) / 1000.0, causes, threads, addresses, groups, inclusive })
}

fn waker_name(trace: &Trace, tid: u32, stack: &[Frame]) -> String {
    if !stack.iter().any(|f| f.owner != Owner::Kernel) {
        let module = stack.iter().find(|f| &*f.module != "ntoskrnl.exe").or(stack.first());
        return format!("Windows, {}", module.map_or("no stack".into(), Frame::label));
    }
    let code = line(&place(Cause::Thread, stack));
    match trace.threads.get(&tid) {
        Some(thread) if !thread.name.is_empty() => format!("thread '{}', {code}", thread.name),
        Some(_) => format!("thread {tid}, {code}"),
        None => format!("another program, {code}"),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn stack(frames: &[(&str, Owner, &str)]) -> Vec<Frame> {
        frames.iter().map(|&(module, owner, name)| Frame { module: module.into(), owner, start: 1, name: Some(name.into()) }).collect()
    }
    const KERNEL: (&str, Owner, &str) = ("ntoskrnl.exe", Owner::Kernel, "KiSwapThread");
    const GAME: (&str, Owner, &str) = ("worldoftanks.exe", Owner::Game, "Frame::update");

    #[test]
    fn waits_are_told_apart() {
        let signal = stack(&[KERNEL, ("ntdll.dll", Owner::Windows, "NtSetEvent"), GAME]);
        let interrupt = stack(&[KERNEL, ("dxgkrnl.sys", Owner::Kernel, "VSync")]);
        let wait = |name| stack(&[KERNEL, ("ntdll.dll", Owner::Windows, name), GAME]);
        assert_eq!(waiting_cause(&wait("NtWaitForSingleObject"), true, &signal, true), Cause::Thread);
        assert_eq!(waiting_cause(&wait("NtWaitForSingleObject"), true, &signal, false), Cause::OtherWait);
        assert_eq!(waiting_cause(&wait("NtWaitForSingleObject"), true, &interrupt, true), Cause::Gpu);
        assert_eq!(waiting_cause(&wait("RtlEnterCriticalSection"), true, &signal, true), Cause::Lock);
        assert_eq!(waiting_cause(&wait("NtDelayExecution"), true, &[], false), Cause::Sleep);
        assert_eq!(waiting_cause(&wait("NtYieldExecution"), false, &[], false), Cause::Yield);
        assert_eq!(waiting_cause(&wait("NtWaitForSingleObject"), false, &[], false), Cause::NoCore);
    }

    #[test]
    fn limiter_is_not_game_work() {
        let clock = ("ntdll.dll", Owner::Windows, "RtlQueryPerformanceCounter");
        let hook = ("rtsshooks64.dll", Owner::Limiter, "x");
        assert_eq!(running_cause(&stack(&[clock, hook, GAME])), Cause::Limiter);
        // The real Present also goes through the hook. That part isn't limiter time when our proxy does the work.
        assert_eq!(running_cause(&stack(&[("proxy", Owner::Proxy, "Present"), hook, GAME])), Cause::Computing);
        assert_eq!(running_cause(&stack(&[clock, GAME, hook])), Cause::Computing);
    }
}
