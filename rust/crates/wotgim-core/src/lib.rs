//! Pure-Rust core engine for WOT G.I.M (zero UI dependency).

pub mod accounts;
pub mod config;
pub mod cpu_topology;
pub mod dds;
pub mod error;
pub mod install_health;
pub mod migrate;
pub mod packed_xml;
pub mod paths;
pub mod pkg_index;
pub mod replays;
pub mod schema;
pub mod status;
pub mod win32;
pub mod worker;

pub fn version() -> &'static str {
    env!("CARGO_PKG_VERSION")
}
