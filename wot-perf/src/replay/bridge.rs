//! The in-game helper mod: put into the game's mods folder for one run, removed afterwards.
use super::Result;
use std::{fs, io, path::{Path, PathBuf}, thread, time::{Duration, Instant}};

/// Built by bridge/build.py from bridge/mod_wotperf_bridge.py.
pub(super) const BRIDGE: &[u8] = include_bytes!("../../bridge/zzz_wotperf_bridge.zip");
const NAME: &str = "zzz_wotperf_bridge.wotmod";
/// Every build of the bridge has this id in its meta.xml, which is how an older build is recognised.
pub(super) const ID: &str = "local.wotperf.bridge";
/// Our file is a few KB. A bigger file with our name is somebody else's, and is not even read.
const MAX_SIZE: u64 = 1 << 20;

pub fn file(mods: &Path) -> PathBuf {
    mods.join(NAME)
}

fn temp(mods: &Path) -> PathBuf {
    mods.join(format!("{NAME}.tmp"))
}

enum Found {
    Missing,
    /// This build or an older one.
    Ours(Vec<u8>),
    Foreign,
}

fn inspect(path: &Path) -> io::Result<Found> {
    match fs::metadata(path) {
        Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(Found::Missing),
        Err(e) => return Err(e),
        Ok(m) if !m.is_file() || m.len() > MAX_SIZE => return Ok(Found::Foreign),
        Ok(_) => {}
    }
    let bytes = fs::read(path)?;
    Ok(if bytes == BRIDGE || meta_id(&bytes).is_some_and(|id| id == ID) { Found::Ours(bytes) } else { Found::Foreign })
}

fn le(bytes: &[u8], at: usize, len: usize) -> Option<usize> {
    let raw = bytes.get(at..at + len)?;
    Some(raw.iter().rev().fold(0, |n, &b| (n << 8) | b as usize))
}

/// The id in the meta.xml of a stored (uncompressed) zip, which is what a .wotmod is.
pub(super) fn meta_id(zip: &[u8]) -> Option<String> {
    let end = zip.windows(4).rposition(|w| w == b"PK\x05\x06")?;
    let (count, mut at) = (le(zip, end + 10, 2)?, le(zip, end + 16, 4)?);
    for _ in 0..count {
        if zip.get(at..at + 4)? != b"PK\x01\x02" {
            return None;
        }
        let (method, size) = (le(zip, at + 10, 2)?, le(zip, at + 24, 4)?);
        let (name, extra, comment, local) = (le(zip, at + 28, 2)?, le(zip, at + 30, 2)?, le(zip, at + 32, 2)?, le(zip, at + 42, 4)?);
        if zip.get(at + 46..at + 46 + name)? == b"meta.xml" && method == 0 {
            let data = local + 30 + le(zip, local + 26, 2)? + le(zip, local + 28, 2)?;
            let xml = std::str::from_utf8(zip.get(data..data + size)?).ok()?;
            let rest = &xml[xml.find("<id>")? + 4..];
            return Some(rest[..rest.find("</id>")?].trim().to_string());
        }
        at += 46 + name + extra + comment;
    }
    None
}

/// Writes the bridge next to the other mods: to a temporary name first, then renamed, so the game never sees half of it.
/// Refuses to overwrite a file that is not ours.
pub fn install(mods: &Path) -> Result<()> {
    let target = file(mods);
    let found = inspect(&target).map_err(|e| format!("Can't check {}: {e}", target.display()))?;
    if matches!(found, Found::Foreign) {
        return Err(format!("{} already exists and was not made by wotperf. It was left alone; move or rename it and try again.", target.display()).into());
    }
    if matches!(&found, Found::Ours(bytes) if bytes == BRIDGE) {
        return Ok(()); // left by a run that was killed
    }
    let temp = temp(mods);
    fs::write(&temp, BRIDGE).map_err(|e| format!("Can't write {}: {e}", temp.display()))?;
    fs::rename(&temp, &target).map_err(|e| format!("Can't install {}: {e}", target.display()))?;
    Ok(())
}

/// Removes our file and our temp file, if they are there and are ours. Returns true if it removed anything.
/// Antivirus or the game can hold a file for a moment, so it tries for a few seconds. Never call this while the game runs.
pub fn remove(mods: &Path) -> Result<bool> {
    let mut removed = fs::remove_file(temp(mods)).is_ok();
    let target = file(mods);
    let started = Instant::now();
    loop {
        let result = match inspect(&target) {
            Ok(Found::Ours(_)) => fs::remove_file(&target).map(|()| removed = true),
            Ok(_) => return Ok(removed),
            Err(e) => Err(e),
        };
        match result {
            Err(e) if e.kind() != io::ErrorKind::NotFound => {
                if started.elapsed() > Duration::from_secs(5) {
                    return Err(format!("Can't remove {}: {e}. It is removed the next time wotperf starts.", target.display()).into());
                }
                thread::sleep(Duration::from_millis(250));
            }
            _ => return Ok(removed),
        }
    }
}
