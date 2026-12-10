"""Run a replay with temporary capture or shader settings and then restore them."""

import argparse
import json
import os
import re
import subprocess
import sys
import time
from io import BytesIO
from hashlib import sha256
from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZIP_STORED, ZipFile

ROOT = Path(__file__).resolve().parents[2]
if __name__ == "__main__":
    sys.path[:0] = [str(ROOT / name) for name in ("", "shadows", "textures/scripts", "unified")]

from build import PROFILE_STATE, write_atomic
from effect import extract_stages, replace_stages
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
BASE_CORE = "baseline/" + CORE_ARCHIVE
TEST_CORE = "native-build/" + CORE_ARCHIVE
DYNAMIC = "shaders/shadow/dynamic_shadows"
CORE_SIGNATURE = re.compile(rb"\[core-sig:[0-9a-f]{16}\]")


def open_replay(client: Path, replay: Path, *, extra_env: dict | None = None) -> subprocess.Popen:
    ensure_wot_not_running()
    exe = client / "win64/WorldOfTanks.exe"
    if not exe.is_file():
        exe = client / "WorldOfTanks.exe"
    if not exe.is_file():
        raise FileNotFoundError("WorldOfTanks.exe is missing from the configured client")
    env = {**os.environ, **extra_env} if extra_env else None
    return subprocess.Popen([str(exe), str(replay)], cwd=exe.parent, stdin=subprocess.DEVNULL, env=env,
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


def _same_assets(left: bytes, right: bytes) -> bool:
    with ZipFile(BytesIO(left)) as a, ZipFile(BytesIO(right)) as b:
        names = set(a.namelist())
        return (names == set(b.namelist()) and len(a.namelist()) == len(b.namelist()) == len(names)
                and CORE_SIGNATURE.sub(b"", a.read("meta.xml")) == CORE_SIGNATURE.sub(b"", b.read("meta.xml"))
                and all(a.read(name) == b.read(name) for name in names - {"meta.xml"}))


def _test_core(folder: Path, installed: bytes | None, variant: str) -> tuple[bytes, str]:
    """Select either checkpoint core after verifying it matches the installed assets."""
    manifest = json.loads((folder / "capture-manifest.json").read_text(encoding="utf-8-sig"))
    artifacts = {}
    for member in (BASE_CORE, TEST_CORE):
        path = (folder / member).resolve(strict=True)
        if not path.is_relative_to(folder.resolve()) or path.stat().st_size >= 2**31:
            raise ValueError("Staged core is outside the checkpoint or exceeds the archive size limit")
        artifacts[member] = path.read_bytes()
        if sha256(artifacts[member]).hexdigest() != manifest["hashes"][member]:
            raise ValueError("Staged core checksum mismatch")
    baseline, candidate = artifacts[BASE_CORE], artifacts[TEST_CORE]
    if installed is None or (installed not in (baseline, candidate) and not any(
            _same_assets(installed, known) for known in (baseline, candidate))):
        raise ValueError("The installed core differs from both saved checkpoint builds. Use Run Replay Benchmark to test the current core.")
    effects = {f"res/{DYNAMIC}.{version}.dx11.fxo" for version in (10, 11)}
    with ZipFile(BytesIO(baseline)) as old, ZipFile(BytesIO(candidate)) as new:
        names = set(new.namelist())
        if names != set(old.namelist()) or len(names) != len(new.namelist()):
            raise ValueError("Staged core has unexpected or invalid archive members")
        if any(item.compress_type != ZIP_STORED for item in new.infolist()):
            raise ValueError("Staged core must use uncompressed ZIP members")
        if new.testzip() is not None:
            raise ValueError("Staged core failed its archive checksums")
        for name in names - effects - {"meta.xml"}:
            if old.read(name) != new.read(name):
                raise ValueError(f"Staged core changes an unrelated asset: {name}")
        if CORE_SIGNATURE.sub(b"", old.read("meta.xml")) != CORE_SIGNATURE.sub(b"", new.read("meta.xml")):
            raise ValueError("Staged core changes package metadata beyond the build signature")
        for name in effects:
            with ZipFile(BytesIO(old.read(name))) as a, ZipFile(BytesIO(new.read(name))) as b:
                if (a.namelist() != b.namelist() or
                        any(a.read(member) != b.read(member) for member in a.namelist() if member != "effect")):
                    raise ValueError("Staged effect changes unrelated resources")
                previous_effect, staged_effect = a.read("effect"), b.read("effect")
                previous = extract_stages(previous_effect)
                staged = extract_stages(staged_effect)
                if (len(previous) != len(staged) or len(previous) <= 18 or
                        [index for index, (prior, test) in enumerate(zip(previous, staged)) if prior != test] != [18] or
                        f"{fnv1a64(previous[18]):016x}" != manifest["baseline_shader"] or
                        f"{fnv1a64(staged[18]):016x}" != manifest["candidate_shader"] or
                        replace_stages(previous_effect, {18: staged[18]}) != staged_effect):
                    raise ValueError("Staged shadow shader does not match the capture manifest")
    package = {"baseline": baseline, "candidate": candidate}[variant]
    return package, manifest[f"{variant}_shader"]


def _capture_ini(raw: bytes, shader: str, *, passthrough: bool = False, trigger: Path | None = None) -> bytes:
    """Change only capture keys in the active INI section and preserve other settings."""
    changes = {b"trace": b"Trace=1" if shader else b"Trace=0", b"tracecaptureps": b"", b"tracetriggerfile": b""}
    if shader:
        changes[b"tracecaptureps"] = b"TraceCapturePS=" + shader.encode("ascii")
    if trigger is not None:
        changes[b"tracetriggerfile"] = b'TraceTriggerFile="' + str(trigger).encode("mbcs") + b'"'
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
    return newline.join([*lines[:header + 1], *section, *filter(None, changes.values()), *lines[end:]]) + newline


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
                *, trace: bool = True, checkpoint: Path | None = None, variant: str = "baseline") -> None:
    with mutation_lock(str(client), str(mod_out)), profile_lock(client):
        ensure_wot_not_running()
        core = _client_core(client)
        transaction = ProfileTransaction(client, {DLL, INI, core}, pending_name=REPLAY_PENDING)
        transaction.recover()
        desired = {}
        original = {}
        if checkpoint is not None:
            original[core] = read_file(client / core)
            desired[core], staged_shader = _test_core(checkpoint, original[core], variant)
            shader = shader or staged_shader
        if not trace:
            if not desired:
                open_replay(client, replay)
                _status(output, "finished", "Replay opened. The prior files were restored.")
                return
            with transaction.temporary(desired, expected=original):
                game = open_replay(client, replay)
                try:
                    _status(output, "running", "Replay opened with the staged test core. Close the replay to restore the prior core.")
                finally:
                    game.wait()
            if read_file(client / core) != original[core]:
                _status(output, "error", "The core changed outside the test and the outside edit was preserved.")
            else:
                _status(output, "finished", "Replay closed. The prior core was restored.")
            return
        ensure_dll_is_ours(client / DLL, "temporarily replace")
        current_dll = read_file(client / DLL)
        existing_ini = read_file(client / INI)
        chosen = shader or _shadow_shader(client, core)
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
        original.update({DLL: current_dll, INI: existing_ini})
        desired.update({DLL: capture_dll, INI: capture_ini})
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
    parser.add_argument("--checkpoint", type=Path)
    parser.add_argument("--variant", choices=("baseline", "candidate"), default="baseline")
    args = parser.parse_args()
    try:
        run_capture(args.game, args.replay, args.status, args.out_dir, args.shader,
                    trace=args.trace, checkpoint=args.checkpoint, variant=args.variant)
    except Exception as error:
        _status(args.status, "error", str(error))
        raise SystemExit(1)
