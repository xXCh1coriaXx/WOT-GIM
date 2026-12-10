//! Where WoT Perf keeps its files, and where the game and G.I.M. are. It works the same from an installed G.I.M. and from
//! a source checkout.
use serde_json::Value;
use std::{env, fs, path::{Path, PathBuf}};

const USUAL_GAME_DIR: &str = r"C:\Games\World_of_Tanks_EU";

pub struct Home {
    /// Runs and downloaded symbols go in here.
    pub dir: PathBuf,
    pub game_dir: PathBuf,
}

fn json(file: &Path) -> Option<Value> {
    let bytes = fs::read(file).ok()?;
    serde_json::from_slice(bytes.strip_prefix(b"\xef\xbb\xbf").unwrap_or(&bytes)).ok()
}

impl Home {
    pub fn find() -> Self {
        Self::of(&env::current_exe().unwrap_or_default())
    }

    fn of(exe: &Path) -> Self {
        let folder = exe.parent().unwrap_or(exe);
        // Installed: the program is in G.I.M.'s program folder, and that names the data folder.
        let data = folder.parent().and_then(|gim| json(&gim.join("install.json"))?["data_dir"].as_str().map(PathBuf::from));
        let project = || exe.ancestors().skip(1).find(|a| a.join("Cargo.toml").is_file());
        let (dir, config) = match (&data, project()) {
            (Some(data), _) => (data.join("wot-perf"), data.join("config.json")),
            (None, Some(project)) => (project.into(), project.join(r"..\config.json")),
            (None, None) => (folder.into(), folder.join("config.json")),
        };
        let game_dir = json(&config).and_then(|c| c["game_dir"].as_str().filter(|d| !d.is_empty()).map(PathBuf::from));
        Home { dir, game_dir: game_dir.unwrap_or(USUAL_GAME_DIR.into()) }
    }
}

/// The PDB of G.I.M.'s own build of the proxy. WOTPERF_PROXY_PDB names another one, for a proxy that was built elsewhere.
pub fn proxy_pdb() -> Option<PathBuf> {
    if let Some(file) = env::var_os("WOTPERF_PROXY_PDB") {
        return Some(file.into());
    }
    env::current_exe().ok()?.ancestors().map(|a| a.join(r"shadows\dist\proxy\d3d11.pdb")).find(|f| f.is_file())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn finds_its_folders() {
        let root = env::temp_dir().join("wotperf-test-home");
        let _ = fs::remove_dir_all(&root);
        let (app, data, source) = (root.join("app"), root.join("data"), root.join("source"));
        for dir in [app.join("wot-perf"), data.clone(), source.join(r"wot-perf\target\release")] {
            fs::create_dir_all(dir).unwrap();
        }
        let config = |game: &str| serde_json::json!({"game_dir": game}).to_string();

        // Setup writes this file with a byte order mark.
        fs::write(app.join("install.json"), format!("\u{feff}{}", serde_json::json!({"data_dir": data}))).unwrap();
        let exe = app.join(r"wot-perf\wotperf.exe");
        let home = Home::of(&exe);
        assert_eq!((home.dir, home.game_dir), (data.join("wot-perf"), USUAL_GAME_DIR.into()));
        fs::write(data.join("config.json"), config(r"D:\Game")).unwrap();
        assert_eq!(Home::of(&exe).game_dir, Path::new(r"D:\Game"));

        fs::write(source.join(r"wot-perf\Cargo.toml"), "").unwrap();
        fs::write(source.join("config.json"), config(r"E:\Game")).unwrap();
        let home = Home::of(&source.join(r"wot-perf\target\release\wotperf.exe"));
        assert_eq!((home.dir, home.game_dir), (source.join("wot-perf"), r"E:\Game".into()));
        fs::remove_dir_all(&root).unwrap();
    }
}
