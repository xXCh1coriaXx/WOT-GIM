//! Native Windows OS integrations: DXGI VRAM enumeration, Toolhelp32 process check,
//! named-mutex single-instance lock, ShellExecuteW explorer open, and MessageBoxW.

use serde::{Deserialize, Serialize};

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct DxgiAdapterInfo {
    pub index: u32,
    pub name: String,
    pub vendor_id: u32,
    pub device_id: u32,
    pub dedicated_vram_bytes: u64,
    pub dedicated_vram_mb: u64,
    pub is_software: bool,
}

#[derive(Debug, Clone, Copy, Serialize, Deserialize, Default)]
pub struct ProcessMemoryInfo {
    pub working_set_bytes: u64,
    pub private_bytes: u64,
}

#[cfg(windows)]
mod imp {
    use super::{DxgiAdapterInfo, ProcessMemoryInfo};
    use std::ffi::{c_void, OsStr};
    use std::os::windows::ffi::OsStrExt;
    use std::path::Path;
    use windows_sys::Win32::Foundation::{
        CloseHandle, FreeLibrary, GetLastError, ERROR_ALREADY_EXISTS, HANDLE, HWND,
        INVALID_HANDLE_VALUE, MAX_PATH, RECT,
    };
    use windows_sys::Win32::Storage::FileSystem::GetDiskFreeSpaceExW;
    use windows_sys::Win32::System::Diagnostics::ToolHelp::{
        CreateToolhelp32Snapshot, Process32FirstW, Process32NextW, PROCESSENTRY32W,
        TH32CS_SNAPPROCESS,
    };
    use windows_sys::Win32::System::LibraryLoader::{GetProcAddress, LoadLibraryW};
    use windows_sys::Win32::System::Registry::{
        RegCloseKey, RegEnumKeyExW, RegOpenKeyExW, RegQueryValueExW, HKEY, HKEY_CURRENT_USER,
        HKEY_LOCAL_MACHINE, KEY_READ, KEY_WOW64_32KEY, KEY_WOW64_64KEY, REG_EXPAND_SZ, REG_SZ,
    };
    use windows_sys::Win32::System::Threading::{CreateMutexW, GetCurrentProcess, ReleaseMutex};
    use windows_sys::Win32::System::WindowsProgramming::GetPrivateProfileIntW;
    use windows_sys::Win32::UI::Shell::ShellExecuteW;
    use windows_sys::Win32::UI::WindowsAndMessaging::{
        AllowSetForegroundWindow, GetSystemMetrics, GetWindowPlacement, GetWindowRect, MessageBoxW,
        SetWindowPos, ShowWindow, ASFW_ANY, IDYES, MB_DEFBUTTON2, MB_ICONWARNING, MB_YESNO,
        SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN, SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN, SWP_NOACTIVATE,
        SWP_NOZORDER, SW_SHOWMAXIMIZED, SW_SHOWMINIMIZED, SW_SHOWNORMAL, WINDOWPLACEMENT,
    };

    pub fn to_wide_null(s: &str) -> Vec<u16> {
        OsStr::new(s).encode_wide().chain(std::iter::once(0)).collect()
    }

    pub fn proxy_ini_int(path: &Path, key: &str, default: i32) -> u32 {
        let path = std::path::absolute(path).unwrap_or_else(|_| path.into());
        let path = to_wide_null(&path.to_string_lossy());
        unsafe {
            GetPrivateProfileIntW(
                to_wide_null("ShadowProxy").as_ptr(),
                to_wide_null(key).as_ptr(),
                default,
                path.as_ptr(),
            ) as u32
        }
    }

    fn from_wide_slice(buf: &[u16]) -> String {
        let len = buf.iter().position(|&c| c == 0).unwrap_or(buf.len());
        String::from_utf16_lossy(&buf[..len])
    }

    // Minimal COM ABI structs for IDXGIFactory1 + IDXGIAdapter1 (zero extra crates).
    #[repr(C)]
    struct Guid {
        data1: u32,
        data2: u16,
        data3: u16,
        data4: [u8; 8],
    }

