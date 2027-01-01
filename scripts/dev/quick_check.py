"""Single-command fast verifier: syntax, DOM IDs, unittest, JS tests, and perf thresholds."""

from __future__ import annotations

import argparse
import ast
import hashlib
import importlib.util
import json
import os
import re
import runpy
import shutil
import stat
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_DOLLAR_ID_RE = re.compile(r"""\$\(\s*["']([A-Za-z0-9_-]+)["']\s*\)""")
_HTML_ID_RE = re.compile(r"""\bid\s*=\s*["']([A-Za-z0-9_-]+)["']""")
_FILE_ATTRIBUTE_REPARSE_POINT = 0x400
_REQUIRED_GAME_FILES = (
    "version.xml",
    "win64/WorldOfTanks.exe",
    "res/engine_config.xml",
    "res/streaming_config.xml",
    "res/packages/shaders.pkg",
    "res/packages/misc.pkg",
    "res/packages/scripts.pkg",
)
sys.path.insert(0, str(ROOT))
from shadows.wet_tanks import WET_PRESETS  # noqa: E402

# Gigabyte packages the build reads a few members of: the fixture holds only those members.
_SLIM_PACKAGES = {f"res/packages/{name}": members for name, members in WET_PRESETS.items()}
_FIXTURE_FILES = (*_REQUIRED_GAME_FILES, *_SLIM_PACKAGES)
_FIXTURE_DEPENDENT_TESTS = {"test_asm_kernel.py", "test_particle_kernel.py", "test_unified.py", "test_wet_shading.py"}
_SLOW_TEST_PRIORITY = (
    "test_unified.py",
    "test_particle_kernel.py",
    "test_asm_kernel.py",
    "test_frametime_report.py",
    "test_settings_examples.py",
    "test_camera_studio.py",
    "test_replay_lab.py",
    "test_host_contracts.py",
    "test_frame_inspector.py",
    "test_quick_check.py",
)
_SERIAL_TIMING_TESTS = {"test_server_enhancements.py"}


def _order_python_tests(files: list[Path]) -> list[Path]:
    rank = {name: i for i, name in enumerate(_SLOW_TEST_PRIORITY)}
    return sorted(files, key=lambda p: (rank.get(p.name, len(rank)), p.name))


