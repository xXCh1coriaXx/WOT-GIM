//! What a run was recorded with, so that two runs can be compared honestly.
use serde_json::{Map, Value, json};
use std::{fs, io, path::Path};
use windows_sys::Win32::Security::Cryptography::{BCRYPT_SHA256_ALG_HANDLE, BCryptCreateHash, BCryptDestroyHash, BCryptFinishHash, BCryptHashData};
use crate::replay::{Places, input};

/// Graphics settings worth keeping. The game's file also holds account data, which is left out.
const SETTINGS: [&str; 6] = ["waitVSync", "tripleBuffering", "fullscreenWidth", "fullscreenHeight", "fullscreenRefresh", "deviceName"];
const RIVATUNER: &str = r"RivaTuner Statistics Server\Profiles";

pub fn sha256(file: &Path) -> io::Result<String> {
    let mut file = fs::File::open(file)?;
    let mut buffer = vec![0u8; 1 << 20];
    let mut sum = [0u8; 32];
    unsafe {
        let mut hash = std::ptr::null_mut();
        if BCryptCreateHash(BCRYPT_SHA256_ALG_HANDLE, &mut hash, std::ptr::null_mut(), 0, std::ptr::null(), 0, 0) != 0 {
            return Err(io::Error::other("Windows can't calculate SHA-256"));
        }
        let read = loop {
            match io::Read::read(&mut file, &mut buffer) {
                Ok(0) => break Ok(()),
                Ok(n) => { BCryptHashData(hash, buffer.as_ptr(), n as u32, 0); }
                Err(e) => break Err(e),
            }
        };
        BCryptFinishHash(hash, sum.as_mut_ptr(), 32, 0);
        BCryptDestroyHash(hash);
        read?;
    }
    Ok(sum.iter().map(|b| format!("{b:02x}")).collect())
}

/// The value of `<tag> value </tag>`.
fn tag<'a>(xml: &'a str, tag: &str) -> Option<&'a str> {
    let rest = &xml[xml.find(&format!("<{tag}>"))? + tag.len() + 2..];
    Some(rest[..rest.find("</")?].trim())
}

fn settings(preferences: &Path) -> Value {
    let xml = String::from_utf8_lossy(&fs::read(preferences).unwrap_or_default()).into_owned();
    let mut out = Map::new();
    for name in SETTINGS {
        out.extend(tag(&xml, name).map(|v| (name.to_string(), v.into())));
    }
    for entry in xml.split("<entry>").skip(1) {
        if let (Some(label), Some(option)) = (tag(entry, "label"), tag(entry, "activeOption")) {
            out.insert(label.to_string(), option.into());
        }
    }
    out.into()
}

fn ini(text: &str) -> Map<String, Value> {
    text.lines().filter(|l| !l.trim_start().starts_with([';', '#', '['])).filter_map(|l| l.split_once('='))
        .map(|(name, value)| (name.trim().to_string(), value.trim().into())).collect()
}

/// RivaTuner's FPS cap for the game. 0 is no cap.
fn fps_cap() -> f64 {
    let folder = Path::new(&std::env::var_os("ProgramFiles(x86)").unwrap_or_default()).join(RIVATUNER);
    for name in ["WorldOfTanks.exe.cfg", "Global"] {
        let values = ini(&fs::read_to_string(folder.join(name)).unwrap_or_default());
        let number = |key: &str| values.get(key).and_then(|v| v.as_str()?.parse::<f64>().ok());
        if let Some(limit) = number("Limit") {
            return limit / number("LimitDenominator").filter(|d| *d > 0.0).unwrap_or(1.0);
        }
    }
    0.0
}

/// Everything that can make two runs differ. Read before the game starts.
pub fn describe(places: &Places, replay: &Path) -> crate::Result<Value> {
    let win64 = places.game_dir.join("win64");
    let mut mods = Map::new();
    for file in fs::read_dir(input::mods_dir(&places.game_dir)?)? {
        let file = file?;
        // A mod is told by its size and date: hashing gigabytes of textures before every run would take too long.
        let info = file.metadata()?;
        let written = info.modified()?.duration_since(std::time::UNIX_EPOCH).map_or(0, |t| t.as_secs());
        mods.insert(file.file_name().to_string_lossy().into_owned(), json!(format!("{} bytes, written {written}", info.len())));
    }
    Ok(json!({
        "game_version": input::game_version(&places.game_dir)?,
        "replay_sha256": sha256(replay)?,
        "game_exe_sha256": sha256(&win64.join("WorldOfTanks.exe"))?,
        "proxy_sha256": sha256(&win64.join("d3d11.dll")).unwrap_or_else(|_| "not installed".into()),
        "proxy_settings": ini(&fs::read_to_string(win64.join("eu_shadow_proxy.ini")).unwrap_or_default()),
        "mods": mods,
        "graphics_settings": settings(&places.preferences),
        "rivatuner_fps_cap": fps_cap(),
    }))
}
