//! Reads a kernel trace file into plain data for one process.
//!
//! Two passes: the first finds processes, threads and modules (some traces only list them at the
//! end), the second collects that process' events and joins them to their call stacks.
use super::*;
use std::{collections::HashMap, ffi::c_void, io, mem, os::windows::ffi::OsStrExt, path::Path, ptr, time::SystemTime};
use windows_sys::Win32::{Foundation::*, System::Diagnostics::Etw::*};

#[derive(Debug, Clone)]
pub struct Image {
    pub pid: u32,
    pub base: u64,
    pub size: u64,
    /// Link time of the file, to tell if it changed since.
    pub timestamp: u32,
    pub path: String,
}

#[derive(Debug, Clone, Default)]
pub struct Thread {
    pub pid: u32,
    pub name: String,
}

/// Index into `Trace::stacks`. 0 is "no stack".
pub type StackId = u32;

#[derive(Debug, Clone, Copy)]
pub struct Switch {
    pub time: i64,
    pub new_tid: u32,
    pub old_tid: u32,
    pub old_state: u8,
    /// Where the incoming thread had stopped.
    pub stack: StackId,
}

#[derive(Debug, Clone, Copy)]
pub struct Ready {
    pub time: i64,
    pub by_tid: u32,
    pub tid: u32,
    pub stack: StackId,
}

#[derive(Debug, Clone, Copy)]
pub struct Sample {
    pub time: i64,
    pub tid: u32,
    pub stack: StackId,
}

pub struct Trace {
    pub pid: u32,
    /// When the trace file was finished.
    pub recorded: SystemTime,
    pub frequency: i64,
    pub events_lost: u32,
    pub images: Vec<Image>,
    pub threads: HashMap<u32, Thread>,
    /// Innermost frame first.
    pub stacks: Vec<Vec<u64>>,
    pub switches: Vec<Switch>,
    pub readies: Vec<Ready>,
    pub samples: Vec<Sample>,
}

pub const STATE_WAITING: u8 = 5;

impl Image {
    pub fn module(&self) -> String {
        self.path.rsplit('\\').next().unwrap_or("").to_lowercase()
    }
}

struct Event<'a> {
    time: i64,
    tid: u32,
    cpu: u8,
    class: u32,
    kind: u8,
    data: &'a [u8],
}

impl Event<'_> {
    fn u32(&self, at: usize) -> u32 {
        self.data.get(at..at + 4).map_or(0, |b| u32::from_le_bytes(b.try_into().unwrap()))
    }
    fn u64(&self, at: usize) -> u64 {
        self.data.get(at..at + 8).map_or(0, |b| u64::from_le_bytes(b.try_into().unwrap()))
    }
    fn text(&self, at: usize) -> String {
        let units = self.data.get(at..).unwrap_or(&[]).chunks_exact(2).map(|b| u16::from_le_bytes([b[0], b[1]]));
        String::from_utf16_lossy(&units.take_while(|&c| c != 0).collect::<Vec<_>>())
    }
    fn addresses(&self, at: usize) -> Vec<u64> {
        let bytes = self.data.get(at..).unwrap_or(&[]).chunks_exact(8);
        bytes.map(|b| u64::from_le_bytes(b.try_into().unwrap())).filter(|&a| a != 0).collect()
    }
}

type Callback<'a> = &'a mut dyn FnMut(&Event);

unsafe extern "system" fn on_event(record: *mut EVENT_RECORD) {
    unsafe {
        let r = &*record;
        let data = if r.UserData.is_null() { &[][..] } else {
            std::slice::from_raw_parts(r.UserData.cast::<u8>(), r.UserDataLength as usize)
        };
        let callback = &mut *r.UserContext.cast::<Callback>();
        callback(&Event {
            time: r.EventHeader.TimeStamp,
            tid: r.EventHeader.ThreadId,
            cpu: r.BufferContext.Anonymous.Anonymous.ProcessorNumber,
            class: r.EventHeader.ProviderId.data1,
            kind: r.EventHeader.EventDescriptor.Opcode,
            data,
        });
    }
}

