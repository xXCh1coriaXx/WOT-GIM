//! Runs use windowed fullscreen, and the game saves that as the user's own setting when it closes. So the old values are
//! kept in a small file during a run and put back once the game is gone, also after a wotperf that was killed.
use super::Result;
use std::{fs, io, ops::Range, path::{Path, PathBuf}};

/// What the game changes in its preferences.xml when it is started with `-borderless 1`.
const TAGS: [&str; 3] = ["windowMode", "borderlessWidth", "borderlessHeight"];
/// `windowMode` for windowed fullscreen.
const BORDERLESS: &str = "2";

fn saved_file(runs: &Path) -> PathBuf {
    runs.join("window_settings_before_run.txt")
}

fn find(text: &[u8], what: &str, from: usize) -> Option<usize> {
    Some(from + text.get(from..)?.windows(what.len()).position(|w| w == what.as_bytes())?)
}

/// Where the value of a display setting is, without the spaces around it.
fn value(xml: &[u8], tag: &str) -> Option<Range<usize>> {
    let start = find(xml, &format!("<{tag}>"), find(xml, "<devicePreferences>", 0)?)? + tag.len() + 2;
    let end = find(xml, &format!("</{tag}>"), start)?;
    let text = &xml[start..end];
    let left = text.len() - text.trim_ascii_start().len();
    Some(start + left..start + left + text.trim_ascii().len())
}

/// Notes the current values. Does nothing if the game has no saved settings yet.
pub fn save(preferences: &Path, runs: &Path) -> Result<()> {
    let xml = match fs::read(preferences) {
        Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(()),
        other => other.map_err(|e| format!("Can't read the game's settings {}: {e}", preferences.display()))?,
    };
    let mut lines = String::new();
    for tag in TAGS {
        let at = value(&xml, tag).ok_or_else(|| format!("{} has no {tag} setting.", preferences.display()))?;
        lines += &format!("{tag} {}\n", String::from_utf8_lossy(&xml[at]));
    }
    let file = saved_file(runs);
    Ok(fs::write(&file, lines).map_err(|e| format!("Can't write {}: {e}", file.display()))?)
}

/// Puts the noted values back, unless somebody picked another window mode since. Returns true if it changed anything.
/// Never call this while the game runs: it would write its own values over them when it closes.
pub fn restore(preferences: &Path, runs: &Path) -> Result<bool> {
    let file = saved_file(runs);
    let Ok(saved) = fs::read_to_string(&file) else { return Ok(false) };
    let failed = |e: io::Error| format!("Can't put the game's window mode back in {}: {e}. It is tried again the next time wotperf starts.", preferences.display());
    let old = fs::read(preferences).map_err(failed)?;
    let mut xml = old.clone();
    if value(&xml, TAGS[0]).is_some_and(|at| &xml[at] == BORDERLESS.as_bytes()) {
        for (tag, text) in saved.lines().filter_map(|line| line.split_once(' ')) {
            if let Some(at) = value(&xml, tag) {
                xml.splice(at, text.bytes());
            }
        }
    }
    let changed = xml != old;
    if changed {
        let temp = preferences.with_extension("xml.wotperf");
        fs::write(&temp, &xml).and_then(|()| fs::rename(&temp, preferences)).map_err(failed)?;
    }
    fs::remove_file(&file)?;
    Ok(changed)
}
