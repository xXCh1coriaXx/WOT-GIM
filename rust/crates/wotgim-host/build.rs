//! Copies `WebView2Loader.dll` (x64) produced by `webview2-com-sys` into `target/<profile>/`
//! alongside `wot-gim.exe` so the binary launches out-of-the-box on `x86_64-pc-windows-gnu`.

use std::env;
use std::fs;
use std::path::{Path, PathBuf};

fn find_webview2_loader(build_dir: &Path) -> Option<PathBuf> {
    let entries = fs::read_dir(build_dir).ok()?;
    for entry in entries.flatten() {
        let name = entry.file_name().to_string_lossy().to_string();
        if !name.starts_with("webview2-com-sys") {
            continue;
        }
        // Standard Cargo layout: build/webview2-com-sys-<hash>/out/x64/WebView2Loader.dll
        let direct = entry.path().join("out").join("x64").join("WebView2Loader.dll");
        if direct.is_file() {
            return Some(direct);
        }
        // Nested Cargo layout: build/webview2-com-sys/<hash>/out/x64/WebView2Loader.dll
        if let Ok(sub) = fs::read_dir(entry.path()) {
            for s in sub.flatten() {
                let nested = s.path().join("out").join("x64").join("WebView2Loader.dll");
                if nested.is_file() {
                    return Some(nested);
                }
            }
        }
    }
    None
}

fn main() {
    println!("cargo:rerun-if-changed=build.rs");
    let Ok(out_dir) = env::var("OUT_DIR") else {
        return;
    };
    let out_path = PathBuf::from(out_dir);
    // Walk up from OUT_DIR until we reach `target/<profile>/build`
    let mut cur = out_path.as_path();
    let mut build_dir = None;
    while let Some(p) = cur.parent() {
        if cur.file_name().and_then(|s| s.to_str()) == Some("build") {
            build_dir = Some(cur.to_path_buf());
            break;
        }
        cur = p;
    }
    let Some(bdir) = build_dir else {
        return;
    };
    let Some(profile_dir) = bdir.parent() else {
        return;
    };
    if let Some(src) = find_webview2_loader(&bdir) {
        let dst = profile_dir.join("WebView2Loader.dll");
        let needs_copy = match (fs::metadata(&src), fs::metadata(&dst)) {
            (Ok(sm), Ok(dm)) => sm.len() != dm.len(),
            (Ok(_), Err(_)) => true,
            _ => false,
        };
        if needs_copy {
            let _ = fs::copy(&src, &dst);
        }
    }
}
