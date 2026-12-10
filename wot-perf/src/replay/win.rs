//! The Windows parts of the replay runner: the game process, its windows, the one-at-a-time lock and Ctrl+C.
use super::Cancel;
use std::{ffi::OsStr, io, mem, os::windows::ffi::OsStrExt, path::Path, ptr, sync::OnceLock, time::Duration};
use windows_sys::{
    Win32::{
        Foundation::*, Security::*, System::{Console::*, Diagnostics::ToolHelp::*, Environment::*, Performance::*, SystemInformation::{GetLocalTime, GetSystemTimePreciseAsFileTime}, Threading::*},
        UI::WindowsAndMessaging::*,
    },
    core::BOOL,
};

const GAME_EXE: &str = "WorldOfTanks.exe";
/// A new process group, so that Ctrl+C in our console stops wotperf only. The game is closed properly by wotperf.
const FLAGS: u32 = CREATE_UNICODE_ENVIRONMENT | CREATE_NEW_PROCESS_GROUP;

fn wide(text: &OsStr) -> Vec<u16> {
    text.encode_wide().chain([0]).collect()
}

/// Held while a replay run is going. A second run, or a clean-up of leftovers, sees it and stays out.
pub struct Lock(HANDLE);

impl Lock {
    /// `None` if another wotperf already holds it.
    pub fn take() -> io::Result<Option<Lock>> {
        let handle = unsafe { CreateMutexW(ptr::null(), 0, wide(OsStr::new(r"Local\WotPerfReplay")).as_ptr()) };
        if handle.is_null() {
            return Err(io::Error::last_os_error());
        }
        if unsafe { GetLastError() } == ERROR_ALREADY_EXISTS {
            unsafe { CloseHandle(handle) };
            return Ok(None);
        }
        Ok(Some(Lock(handle)))
    }
}

impl Drop for Lock {
    fn drop(&mut self) {
        unsafe { CloseHandle(self.0) };
    }
}

/// True if any program called WorldOfTanks.exe is running, whoever started it.
pub fn game_running() -> io::Result<bool> {
    unsafe {
        let snapshot = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
        if snapshot == INVALID_HANDLE_VALUE {
            return Err(io::Error::last_os_error());
        }
        let mut entry: PROCESSENTRY32W = mem::zeroed();
        entry.dwSize = mem::size_of::<PROCESSENTRY32W>() as u32;
        let mut found = false;
        let mut more = Process32FirstW(snapshot, &mut entry) != 0;
        while more && !found {
            let len = entry.szExeFile.iter().position(|&c| c == 0).unwrap_or(entry.szExeFile.len());
            found = String::from_utf16_lossy(&entry.szExeFile[..len]).eq_ignore_ascii_case(GAME_EXE);
            more = Process32NextW(snapshot, &mut entry) != 0;
        }
        CloseHandle(snapshot);
        Ok(found)
    }
}

/// The QueryPerformanceCounter ticks per second, to turn the bridge's timestamps into seconds.
pub fn qpc_frequency() -> i64 {
    let mut ticks = 0;
    unsafe { QueryPerformanceFrequency(&mut ticks) };
    ticks
}

/// The QueryPerformanceCounter value at a moment of the wall clock (seconds since 1970), which is what the game's Python has.
/// Meant for moments just now, so that a clock correction in between doesn't matter.
pub fn qpc_at(unix: f64) -> i64 {
    let mut qpc = 0;
    let now = unsafe {
        let mut t = mem::zeroed();
        GetSystemTimePreciseAsFileTime(&mut t);
        QueryPerformanceCounter(&mut qpc);
        ((t.dwHighDateTime as i64) << 32 | t.dwLowDateTime as i64) - 116_444_736_000_000_000
    };
    qpc - ((now as f64 / 1e7 - unix) * qpc_frequency() as f64) as i64
}

/// For the run folder's name, like 20261210_141530.
pub fn local_timestamp() -> String {
    let t = unsafe {
        let mut t = mem::zeroed();
        GetLocalTime(&mut t);
        t
    };
    format!("{:04}{:02}{:02}_{:02}{:02}{:02}", t.wYear, t.wMonth, t.wDay, t.wHour, t.wMinute, t.wSecond)
}

static CTRL_C: OnceLock<Cancel> = OnceLock::new();

