#!/usr/bin/env python
"""Build a WOT G.I.M Windows installer. Every release ships both editions:

    python installer/build_installer.py                  dist/installer/WOT-GIM-Setup-<version>.exe
    python installer/build_installer.py --edition lite   dist/installer/WOT-GIM-Lite-Setup-<version>.exe

Lite has no garage and no texture upscaling. It is the same source tree: the "editions" entry in
dist_manifest.json drops files, and the staged EDITION file tells the app which edition it is.
Run with the dev Python 3.12 (stdlib only).

Steps: download + stage an embedded Python 3.12.10,
install the hash-pinned requirements, copy the explicitly listed distributable files from
installer/dist_manifest.json and the local tools, smoke-test the stage with the staged
interpreter and wot-gim.exe, then compile installer/wot-gim.iss with Inno Setup 6.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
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

ISCC_DIRS = [
    os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Inno Setup 6"),
    os.path.join(os.environ.get("ProgramFiles(x86)", ""), "Inno Setup 6"),
    os.path.join(os.environ.get("ProgramFiles", ""), "Inno Setup 6"),
]
ISCC_INSTALL_CMD = ("winget install --id JRSoftware.InnoSetup -e --scope user "
                    "--accept-source-agreements --accept-package-agreements")


MUSIC_TYPES = (".flac", ".mp3", ".ogg", ".wav")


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


def load_dist_manifest(root: Path = ROOT, edition: str = "full") -> dict:
    """The distribution manifest, without the files that the edition leaves out."""
    manifest_file = root / "installer" / "dist_manifest.json"
    if not manifest_file.is_file():
        raise FileNotFoundError(f"Distribution manifest missing: {manifest_file}")
    data = json.loads(manifest_file.read_text(encoding="utf-8"))
    if data.get("schema_version") != 1:
        raise ValueError(f"Unsupported dist_manifest schema_version: {data.get('schema_version')!r}")
    if edition != "full":
        drop = set(data["editions"][edition]["exclude"])
        data["exclude_within_globs"] += sorted(drop)
        for group in (*data["categories"].values(), data["tools"], data["required_stage_files"]):
            group[:] = [rel for rel in group if rel not in drop]
        for name in [n for n in data["licenses"] if f"tools/licenses/{n}" in drop]:
            del data["licenses"][name]
    return data


def _is_glob(pattern: str) -> bool:
    return any(ch in pattern for ch in ("*", "?", "["))


def select_dist_files(root: Path = ROOT, manifest: dict | None = None) -> list[str]:
    """Resolve the explicit distributable file list from installer/dist_manifest.json.

    Never walks arbitrary top-level directories or relies on git ls-files exclusions.
    Raises ValueError if any explicit entry is missing or matches a forbidden path.
    """
    data = manifest if manifest is not None else load_dist_manifest(root)
    excluded = set(data.get("exclude_within_globs", ()))
    forbidden_prefixes = tuple(data.get("forbidden_prefixes", ()))
    forbidden_names = {name.lower() for name in data.get("forbidden_names", ())}

    selected: list[str] = []
    seen: set[str] = set()

    for category, patterns in data.get("categories", {}).items():
        for pattern in patterns:
            if _is_glob(pattern):
                matches = sorted(p for p in root.glob(pattern) if p.is_file())
                if not matches:
                    raise ValueError(f"Manifest pattern in '{category}' matched no files: {pattern}")
                for path in matches:
                    rel = path.relative_to(root).as_posix()
                    if rel in excluded or rel.endswith((".pyc", ".pyo")) or "/__pycache__/" in f"/{rel}":
                        continue
                    if rel not in seen:
                        seen.add(rel)
                        selected.append(rel)
            else:
                path = root / pattern
                if not path.is_file():
                    raise ValueError(f"Manifest file in '{category}' is missing: {pattern}")
                rel = path.relative_to(root).as_posix()
                if rel not in seen:
                    seen.add(rel)
                    selected.append(rel)

    for rel in selected:
        base = Path(rel).name.lower()
        if base in forbidden_names or rel.startswith(forbidden_prefixes):
            raise ValueError(f"Forbidden file matched by dist_manifest.json: {rel}")

    return sorted(selected)


def app_files(root: Path = ROOT) -> list[str]:
    """Return the explicitly allowed repository files for staging."""
    return select_dist_files(root)


def download(url: str, dest: Path, sha256: str | None = None) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    log(f"downloading {url}")
    req = urllib.request.Request(url, headers={"User-Agent": "wot-gim-installer-build"})
    with tempfile.TemporaryDirectory(dir=dest.parent) as work:
        tmp = Path(work) / dest.name
        with urllib.request.urlopen(req, timeout=120) as resp, tmp.open("wb") as out:
            shutil.copyfileobj(resp, out)
        if sha256:
            actual = sha256_of(tmp)
            if actual != sha256:
                die(f"sha256 mismatch for {dest.name}: got {actual}, expected {sha256}")
        tmp.replace(dest)


def cached_download(url: str, name: str, sha256: str | None = None) -> Path:
    dest = CACHE / name
    if not dest.exists() or (sha256 and sha256_of(dest) != sha256):
        download(url, dest, sha256)
    return dest


def run(cmd: list, **kw) -> subprocess.CompletedProcess:
    log("run: " + " ".join(str(c) for c in cmd))
    return subprocess.run([str(c) for c in cmd], check=True, **kw)


def stage_python(stage_dir: Path = STAGE) -> Path:
    py = stage_dir / "python"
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


def stage_packages(py: Path, edition: str = "full") -> None:
    site = py / "Lib" / "site-packages"
    run([sys.executable, "-m", "pip", "install", "--target", site, "--require-hashes",
         "--only-binary=:all:", "--platform", "win_amd64", "--python-version", "3.12",
         "--implementation", "cp", "--no-deps", "--no-compile", "--disable-pip-version-check",
         "-r", ROOT / "requirements.txt"])
    shutil.rmtree(site / "bin", ignore_errors=True)  # pip.exe & friends: not needed
    if edition == "lite":  # the app uses pip only to install DirectML
        for path in (site / "pip", *site.glob("pip-*.dist-info")):
            shutil.rmtree(path)


def copy_rel(rel: str, stage_dir: Path = STAGE) -> None:
    src = ROOT / rel
    if not src.is_file():
        die(f"required file missing: {rel}")
    dst = stage_dir / rel
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


def stage_app(stage_dir: Path = STAGE, manifest: dict | None = None) -> None:
    data = manifest if manifest is not None else load_dist_manifest(ROOT)
    files = select_dist_files(ROOT, data)
    log(f"copying {len(files)} explicitly listed app files")
    # Keep complete, lossless comparison pairs for a smaller set of scenes.
    gallery = "unified/gui_static/comparison.js"
    lines = (ROOT / gallery).read_text(encoding="utf-8").splitlines(keepends=True)
    compact = "".join(line for line in lines if "/* full gallery */" not in line)
    scenes = set(re.findall(r'file: "([A-Za-z0-9]+)"', compact))
    for rel in files:
        if rel.startswith(("unified/gui_static/taa/", "unified/gui_static/ssr/")):
            if Path(rel).name.split("-")[0] not in scenes:
                continue
        copy_rel(rel, stage_dir)
    (stage_dir / gallery).write_text(compact, encoding="utf-8")
    for rel in list(data.get("tools", ())) + list(data.get("runtime_binaries", ())):
        copy_rel(rel, stage_dir)
    lic = stage_dir / "tools" / "licenses"
    for name, url in data.get("licenses", {}).items():
        lic.mkdir(parents=True, exist_ok=True)
        (lic / name).write_bytes(cached_download(url, name).read_bytes())


def stage_rust_host(stage_dir: Path = STAGE, manifest: dict | None = None, skip_build: bool = False) -> None:
    data = manifest if manifest is not None else load_dist_manifest(ROOT)
    release_dir = ROOT / "rust" / "target" / "release"
    if not skip_build:
        cargo = shutil.which("cargo")
        if not cargo:
            die("cargo is required to build wot-gim.exe")
        sys.path.insert(0, str(ROOT / "scripts" / "dev"))
        from build_rust import release_env

        run([cargo, "build", "--manifest-path", ROOT / "rust" / "Cargo.toml", "--release", "--locked"],
            env=release_env())
    artifacts = list(data.get("rust_host_artifacts", ("wot-gim.exe", "WebView2Loader.dll")))
    for name in artifacts:
        artifact = release_dir / name
        if not artifact.is_file() and name == "WebView2Loader.dll":
            for cand in (release_dir / "build").rglob("x64/WebView2Loader.dll"):
                shutil.copy2(cand, artifact)
                break
        if not artifact.is_file():
            die(f"Rust release artifact missing: {artifact}")
        shutil.copy2(artifact, stage_dir / artifact.name)
    log("staged " + " + ".join(artifacts))


def stage_music(source: Path, stage_dir: Path = STAGE) -> None:
    ext = source.suffix.lower()
    if ext not in MUSIC_TYPES:
        die(f"--music must be one of {', '.join(MUSIC_TYPES)}: {source}")
    if not source.is_file():
        die(f"--music file not found: {source}")
    dest = stage_dir / "audio" / f"garage_ambience{ext}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, dest)
    log(f"staged {source.name} as background music; share this installer only if you may share the music")


def verify_stage_manifest(stage_dir: Path = STAGE, manifest: dict | None = None) -> None:
    data = manifest if manifest is not None else load_dist_manifest(ROOT)
    for rel in data.get("required_stage_files", ()):
        if not (stage_dir / rel).is_file():
            die(f"stage is missing required file: {rel}")
    forbidden_prefixes = tuple(data.get("forbidden_prefixes", ()))
    forbidden_names = {name.lower() for name in data.get("forbidden_names", ())}
    for path in stage_dir.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(stage_dir).as_posix()
        if rel.startswith("python/"):
            continue
        if path.name.lower() in forbidden_names or rel.startswith(forbidden_prefixes):
            die(f"stage contains forbidden file: {rel}")


def write_stage_manifest(stage_dir: Path, out_path: Path) -> dict:
    entries = []
    for path in sorted(p for p in stage_dir.rglob("*") if p.is_file()):
        rel = path.relative_to(stage_dir).as_posix()
        entries.append({
            "path": rel,
            "size": path.stat().st_size,
            "sha256": sha256_of(path),
        })
    payload = {
        "stage_dir": str(stage_dir),
        "file_count": len(entries),
        "total_bytes": sum(e["size"] for e in entries),
        "files": entries,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return payload


def smoke_check(stage_dir: Path = STAGE, edition: str = "full") -> None:
    py = stage_dir / "python" / "python.exe"
    smoke_data = stage_dir.parent / "smoke-data"
    env = dict(os.environ)
    for k in ("PYTHONPATH", "PYTHONHOME", "WOT_GIM_DATA_DIR", "WOT_GAME_DIR"):
        env.pop(k, None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["WOT_GIM_DATA_DIR"] = str(smoke_data)
    checks = [
        f"import numpy, PIL{'' if edition == 'lite' else ', pip'}; print('imports ok')",
        "from unified import unified_core, verify_unified, worker, diagnostics; print('app imports ok')",
    ]
    # Started the way the uninstaller, the app and the docs start them: no help with the import path.
    commands = [["-c", code] for code in checks] + [
        ["-c", "from unified import running_instances, uninstall_restore; from unified.unified_core import restore_stock; print('uninstall step ok')"],
        *([script, "--help"] for script in (
            "unified/unified_core.py", "unified/verify_unified.py", "unified/worker.py",
            "textures/scripts/build_mod.py", "textures/scripts/setup_models.py",
            "frame_inspector/frame.py") if (stage_dir / script).is_file() or edition == "full"),
    ]
    for command in commands:
        r = subprocess.run([str(py), *command], cwd=stage_dir, env=env, capture_output=True, text=True)
        print(r.stdout.strip() if command[0] == "-c" else f"{command[0]} starts")
        if r.returncode != 0:
            die(f"smoke check failed: {command}\n{r.stdout}\n{r.stderr}")
    rust_ver = subprocess.run([str(stage_dir / "wot-gim.exe"), "--version"], cwd=stage_dir, env=env, capture_output=True, text=True)
    if rust_ver.returncode != 0:
        die(f"wot-gim.exe smoke check failed:\n{rust_ver.stdout}\n{rust_ver.stderr}")
    print(rust_ver.stdout.strip())
    shutil.rmtree(smoke_data, ignore_errors=True)
    for p in stage_dir.rglob("__pycache__"):
        if "python" not in p.relative_to(stage_dir).parts[:1]:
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


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Stage and build the WOT G.I.M Windows installer.")
    parser.add_argument("--edition", choices=("full", "lite"), default="full",
                        help="lite leaves out the garage and texture upscaling (default: full).")
    parser.add_argument("--stage-only", action="store_true",
                        help="Build and smoke-test the staging directory without compiling the Inno Setup installer.")
    parser.add_argument("--stage-dir", type=Path, default=STAGE,
                        help="New or empty destination directory (default: replace installer/build/stage).")
    parser.add_argument("--out-dir", type=Path, default=OUT_DIR,
                        help="Destination directory for the compiled installer (default: dist/installer).")
    parser.add_argument("--manifest-out", type=Path, default=None,
                        help="Optional path to write a JSON manifest (paths, sizes, SHA-256) of the staged directory.")
    parser.add_argument("--skip-native-build", action="store_true",
                        help="Reuse already-built proxy, cpu_opt, and Rust release binaries instead of rebuilding them.")
    parser.add_argument("--music", type=Path, default=None,
                        help="Your own audio file to install as the background music. The installer gets '-music' in its name.")
    return parser.parse_args(argv)


def build_stage(stage_dir: Path, args: argparse.Namespace, manifest: dict) -> None:
    py = stage_python(stage_dir)
    stage_packages(py, args.edition)
    if not args.skip_native_build:
        for builder in ("proxy/build_proxy.py", "cpu_opt/build_cpu_opt.py"):
            run([sys.executable, "-B", ROOT / "shadows" / builder])
    stage_app(stage_dir, manifest)
    if args.edition != "full":  # app_paths.is_lite and paths.rs read it
        (stage_dir / "EDITION").write_text(args.edition + "\n", encoding="ascii")
    stage_rust_host(stage_dir, manifest, skip_build=args.skip_native_build)
    if args.music is not None:
        stage_music(args.music, stage_dir)
    verify_stage_manifest(stage_dir, manifest)
    smoke_check(stage_dir, args.edition)


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from textures.scripts.wot_lock import mutation_lock

    # Native artifacts are shared even when the caller uses a private stage.
    with mutation_lock(str(BUILD), str(args.stage_dir),
                       str(args.out_dir) if not args.stage_only else "",
                       str(args.manifest_out) if args.manifest_out else ""):
        _build(args)


def _build(args: argparse.Namespace) -> None:
    version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    if not version:
        die("VERSION is empty")
    iscc = None if args.stage_only else find_iscc()
    manifest = load_dist_manifest(ROOT, args.edition)
    stage_dir = args.stage_dir.resolve()
    default = stage_dir == STAGE.absolute()
    if not default and stage_dir.exists() and (not stage_dir.is_dir() or any(stage_dir.iterdir())):
        die(f"custom stage directory must be empty: {stage_dir}")
    stage_dir.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=stage_dir.parent) as work:
        candidate = Path(work) / "stage"
        candidate.mkdir()
        build_stage(candidate, args, manifest)
        if not default and stage_dir.exists():
            stage_dir.rmdir()  # refuses a directory populated during the build
        if stage_dir.exists():
            if not default or stage_dir.resolve() != stage_dir or not stage_dir.is_dir():
                die(f"unexpected stage destination: {stage_dir}")
            backup = Path(tempfile.mkdtemp(dir=stage_dir.parent)) / "previous"
            try:
                stage_dir.rename(backup)
                try:
                    candidate.rename(stage_dir)
                except OSError:
                    backup.rename(stage_dir)
                    raise
                shutil.rmtree(backup)
            finally:
                if not backup.exists():
                    backup.parent.rmdir()
        else:
            candidate.rename(stage_dir)
    if args.manifest_out is not None:
        summary = write_stage_manifest(stage_dir, args.manifest_out.resolve())
        log(f"wrote stage manifest: {args.manifest_out} ({summary['file_count']} files, {summary['total_bytes'] / 1048576:.1f} MiB)")
    if args.stage_only:
        log(f"stage-only build complete: {stage_dir}")
        return
    out_dir = args.out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    base = f"WOT-GIM-{'Lite-' if args.edition == 'lite' else ''}Setup-{version}" + ("-music" if args.music is not None else "")
    run([iscc, f"/DAppVersion={version}", f"/DFileVersion={version.split('-')[0]}", f"/DStageDir={stage_dir}", f"/DOutputDir={out_dir}",
         f"/DOutputBase={base}", *(["/DLite"] if args.edition == "lite" else []), INSTALLER / "wot-gim.iss"])
    exe = out_dir / f"{base}.exe"
    if not exe.is_file():
        die("ISCC did not produce the installer")
    log(f"built {exe} ({exe.stat().st_size / 1048576:.1f} MiB)")


if __name__ == "__main__":
    main()
