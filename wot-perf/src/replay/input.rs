//! What the runner checks before it touches anything: the replay file and the game folder.
use super::Result;
use std::{fs::{self, File}, io::Read, path::{Path, PathBuf}};

/// Replay files start with this number.
const MAGIC: u32 = 0x1134_3212;
/// No real replay block is anywhere near this big, so a bigger length means the file is not a replay.
const MAX_BLOCK: u32 = 64 << 20;

pub struct Replay {
    /// The game version the replay was recorded with, e.g. "v.2.4.2.1 #1011".
    pub version: String,
    /// Battle length in seconds. Replays that were cut short don't have it.
    pub duration: Option<f64>,
}

/// Collapses all kinds of whitespace, including the non-breaking spaces replays use.
fn tidy(text: &str) -> String {
    text.split_whitespace().collect::<Vec<_>>().join(" ")
}

/// Reads only what the runner needs. The player's name and other account data are never kept.
pub fn read_replay(file: &Path) -> Result<Replay> {
    let bad = || format!("{} is not a World of Tanks replay (.wotreplay) file.", file.display());
    let mut f = File::open(file).map_err(|e| format!("Can't open the replay {}: {e}", file.display()))?;
    let mut number = || -> Option<u32> {
        let mut bytes = [0; 4];
        f.read_exact(&mut bytes).ok()?;
        Some(u32::from_le_bytes(bytes))
    };
    if number() != Some(MAGIC) {
        return Err(bad().into());
    }
    let blocks = number().ok_or_else(bad)?;
    let block = |f: &mut File| -> Option<serde_json::Value> {
        let mut len = [0; 4];
        f.read_exact(&mut len).ok()?;
        let len = u32::from_le_bytes(len);
        if len > MAX_BLOCK {
            return None;
        }
        let mut data = vec![0; len as usize];
        f.read_exact(&mut data).ok()?;
        serde_json::from_slice(&data).ok()
    };
    if blocks == 0 {
        return Err(bad().into());
    }
    let first = block(&mut f).ok_or_else(bad)?;
    let version = first["clientVersionFromXml"].as_str().map(tidy).filter(|v| !v.is_empty());
    let version = version.ok_or("The replay doesn't say which game version it was recorded with.")?;
    let duration = if blocks >= 2 { block(&mut f) } else { None };
    let duration = duration.and_then(|b| b[0]["common"]["duration"].as_f64()).filter(|d| *d > 0.0);
    Ok(Replay { version: version.strip_prefix("World of Tanks ").unwrap_or(&version).to_string(), duration })
}

/// The text between `<tag>` and `</tag>`.
fn tag_text<'a>(xml: &'a str, tag: &str) -> Option<&'a str> {
    let rest = &xml[xml.find(&format!("<{tag}>"))? + tag.len() + 2..];
    Some(&rest[..rest.find(&format!("</{tag}>"))?])
}

/// The installed game version, as written in version.xml.
pub fn game_version(game_dir: &Path) -> Result<String> {
    let file = game_dir.join("version.xml");
    let xml = fs::read_to_string(&file).map_err(|e| format!("Can't read {}: {e}", file.display()))?;
    let version = tag_text(&xml, "version").map(tidy).filter(|v| !v.is_empty());
    Ok(version.ok_or_else(|| format!("{} doesn't contain a game version.", file.display()))?)
}

/// The folder paths.xml lists for `*.wotmod` files. Must be inside the game folder.
pub fn mods_dir(game_dir: &Path) -> Result<PathBuf> {
    let file = game_dir.join("paths.xml");
    let xml = fs::read_to_string(&file).map_err(|e| format!("Can't read {}: {e}", file.display()))?;
    let relative = xml
        .match_indices("<Path ")
        .find_map(|(at, _)| {
            let tag = &xml[at..at + xml[at..].find('>')?];
            let text = &xml[at + tag.len() + 1..];
            tag.contains("mask=\"*.wotmod\"").then(|| text[..text.find("</Path>").unwrap_or(0)].trim())
        })
        .filter(|path| !path.is_empty())
        .ok_or_else(|| format!("{} doesn't say where the mods folder is.", file.display()))?;
    let game = fs::canonicalize(game_dir).map_err(|e| format!("Can't open the game folder {}: {e}", game_dir.display()))?;
    let mods = fs::canonicalize(game.join(relative)).map_err(|e| format!("Can't open the mods folder \"{relative}\": {e}"))?;
    if mods == game || !mods.starts_with(&game) {
        return Err(format!("The mods folder \"{relative}\" is outside the game folder, so wotperf won't touch it.").into());
    }
    Ok(mods)
}
