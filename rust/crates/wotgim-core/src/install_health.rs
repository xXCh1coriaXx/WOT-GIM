//! Cheap install facts for status polling, read from what `unified/core/publish.py` writes:
//! a leftover install journal, a game update since the last Apply, missing or resized packages.
//! Hashing stays in Check installation (`verify_installed`), which is too slow for every poll.

use serde_json::{json, Value};
use std::fs;
use std::path::Path;

const JOURNAL: &str = "mods/.wotgim_txn/journal.json";
const MANIFEST: &str = ".shadow-port/install_manifest.json";

/// Trimmed text of the first `<tag>…</tag>` in `xml`.
pub(crate) fn xml_text<'a>(xml: &'a str, tag: &str) -> &'a str {
    let open = format!("<{tag}>");
    let Some(start) = xml.find(&open).map(|i| i + open.len()) else { return "" };
    xml[start..].find(&format!("</{tag}>")).map_or("", |end| xml[start..start + end].trim())
}

pub fn install_health(game_dir: &str, mods_dir: &str) -> Value {
    let game = Path::new(game_dir);
    let interrupted = !game_dir.is_empty() && game.join(JOURNAL).is_file();
    let mut problems: Vec<String> = Vec::new();
    if interrupted {
        problems.push("The last install was interrupted. Apply or Remove everything puts the previous files back".into());
    }
    let manifest: Option<Value> = (!game_dir.is_empty())
        .then(|| fs::read_to_string(game.join(MANIFEST)).ok())
        .flatten()
        .and_then(|text| serde_json::from_str(&text).ok())
        .filter(|m: &Value| m.get("packages").is_some_and(Value::is_object));
    let Some(manifest) = manifest else {
        return json!({"interrupted": interrupted, "recorded": false, "game_updated": false, "packages": 0, "problems": problems});
    };

    let xml = fs::read_to_string(game.join("version.xml")).unwrap_or_default();
    let (version, build) = (xml_text(&xml, "version"), xml_text(&xml, "client"));
    let recorded = |key: &str| manifest["client"][key].as_str().unwrap_or("").to_string();
    let mut game_updated = false;
    if (recorded("version").as_str(), recorded("build").as_str()) != (version, build) {
        game_updated = true;
        problems.push(format!("The game was updated since the last Apply ({} -> {}). Apply again",
            Some(recorded("version")).filter(|v| !v.is_empty()).unwrap_or_else(|| "unknown".into()),
            if version.is_empty() { "unknown" } else { version }));
    }
    let packages = manifest["packages"].as_object().cloned().unwrap_or_default();
    let folder = Path::new(mods_dir).file_name().and_then(|n| n.to_str()).unwrap_or("");
    if mods_dir.is_empty() {
        // No valid client: nothing to compare packages against.
    } else if manifest["mods_folder"].as_str() != Some(folder) {
        game_updated = true;
        problems.push(format!("The game now loads mods from {}, not {}. Apply again",
            if folder.is_empty() { "an unknown folder" } else { folder },
            manifest["mods_folder"].as_str().unwrap_or("unknown")));
    } else {
        for (name, facts) in &packages {
            match fs::symlink_metadata(Path::new(mods_dir).join(name)) {
                Ok(meta) if meta.is_file() => {
                    if Some(meta.len()) != facts["size"].as_u64() {
                        problems.push(format!("{name} was changed or damaged after it was installed"));
                    }
                }
                _ => problems.push(format!("{name} is missing from the game")),
            }
        }
    }
    json!({"interrupted": interrupted, "recorded": true, "game_updated": game_updated,
           "packages": packages.len(), "problems": problems})
}

#[cfg(test)]
mod tests {
    use super::*;

    fn game(tag: &str) -> std::path::PathBuf {
        let dir = std::env::temp_dir().join(format!("wotgim_health_{tag}_{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(dir.join("mods/2.4.2.1")).unwrap();
        fs::create_dir_all(dir.join(".shadow-port")).unwrap();
        fs::write(dir.join("version.xml"),
            "<version.xml><version> v.2.4.2.1 #1011 </version><meta><client>2672068</client></meta></version.xml>").unwrap();
        dir
    }

    fn manifest(dir: &Path, version: &str, folder: &str) {
        fs::write(dir.join(MANIFEST), json!({"version": 1, "mods_folder": folder,
            "client": {"version": version, "build": "2672068", "realm": "EU"},
            "packages": {"a.wotmod": {"size": 3, "sha256": "x"}, "b.wotmod": {"size": 5, "sha256": "y"}}}).to_string()).unwrap();
    }

    #[test]
    fn no_record_is_healthy() {
        let dir = game("none");
        let h = install_health(dir.to_str().unwrap(), dir.join("mods/2.4.2.1").to_str().unwrap());
        assert_eq!(h["recorded"], false);
        assert!(h["problems"].as_array().unwrap().is_empty());
    }

    #[test]
    fn reports_missing_resized_and_interrupted() {
        let dir = game("pkgs");
        let mods = dir.join("mods/2.4.2.1");
        manifest(&dir, "v.2.4.2.1 #1011", "2.4.2.1");
        fs::write(mods.join("a.wotmod"), b"abc").unwrap();
        let h = install_health(dir.to_str().unwrap(), mods.to_str().unwrap());
        assert_eq!(h["game_updated"], false);
        assert_eq!(h["problems"], json!(["b.wotmod is missing from the game"]));
        fs::write(mods.join("b.wotmod"), b"toolong").unwrap();
        fs::create_dir_all(dir.join("mods/.wotgim_txn")).unwrap();
        fs::write(dir.join(JOURNAL), "{}").unwrap();
        let h = install_health(dir.to_str().unwrap(), mods.to_str().unwrap());
        assert_eq!(h["interrupted"], true);
        assert_eq!(h["problems"].as_array().unwrap().len(), 2);
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn detects_game_update_and_new_mods_folder() {
        let dir = game("update");
        manifest(&dir, "v.2.4.2.0 #1000", "2.4.2.0");
        let h = install_health(dir.to_str().unwrap(), dir.join("mods/2.4.2.1").to_str().unwrap());
        assert_eq!(h["game_updated"], true);
        let problems = h["problems"].as_array().unwrap();
        assert!(problems[0].as_str().unwrap().contains("v.2.4.2.0 #1000 -> v.2.4.2.1 #1011"));
        assert!(problems[1].as_str().unwrap().contains("now loads mods from 2.4.2.1"));
        let _ = fs::remove_dir_all(&dir);
    }
}