def _is_reparse_or_link(path: Path) -> bool:
    if path.is_symlink():
        return True
    is_junc = getattr(os.path, "isjunction", None)
    if is_junc and is_junc(path):
        return True
    try:
        st = os.lstat(path)
        return bool(getattr(st, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT)
    except OSError:
        return False


def validate_within_root(root: Path, target: Path, label: str = "path") -> Path:
    """Validate that target resolves strictly inside root with no symlink/junction escape."""
    if not str(root).strip() or not str(target).strip():
        raise ValueError(f"Empty {label} or scratch root")
    if _is_reparse_or_link(root):
        raise ValueError(f"Unsafe scratch root (symlink/junction): {root}")
    real_root = Path(os.path.realpath(root))
    raw_target = Path(os.path.abspath(target)) if not target.is_absolute() else target
    # Check every existing prefix component along the raw path for symlinks or junctions
    cur = raw_target
    while True:
        if cur.exists() and _is_reparse_or_link(cur):
            raise ValueError(f"Unsafe {label} traverses symlink/junction: {cur}")
        if cur == cur.parent:
            break
        cur = cur.parent
    real_target = Path(os.path.realpath(raw_target))
    try:
        common = Path(os.path.commonpath([str(real_root), str(real_target)]))
    except ValueError as exc:
        raise ValueError(f"Unsafe {label} outside scratch root: {target} -> {real_target}") from exc
    if os.path.normcase(str(common)) != os.path.normcase(str(real_root)):
        raise ValueError(f"Unsafe {label} resolves outside scratch root {real_root}: {real_target}")
    return real_target


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _load_manifest() -> dict:
    return json.loads((ROOT / "client_manifest.json").read_text(encoding="utf-8"))


def _read_version_xml(game_dir: Path) -> tuple[str, str, str]:
    root = ET.parse(game_dir / "version.xml").getroot()
    return tuple((root.findtext(f) or "").strip() for f in ("version", "meta/client", "meta/realm"))


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        try:
            code = ctypes.c_ulong()
            if k32.GetExitCodeProcess(h, ctypes.byref(code)):
                return code.value == 259  # STILL_ACTIVE
            return False
        finally:
            k32.CloseHandle(h)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _validate_game_dir(game_dir: Path, manifest: dict, full_hash: bool = False) -> list[str]:
    missing: list[str] = []
    for rel in _FIXTURE_FILES:
        if not (game_dir / rel).is_file():
            missing.append(rel)
    if missing:
        return [f"missing:{m}" for m in missing]
    try:
        actual = _read_version_xml(game_dir)
    except Exception as exc:
        return [f"invalid_version_xml:{exc}"]
    expected = (manifest["CLIENT_VERSION"], manifest["CLIENT_BUILD"], "EU")
    if actual[:2] != expected[:2]:
        return [f"version_mismatch:expected={expected[:2]},actual={actual[:2]}"]
    if full_hash:
        checks = (
            ("res/engine_config.xml", manifest["STOCK_ENGINE_SHA256"]),
            ("res/streaming_config.xml", manifest["STOCK_STREAMING_SHA256"]),
        )
        for rel, exp_sha in checks:
            if _sha256(game_dir / rel) != exp_sha:
                return [f"hash_mismatch:{rel}"]
    return []


def _default_fixture_root() -> Path:
    env = os.environ.get("WOT_FIXTURE_DIR", "").strip()
    if env:
        return Path(env)
    # Managed runs pass --fixture-dir. Standalone clones need no private workspace.
    return ROOT / "scratch" / "fixtures"


def _discover_fixture_source(explicit: str | None) -> Path | None:
    candidates = []
    if explicit:
        candidates.append(Path(explicit))
    env_src = os.environ.get("WOT_FIXTURE_SOURCE_DIR", "").strip()
    if env_src:
        candidates.append(Path(env_src))
    cfg_path = ROOT / "config.json"
    if cfg_path.is_file():
        try:
            gd = json.loads(cfg_path.read_text(encoding="utf-8")).get("game_dir", "")
            if gd:
                candidates.append(Path(gd))
        except Exception:
            pass
    candidates.append(Path(r"C:\Games\World_of_Tanks_EU"))
    for c in candidates:
        if c.is_dir() and (c / "version.xml").is_file():
            return c
    return None


def _acquire_lock(lock_path: Path, run_id: str, timeout: float = 30.0) -> None:
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout
    while True:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                os.write(fd, json.dumps({"pid": os.getpid(), "run_id": run_id, "ts": time.time()}).encode("utf-8"))
            finally:
                os.close(fd)
            return
        except FileExistsError:
            try:
                info = json.loads(lock_path.read_text(encoding="utf-8"))
                owner = int(info.get("pid", 0))
                if owner and not _pid_alive(owner):
                    lock_path.unlink(missing_ok=True)
                    continue
            except Exception:
                pass
            if time.monotonic() >= deadline:
                raise TimeoutError(f"Timed out waiting for fixture lock: {lock_path}") from None
            time.sleep(0.05)


def _remove_tree(path: Path) -> None:
    """Fixture files are read-only, and Windows does not delete those."""
    def retry(remove, name, _error) -> None:
        try:
            os.chmod(name, stat.S_IWRITE)
            remove(name)
        except OSError:
            pass  # still in use: a later run sweeps it

    shutil.rmtree(path, onexc=retry)


def _cleanup_stale_staging(fixture_root: Path) -> None:
    for entry in (*fixture_root.glob(".staging-*"), *fixture_root.glob(".old-*")):
        if not entry.is_dir():
            continue
        pid_part = entry.name.split("-", 2)[1]
        try:
            pid = int(pid_part)
        except ValueError:
            pid = 0
        if pid == 0 or not _pid_alive(pid):
            _remove_tree(entry)


def _fixture_store_valid(store_dir: Path, manifest: dict) -> bool:
    ready_file = store_dir / "fixture_ready.json"
    if not ready_file.is_file():
        return False
    try:
        ready = json.loads(ready_file.read_text(encoding="utf-8"))
    except Exception:
        return False
    if ready.get("version") != manifest["CLIENT_VERSION"] or ready.get("build") != manifest["CLIENT_BUILD"]:
        return False
    files_meta = ready.get("files") or {}
    for rel in _FIXTURE_FILES:
        p = store_dir / rel
        meta = files_meta.get(rel)
        if not p.is_file() or not meta or p.stat().st_size != meta.get("size"):
            return False
        if meta.get("members", []) != list(_SLIM_PACKAGES.get(rel, ())):
            return False
    return True


def _stage_fixture_store(fixture_root: Path, manifest: dict, source_dir: Path | None, run_id: str) -> tuple[Path, list[str]]:
    store_dir = fixture_root / f"{manifest['MOD_DIRECTORY']}_{manifest['CLIENT_BUILD']}"
    if _fixture_store_valid(store_dir, manifest):
        return store_dir, []

    lock_path = fixture_root / ".fixture.lock"
    _acquire_lock(lock_path, run_id)
    try:
        _cleanup_stale_staging(fixture_root)
        if _fixture_store_valid(store_dir, manifest):
            return store_dir, []
        if source_dir is None:
            return store_dir, ["fixture_source:no_matching_local_source"]
        src_issues = _validate_game_dir(source_dir, manifest, full_hash=True)
        if src_issues:
            return store_dir, [f"fixture_source:{i}" for i in src_issues]

        needed_bytes = sum((source_dir / rel).stat().st_size for rel in _REQUIRED_GAME_FILES)
        free_bytes = shutil.disk_usage(fixture_root if fixture_root.exists() else fixture_root.parent).free
        if free_bytes < needed_bytes + 64 * 1024 * 1024:
            return store_dir, [f"insufficient_disk_space:need={needed_bytes},free={free_bytes}"]

        stage_dir = fixture_root / f".staging-{os.getpid()}-{run_id}"
        if stage_dir.exists():
            _remove_tree(stage_dir)
        stage_dir.mkdir(parents=True, exist_ok=True)
        files_meta = {}
        try:
            for rel in _FIXTURE_FILES:
                src = source_dir / rel
                dst = stage_dir / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                members = _SLIM_PACKAGES.get(rel, ())
                if members:
                    with zipfile.ZipFile(src) as full, zipfile.ZipFile(dst, "w") as slim:
                        for member in members:
                            slim.writestr(member, full.read(member))
                else:
                    shutil.copy2(src, dst)
                try:
                    os.chmod(dst, stat.S_IREAD)
                except OSError:
                    pass
                files_meta[rel] = {"size": dst.stat().st_size, "members": list(members)}
            (stage_dir / "fixture_ready.json").write_text(
                json.dumps(
                    {
                        "version": manifest["CLIENT_VERSION"],
                        "build": manifest["CLIENT_BUILD"],
                        "mod_directory": manifest["MOD_DIRECTORY"],
                        "files": files_meta,
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            if store_dir.exists():
                old_dir = fixture_root / f".old-{os.getpid()}-{int(time.time())}"
                store_dir.rename(old_dir)
                _remove_tree(old_dir)
            stage_dir.rename(store_dir)
        except Exception as exc:
            _remove_tree(stage_dir)
            return store_dir, [f"fixture_stage_failed:{exc}"]
        return store_dir, []
    finally:
        lock_path.unlink(missing_ok=True)


def _populate_run_game_dir(store_dir: Path, run_game_dir: Path, mod_dir: str) -> list[str]:
    run_game_dir.mkdir(parents=True, exist_ok=True)
    (run_game_dir / "mods" / mod_dir).mkdir(parents=True, exist_ok=True)
    (run_game_dir / ".shadow-port").mkdir(parents=True, exist_ok=True)
    same_vol = os.path.splitdrive(str(store_dir))[0].lower() == os.path.splitdrive(str(run_game_dir))[0].lower()
    if not same_vol:
        needed = sum((store_dir / rel).stat().st_size for rel in _FIXTURE_FILES)
        free_b = shutil.disk_usage(run_game_dir).free
        if free_b < needed + 64 * 1024 * 1024:
            return [f"insufficient_disk_space:need={needed},free={free_b}"]
    for rel in _FIXTURE_FILES:
        src = store_dir / rel
        dst = run_game_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.exists():
            continue
        if same_vol:
            try:
                os.link(src, dst)
                continue
            except OSError:
                pass
        shutil.copy2(src, dst)
        try:
            os.chmod(dst, stat.S_IREAD)
        except OSError:
            pass
    return []


def check_dom_ids() -> tuple[bool, str]:
    gui_dir = ROOT / "unified" / "gui_static"
    index_html = gui_dir / "index.html"
    app_js = gui_dir / "app.js"
    if not index_html.is_file() or not app_js.is_file():
        return False, "FAIL (missing index.html or app.js)"

    defined_ids: set[str] = set(_HTML_ID_RE.findall(index_html.read_text(encoding="utf-8", errors="replace")))
    referenced_ids: set[str] = set()
    for js_file in gui_dir.rglob("*.js"):
        text = js_file.read_text(encoding="utf-8", errors="replace")
        defined_ids.update(_HTML_ID_RE.findall(text))
        referenced_ids.update(_DOLLAR_ID_RE.findall(text))
    missing = sorted(referenced_ids - defined_ids)
    if missing:
        return False, f"FAIL (missing {len(missing)} IDs: {', '.join(missing[:8])})"
    return True, f"PASS ({len(referenced_ids)} DOM IDs verified)"


def on_every_core() -> bool:
    """False while this process is limited to part of the CPU, as under the workspace's ecore.py."""
    if os.name != "nt":
        return True
    import ctypes
    own, every = ctypes.c_size_t(), ctypes.c_size_t()
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    kernel32.GetProcessAffinityMask.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_size_t), ctypes.POINTER(ctypes.c_size_t)]
    if not kernel32.GetProcessAffinityMask(kernel32.GetCurrentProcess(), ctypes.byref(own), ctypes.byref(every)):
        return True
    return own.value == every.value


def doc_budgets():
    limits = {"AGENTS.md": 3000, ".agents/CODE_MAP.md": 8192,
              "shadows/docs/FINDINGS.md": 6000, "textures/docs/ENGINE_NOTES.md": 5000,
              "unified/docs/GUI_DESIGN.md": 7500, "frame_inspector/AGENT_GUIDE.md": 4500}
    files = subprocess.check_output(["git", "ls-files", "-co", "--exclude-standard", "-z", "--", "*.md"],
                                    cwd=ROOT).decode().split("\0")
    for name in files:
        # ls-files -c still lists tracked files deleted from disk until staged.
        if name.startswith("docs/archive/") or not (ROOT / name).is_file():
            continue
        if name.endswith("/AGENTS.md"):
            limits[name] = 1500
        elif "/docs/" in name or name.endswith("/AGENT_GUIDE.md"):
            limits.setdefault(name, 8000)
    errors = []
    for name, limit in limits.items():
        path = ROOT / name
        if not path.is_file():
            errors.append(f"{name} missing")
        elif (size := path.stat().st_size) > limit:
            errors.append(f"{name} {size} B exceeds {limit} B")
    print(*errors or [f"Doc budgets OK ({len(limits)} files)"], sep="\n")
    return not errors


def sources():
    files = [p for folder in ("unified", "textures/scripts", "shadows", "frame_inspector", "tests", "scripts/dev")
             for p in (ROOT / folder).rglob("*.py") if "dist" not in p.parts]
    for path in files:
        ast.parse(path.read_text("utf-8-sig"), filename=str(path))
    garage = ROOT / "unified/garage_sync"
    lab = ROOT / "unified/replay_lab"
    check = runpy.run_path(str(garage / "py27_pyc.py"))["check_py27_source_syntax"]
    runtime = [garage / "mod_wotgim_garage.py", lab / "mod_wotgim_replay_cam.py", *lab.glob("studio/*.py")]
    for path in runtime:
        try:
            check(path.read_text("utf-8"))
        except (SyntaxError, ValueError) as exc:
            raise ValueError(f"{path}: {exc}") from exc
    print(f"Syntax OK ({len(files)} Python, {len(runtime)} Py2.7)")
    ok, detail = check_dom_ids()
    print(detail)
    return ok


def run(label, *cmd, env=None):
    start = time.monotonic()
    proc = subprocess.run(cmd, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          encoding="utf-8", errors="replace")
    lines = proc.stdout.splitlines()
    print(f"{label} exit={proc.returncode} ({time.monotonic()-start:.2f}s)",
          *lines[-(8 if not proc.returncode else 35):], sep="\n", flush=True)
    return proc.returncode == 0


def ruff_command() -> list[str] | None:
    """The same lint as CI: the whole tree with the rules in pyproject.toml."""
    if importlib.util.find_spec("ruff") is None:
        return None
    return [sys.executable, "-m", "ruff", "check", "."]


def run_python_tests(files: list[Path], data_dir: Path, max_workers: int | None = None, label: str = "Python tests") -> bool:
    """Run each test file in its own process and data folder, parallelized (LPT order)."""
    start = time.monotonic()

    def one(path: Path) -> subprocess.CompletedProcess:
        own_data = data_dir / path.stem
        own_data.mkdir(parents=True, exist_ok=True)
        return subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-p", path.name, "-q", "-b"],
                              cwd=ROOT, env={**os.environ, "WOT_GIM_DATA_DIR": str(own_data)}, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, encoding="utf-8", errors="replace")

    ordered = _order_python_tests(files)
    workers = max_workers if max_workers is not None else min(12, max(4, os.cpu_count() or 4))
    if workers <= 1 or len(ordered) <= 1:
        results = [(path, one(path)) for path in ordered]
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(zip(ordered, pool.map(one, ordered)))
    failed = [(path, proc) for path, proc in results if proc.returncode]
    for path, proc in failed:
        print(f"{path.name} exit={proc.returncode}", *proc.stdout.splitlines()[-35:], sep="\n", flush=True)
    ran, skipped = (sum(int(n) for _, proc in results for n in re.findall(pattern, proc.stdout, re.M))
                    for pattern in (r"^Ran (\d+) tests?", r"^(?:OK|FAILED) \(.*?skipped=(\d+)"))
    print(f"{label} exit={int(bool(failed))} ({time.monotonic() - start:.2f}s): {len(files)} files, {ran} tests, "
          f"{len(failed)} files failed, {skipped} skipped", flush=True)
    return not failed


def main():
    sys.stdout.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--fast", action="store_true", help="parallel Python smoke suites plus JS and static checks")
    mode.add_argument("--full", action="store_true", help="also compile and run proxy WARP tests")
    parser.add_argument("--scratch-root", default=os.environ.get("WOT_SCRATCH_ROOT", ""))
    parser.add_argument("--game-dir", default=os.environ.get("WOT_GAME_DIR", ""))
    parser.add_argument("--data-dir", default=os.environ.get("WOT_GIM_DATA_DIR", ""))
    parser.add_argument("--fixture-dir", default=os.environ.get("WOT_FIXTURE_DIR", ""))
    parser.add_argument("--fixture-source", default=os.environ.get("WOT_FIXTURE_SOURCE_DIR", ""))
    parser.add_argument("--run-id", default="")
    parser.add_argument("--json-report", default="")
    args = parser.parse_args()
    start = time.monotonic()

    run_id = args.run_id.strip() or f"{os.getpid()}-{int(time.time() * 1000)}"
    scratch_root = Path(args.scratch_root) if args.scratch_root.strip() else (ROOT / "scratch" / "runs")
    if _is_reparse_or_link(scratch_root):
        print(f"ERROR: Unsafe scratch root (symlink/junction): {scratch_root}", flush=True)
        return 2
    scratch_root.mkdir(parents=True, exist_ok=True)
    run_root = validate_within_root(scratch_root, scratch_root / run_id, "run_root")

    raw_game = Path(args.game_dir) if args.game_dir.strip() else (run_root / "game")
    raw_data = Path(args.data_dir) if args.data_dir.strip() else (run_root / "data")
    try:
        game_dir = validate_within_root(scratch_root, raw_game, "game_dir")
        data_dir = validate_within_root(scratch_root, raw_data, "data_dir")
        report_path = validate_within_root(scratch_root, Path(args.json_report), "json_report") if args.json_report.strip() else None
    except ValueError as exc:
        print(f"ERROR: {exc}", flush=True)
        return 2

    game_dir.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    os.environ["WOT_GAME_DIR"] = str(game_dir)
    os.environ["WOT_GIM_DATA_DIR"] = str(data_dir)

    manifest = _load_manifest()
    fixture_root = Path(args.fixture_dir) if args.fixture_dir.strip() else _default_fixture_root()
    fixture_root.mkdir(parents=True, exist_ok=True)
    missing_inputs: list[str] = []
    blocked_suites: list[str] = []

    texconv = Path(os.environ.get("WOT_TEXCONV_PATH") or (ROOT / "tools" / "texconv.exe"))
    if not texconv.is_file():
        missing_inputs.append(f"converter:{texconv}")

    # Only stage/validate full game fixtures when running full Python suites or --full,
    # or if caller explicitly passed --fixture-source / populated game_dir.
    need_fixture = not args.fast
    fixture_status = "not_required"
    if need_fixture:
        game_issues = _validate_game_dir(game_dir, manifest, full_hash=False)
        if game_issues:
            source_dir = _discover_fixture_source(args.fixture_source.strip() or None)
            store_dir, stage_issues = _stage_fixture_store(fixture_root, manifest, source_dir, run_id)
            if stage_issues:
                missing_inputs.extend(stage_issues)
                fixture_status = "blocked"
            else:
                pop_issues = _populate_run_game_dir(store_dir, game_dir, manifest["MOD_DIRECTORY"])
                if pop_issues:
                    missing_inputs.extend(pop_issues)
                    fixture_status = "blocked"
                else:
                    fixture_status = "ready"
        else:
            fixture_status = "ready"

    node = shutil.which("node") or ROOT / "tools/node/node.exe"
    if not Path(node).is_file():
        parser.error("Node required on PATH or in tools/node")
    js = sorted((ROOT / "tests").glob("test_*.js"))
    if not js:
        parser.error("No JS suites found")

    built = True
    if not args.fast and shutil.which("cargo"):
        # Web API tests run the release host; a stale one fails them for no code reason.
        built = run("cargo build", "cargo", "build", "--release", "--manifest-path", "rust/Cargo.toml", "--quiet")
    serial_py_files: list[Path] = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        jobs = [pool.submit(doc_budgets), pool.submit(sources), pool.submit(run, "Settings schema", sys.executable, "scripts/dev/graphics_schema.py", "--check"),
                pool.submit(run, f"JS ({len(js)} files)", node, "--test", *js)]
        if args.fast:
            for pattern in ("test_garage_sync.py", "test_shadow_controls.py", "test_config_save_overhaul.py"):
                jobs.append(pool.submit(run, pattern, sys.executable, "-m", "unittest", "discover",
                                        "-s", "tests", "-p", pattern, "-q", "-b"))
        else:
            py_files = sorted((ROOT / "tests").glob("test*.py"))
            if fixture_status == "blocked":
                blocked_suites = [pf.name for pf in py_files if pf.name in _FIXTURE_DEPENDENT_TESTS]
                py_files = [pf for pf in py_files if pf.name not in _FIXTURE_DEPENDENT_TESTS]
                print(f"BLOCKED {', '.join(blocked_suites)} (missing/invalid fixture: {', '.join(missing_inputs)})", flush=True)
            serial_py_files = [pf for pf in py_files if pf.name in _SERIAL_TIMING_TESTS]
            parallel_py_files = [pf for pf in py_files if pf.name not in _SERIAL_TIMING_TESTS]
            jobs.append(pool.submit(run_python_tests, parallel_py_files, data_dir))
        if not args.fast and shutil.which("cargo"):
            cargo_env = {**os.environ, "WOT_GIM_PYTHON": sys.executable}
            jobs.append(pool.submit(run, "cargo test", "cargo", "test", "--manifest-path", "rust/Cargo.toml", "--quiet",
                                    env=cargo_env))
        if ruff := ruff_command():
            jobs.append(pool.submit(run, "ruff", *ruff))
        else:
            print("Ruff unavailable (optional)")
        ok = all([job.result() for job in jobs]) and built

    if serial_py_files:
        # Run latency-sensitive suites only after cargo/ruff/JS/parallel Python have all finished.
        ok = run_python_tests(serial_py_files, data_dir, max_workers=1, label="Timing tests") and ok

    elapsed = time.monotonic() - start
    budget = 10 if args.fast else 45
    budget_exceeded = elapsed > budget
    # The limit is a speed measurement for the whole CPU; a run kept on part of it only reports the time.
    budget_counts = on_every_core()
    print(f"Checks {elapsed:.2f}s (target {budget}s)"
          + ((" - budget exceeded" if budget_counts else " - over target, not counted on part of the CPU") if budget_exceeded else ""))
    if args.full:
        if fixture_status == "blocked":
            blocked_suites.extend(["proxy", "cpu_opt"])
            print(f"BLOCKED Proxy/CPU Opt (missing/invalid fixture: {', '.join(missing_inputs)})", flush=True)
        else:
            ok = run("Proxy", sys.executable, "-B", "shadows/proxy/build_proxy.py") and ok
            ok = run("CPU Opt", sys.executable, "-B", "shadows/cpu_opt/build_cpu_opt.py") and ok

    passed = bool(ok and not blocked_suites and not (budget_exceeded and budget_counts))
    if report_path is not None:
        report = {
            "run_id": run_id,
            "passed": passed,
            "budget_sec": budget,
            "budget_exceeded": budget_exceeded,
            "budget_counts": budget_counts,
            "independent_passed": bool(ok),
            "fixture_status": fixture_status,
            "missing_inputs": missing_inputs,
            "blocked_suites": blocked_suites,
            "elapsed_sec": round(elapsed, 2),
            "game_dir": str(game_dir),
            "data_dir": str(data_dir),
        }
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")

    return int(not passed)


if __name__ == "__main__":
    raise SystemExit(main())