    // IID_IDXGIFactory1 = {770aae78-f26f-4dba-a829-253c83d1b387}
    const IID_IDXGIFACTORY1: Guid = Guid {
        data1: 0x770a_ae78,
        data2: 0xf26f,
        data3: 0x4dba,
        data4: [0xa8, 0x29, 0x25, 0x3c, 0x83, 0xd1, 0xb3, 0x87],
    };

    #[repr(C)]
    struct DxgiLuid {
        low_part: u32,
        high_part: i32,
    }

    #[repr(C)]
    struct DxgiAdapterDesc1 {
        description: [u16; 128],
        vendor_id: u32,
        device_id: u32,
        sub_sys_id: u32,
        revision: u32,
        dedicated_video_memory: usize,
        dedicated_system_memory: usize,
        shared_system_memory: usize,
        adapter_luid: DxgiLuid,
        flags: u32,
    }

    #[repr(C)]
    struct IUnknownVtbl {
        query_interface: usize,
        add_ref: usize,
        release: unsafe extern "system" fn(*mut c_void) -> u32,
    }

    #[repr(C)]
    struct IDxgiFactory1Vtbl {
        // IUnknown (3) + IDXGIObject (4) + IDXGIFactory (5) = 12 entries before EnumAdapters1
        unknown: IUnknownVtbl,
        _object: [usize; 4],
        _factory: [usize; 5],
        enum_adapters1:
            unsafe extern "system" fn(*mut c_void, u32, *mut *mut c_void) -> i32,
    }

    #[repr(C)]
    struct IDxgiAdapter1Vtbl {
        // IUnknown (3) + IDXGIObject (4) + IDXGIAdapter (3) = 10 entries before GetDesc1
        unknown: IUnknownVtbl,
        _object: [usize; 4],
        _adapter: [usize; 3],
        get_desc1: unsafe extern "system" fn(*mut c_void, *mut DxgiAdapterDesc1) -> i32,
    }

    type CreateDxgiFactory1Fn =
        unsafe extern "system" fn(*const Guid, *mut *mut c_void) -> i32;

    const DXGI_ERROR_NOT_FOUND: i32 = 0x887A_0002u32 as i32;
    const DXGI_ADAPTER_FLAG_SOFTWARE: u32 = 2;

    pub fn enumerate_dxgi_adapters() -> Vec<DxgiAdapterInfo> {
        let mut out = Vec::new();
        unsafe {
            let dll_name = to_wide_null("dxgi.dll");
            let module = LoadLibraryW(dll_name.as_ptr());
            if module.is_null() {
                return out;
            }
            let proc = GetProcAddress(module, b"CreateDXGIFactory1\0".as_ptr());
            let Some(proc_fn) = proc else {
                FreeLibrary(module);
                return out;
            };
            let create_factory: CreateDxgiFactory1Fn = std::mem::transmute(proc_fn);
            let mut factory: *mut c_void = std::ptr::null_mut();
            let hr = create_factory(&IID_IDXGIFACTORY1, &mut factory);
            if hr < 0 || factory.is_null() {
                FreeLibrary(module);
                return out;
            }
            let factory_vtbl = *(factory as *const *const IDxgiFactory1Vtbl);
            let mut idx = 0u32;
            loop {
                let mut adapter: *mut c_void = std::ptr::null_mut();
                let ahr = ((*factory_vtbl).enum_adapters1)(factory, idx, &mut adapter);
                if ahr == DXGI_ERROR_NOT_FOUND || ahr < 0 || adapter.is_null() {
                    break;
                }
                let adapter_vtbl = *(adapter as *const *const IDxgiAdapter1Vtbl);
                let mut desc: DxgiAdapterDesc1 = std::mem::zeroed();
                if ((*adapter_vtbl).get_desc1)(adapter, &mut desc) >= 0 {
                    let is_sw = (desc.flags & DXGI_ADAPTER_FLAG_SOFTWARE) != 0;
                    let vram = desc.dedicated_video_memory as u64;
                    out.push(DxgiAdapterInfo {
                        index: idx,
                        name: from_wide_slice(&desc.description).trim().to_string(),
                        vendor_id: desc.vendor_id,
                        device_id: desc.device_id,
                        dedicated_vram_bytes: vram,
                        dedicated_vram_mb: vram / (1024 * 1024),
                        is_software: is_sw,
                    });
                }
                ((*adapter_vtbl).unknown.release)(adapter);
                idx += 1;
            }
            ((*factory_vtbl).unknown.release)(factory);
            FreeLibrary(module);
        }
        out
    }

