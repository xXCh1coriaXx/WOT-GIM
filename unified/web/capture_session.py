"""Run a replay with temporary F10 capture settings and then restore them."""

import argparse
import json
import re
import subprocess
import sys
import time
from io import BytesIO
from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[2]
if __name__ == "__main__":
    sys.path[:0] = [str(ROOT / name) for name in ("", "shadows", "textures/scripts", "unified")]

from build import PROFILE_STATE, write_atomic
from effect import extract_stages
from profile_transaction import ProfileTransaction, profile_lock, read_file
from shadows.proxy.build_proxy import ensure_dll_is_ours, ensure_wot_not_running
from trace_analyze import fnv1a64
from wot_lock import mutation_lock

DLL = Path("win64/d3d11.dll")
INI = Path("win64/eu_shadow_proxy.ini")
LOG = Path("win64/eu_shadow_proxy.log")
TRACE_DIR = Path("win64/shadow_trace")
PROXY_BUILD = ROOT / "shadows/dist/proxy"
DETACHED = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
HASH = re.compile(r"[0-9a-fA-F]{16}\Z")
REPLAY_PENDING = "replay-capture.zip"
CORE_ARCHIVE = "zzz_wotgim_core.wotmod"
DYNAMIC = "shaders/shadow/dynamic_shadows"


def open_replay(client: Path, replay: Path) -> subprocess.Popen:
    ensure_wot_not_running()
    exe = client / "win64/WorldOfTanks.exe"
    if not exe.is_file():
        exe = client / "WorldOfTanks.exe"
    if not exe.is_file():
        raise FileNotFoundError("WorldOfTanks.exe is missing from the configured client")
    return subprocess.Popen([str(exe), str(replay)], cwd=exe.parent, stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=DETACHED)


def _client_core(client: Path) -> Path:
    version_parts = ElementTree.parse(client / "version.xml").findtext("version", "").split()
    if not version_parts or not re.fullmatch(r"(?:v\.)?\d+(?:\.\d+){2,3}", version_parts[0]):
        raise ValueError("Could not read the client version for replay capture")
    return Path("mods") / version_parts[0].removeprefix("v.") / CORE_ARCHIVE


def _shader_hash(fxo: bytes) -> str:
    with ZipFile(BytesIO(fxo)) as archive:
        stages = extract_stages(archive.read("effect"))
    if len(stages) <= 18:
        raise ValueError("The installed dynamic-shadow shader has no stage 18")
    return f"{fnv1a64(stages[18]):016x}"


def _shadow_shader(client: Path, core: Path) -> str:
    member = DYNAMIC + ".10.dx11.fxo"
    try:
        with ZipFile(client / core) as archive:
            fxo = archive.read("res/" + member)
    except (FileNotFoundError, KeyError):
        with ZipFile(client / "res/packages/shaders.pkg") as archive:
            fxo = archive.read(member)
    return _shader_hash(fxo)


def _capture_ini(raw: bytes, shader: str, *, passthrough: bool = False) -> bytes:
    """Change only capture keys in the active INI section and preserve other settings."""
    changes = {b"trace": b"Trace=1", b"tracecaptureps": b"TraceCapturePS=" + shader.encode("ascii")}
    if passthrough:
        changes[b"enabled"] = b"Enabled=0"
    lines = raw.splitlines()
    header = next((i for i, line in enumerate(lines) if line.lstrip(b"\xef\xbb\xbf").strip().lower()
                   == b"[shadowproxy]"), None)
    if header is None:
        raise ValueError("The proxy INI has no [ShadowProxy] section")
    end = next((i for i in range(header + 1, len(lines)) if lines[i].lstrip().startswith(b"[")), len(lines))
    section = lines[header + 1:end]
    if not any(re.fullmatch(rb"\s*LogLevel\s*=\s*[1-9][0-9]*\s*", line, re.I) for line in section):
        changes[b"loglevel"] = b"LogLevel=1"
    section = [line for line in section if line.partition(b"=")[0].strip().lower() not in changes]
    newline = b"\r\n" if b"\r\n" in raw else b"\n"
    return newline.join([*lines[:header + 1], *section, *changes.values(), *lines[end:]]) + newline