unsafe extern "system" fn on_ctrl(kind: u32) -> BOOL {
    match CTRL_C.get() {
        Some(cancel) if kind == CTRL_C_EVENT || kind == CTRL_BREAK_EVENT => {
            cancel.cancel();
            1
        }
        _ => 0,
    }
}

/// Makes Ctrl+C cancel the run instead of killing wotperf, so the game is closed and cleaned up properly.
pub fn cancel_on_ctrl_c(cancel: &Cancel) {
    if CTRL_C.set(cancel.clone()).is_ok() {
        unsafe { SetConsoleCtrlHandler(Some(on_ctrl), 1) };
    }
}

/// The game, started by us. The handle is kept so we notice at once when it exits.
pub struct Process {
    handle: HANDLE,
    pub id: u32,
}

impl Drop for Process {
    fn drop(&mut self) {
        unsafe { CloseHandle(self.handle) };
    }
}

impl Process {
    /// Starts `exe replay` in `cwd` in windowed fullscreen, with one extra environment variable that only this process gets.
    /// Even if wotperf is elevated, the game gets the normal rights of the desktop user.
    pub fn start(exe: &Path, replay: &Path, cwd: &Path, var: (&str, &OsStr)) -> io::Result<Process> {
        let mut command = wide(OsStr::new(&format!("\"{}\" \"{}\" -borderless 1", exe.display(), replay.display())));
        let (exe, cwd) = (wide(exe.as_os_str()), wide(cwd.as_os_str()));
        let mut desktop = wide(OsStr::new(r"winsta0\default"));
        unsafe {
            let mut startup: STARTUPINFOW = mem::zeroed();
            startup.cb = mem::size_of::<STARTUPINFOW>() as u32;
            let mut info: PROCESS_INFORMATION = mem::zeroed();
            let (created, error) = if is_elevated() {
                let token = shell_token()?;
                let env = environment(user_environment(token)?, var);
                startup.lpDesktop = desktop.as_mut_ptr();
                let created = CreateProcessWithTokenW(token, 0, exe.as_ptr(), command.as_mut_ptr(), FLAGS,
                    env.as_ptr().cast(), cwd.as_ptr(), &startup, &mut info);
                let error = io::Error::last_os_error();
                CloseHandle(token);
                (created, error)
            } else {
                let env = environment(std::env::vars_os().map(|(name, value)| entry(&name, &value)).collect(), var);
                let created = CreateProcessW(exe.as_ptr(), command.as_mut_ptr(), ptr::null(), ptr::null(), 0,
                    FLAGS, env.as_ptr().cast(), cwd.as_ptr(), &startup, &mut info);
                (created, io::Error::last_os_error())
            };
            if created == 0 {
                return Err(error);
            }
            CloseHandle(info.hThread);
            Ok(Process { handle: info.hProcess, id: info.dwProcessId })
        }
    }

    /// Waits for the game to exit. True if it has.
    pub fn wait(&self, up_to: Duration) -> bool {
        let ms = up_to.as_millis().min(u32::MAX as u128 - 1) as u32;
        unsafe { WaitForSingleObject(self.handle, ms) == WAIT_OBJECT_0 }
    }

    pub fn exit_code(&self) -> u32 {
        let mut code = 0;
        unsafe { GetExitCodeProcess(self.handle, &mut code) };
        code
    }

    /// Asks the game's visible windows to close, like the X button. Only windows of this process.
    pub fn close_windows(&self) {
        unsafe extern "system" fn close(window: HWND, id: LPARAM) -> BOOL {
            let mut owner = 0;
            unsafe {
                GetWindowThreadProcessId(window, &mut owner);
                if owner == id as u32 && IsWindowVisible(window) != 0 {
                    PostMessageW(window, WM_CLOSE, 0, 0);
                }
            }
            1
        }
        unsafe { EnumWindows(Some(close), self.id as LPARAM) };
    }
}

/// The window the user is working in belongs to this process.
pub fn in_front(pid: u32) -> bool {
    let mut owner = 0;
    unsafe { GetWindowThreadProcessId(GetForegroundWindow(), &mut owner) };
    owner == pid
}

