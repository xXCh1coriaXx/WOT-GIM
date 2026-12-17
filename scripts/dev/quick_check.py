"""Single-command fast verifier: syntax, DOM IDs, unittest, JS tests, and perf thresholds."""

from __future__ import annotations

import argparse
import ast
import os
import runpy
from concurrent.futures import ThreadPoolExecutor
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_DOLLAR_ID_RE = re.compile(r"""\$\(\s*["']([A-Za-z0-9_-]+)["']\s*\)""")
_HTML_ID_RE = re.compile(r"""\bid\s*=\s*["']([A-Za-z0-9_-]+)["']""")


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


def run(label, *cmd):
    start = time.monotonic()
    proc = subprocess.run(cmd, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          encoding="utf-8", errors="replace")
    lines = proc.stdout.splitlines()
    print(f"{label} exit={proc.returncode} ({time.monotonic()-start:.2f}s)",
          *lines[-(8 if not proc.returncode else 35):], sep="\n", flush=True)
    return proc.returncode == 0


def main():
    sys.stdout.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--fast", action="store_true", help="parallel Python smoke suites plus JS and static checks")
    mode.add_argument("--full", action="store_true", help="also compile and run proxy WARP tests")
    args = parser.parse_args()
    start = time.monotonic()
    for key, leaf in (("WOT_GAME_DIR", "game"), ("WOT_GIM_DATA_DIR", "data")):
        path = ROOT / "scratch/gate" / leaf
        path.mkdir(parents=True, exist_ok=True)
        os.environ[key] = str(path)
    node = shutil.which("node") or ROOT / "tools/node/node.exe"
    if not Path(node).is_file():
        parser.error("Node required on PATH or in tools/node")
    js = sorted((ROOT / "tests").glob("test_*.js"))
    if not js:
        parser.error("No JS suites found")
    with ThreadPoolExecutor(max_workers=6) as pool:
        jobs = [pool.submit(doc_budgets), pool.submit(sources), pool.submit(run, f"JS ({len(js)} files)", node, "--test", *js)]
        for pattern in (["test_garage_sync.py", "test_shadow_controls.py", "test_config_save_overhaul.py"]
                        if args.fast else ["test*.py"]):
            jobs.append(pool.submit(run, pattern, sys.executable, "-m", "unittest", "discover",
                                    "-s", "tests", "-p", pattern, "-q", "-b"))
        if not args.fast and shutil.which("cargo"):
            jobs.append(pool.submit(run, "cargo test", "cargo", "test", "--manifest-path", "rust/Cargo.toml", "--quiet"))
        if shutil.which("ruff"):
            jobs.append(pool.submit(run, "ruff", "ruff", "check", "--select", "F401,F821,F841",
                                    "unified", "textures/scripts", "shadows", "frame_inspector", "tests", "scripts/dev"))
        else:
            print("Ruff unavailable (optional)")
        ok = all([job.result() for job in jobs])
    elapsed = time.monotonic() - start
    budget = 10 if args.fast else 45
    print(f"Checks {elapsed:.2f}s (target {budget}s)")
    if args.full:
        ok = run("Proxy", sys.executable, "-B", "shadows/proxy/build_proxy.py") and ok
        ok = run("CPU Opt", sys.executable, "-B", "shadows/cpu_opt/build_cpu_opt.py") and ok
    return int(not ok or elapsed > budget)


if __name__ == "__main__":
    raise SystemExit(main())
