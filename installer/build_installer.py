#!/usr/bin/env python
"""Build the WOT G.I.M Windows installer (dist/installer/WOT-GIM-Setup-<version>.exe).

Run with the dev Python 3.12 (stdlib only):  python installer/build_installer.py

Steps: download + stage an embedded Python 3.12.10 (with tkinter copied from the dev Python),
install the hash-pinned requirements, copy the app files and the local tools, smoke-test the
stage with the staged interpreter, then compile installer/wot-gim.iss with Inno Setup 6.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import tarfile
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

# pywebview needs proxy_tools, which is published as an sdist only (single pure-Python package).
PROXY_TOOLS_URL = ("https://files.pythonhosted.org/packages/f2/cf/77d3e19b7fabd03895caca7857ef51e4c409e0ca6b37ee6e9f7daa50b642/"
                   "proxy_tools-0.1.0.tar.gz")
PROXY_TOOLS_SHA256 = "ccb3751f529c047e2d8a58440d86b205303cf0fe8146f784d1cbcd94f0a28010"

LICENSES = {
    "DirectXTex-LICENSE.txt": "https://raw.githubusercontent.com/microsoft/DirectXTex/main/LICENSE",
    "Real-ESRGAN-ncnn-vulkan-LICENSE.txt": "https://raw.githubusercontent.com/xinntao/Real-ESRGAN-ncnn-vulkan/master/LICENSE",
}

EXCLUDE_PREFIXES = ("docs/archive/", "docs/findings/", "scripts/dev/", "tests/", ".agents/", ".claude/", "installer/", "rust/", "shadows/cpu_opt/tests/")
EXCLUDE_FILES = {"AGENTS.md", "GEMINI.md", ".gitignore", "launch_unified.bat", "shadows/proxy/test_proxy.cpp"}
EXCLUDE_FILENAMES = {"AGENTS.md", "GEMINI.md", ".gitignore"}

TOOL_FILES = [
    "tools/texconv.exe",
    "tools/realesrgan/realesrgan-ncnn-vulkan.exe",
    "tools/realesrgan/vcomp140.dll",
    "tools/realesrgan/models/realesrgan-x4plus.param",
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


def dev_python_home() -> Path:
    base = Path(sys.base_prefix)
    if sys.version_info[:2] != (3, 12) or not (base / "DLLs" / "_tkinter.pyd").exists():
        die("run this script with Python 3.12 that includes tkinter")
    return base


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

    # tkinter from the dev Python of the same version
    home = dev_python_home()
    shutil.copytree(home / "Lib" / "tkinter", py / "Lib" / "tkinter",
                    ignore=shutil.ignore_patterns("__pycache__", "test", "tests"))
    for rel in ("DLLs/_tkinter.pyd", "DLLs/tcl86t.dll", "DLLs/tk86t.dll", "DLLs/zlib1.dll"):
        shutil.copy2(home / rel, py / Path(rel).name)
    shutil.copytree(home / "tcl", py / "tcl",
                    ignore=shutil.ignore_patterns("nmake", "*.lib", "*.sh"))
    return py


def stage_packages(py: Path) -> None:
    site = py / "Lib" / "site-packages"
    run([sys.executable, "-m", "pip", "install", "--target", site, "--require-hashes",
         "--only-binary=:all:", "--platform", "win_amd64", "--python-version", "3.12",
         "--implementation", "cp", "--no-deps", "--no-compile", "--disable-pip-version-check",
         "-r", ROOT / "requirements.txt"])
    shutil.rmtree(site / "bin", ignore_errors=True)  # pip.exe & friends: not needed

    tgz = cached_download(PROXY_TOOLS_URL, "proxy_tools-0.1.0.tar.gz", PROXY_TOOLS_SHA256)
    with tarfile.open(tgz) as tf:
        member = tf.extractfile("proxy_tools-0.1.0/proxy_tools/__init__.py")
        (site / "proxy_tools").mkdir()
        (site / "proxy_tools" / "__init__.py").write_bytes(member.read())


def app_files() -> list[str]:
    out = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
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
    for need in ("VERSION", "requirements-openvino.txt"):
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
    for rel in files:
        copy_rel(rel)
    for rel in TOOL_FILES + PROXY_FILES:
        copy_rel(rel)
    lic = STAGE / "tools" / "licenses"
    lic.mkdir(parents=True, exist_ok=True)
    for name, url in LICENSES.items():
        (lic / name).write_bytes(cached_download(url, name).read_bytes())
    for rel in ("VERSION", "client_manifest.json", "unified/web_gui.py", "unified/unified_core.py", "unified/worker.py", "unified/uninstall_restore.py",
                "shadows/shadow_patcher_gui.py", "unified/gui_static/favicon.ico"):
        if not (STAGE / rel).is_file():
            die(f"stage is missing {rel}")


def stage_rust_host() -> None:
    release_dir = ROOT / "rust" / "target" / "release"
    exe = release_dir / "wot-gim.exe"
    loader = release_dir / "WebView2Loader.dll"
    if not exe.is_file() or not loader.is_file():
        cargo = shutil.which("cargo")
        if not cargo:
            die("cargo is required to build wot-gim.exe")
        run([cargo, "build", "--manifest-path", ROOT / "rust" / "Cargo.toml", "--release"])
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
        "import numpy, PIL, webview, tkinter, pip; "
        "print('imports ok, tcl', tkinter.Tcl().eval('info patchlevel'))",
        "from unified import web_gui, unified_core, verify_unified; print('app imports ok')",
    ]
    # Started the way the uninstaller, the app and the docs start them: no help with the import path.
    commands = [["-c", code] for code in checks] + [
        ["-c", "from unified import running_instances, uninstall_restore; from unified.unified_core import restore_stock; print('uninstall step ok')"],
        *([script, "--help"] for script in (
            "unified/unified_core.py", "unified/verify_unified.py", "unified/web_gui.py", "unified/worker.py",
            "textures/scripts/build_mod.py", "textures/scripts/setup_models.py",
            "shadows/shadow_patcher_gui.py", "frame_inspector/frame.py")),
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
    stage_app()
    stage_rust_host()
    smoke_check()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    base = f"WOT-GIM-Setup-{version}"
    run([iscc, f"/DAppVersion={version}", f"/DStageDir={STAGE}", f"/DOutputDir={OUT_DIR}",
         f"/DOutputBase={base}", INSTALLER / "wot-gim.iss"])
    exe = OUT_DIR / f"{base}.exe"
    if not exe.is_file():
        die("ISCC did not produce the installer")
    log(f"built {exe} ({exe.stat().st_size / 1048576:.1f} MiB)")


if __name__ == "__main__":
    main()