/// Calls `callback` for every event. Returns the clock frequency and the number of lost events.
fn each_event(file: &Path, mut callback: Callback) -> io::Result<(i64, u32)> {
    let mut path: Vec<u16> = file.as_os_str().encode_wide().chain([0]).collect();
    unsafe {
        let mut log: EVENT_TRACE_LOGFILEW = mem::zeroed();
        log.LogFileName = path.as_mut_ptr();
        log.Anonymous1.ProcessTraceMode = PROCESS_TRACE_MODE_EVENT_RECORD | PROCESS_TRACE_MODE_RAW_TIMESTAMP;
        log.Anonymous2.EventRecordCallback = Some(on_event);
        log.Context = (&mut callback as *mut Callback).cast::<c_void>();
        let handle = OpenTraceW(&mut log);
        if handle.Value == u64::MAX {
            return Err(io::Error::last_os_error());
        }
        let code = ProcessTrace(&handle, 1, ptr::null(), ptr::null());
        CloseTrace(handle);
        if code != ERROR_SUCCESS {
            return Err(io::Error::from_raw_os_error(code as i32));
        }
        Ok((log.LogfileHeader.PerfFreq, log.LogfileHeader.Anonymous2.Anonymous.EventsLost))
    }
}

/// Which list a stack belongs to.
#[derive(Clone, Copy)]
enum Owner {
    Switch(usize),
    Ready(usize),
    Sample(usize),
}

/// Pieces of call stacks. Windows stores the kernel and the user half apart, and may store a key
/// first and the addresses for that key later.
#[derive(Default)]
struct Pieces {
    addresses: Vec<Vec<u64>>,
    by_key: HashMap<u64, usize>,
    of: HashMap<(i64, u32), (Vec<Owner>, Vec<usize>)>,
}

impl Pieces {
    fn expect(&mut self, time: i64, tid: u32, owner: Owner) {
        self.of.entry((time, tid)).or_default().0.push(owner);
    }

    fn on_stack(&mut self, e: &Event) {
        let event = (e.u64(0) as i64, e.u32(12));
        match e.kind {
            32 => if let Some((_, pieces)) = self.of.get_mut(&event) {
                pieces.push(self.addresses.len());
                self.addresses.push(e.addresses(16));
            },
            37 | 38 => if let Some((_, pieces)) = self.of.get_mut(&event) {
                let index = *self.by_key.entry(e.u64(16)).or_insert_with(|| {
                    self.addresses.push(Vec::new());
                    self.addresses.len() - 1
                });
                pieces.push(index);
            },
            // The addresses behind a key. The key can mean another stack afterwards.
            35 | 36 => if let Some(index) = self.by_key.remove(&e.u64(0)) {
                self.addresses[index] = e.addresses(8);
            },
            _ => {}
        }
    }

    fn finish(self, trace: &mut Trace) {
        let mut ids: HashMap<Vec<u64>, StackId> = HashMap::from([(Vec::new(), 0)]);
        trace.stacks.push(Vec::new());
        for (owners, mut pieces) in self.of.into_values() {
            // Kernel half first: kernel addresses have the top bit set.
            pieces.sort_by_key(|&p| self.addresses[p].first().is_none_or(|a| a >> 63 == 0));
            let stack: Vec<u64> = pieces.iter().flat_map(|&p| self.addresses[p].iter().copied()).collect();
            let id = *ids.entry(stack).or_insert_with_key(|stack| {
                trace.stacks.push(stack.clone());
                trace.stacks.len() as StackId - 1
            });
            for owner in owners {
                match owner {
                    Owner::Switch(i) => trace.switches[i].stack = id,
                    Owner::Ready(i) => trace.readies[i].stack = id,
                    Owner::Sample(i) => trace.samples[i].stack = id,
                }
            }
        }
    }
}

