//! Starts and stops our own kernel trace session. Needs admin rights.
use super::*;
use std::{ffi::OsStr, io, mem, os::windows::ffi::OsStrExt, path::Path, ptr};
use windows_sys::Win32::{
    Foundation::*, Security::*, System::Diagnostics::Etw::*, System::Threading::*,
};

const NAME: &str = "WotPerfKernel";

#[repr(C)]
struct Properties {
    base: EVENT_TRACE_PROPERTIES,
    logger: [u16; 64],
    file: [u16; 1024],
}

/// A running trace. Dropping it stops the session, so an early return never leaves one behind.
pub struct Session {
    handle: CONTROLTRACE_HANDLE,
    stopped: bool,
}

fn wide(text: &OsStr) -> Vec<u16> {
    text.encode_wide().chain([0]).collect()
}

fn check(code: u32, what: &str) -> io::Result<()> {
    if code == ERROR_SUCCESS {
        return Ok(());
    }
    let error = io::Error::from_raw_os_error(code as i32);
    Err(io::Error::new(error.kind(), format!("{what}: {error}")))
}

fn properties() -> Box<Properties> {
    let mut p: Box<Properties> = Box::new(unsafe { mem::zeroed() });
    p.base.Wnode.BufferSize = mem::size_of::<Properties>() as u32;
    p.base.LoggerNameOffset = mem::offset_of!(Properties, logger) as u32;
    p.base.LogFileNameOffset = mem::offset_of!(Properties, file) as u32;
    p
}

fn control(handle: CONTROLTRACE_HANDLE, code: EVENT_TRACE_CONTROL) -> io::Result<()> {
    let mut p = properties();
    let name = wide(OsStr::new(NAME));
    let name = if handle.Value == 0 { name.as_ptr() } else { ptr::null() };
    check(unsafe { ControlTraceW(handle, name, &mut p.base, code) }, "control the trace")
}

/// CPU sampling needs this privilege switched on, even for an admin.
fn enable_profiling_privilege() -> io::Result<()> {
    unsafe {
        let mut token = ptr::null_mut();
        if OpenProcessToken(GetCurrentProcess(), TOKEN_ADJUST_PRIVILEGES | TOKEN_QUERY, &mut token) == 0 {
            return Err(io::Error::last_os_error());
        }
        let mut p: TOKEN_PRIVILEGES = mem::zeroed();
        p.PrivilegeCount = 1;
        p.Privileges[0].Attributes = SE_PRIVILEGE_ENABLED;
        let name = wide(OsStr::new("SeSystemProfilePrivilege"));
        let ok = LookupPrivilegeValueW(ptr::null(), name.as_ptr(), &mut p.Privileges[0].Luid) != 0
            && AdjustTokenPrivileges(token, 0, &p, 0, ptr::null_mut(), ptr::null_mut()) != 0;
        let error = io::Error::last_os_error(); // AdjustTokenPrivileges can "succeed" without granting
        CloseHandle(token);
        if ok && error.raw_os_error() == Some(0) { Ok(()) } else {
            Err(io::Error::new(io::ErrorKind::PermissionDenied, "Admin rights are needed for a CPU trace"))
        }
    }
}

/// Stops a trace that a killed wotperf left running. Does nothing without admin rights.
pub fn stop_leftover() {
    let _ = control(CONTROLTRACE_HANDLE { Value: 0 }, EVENT_TRACE_CONTROL_STOP);
}

impl Session {
    pub fn start(file: &Path) -> io::Result<Self> {
        enable_profiling_privilege()?;
        stop_leftover();

        let mut p = properties();
        let path = wide(std::path::absolute(file)?.as_os_str());
        if path.len() > p.file.len() {
            return Err(io::Error::new(io::ErrorKind::InvalidInput, "The trace path is too long"));
        }
        p.file[..path.len()].copy_from_slice(&path);
        p.base.Wnode.Flags = WNODE_FLAG_TRACED_GUID;
        p.base.Wnode.ClientContext = 1; // QueryPerformanceCounter, the same clock as PresentMon
        p.base.BufferSize = 1024; // KB
        p.base.MinimumBuffers = 128;
        p.base.MaximumBuffers = 512;
        p.base.MaximumFileSize = 4096; // MB. Windows goes on tracing if wotperf is killed, so there must be an end.
        p.base.LogFileMode = EVENT_TRACE_FILE_MODE_SEQUENTIAL | EVENT_TRACE_SYSTEM_LOGGER_MODE;
        p.base.EnableFlags = EVENT_TRACE_FLAG_PROCESS | EVENT_TRACE_FLAG_THREAD | EVENT_TRACE_FLAG_IMAGE_LOAD
            | EVENT_TRACE_FLAG_CSWITCH | EVENT_TRACE_FLAG_DISPATCHER | EVENT_TRACE_FLAG_PROFILE
            | EVENT_TRACE_FLAG_DISK_IO;
        let name = wide(OsStr::new(NAME));
        let mut handle = CONTROLTRACE_HANDLE { Value: 0 };
        check(unsafe { StartTraceW(&mut handle, name.as_ptr(), &mut p.base) }, "start the trace")?;
        let session = Session { handle, stopped: false };

        // Repeated stacks are stored once. This must be set before stacks are switched on.
        let cache = TRACE_STACK_CACHING_INFO { Enabled: true, CacheSize: 64 << 20, BucketCount: 16381 };
        session.set(TraceStackCachingInfo, &cache, "turn on stack caching")?;
        let id = |class, kind| CLASSIC_EVENT_ID { EventGuid: class, Type: kind, Reserved: [0; 7] };
        let stacks = [id(THREAD, CSWITCH), id(THREAD, READY_THREAD), id(PERF_INFO, SAMPLED_PROFILE)];
        session.set(TraceStackTracingInfo, &stacks, "turn on call stacks")?;
        Ok(session)
    }

    fn set<T>(&self, class: TRACE_QUERY_INFO_CLASS, value: &T, what: &str) -> io::Result<()> {
        let size = mem::size_of::<T>() as u32;
        check(unsafe { TraceSetInformation(self.handle, class, (value as *const T).cast(), size) }, what)
    }

    pub fn stop(mut self) -> io::Result<()> {
        self.stopped = true;
        control(self.handle, EVENT_TRACE_CONTROL_STOP)
    }
}

impl Drop for Session {
    fn drop(&mut self) {
        if !self.stopped {
            let _ = control(self.handle, EVENT_TRACE_CONTROL_STOP);
        }
    }
}