def _status(output: Path, state: str, message: str, *, capture: Path | None = None) -> None:
    result = {"state": state, "message": message}
    if capture is not None:
        result["path"] = str(capture)
    write_atomic(output, json.dumps(result).encode("utf-8"))


def _trace_results(root: Path, shader: str) -> dict[Path, int]:
    return {
        path: timing.stat().st_mtime_ns
        for path in root.glob("cap_*")
        if (timing := path / "pass_timings.csv").is_file()
        and any(after.with_name(after.name.replace("rt_after_", "rt_before_", 1)).is_file()
                for after in path.glob(f"rt_after_d*_o0_{shader}.wtrc"))
    }


def run_capture(client: Path, replay: Path, output: Path, mod_out: Path, shader: str = "",
                *, trace: bool = True) -> None:
    with mutation_lock(str(client), str(mod_out)), profile_lock(client):
        ensure_wot_not_running()
        transaction = ProfileTransaction(client, {DLL, INI}, pending_name=REPLAY_PENDING)
        transaction.recover()
        if not trace:
            open_replay(client, replay)
            _status(output, "finished", "Replay opened. The prior files were restored.")
            return
        ensure_dll_is_ours(client / DLL, "temporarily replace")
        current_dll = read_file(client / DLL)
        existing_ini = read_file(client / INI)
        chosen = shader or _shadow_shader(client, _client_core(client))
        if not HASH.fullmatch(chosen) or int(chosen, 16) == 0:
            raise ValueError("Enter a nonzero 16-digit pixel shader hash")
        chosen = chosen.lower()
        capture_dll = (PROXY_BUILD / DLL.name).read_bytes()
        if "(TraceCapturePS)".encode("utf-16-le") not in capture_dll and b"(TraceCapturePS)" not in capture_dll:
            raise RuntimeError("The bundled capture proxy needs to be rebuilt")
        config = existing_ini if existing_ini is not None else (PROXY_BUILD / INI.name).read_bytes()
        capture_ini = _capture_ini(config, chosen, passthrough=current_dll is None)
        log_path = client / LOG
        log_start = log_path.stat().st_size if log_path.is_file() else 0
        marker = f"Trace: selected pixel shader {chosen} (TraceCapturePS)".encode("ascii")
        previous_captures = _trace_results(client / TRACE_DIR, chosen)
        original = {DLL: current_dll, INI: existing_ini}
        desired = {DLL: capture_dll, INI: capture_ini}
        confirmed = False
        with transaction.temporary(desired, expected=original):
            _status(output, "starting", "Waiting for the replay to load the capture proxy.")
            game = open_replay(client, replay)
            try:
                deadline = time.monotonic() + 30
                while game.poll() is None and time.monotonic() < deadline:
                    try:
                        with log_path.open("rb") as log:
                            log.seek(log_start if log.seek(0, 2) >= log_start else 0)
                            confirmed = marker in log.read(262144)
                    except FileNotFoundError:
                        pass
                    if confirmed:
                        _status(output, "ready", "F10 is ready. Pause at a repeatable camera view, then press F10.")
                        break
                    time.sleep(0.25)
                if not confirmed and game.poll() is None:
                    _status(output, "error", "The proxy did not confirm F10. Close the replay to restore the prior settings.")
            finally:
                game.wait()
        if any(read_file(client / relative) != data for relative, data in original.items()):
            _status(output, "error", "The replay closed. Files changed outside this capture and those edits were preserved.")
            return
        captures = _trace_results(client / TRACE_DIR, chosen)
        saved = max((path for path, saved_at in captures.items() if previous_captures.get(path) != saved_at),
                    key=captures.get, default=None)
        if not confirmed:
            _status(output, "error", "The replay closed without confirming the capture proxy. The prior settings were restored.")
        elif saved is None:
            _status(output, "error", f"No completed F10 capture contained shader {chosen}. The prior settings were restored.")
        else:
            _status(output, "finished", "F10 capture saved. The prior files were restored.", capture=saved)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for label in ("game", "replay", "status", "out_dir"):
        parser.add_argument(label, type=Path)
    parser.add_argument("--trace", action="store_true")
    parser.add_argument("--shader", default="")
    args = parser.parse_args()
    try:
        run_capture(args.game, args.replay, args.status, args.out_dir, args.shader, trace=args.trace)
    except Exception as error:
        _status(args.status, "error", str(error))
        raise SystemExit(1)
