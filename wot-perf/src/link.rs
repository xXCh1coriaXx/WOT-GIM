//! Lets commands without admin rights ask the open window to record. One request and one answer per connection, as JSON lines.
use crate::jobs::Jobs;
use serde_json::{Value, json};
use std::{ffi::OsStr, fs::{File, OpenOptions}, io::{self, BufRead, BufReader, Read, Write}, os::windows::{ffi::OsStrExt, io::FromRawHandle}, ptr, thread, time::Duration};
use windows_sys::Win32::{
    Foundation::*, Security::{Authorization::*, *}, Storage::FileSystem::{FILE_FLAG_FIRST_PIPE_INSTANCE, PIPE_ACCESS_DUPLEX},
    System::{Pipes::*, Threading::{GetCurrentProcess, OpenProcessToken}},
};

const PIPE: &str = r"\\.\pipe\WotPerf";
const MAX_REQUEST: u64 = 4096;

fn wide(text: &str) -> Vec<u16> {
    OsStr::new(text).encode_wide().chain([0]).collect()
}

/// The user running this, as text like S-1-5-21-...
fn user_id() -> io::Result<String> {
    unsafe {
        let mut token = ptr::null_mut();
        if OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &mut token) == 0 {
            return Err(io::Error::last_os_error());
        }
        let mut buffer = [0u64; 64];
        let mut size = 0;
        let ok = GetTokenInformation(token, TokenUser, buffer.as_mut_ptr().cast(), size_of_val(&buffer) as u32, &mut size);
        let error = io::Error::last_os_error();
        CloseHandle(token);
        if ok == 0 {
            return Err(error);
        }
        let mut text = ptr::null_mut();
        if ConvertSidToStringSidW((*buffer.as_ptr().cast::<TOKEN_USER>()).User.Sid, &mut text) == 0 {
            return Err(io::Error::last_os_error());
        }
        let length = (0..).find(|&i| *text.add(i) == 0).unwrap();
        let id = String::from_utf16_lossy(std::slice::from_raw_parts(text, length));
        LocalFree(text.cast());
        Ok(id)
    }
}

/// One end of the connection, for one request. Not reachable over the network.
fn create(descriptor: PSECURITY_DESCRIPTOR, first: bool) -> io::Result<HANDLE> {
    let security = SECURITY_ATTRIBUTES { nLength: size_of::<SECURITY_ATTRIBUTES>() as u32, lpSecurityDescriptor: descriptor, bInheritHandle: 0 };
    let first = if first { FILE_FLAG_FIRST_PIPE_INSTANCE } else { 0 };
    let mode = PIPE_TYPE_BYTE | PIPE_READMODE_BYTE | PIPE_WAIT | PIPE_REJECT_REMOTE_CLIENTS;
    let pipe = unsafe { CreateNamedPipeW(wide(PIPE).as_ptr(), PIPE_ACCESS_DUPLEX | first, mode, PIPE_UNLIMITED_INSTANCES, 4096, 4096, 0, &security) };
    if pipe == INVALID_HANDLE_VALUE { Err(io::Error::last_os_error()) } else { Ok(pipe) }
}

fn handle(mut pipe: File, jobs: &Jobs) -> io::Result<()> {
    let mut line = String::new();
    BufReader::new((&pipe).take(MAX_REQUEST)).read_line(&mut line)?;
    let answer = serde_json::from_str(&line).map_or_else(|_| json!({"error": "Not a request"}), |request| jobs.answer(&request));
    writeln!(pipe, "{answer}")?;
    pipe.sync_all() // until the other side has read it
}

/// Starts answering. An error if another WoT Perf window is open already.
pub fn serve(jobs: Jobs) -> io::Result<()> {
    // Only this Windows user may connect, also without admin rights.
    let rules = wide(&format!("D:P(A;;GA;;;{})S:(ML;;NW;;;ME)", user_id()?));
    let mut descriptor = ptr::null_mut();
    if unsafe { ConvertStringSecurityDescriptorToSecurityDescriptorW(rules.as_ptr(), SDDL_REVISION_1, &mut descriptor, ptr::null_mut()) } == 0 {
        return Err(io::Error::last_os_error());
    }
    // The descriptor is kept for as long as the app runs. As numbers, because pointers can't go to another thread.
    let (first, descriptor) = (create(descriptor, true)? as isize, descriptor as isize);
    thread::spawn(move || {
        let mut pipe = first as HANDLE;
        loop {
            let connected = unsafe { ConnectNamedPipe(pipe, ptr::null_mut()) != 0 || GetLastError() == ERROR_PIPE_CONNECTED };
            // The next one exists before this one is answered, so a command never finds the app "closed".
            let next = loop {
                match create(descriptor as PSECURITY_DESCRIPTOR, false) {
                    Ok(next) => break next,
                    Err(_) => thread::sleep(Duration::from_millis(200)),
                }
            };
            let file = unsafe { File::from_raw_handle(pipe) };
            if connected {
                let jobs = jobs.clone();
                thread::spawn(move || handle(file, &jobs));
            }
            pipe = next;
        }
    });
    Ok(())
}

/// Sends a request to the window. `NotFound` means it isn't open.
pub fn ask(request: &Value) -> io::Result<Value> {
    for _ in 0..50 {
        match OpenOptions::new().read(true).write(true).open(PIPE) {
            Ok(mut pipe) => {
                writeln!(pipe, "{request}")?;
                let mut line = String::new();
                BufReader::new(pipe).read_line(&mut line)?;
                return serde_json::from_str(&line).map_err(io::Error::other);
            }
            Err(e) if e.raw_os_error() == Some(ERROR_PIPE_BUSY as i32) => thread::sleep(Duration::from_millis(100)),
            Err(e) => return Err(e),
        }
    }
    Err(io::Error::new(io::ErrorKind::TimedOut, "The WoT Perf window doesn't answer"))
}
