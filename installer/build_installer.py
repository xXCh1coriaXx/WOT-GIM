#!/usr/bin/env python
"""Build the WOT G.I.M Windows installer (dist/installer/WOT-GIM-Setup-<version>.exe).

Run with the dev Python 3.12 (stdlib only):  python installer/build_installer.py

Steps: download + stage an embedded Python 3.12.10,
install the hash-pinned requirements, copy the app files and the local tools, smoke-test the
stage with the staged interpreter and wot-gim.exe, then compile installer/wot-gim.iss with Inno Setup 6.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INSTALLER = ROOT / "installer"
CACHE = INSTALLER / ".cache"
BUILD = INSTALLER / "build"
STAGE = BUILD / "stage"
OUT_DIR = ROOT / "dist" / "installer"

PY_VERSION = "3.12.10"
PY_EMBED_URL = f"https://www.python.org/ftp/python/{PY_VERSION}/python-{PY_VERSION}-embed-amd64.zip"
# Trust-on-first-use: computed from the first download of the official file (2026-12-07).
PY_EMBED_SHA256 = "4acbed6dd1c744b0376e3b1cf57ce906f9dc9e95e68824584c8099a63025a3c3"

LICENSES = {
    "DirectXTex-LICENSE.txt": "https://raw.githubusercontent.com/microsoft/DirectXTex/main/LICENSE",
}

EXCLUDE_PREFIXES = ("docs/archive/", "docs/findings/", "scripts/dev/", "tests/", ".agents/", ".claude/", "installer/", "rust/", "shadows/cpu_opt/tests/")
EXCLUDE_FILES = {"AGENTS.md", "GEMINI.md", ".gitignore", "launch_unified.bat", "shadows/proxy/test_proxy.cpp"}
EXCLUDE_FILENAMES = {"AGENTS.md", "GEMINI.md", ".gitignore"}

TOOL_FILES = [
    "tools/texconv.exe",
]
PROXY_FILES = [
    "shadows/dist/proxy/d3d11.dll",
    "shadows/dist/proxy/eu_shadow_proxy.ini",
    "shadows/dist/cpu_opt/version.dll",
    "shadows/dist/cpu_opt/wot_cpu_opt.ini",
]

ISCC_DIRS = [
    os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Inno Setup 6"),
    os.path.join(os.environ.get("ProgramFiles(x86)", ""), "Inno Setup 6"),
    os.path.join(os.environ.get("ProgramFiles", ""), "Inno Setup 6"),
]
ISCC_INSTALL_CMD = ("winget install --id JRSoftware.InnoSetup -e --scope user "
                    "--accept-source-agreements --accept-package-agreements")


def log(msg: str) -> None:
    print(f"[installer] {msg}", flush=True)


def die(msg: str) -> None:
    print(f"[installer] ERROR: {msg}", file=sys.stderr, flush=True)
    sys.exit(1)


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def download(url: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    log(f"downloading {url}")
    req = urllib.request.Request(url, headers={"User-Agent": "wot-gim-installer-build"})
    tmp = dest.with_suffix(dest.suffix + ".part")
    with urllib.request.urlopen(req, timeout=120) as resp, open(tmp, "wb") as out:
        shutil.copyfileobj(resp, out)
    tmp.replace(dest)


def cached_download(url: str, name: str, sha256: str | None = None) -> Path:
    dest = CACHE / name
    if dest.exists() and sha256 and sha256_of(dest) != sha256:
        dest.unlink()
    if not dest.exists():
        download(url, dest)
    if sha256 and sha256_of(dest) != sha256:
        die(f"sha256 mismatch for {name}: got {sha256_of(dest)}, expected {sha256}")
    return dest


def run(cmd: list, **kw) -> subprocess.CompletedProcess:
    log("run: " + " ".join(str(c) for c in cmd))
    return subprocess.run([str(c) for c in cmd], check=True, **kw)


def stage_python() -> Path:
    py = STAGE / "python"
    zpath = cached_download(PY_EMBED_URL, f"python-{PY_VERSION}-embed-amd64.zip", PY_EMBED_SHA256)
    with zipfile.ZipFile(zpath) as zf:
        zf.extractall(py)
    # With a ._pth file Python doesn't add a script's own folder, so name the app's folders here.
    # Without them the uninstaller's restore step and the command-line tools can't start.
    (py / "python312._pth").write_text(
        "python312.zip\n.\nLib\nLib\\site-packages\n"
        "..\nimport site\n", encoding="ascii")
    (py / "Lib" / "site-packages").mkdir(parents=True)
    return py


def stage_packages(py: Path) -> None:
    site = py / "Lib" / "site-packages"
    run([sys.executable, "-m", "pip", "install", "--target", site, "--require-hashes",
         "--only-binary=:all:", "--platform", "win_amd64", "--python-version", "3.12",
         "--implementation", "cp", "--no-deps", "--no-compile", "--disable-pip-version-check",
         "-r", ROOT / "requirements.txt"])
    shutil.rmtree(site / "bin", ignore_errors=True)  # pip.exe & friends: not needed


def app_files() -> list[str]:
    out = subprocess.run(["git", "ls-files", "--cached", "-z"],
                         cwd=ROOT, check=True, capture_output=True).stdout.decode("utf-8")
    files, seen = [], set()
    for rel in out.split("\0"):
        if not rel or rel in seen:
            continue
        seen.add(rel)
        if (
            rel in EXCLUDE_FILES
            or Path(rel).name in EXCLUDE_FILENAMES
            or rel.startswith(EXCLUDE_PREFIXES)
            or rel.endswith((".pyc", ".pyo"))
            or "/__pycache__/" in f"/{rel}"
        ):
            continue
        if (ROOT / rel).is_file():
            files.append(rel)
    for need in ("VERSION", "requirements-directml.txt"):
        if need not in seen and (ROOT / need).is_file():
            files.append(need)
    return files


def copy_rel(rel: str) -> None:
    src = ROOT / rel
    if not src.is_file():
        die(f"required file missing: {rel}")
    dst = STAGE / rel
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


def stage_app() -> None:
    files = app_files()
    log(f"copying {len(files)} app files")
    # Keep complete, lossless comparison pairs for a smaller set of scenes.
    gallery = "unified/gui_static/comparison.js"
    lines = (ROOT / gallery).read_text(encoding="utf-8").splitlines(keepends=True)
    compact = "".join(line for line in lines if "/* full gallery */" not in line)
    scenes = set(re.findall(r'file: "([A-Za-z0-9]+)"', compact))
    for rel in files:
        if rel.startswith(("unified/gui_static/taa/", "unified/gui_static/ssr/")):
            if Path(rel).name.split("-")[0] not in scenes:
                continue
        copy_rel(rel)
    (STAGE / gallery).write_text(compact, encoding="utf-8")
    for rel in TOOL_FILES + PROXY_FILES:
        copy_rel(rel)
    lic = STAGE / "tools" / "licenses"
    lic.mkdir(parents=True, exist_ok=True)
    for name, url in LICENSES.items():
        (lic / name).write_bytes(cached_download(url, name).read_bytes())
    for rel in ("VERSION", "client_manifest.json", "schema/graphics_settings.json", "schema/config_and_textures.json",
                "unified/unified_core.py", "unified/worker.py", "unified/diagnostics.py", "unified/uninstall_restore.py",
                "unified/gui_static/favicon.ico"):
        if not (STAGE / rel).is_file():
            die(f"stage is missing {rel}")


def stage_rust_host() -> None:
    release_dir = ROOT / "rust" / "target" / "release"
    exe = release_dir / "wot-gim.exe"
    loader = release_dir / "WebView2Loader.dll"
    cargo = shutil.which("cargo")
    if not cargo:
        die("cargo is required to build wot-gim.exe")
    sys.path.insert(0, str(ROOT / "scripts" / "dev"))
    from build_rust import release_env

    run([cargo, "build", "--manifest-path", ROOT / "rust" / "Cargo.toml", "--release", "--locked"],
        env=release_env())
    for artifact in (exe, loader):
        if not artifact.is_file():
            die(f"Rust release artifact missing: {artifact}")
        shutil.copy2(artifact, STAGE / artifact.name)
    log("staged wot-gim.exe + WebView2Loader.dll")


def smoke_check() -> None:
    py = STAGE / "python" / "python.exe"
    env = dict(os.environ)
    for k in ("PYTHONPATH", "PYTHONHOME", "WOT_GIM_DATA_DIR", "WOT_GAME_DIR"):
        env.pop(k, None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["WOT_GIM_DATA_DIR"] = str(BUILD / "smoke-data")
    checks = [
        "import numpy, PIL, pip; print('imports ok')",
        "from unified import unified_core, verify_unified, worker, diagnostics; print('app imports ok')",
    ]
    # Started the way the uninstaller, the app and the docs start them: no help with the import path.
    commands = [["-c", code] for code in checks] + [
        ["-c", "from unified import running_instances, uninstall_restore; from unified.unified_core import restore_stock; print('uninstall step ok')"],
        *([script, "--help"] for script in (
            "unified/unified_core.py", "unified/verify_unified.py", "unified/worker.py",
            "textures/scripts/build_mod.py", "textures/scripts/setup_models.py",
            "frame_inspector/frame.py")),
    ]
    for command in commands:
        r = subprocess.run([str(py), *command], cwd=STAGE, env=env, capture_output=True, text=True)
        print(r.stdout.strip() if command[0] == "-c" else f"{command[0]} starts")
        if r.returncode != 0:
            die(f"smoke check failed: {command}\n{r.stdout}\n{r.stderr}")
    rust_ver = subprocess.run([str(STAGE / "wot-gim.exe"), "--version"], cwd=STAGE, env=env, capture_output=True, text=True)
    if rust_ver.returncode != 0:
        die(f"wot-gim.exe smoke check failed:\n{rust_ver.stdout}\n{rust_ver.stderr}")
    print(rust_ver.stdout.strip())
    shutil.rmtree(BUILD / "smoke-data", ignore_errors=True)
    for p in STAGE.rglob("__pycache__"):
        if "python" not in p.relative_to(STAGE).parts[:1]:
            shutil.rmtree(p, ignore_errors=True)


def find_iscc() -> str:
    for d in ISCC_DIRS:
        p = os.path.join(d, "ISCC.exe")
        if d and os.path.isfile(p):
            return p
    found = shutil.which("ISCC.exe")
    if found:
        return found
    print("[installer] Inno Setup 6 (ISCC.exe) not found. Install it with:\n    " + ISCC_INSTALL_CMD,
          file=sys.stderr)
    sys.exit(2)


def main() -> None:
    version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    if not version:
        die("VERSION is empty")
    iscc = find_iscc()
    if STAGE.exists():
        shutil.rmtree(STAGE)
    STAGE.mkdir(parents=True)
    py = stage_python()
    stage_packages(py)
    for builder in ("proxy/build_proxy.py", "cpu_opt/build_cpu_opt.py"):
        run([sys.executable, "-B", ROOT / "shadows" / builder])
    stage_app()
    stage_rust_host()
    smoke_check()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    base = f"WOT-GIM-Setup-{version}"
    run([iscc, f"/DAppVersion={version}", f"/DFileVersion={version.split('-')[0]}", f"/DStageDir={STAGE}", f"/DOutputDir={OUT_DIR}",
         f"/DOutputBase={base}", INSTALLER / "wot-gim.iss"])
    exe = OUT_DIR / f"{base}.exe"
    if not exe.is_file():
        die("ISCC did not produce the installer")
    log(f"built {exe} ({exe.stat().st_size / 1048576:.1f} MiB)")


if __name__ == "__main__":
    main()