/// Reads the events of the newest process running `exe`.
pub fn read(file: &Path, exe: &str) -> io::Result<Trace> {
    let mut trace = Trace {
        pid: 0, recorded: std::fs::metadata(file)?.modified()?, frequency: 0, events_lost: 0, images: Vec::new(),
        threads: HashMap::new(), stacks: Vec::new(), switches: Vec::new(), readies: Vec::new(), samples: Vec::new(),
    };
    let mut images: HashMap<(u32, u64), Image> = HashMap::new();
    each_event(file, &mut |e| {
        match (e.class, e.kind) {
            (c, 2 | 3 | 4 | 10) if c == IMAGE.data1 => {
                let image = Image { pid: e.u32(16), base: e.u64(0), size: e.u64(8), timestamp: e.u32(24), path: e.text(56) };
                images.insert((image.pid, image.base), image);
            }
            (c, 1..=4) if c == THREAD.data1 => {
                let thread = trace.threads.entry(e.u32(4)).or_default();
                thread.pid = e.u32(0);
                let name = e.text(72);
                if !name.is_empty() {
                    thread.name = name;
                }
            }
            (c, 72) if c == THREAD.data1 => {
                let thread = trace.threads.entry(e.u32(4)).or_default();
                thread.pid = e.u32(0);
                thread.name = e.text(8);
            }
            _ => {}
        }
    })?;
    let suffix = format!("\\{}", exe.to_lowercase());
    trace.pid = images.values().filter(|i| i.path.to_lowercase().ends_with(&suffix)).map(|i| i.pid).max()
        .ok_or_else(|| io::Error::new(io::ErrorKind::NotFound, format!("{exe} is not in this trace")))?;
    let pid = trace.pid;
    trace.images = images.into_values().filter(|i| i.pid == pid || i.base >> 63 == 1).collect();
    trace.threads.retain(|_, t| t.pid == pid);

    let mut pieces = Pieces::default();
    let mut running = [0u32; 256]; // thread on each core
    let (frequency, lost) = each_event(file, &mut |e| {
        let ours = |tid: u32| trace.threads.contains_key(&tid);
        match (e.class, e.kind) {
            (c, CSWITCH) if c == THREAD.data1 => {
                let (new_tid, old_tid) = (e.u32(0), e.u32(4));
                running[e.cpu as usize] = new_tid;
                let (new_ours, old_ours) = (ours(new_tid), ours(old_tid));
                if new_ours || old_ours {
                    let old_state = e.data.get(14).copied().unwrap_or(0);
                    if new_ours {
                        pieces.expect(e.time, new_tid, Owner::Switch(trace.switches.len()));
                    }
                    trace.switches.push(Switch { time: e.time, new_tid, old_tid, old_state, stack: 0 });
                }
            }
            (c, READY_THREAD) if c == THREAD.data1 && ours(e.u32(0)) => {
                // Windows leaves the thread out of this event.
                let by_tid = if e.tid == u32::MAX { running[e.cpu as usize] } else { e.tid };
                pieces.expect(e.time, by_tid, Owner::Ready(trace.readies.len()));
                trace.readies.push(Ready { time: e.time, by_tid, tid: e.u32(0), stack: 0 });
            }
            (c, SAMPLED_PROFILE) if c == PERF_INFO.data1 && ours(e.u32(8)) => {
                let tid = e.u32(8);
                pieces.expect(e.time, tid, Owner::Sample(trace.samples.len()));
                trace.samples.push(Sample { time: e.time, tid, stack: 0 });
            }
            (c, _) if c == STACK_WALK.data1 => pieces.on_stack(e),
            _ => {}
        }
    })?;
    trace.frequency = frequency;
    trace.events_lost = lost;
    pieces.finish(&mut trace);
    Ok(trace)
}
