//! Copies `WebView2Loader.dll` (x64) produced by `webview2-com-sys` into `target/<profile>/`
//! alongside `wot-gim.exe` and embeds Windows PE icon + VERSIONINFO (`FileDescription` shown in
//! Task Manager) using `zig rc`.

use std::env;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;

use webview2_com_sys as _; // built first, so the DLL is there to copy

fn find_webview2_loader(build_dir: &Path) -> Option<PathBuf> {
    let entries = fs::read_dir(build_dir).ok()?;
    for entry in entries.flatten() {
        let name = entry.file_name().to_string_lossy().to_string();
        if !name.starts_with("webview2-com-sys") {
            continue;
        }
        let direct = entry.path().join("out").join("x64").join("WebView2Loader.dll");
        if direct.is_file() {
            return Some(direct);
        }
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

fn find_zig() -> Option<PathBuf> {
    if let Ok(path_var) = env::var("PATH") {
        for dir in env::split_paths(&path_var) {
            let cand = dir.join("zig.exe");
            if cand.is_file() {
                return Some(cand);
            }
        }
    }
    if let Ok(local_app) = env::var("LOCALAPPDATA") {
        let winget_link = PathBuf::from(&local_app)
            .join("Microsoft")
            .join("WinGet")
            .join("Links")
            .join("zig.exe");
        if winget_link.is_file() {
            return Some(winget_link);
        }
        let pkgs = PathBuf::from(&local_app)
            .join("Microsoft")
            .join("WinGet")
            .join("Packages");
        if let Ok(entries) = fs::read_dir(pkgs) {
            for entry in entries.flatten() {
                let name = entry.file_name().to_string_lossy().to_string();
                if !name.starts_with("zig.zig") {
                    continue;
                }
                if let Ok(sub) = fs::read_dir(entry.path()) {
                    for s in sub.flatten() {
                        let exe = s.path().join("zig.exe");
                        if exe.is_file() {
                            return Some(exe);
                        }
                    }
                }
            }
        }
    }
    None
}

fn parse_ver_tuple(ver: &str) -> (u16, u16, u16, u16) {
    let mut parts = ver.split('.').map(|s| s.parse::<u16>().unwrap_or(0));
    (
        parts.next().unwrap_or(1),
        parts.next().unwrap_or(0),
        parts.next().unwrap_or(0),
        parts.next().unwrap_or(0),
    )
}

fn embed_windows_resources(out_path: &Path) {
    let manifest_dir = env::var("CARGO_MANIFEST_DIR")
        .map(PathBuf::from)
        .unwrap_or_else(|_| PathBuf::from("."));
    let ico = manifest_dir
        .join("..")
        .join("..")
        .join("..")
        .join("unified")
        .join("gui_static")
        .join("favicon.ico");
    let ico_abs = fs::canonicalize(&ico).unwrap_or(ico);
    println!("cargo:rerun-if-changed={}", ico_abs.display());
    println!("cargo:rerun-if-env-changed=CARGO_PKG_VERSION");

    let pkg_ver = env::var("CARGO_PKG_VERSION").unwrap_or_else(|_| "1.3.1".to_string());
    let (v1, v2, v3, v4) = parse_ver_tuple(&pkg_ver);
    let ver_commas = format!("{v1},{v2},{v3},{v4}");
    let ver_dots = format!("{v1}.{v2}.{v3}.{v4}");
    let ico_rc = ico_abs
        .to_string_lossy()
        .trim_start_matches(r"\\?\")
        .replace('\\', "\\\\");

    let rc_content = format!(
        r#"#pragma code_page(65001)
1 ICON "{ico_rc}"

1 VERSIONINFO
FILEVERSION {ver_commas}
PRODUCTVERSION {ver_commas}
FILEFLAGSMASK 0x3fL
FILEFLAGS 0x0L
FILEOS 0x40004L
FILETYPE 0x1L
FILESUBTYPE 0x0L
BEGIN
    BLOCK "StringFileInfo"
    BEGIN
        BLOCK "040904B0"
        BEGIN
            VALUE "CompanyName", "WOT G.I.M\0"
            VALUE "FileDescription", "WOT G.I.M — WoT 3.0\0"
            VALUE "FileVersion", "{ver_dots}\0"
            VALUE "InternalName", "wot-gim\0"
            VALUE "OriginalFilename", "wot-gim.exe\0"
            VALUE "ProductName", "WOT G.I.M (WoT 3.0)\0"
            VALUE "ProductVersion", "{ver_dots}\0"
        END
    END
    BLOCK "VarFileInfo"
    BEGIN
        VALUE "Translation", 0x0409, 1200
    END
END
"#
    );

    let rc_path = out_path.join("wot-gim.rc");
    let obj_path = out_path.join("wot-gim.o");
    if fs::write(&rc_path, rc_content).is_err() {
        return;
    }
    let Some(zig) = find_zig() else {
        println!("cargo:warning=zig not found; skipping Windows PE resource embedding");
        return;
    };
    let status = Command::new(&zig)
        .args(["rc", "/:output-format", "coff", "/:target", "x86_64", "/c", "65001", "/fo"])
        .arg(&obj_path)
        .arg(&rc_path)
        .status();
    match status {
        Ok(st) if st.success() && obj_path.is_file() => {
            println!("cargo:rustc-link-arg={}", obj_path.display());
        }
        Ok(st) => {
            println!("cargo:warning=zig rc exited with {st}; skipping PE resource embedding");
        }
        Err(err) => {
            println!("cargo:warning=zig rc failed ({err}); skipping PE resource embedding");
        }
    }
}

fn main() {
    println!("cargo:rerun-if-changed=build.rs");
    let Ok(out_dir) = env::var("OUT_DIR") else {
        return;
    };
    let out_path = PathBuf::from(out_dir);

    if env::var("CARGO_CFG_TARGET_OS").as_deref() == Ok("windows") {
        embed_windows_resources(&out_path);
    }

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
