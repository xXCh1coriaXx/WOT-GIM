//! Windows event tracing: `record` makes a kernel trace file, `read` turns one into plain data.
pub mod read;
pub mod record;

use windows_sys::core::GUID;

// Classic kernel event classes and the event types we use.
pub const THREAD: GUID = GUID::from_u128(0x3d6fa8d1_fe05_11d0_9dda_00c04fd7ba7c);
pub const PERF_INFO: GUID = GUID::from_u128(0xce1dbfb4_137e_4da6_87b0_3f59aa102cbc);
pub const IMAGE: GUID = GUID::from_u128(0x2cb15d1d_5fc1_11d2_abe1_00a0c911f518);
pub const STACK_WALK: GUID = GUID::from_u128(0xdef2fe46_7bd6_4b80_bd94_f57fe20d0ce3);
pub const CSWITCH: u8 = 36;
pub const READY_THREAD: u8 = 50;
pub const SAMPLED_PROFILE: u8 = 46;

/// The clock all trace events use.
pub fn now() -> i64 {
    let mut ticks = 0;
    unsafe { windows_sys::Win32::System::Performance::QueryPerformanceCounter(&mut ticks) };
    ticks
}