    pub fn is_process_running(exe_name: &str) -> bool {
        let target = exe_name.trim().to_ascii_lowercase();
        if target.is_empty() {
            return false;
        }
        unsafe {
            let snapshot = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
            if snapshot == INVALID_HANDLE_VALUE || snapshot.is_null() {
                return false;
            }
            let mut entry: PROCESSENTRY32W = std::mem::zeroed();
            entry.dwSize = std::mem::size_of::<PROCESSENTRY32W>() as u32;
            let mut found = false;
            if Process32FirstW(snapshot, &mut entry) != 0 {
                loop {
                    let name = from_wide_slice(&entry.szExeFile);
                    if name.eq_ignore_ascii_case(&target) {
                        found = true;
                        break;
                    }
                    if Process32NextW(snapshot, &mut entry) == 0 {
                        break;
                    }
                }
            }
            CloseHandle(snapshot);
            found
        }
    }

    pub struct SingleInstanceGuard {
        handle: HANDLE,
    }

    // Mutex HANDLE is only closed on Drop when the app exits.
    unsafe impl Send for SingleInstanceGuard {}
    unsafe impl Sync for SingleInstanceGuard {}

    impl SingleInstanceGuard {
        pub fn acquire(name: &str) -> Result<Option<Self>, String> {
            let wide = to_wide_null(name);
            unsafe {
                let handle = CreateMutexW(std::ptr::null(), 1, wide.as_ptr());
                if handle.is_null() {
                    return Err(format!("CreateMutexW failed (error {})", GetLastError()));
                }
                if GetLastError() == ERROR_ALREADY_EXISTS {
                    CloseHandle(handle);
                    return Ok(None);
                }
                Ok(Some(Self { handle }))
            }
        }
    }

    impl Drop for SingleInstanceGuard {
        fn drop(&mut self) {
            unsafe {
                let _ = ReleaseMutex(self.handle);
                let _ = CloseHandle(self.handle);
            }
        }
    }

    pub fn allow_any_foreground_window() {
        unsafe {
            let _ = AllowSetForegroundWindow(ASFW_ANY);
        }
    }

