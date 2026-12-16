"""Offline Windows UI measurements. Requires psutil and a release host. No game files."""
import argparse
import ctypes as ct
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

import psutil

ROOT = Path(__file__).resolve().parents[2]
USER = ct.windll.user32

# Only the disposable copy of the frontend runs these synthetic scenarios.
FIXTURE = """
import {renderMyTanks} from "/static/js/dashboard.js";
import {renderReplayList} from "/static/js/replays.js";
async function profileUI() {
  const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
  async function report(name, start) {
    const elapsed = Math.round(performance.now()-start);
    const tab = [name, document.getElementsByTagName("*").length, elapsed].join("-");
    await apiFetch("/api/ui-state", {method:"POST", body:{tab}});
    await wait(2400);
  }
  await report("startup", 0);
  for (const n of [0,50,500]) {
    const tanks = Array.from({length:n}, (_,i)=>({key:"test"+i,vehicle_dir:"test"+i,display_name:"Test "+i}));
    for (const cfg of [state.config,state.savedConfig,state.draft]) cfg.tanks=tanks;
    const start = performance.now();
    renderMyTanks();
    await report("garage"+n,start);
  }
  for (const n of [100,1000,10000]) {
    state.replayLab={client_replays:Array.from({length:n},(_,i)=>({
      filename:"test"+i,path:"test"+i,vehicle_dir:"test"+(i%50),map_display_name:"Test map",mtime:1700000000-i
    }))};
    const start=performance.now();
    renderReplayList();
    await report("list"+n,start);
  }
  state.replayLab=null;
  const start=performance.now();
  for(let i=0;i<20;i++){showPage("shadows");showPage("tanks");}
  await report("cycles",start);
}
"""

def visible_window(pid):
    found = []

    @ct.WINFUNCTYPE(ct.c_bool, ct.c_void_p, ct.c_void_p)
    def visit(hwnd, _):
        owner = ct.c_ulong()
        USER.GetWindowThreadProcessId(ct.c_void_p(hwnd), ct.byref(owner))
        if owner.value == pid and USER.IsWindowVisible(ct.c_void_p(hwnd)):
            title = ct.create_unicode_buffer(256)
            USER.GetWindowTextW(ct.c_void_p(hwnd), title, len(title))
            if title.value.startswith("WOT G.I.M"):
                found.append(hwnd)
        return True

    USER.EnumWindows(visit, 0)
    return found[0] if found else None


def sample(host):
    private = committed = cpu = count = reads = writes = 0
    for proc in [host, *host.children(recursive=True)]:
        try:
            mem = proc.memory_full_info()
            private += mem.uss
            committed += mem.private
            io = proc.io_counters()
            reads += io.read_bytes
            writes += io.write_bytes
            times = proc.cpu_times()
            cpu += times.user + times.system
            count += 1
        except psutil.NoSuchProcess:
            continue
    return count, round(private / 2**20, 1), round(committed / 2**20, 1), cpu, reads, writes


def measure(host, label):
    time.sleep(0.65)
    a = sample(host)
    start = time.monotonic()
    time.sleep(1)
    count, private, commit, cpu, reads, writes = sample(host)
    pct = 100 * (cpu-a[3]) / (time.monotonic()-start) / psutil.cpu_count()
    stable = count == a[0] and pct >= 0
    print(label, count, private, commit, round(pct, 3) if stable else "-",
          reads-a[4] if stable else "-", writes-a[5] if stable else "-", flush=True)


def check_tray(proc, env, ui, cycles):
    """Reopen through the real single-instance handler. Only target this fixture PID."""
    host = psutil.Process(proc.pid)
    for i in range(cycles):
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            hwnd = visible_window(proc.pid)
            if hwnd and ui.exists() and json.loads(ui.read_text(encoding="utf8")).get("tab") == "ready":
                break
            time.sleep(.1)
        else:
            raise RuntimeError(f"Window {i} did not initialize")
        ui.write_text("{}", encoding="utf8")
        USER.PostMessageW(ct.c_void_p(hwnd), 0x10, 0, 0)
        start = time.monotonic()
        while host.children() and time.monotonic() - start < 12:
            time.sleep(.1)
        if host.children() or visible_window(proc.pid):
            raise RuntimeError(f"Clean tray cycle {i}: {ui.read_text()}, visible {visible_window(proc.pid)}, children {host.children()}")
        print("cycle", i + 1, "private_MiB", sample(host)[1], flush=True)
        if i + 1 < cycles:
            subprocess.run(proc.args, env=env, cwd=ui.parent, timeout=6, check=True)


def run(source, binary, root, cycles):
    game = root / "game"
    game.mkdir()
    ui = root / "state.json"
    cfg = root / "config.json"
    cfg.write_text(json.dumps({"game_dir": str(game), "ui": {"minimize_to_tray": True}}))
    static = root / "unified/gui_static"
    shutil.copytree(source / "unified/gui_static", static)
    app = static / "app.js"
    fixture = FIXTURE if not cycles else """
async function profileUI() {
  await new Promise(resolve => setTimeout(resolve, 600));
  await apiFetch("/api/ui-state", {method:"POST", body:{tab:"ready"}});
}
"""
    source_text = app.read_text(encoding="utf8")
    if "  init();" not in source_text:
        raise RuntimeError("UI initialization changed, update the fixture")
    app.write_text(source_text.replace("  init();", "  init().then(profileUI);") + fixture, encoding="utf8")
    env = dict(os.environ, TEMP=str(root), TMP=str(root), WOT_GAME_DIR=str(game), WOT_GIM_DATA_DIR=str(root),
               WOT_GIM_GUI_STATE_PATH=str(ui), WOT_GIM_APP_ROOT=str(root),
               WEBVIEW2_USER_DATA_FOLDER=str(root / "profile"))
    proc = subprocess.Popen([binary, "--config", cfg, "--port", "0"], env=env, cwd=root)
    try:
        if cycles:
            return check_tray(proc, env, ui, cycles)
        host = psutil.Process(proc.pid)
        last = ""
        deadline = time.monotonic() + 55
        while time.monotonic() < deadline and proc.poll() is None:
            time.sleep(.08)
            if not ui.exists():
                continue
            tab = json.loads(ui.read_text(encoding="utf8")).get("tab", "")
            if tab != last and tab.count("-") == 2:
                measure(host, tab)
                last = tab
                if tab.startswith("cycles-"):
                    break
        else:
            raise RuntimeError(f"Fixture incomplete: {last}, exit {proc.poll()}")
        hwnd = ct.c_void_p(visible_window(proc.pid))
        if not hwnd.value:
            raise RuntimeError("Host window missing")
        USER.ShowWindowAsync(hwnd, 6)
        measure(host, "minimized")
        USER.PostMessageW(hwnd, 0x10, 0, 0)
        start = time.monotonic()
        while host.children() and time.monotonic() - start < 15:
            time.sleep(.2)
        print("tray_wait_seconds", round(time.monotonic() - start, 1), flush=True)
        measure(host, "tray")
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait()
        time.sleep(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, help="Directory with wot-gim.exe and unified/gui_static")
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--tray-cycles", type=int, default=0, help="Check clean release and reopening instead of profiling")
    args = parser.parse_args()
    base = args.snapshot.resolve() if args.snapshot else ROOT
    exe = (base if args.snapshot else ROOT / "rust/target/release") / "wot-gim.exe"
    print("scenario-dom-ms processes private_MiB commit_MiB cpu_percent read_bytes write_bytes")
    for _ in range(1 if args.tray_cycles else args.runs):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            run(base, exe, Path(folder), args.tray_cycles)