/// Switches to the process' window, like Alt+Tab. Windows may refuse.
pub fn bring_to_front(pid: u32) {
    unsafe extern "system" fn switch(window: HWND, pid: LPARAM) -> BOOL {
        let mut owner = 0;
        unsafe {
            GetWindowThreadProcessId(window, &mut owner);
            if owner != pid as u32 || IsWindowVisible(window) == 0 {
                return 1;
            }
            SwitchToThisWindow(window, 1);
        }
        0
    }
    unsafe { EnumWindows(Some(switch), pid as LPARAM) };
}

fn entry(name: &OsStr, value: &OsStr) -> Vec<u16> {
    name.encode_wide().chain([b'=' as u16]).chain(value.encode_wide()).collect()
}

/// The variable name of an environment entry in capitals, to compare and sort like Windows does.
/// A few entries start with `=` (like `=C:`), which belongs to the name.
fn name_of(entry: &[u16]) -> String {
    let end = entry.iter().skip(1).position(|&c| c == b'=' as u16).map_or(entry.len(), |i| i + 1);
    String::from_utf16_lossy(&entry[..end]).to_uppercase()
}

/// The game's environment as one block: sorted, our variable set, ended by an empty entry.
fn environment(mut vars: Vec<Vec<u16>>, (name, value): (&str, &OsStr)) -> Vec<u16> {
    vars.retain(|var| name_of(var) != name.to_uppercase());
    vars.push(entry(OsStr::new(name), value));
    vars.sort_by_key(|var| name_of(var));
    vars.into_iter().flat_map(|var| var.into_iter().chain([0])).chain([0]).collect()
}

/// What the desktop user's environment looks like (the elevated wotperf may have different folders).
unsafe fn user_environment(token: HANDLE) -> io::Result<Vec<Vec<u16>>> {
    let mut vars = Vec::new();
    let mut block = ptr::null_mut();
    unsafe {
        if CreateEnvironmentBlock(&mut block, token, 0) == 0 {
            return Err(io::Error::last_os_error());
        }
        let mut at = block as *const u16;
        while *at != 0 {
            let len = (0..).find(|&i| *at.add(i) == 0).unwrap();
            vars.push(std::slice::from_raw_parts(at, len).to_vec());
            at = at.add(len + 1);
        }
        DestroyEnvironmentBlock(block);
    }
    Ok(vars)
}

pub fn is_elevated() -> bool {
    unsafe {
        let mut token = ptr::null_mut();
        if OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &mut token) == 0 {
            return false;
        }
        let mut elevation = TOKEN_ELEVATION { TokenIsElevated: 0 };
        let mut size = 0;
        let ok = GetTokenInformation(token, TokenElevation, (&mut elevation as *mut TOKEN_ELEVATION).cast(),
            mem::size_of::<TOKEN_ELEVATION>() as u32, &mut size);
        CloseHandle(token);
        ok != 0 && elevation.TokenIsElevated != 0
    }
}

/// False on a hidden desktop, where agents may run their shells. Nobody would see a window there, and the game can't start.
pub fn on_the_users_desktop() -> bool {
    unsafe { !GetShellWindow().is_null() }
}

/// The desktop user's normal token, taken from the Explorer shell.
fn shell_token() -> io::Result<HANDLE> {
    unsafe {
        let shell = GetShellWindow();
        let mut id = 0;
        if shell.is_null() || GetWindowThreadProcessId(shell, &mut id) == 0 {
            return Err(io::Error::other("There is no desktop shell (Explorer) to take the normal user rights from"));
        }
        let process = OpenProcess(PROCESS_QUERY_INFORMATION, 0, id);
        if process.is_null() {
            return Err(io::Error::last_os_error());
        }
        let mut token = ptr::null_mut();
        let opened = OpenProcessToken(process, TOKEN_DUPLICATE, &mut token);
        let error = io::Error::last_os_error();
        CloseHandle(process);
        if opened == 0 {
            return Err(error);
        }
        let mut primary = ptr::null_mut();
        let access = TOKEN_QUERY | TOKEN_ASSIGN_PRIMARY | TOKEN_DUPLICATE | TOKEN_ADJUST_DEFAULT | TOKEN_ADJUST_SESSIONID;
        let duplicated = DuplicateTokenEx(token, access, ptr::null(), SecurityImpersonation, TokenPrimary, &mut primary);
        let error = io::Error::last_os_error();
        CloseHandle(token);
        if duplicated == 0 { Err(error) } else { Ok(primary) }
    }
}