    pub fn open_folder_in_explorer(path: &Path) -> Result<(), String> {
        if !path.is_dir() {
            return Err(format!("That folder doesn't exist yet: {}", path.display()));
        }
        let canonical = std::fs::canonicalize(path).unwrap_or_else(|_| path.to_path_buf());
        // Strip \\?\ prefix because Explorer can reject verbatim paths on some shells.
        let display = canonical.to_string_lossy();
        let clean = display.strip_prefix(r"\\?\").unwrap_or(&display);
        let verb = to_wide_null("open");
        let target = to_wide_null(clean);
        unsafe {
            let rc = ShellExecuteW(
                std::ptr::null_mut(),
                verb.as_ptr(),
                target.as_ptr(),
                std::ptr::null(),
                std::ptr::null(),
                SW_SHOWNORMAL,
            ) as isize;
            if rc <= 32 {
                return Err(format!("ShellExecuteW failed with code {rc}"));
            }
        }
        Ok(())
    }

    pub fn open_external_url(url: &str) -> Result<(), String> {
        if !url.starts_with("https://") || url.chars().any(|c| c.is_control() || c.is_whitespace()) {
            return Err("Only plain https:// URLs can be opened externally".into());
        }
        let verb = to_wide_null("open");
        let target = to_wide_null(url);
        unsafe {
            let rc = ShellExecuteW(
                std::ptr::null_mut(),
                verb.as_ptr(),
                target.as_ptr(),
                std::ptr::null(),
                std::ptr::null(),
                SW_SHOWNORMAL,
            ) as isize;
            if rc <= 32 {
                return Err(format!("ShellExecuteW failed with code {rc}"));
            }
        }
        Ok(())
    }

    pub fn confirm_yes_no_warning(hwnd: isize, title: &str, message: &str) -> bool {
        let w_title = to_wide_null(title);
        let w_msg = to_wide_null(message);
        unsafe {
            let rc = MessageBoxW(
                hwnd as *mut c_void,
                w_msg.as_ptr(),
                w_title.as_ptr(),
                MB_YESNO | MB_ICONWARNING | MB_DEFBUTTON2,
            );
            rc == IDYES
        }
    }

    pub fn disk_free_bytes(path: &Path) -> Option<u64> {
        let s = path.to_string_lossy();
        let wide = to_wide_null(&s);
        let mut free_avail: u64 = 0;
        let mut total: u64 = 0;
        let mut total_free: u64 = 0;
        unsafe {
            if GetDiskFreeSpaceExW(
                wide.as_ptr(),
                &mut free_avail,
                &mut total,
                &mut total_free,
            ) != 0
            {
                Some(free_avail)
            } else {
                None
            }
        }
    }

    pub fn registry_wot_install_locations() -> Vec<String> {
        let subkey = to_wide_null(r"Software\Microsoft\Windows\CurrentVersion\Uninstall");
        let views: [(HKEY, u32); 3] = [
            (HKEY_CURRENT_USER, 0),
            (HKEY_LOCAL_MACHINE, KEY_WOW64_64KEY),
            (HKEY_LOCAL_MACHINE, KEY_WOW64_32KEY),
        ];
        let mut found = Vec::new();
        for (hive, view) in views {
            let access = KEY_READ | view;
            let mut root: HKEY = std::ptr::null_mut();
            unsafe {
                if RegOpenKeyExW(hive, subkey.as_ptr(), 0, access, &mut root) != 0 {
                    continue;
                }
                let mut index = 0u32;
                let mut name_buf = [0u16; MAX_PATH as usize + 1];
                loop {
                    let mut name_len = name_buf.len() as u32;
                    let rc = RegEnumKeyExW(
                        root,
                        index,
                        name_buf.as_mut_ptr(),
                        &mut name_len,
                        std::ptr::null_mut(),
                        std::ptr::null_mut(),
                        std::ptr::null_mut(),
                        std::ptr::null_mut(),
                    );
                    if rc != 0 {
                        break;
                    }
                    index += 1;
                    let mut child: HKEY = std::ptr::null_mut();
                    if RegOpenKeyExW(root, name_buf.as_ptr(), 0, access, &mut child) == 0 {
                        if let Some(display) = query_reg_string(child, "DisplayName") {
                            if display.to_ascii_lowercase().starts_with("world of tanks") {
                                if let Some(loc) = query_reg_string(child, "InstallLocation") {
                                    let trimmed = loc.trim();
                                    if !trimmed.is_empty() {
                                        found.push(trimmed.to_string());
                                    }
                                }
                            }
                        }
                        let _ = RegCloseKey(child);
                    }
                }
                let _ = RegCloseKey(root);
            }
        }
        found
    }

    unsafe fn query_reg_string(key: HKEY, value_name: &str) -> Option<String> {
        let wide_name = to_wide_null(value_name);
        let mut reg_type: u32 = 0;
        let mut byte_len: u32 = 0;
        let rc = RegQueryValueExW(
            key,
            wide_name.as_ptr(),
            std::ptr::null_mut(),
            &mut reg_type,
            std::ptr::null_mut(),
            &mut byte_len,
        );
        if rc != 0 || (reg_type != REG_SZ && reg_type != REG_EXPAND_SZ) || byte_len < 2 {
            return None;
        }
        let u16_len = (byte_len as usize).div_ceil(2);
        let mut buf = vec![0u16; u16_len];
        let mut out_len = (u16_len * 2) as u32;
        let rc2 = RegQueryValueExW(
            key,
            wide_name.as_ptr(),
            std::ptr::null_mut(),
            &mut reg_type,
            buf.as_mut_ptr() as *mut u8,
            &mut out_len,
        );
        if rc2 != 0 {
            return None;
        }
        Some(from_wide_slice(&buf))
    }

    #[repr(C)]
    struct ProcessMemoryCountersEx {
        cb: u32,
        page_fault_count: u32,
        peak_working_set_size: usize,
        working_set_size: usize,
        quota_peak_paged_pool_usage: usize,
        quota_paged_pool_usage: usize,
        quota_peak_non_paged_pool_usage: usize,
        quota_non_paged_pool_usage: usize,
        pagefile_usage: usize,
        peak_pagefile_usage: usize,
        private_usage: usize,
    }

    type K32GetProcessMemoryInfoFn =
        unsafe extern "system" fn(HANDLE, *mut ProcessMemoryCountersEx, u32) -> i32;

    pub fn current_process_memory() -> ProcessMemoryInfo {
        unsafe {
            let dll = to_wide_null("kernel32.dll");
            let module = LoadLibraryW(dll.as_ptr());
            if module.is_null() {
                return ProcessMemoryInfo::default();
            }
            let proc = GetProcAddress(module, b"K32GetProcessMemoryInfo\0".as_ptr());
            let mut info = ProcessMemoryInfo::default();
            if let Some(p) = proc {
                let func: K32GetProcessMemoryInfoFn = std::mem::transmute(p);
                let mut pmc: ProcessMemoryCountersEx = std::mem::zeroed();
                pmc.cb = std::mem::size_of::<ProcessMemoryCountersEx>() as u32;
                if func(GetCurrentProcess(), &mut pmc, pmc.cb) != 0 {
                    info.working_set_bytes = pmc.working_set_size as u64;
                    info.private_bytes = pmc.private_usage as u64;
                }
            }
            FreeLibrary(module);
            info
        }
    }

    pub fn get_window_placement(hwnd: isize) -> Option<crate::paths::WindowPlacement> {
        if hwnd == 0 {
            return None;
        }
        unsafe {
            let mut wp: WINDOWPLACEMENT = std::mem::zeroed();
            wp.length = std::mem::size_of::<WINDOWPLACEMENT>() as u32;
            if GetWindowPlacement(hwnd as HWND, &mut wp) == 0 {
                return None;
            }
            if wp.showCmd == SW_SHOWMINIMIZED as u32 {
                return None;
            }
            let maximized = wp.showCmd == SW_SHOWMAXIMIZED as u32;
            let mut cur_rc: RECT = std::mem::zeroed();
            let have_cur = GetWindowRect(hwnd as HWND, &mut cur_rc) != 0;
            let (x, y, width, height) = if !maximized && have_cur {
                let w = (cur_rc.right - cur_rc.left).max(0) as u32;
                let h = (cur_rc.bottom - cur_rc.top).max(0) as u32;
                (cur_rc.left, cur_rc.top, w, h)
            } else {
                let rc = wp.rcNormalPosition;
                let w = (rc.right - rc.left).max(0) as u32;
                let h = (rc.bottom - rc.top).max(0) as u32;
                let mut nx = rc.left;
                let mut ny = rc.top;
                if maximized && have_cur {
                    let cx = rc.left + (w as i32) / 2;
                    let cy = rc.top + (h as i32) / 2;
                    if cx < cur_rc.left || cx >= cur_rc.right || cy < cur_rc.top || cy >= cur_rc.bottom {
                        nx = cur_rc.left + 40;
                        ny = cur_rc.top + 40;
                    }
                }
                (nx, ny, w, h)
            };
            if width < 300 || height < 200 {
                return None;
            }
            Some(crate::paths::WindowPlacement {
                x,
                y,
                width,
                height,
                maximized,
                physical_outer: true,
            })
        }
    }

    pub fn set_window_placement(hwnd: isize, p: &crate::paths::WindowPlacement) -> bool {
        if hwnd == 0 || p.width < 300 || p.height < 200 {
            return false;
        }
        unsafe {
            let vx = GetSystemMetrics(SM_XVIRTUALSCREEN);
            let vy = GetSystemMetrics(SM_YVIRTUALSCREEN);
            let vw = GetSystemMetrics(SM_CXVIRTUALSCREEN);
            let vh = GetSystemMetrics(SM_CYVIRTUALSCREEN);
            let mut x = p.x;
            let mut y = p.y;
            if vw > 0 && vh > 0 {
                let max_x = vx + vw - 120;
                let max_y = vy + vh - 60;
                x = x.clamp(vx - (p.width as i32 - 120), max_x.max(vx));
                y = y.clamp(vy, max_y.max(vy));
            }
            SetWindowPos(
                hwnd as HWND,
                std::ptr::null_mut(),
                x,
                y,
                p.width as i32,
                p.height as i32,
                SWP_NOZORDER | SWP_NOACTIVATE,
            ) != 0
        }
    }

    pub fn show_window(hwnd: isize, maximized: bool) {
        if hwnd == 0 {
            return;
        }
        unsafe {
            ShowWindow(
                hwnd as HWND,
                if maximized { SW_SHOWMAXIMIZED } else { SW_SHOWNORMAL },
            );
        }
    }
}

#[cfg(not(windows))]
mod imp {
    use super::{DxgiAdapterInfo, ProcessMemoryInfo};
    use std::path::Path;

    pub fn enumerate_dxgi_adapters() -> Vec<DxgiAdapterInfo> {
        Vec::new()
    }
    pub fn proxy_ini_int(_path: &Path, _key: &str, default: i32) -> u32 {
        default as u32
    }
    pub fn is_process_running(_exe_name: &str) -> bool {
        false
    }
    pub struct SingleInstanceGuard;
    impl SingleInstanceGuard {
        pub fn acquire(_name: &str) -> Result<Option<Self>, String> {
            Ok(Some(Self))
        }
    }
    pub fn allow_any_foreground_window() {}
    pub fn open_folder_in_explorer(_path: &Path) -> Result<(), String> {
        Err("Not supported on non-Windows platforms".into())
    }
    pub fn open_external_url(_url: &str) -> Result<(), String> {
        Err("Not supported on non-Windows platforms".into())
    }
    pub fn confirm_yes_no_warning(_hwnd: isize, _title: &str, _message: &str) -> bool {
        true
    }
    pub fn disk_free_bytes(_path: &Path) -> Option<u64> {
        None
    }
    pub fn registry_wot_install_locations() -> Vec<String> {
        Vec::new()
    }
    pub fn current_process_memory() -> ProcessMemoryInfo {
        ProcessMemoryInfo::default()
    }
    pub fn get_window_placement(_hwnd: isize) -> Option<crate::paths::WindowPlacement> {
        None
    }
    pub fn set_window_placement(_hwnd: isize, _p: &crate::paths::WindowPlacement) -> bool {
        false
    }
    pub fn show_window(_hwnd: isize, _maximized: bool) {}
}

pub use imp::{
    allow_any_foreground_window, confirm_yes_no_warning, current_process_memory, disk_free_bytes,
    enumerate_dxgi_adapters, get_window_placement, is_process_running, open_external_url,
    open_folder_in_explorer, proxy_ini_int, registry_wot_install_locations, set_window_placement,
    show_window, SingleInstanceGuard,
};

pub fn is_wot_running() -> bool {
    is_process_running("WorldOfTanks.exe")
}

/// Hardware GPUs sorted by dedicated VRAM descending (software adapters omitted).
pub fn hardware_gpus() -> Vec<DxgiAdapterInfo> {
    let mut gpus: Vec<DxgiAdapterInfo> = enumerate_dxgi_adapters()
        .into_iter()
        .filter(|a| !a.is_software && !a.name.is_empty())
        .collect();
    gpus.sort_by(|a, b| b.dedicated_vram_bytes.cmp(&a.dedicated_vram_bytes));
    gpus
}
