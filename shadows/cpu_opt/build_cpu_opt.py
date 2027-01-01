"""Build, verify, test, and install the version.dll CPU & Frame-Time Optimizer."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

# This checkout's own packages, not ones installed from another folder.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from shadows.build import write_atomic  # noqa: E402
from shadows.proxy.build_proxy import (  # noqa: E402
    DEFAULT_CLIENT,
    ensure_wot_not_running,
    find_zig,
    parse_pe_exports_and_imports,
    run_cmd,
    write_manifest_header,
)

PROJECT_DIR = Path(__file__).resolve().parent.parent
CPU_OPT_DIR = PROJECT_DIR / "cpu_opt"
SRC_DIR = CPU_OPT_DIR / "src"
TESTS_DIR = CPU_OPT_DIR / "tests"
PROXY_DIR = PROJECT_DIR / "proxy"
DIST_CPU_OPT_DIR = PROJECT_DIR / "dist" / "cpu_opt"
SYSTEM32_VERSION = Path(r"C:\Windows\System32\version.dll")

FORBIDDEN_IMPORT_PREFIXES = ("version.dll", "libstdc++", "libgcc", "libwinpthread")


def verify_cpu_opt_pe(cpu_opt_dll: Path) -> None:
    if not SYSTEM32_VERSION.is_file():
        raise FileNotFoundError(f"Missing reference {SYSTEM32_VERSION}")

    sys_exports, _ = parse_pe_exports_and_imports(SYSTEM32_VERSION)
    dll_exports, dll_imports = parse_pe_exports_and_imports(cpu_opt_dll)

    if len(sys_exports) != 17:
        raise ValueError(f"Expected 17 exports in {SYSTEM32_VERSION}, found {len(sys_exports)}")
    if dll_exports != sys_exports:
        missing = set(sys_exports.items()) - set(dll_exports.items())
        extra = set(dll_exports.items()) - set(sys_exports.items())
        raise ValueError(f"Export mismatch vs System32 version.dll: missing={missing}, extra={extra}")

    for dll_name in dll_imports:
        lower = dll_name.casefold()
        if any(lower.startswith(prefix) for prefix in FORBIDDEN_IMPORT_PREFIXES):
            raise ValueError(f"Forbidden PE import in {cpu_opt_dll}: {dll_name}")

    print(
        f"Verified PE headers: {len(dll_exports)} exports match System32\\version.dll "
        f"(@1..@17); imports={dll_imports}"
    )


def build_artifacts(zig: Path) -> tuple[Path, Path, Path]:
    DIST_CPU_OPT_DIR.mkdir(parents=True, exist_ok=True)
    out_dll = DIST_CPU_OPT_DIR / "version.dll"
    out_ini = DIST_CPU_OPT_DIR / "wot_cpu_opt.ini"
    out_test = DIST_CPU_OPT_DIR / "test_py27.exe"

    dll_sources = [
        SRC_DIR / "dllmain.cpp",
        SRC_DIR / "config.cpp",
        SRC_DIR / "hook_utils.cpp",
        SRC_DIR / "os_sched.cpp",
        SRC_DIR / "tbb_opt.cpp",
        SRC_DIR / "exe_opt.cpp",
        SRC_DIR / "py_opt.cpp",
        SRC_DIR / "py_patch.cpp",
        SRC_DIR / "frame_tracker.cpp",
        SRC_DIR / "io_trace.cpp",
        SRC_DIR / "profiler.cpp",
        SRC_DIR / "exports_fwd.S",
        SRC_DIR / "version.def",
    ]
    for src in dll_sources:
        if not src.is_file():
            raise FileNotFoundError(f"Missing cpu_opt source file: {src}")

    cmd_dll = [
        str(zig),
        "c++",
        "-target",
        "x86_64-windows-gnu",
        "-shared",
        "-O2",
        "-Wall",
        "-Wextra",
        "-fno-exceptions",
        "-fno-rtti",
        "-static-libgcc",
        "-static-libstdc++",
        f"-I{SRC_DIR}",
        f"-I{PROXY_DIR}",
        *(str(s) for s in dll_sources),
        "-lavrt",
        "-lpsapi",
        "-lshell32",
        "-luser32",
        "-lkernel32",
        "-o",
        str(out_dll),
    ]
    run_cmd(cmd_dll, cwd=PROJECT_DIR)
    verify_cpu_opt_pe(out_dll)

    src_ini = CPU_OPT_DIR / "wot_cpu_opt.ini"
    if not src_ini.is_file():
        raise FileNotFoundError(f"Missing cpu_opt INI template: {src_ini}")
    write_atomic(out_ini, src_ini.read_bytes())

    test_src = TESTS_DIR / "test_py27.cpp"
    py_opt_src = SRC_DIR / "py_opt.cpp"
    config_src = SRC_DIR / "config.cpp"
    hook_src = SRC_DIR / "hook_utils.cpp"
    for src in (test_src, py_opt_src, config_src, hook_src):
        if not src.is_file():
            raise FileNotFoundError(f"Missing test source file: {src}")

    cmd_test = [
        str(zig),
        "c++",
        "-target",
        "x86_64-windows-gnu",
        "-O2",
        "-Wall",
        "-Wextra",
        "-fno-exceptions",
        "-fno-rtti",
        "-static-libgcc",
        "-static-libstdc++",
        "-municode",
        f"-I{SRC_DIR}",
        f"-I{PROXY_DIR}",
        str(test_src),
        str(py_opt_src),
        str(SRC_DIR / "py_patch.cpp"),
        str(config_src),
        str(hook_src),
        "-lshell32",
        "-luser32",
        "-lkernel32",
        "-o",
        str(out_test),
    ]
    run_cmd(cmd_test, cwd=PROJECT_DIR)

    for path in (out_dll, out_ini, out_test):
        digest = sha256(path.read_bytes()).hexdigest()
        print(f"Built {path} ({path.stat().st_size} bytes, SHA-256 {digest})")

    return out_dll, out_ini, out_test


def run_smoke_tests(out_dll: Path, out_ini: Path, out_test: Path, client: Path, python27: Path | None = None) -> None:
    with TemporaryDirectory(prefix="wot_cpu_opt_test_") as tmp_dir:
        tmp = Path(tmp_dir)
        shutil.copy2(out_dll, tmp / "version.dll")
        shutil.copy2(out_ini, tmp / "wot_cpu_opt.ini")
        probe = (
            "import ctypes; "
            "dll = ctypes.WinDLL(r'" + str(tmp / "version.dll") + "'); "
            "h = ctypes.c_uint32(0); "
            "sz = dll.GetFileVersionInfoSizeW(r'C:\\Windows\\System32\\kernel32.dll', ctypes.byref(h)); "
            "assert sz > 0, f'GetFileVersionInfoSizeW returned {sz}'; "
            "buf = ctypes.create_string_buffer(sz); "
            "assert dll.GetFileVersionInfoW(r'C:\\Windows\\System32\\kernel32.dll', 0, sz, buf); "
            "ptr = ctypes.c_void_p(); length = ctypes.c_uint32(0); "
            "assert dll.VerQueryValueW(buf, '\\\\', ctypes.byref(ptr), ctypes.byref(length)) and length.value > 0; "
            "print(f'[PASS] version.dll forwarding verified (info={sz} B, fixed={length.value} B)')"
        )
        res = subprocess.run(
            [sys.executable, "-B", "-c", probe],
            cwd=tmp,
            capture_output=True,
            text=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if res.returncode != 0:
            raise RuntimeError(f"version.dll forwarding test failed:\n{res.stdout}\n{res.stderr}")
        print(res.stdout.strip())

        py27 = python27 or (client / "win64" / "python27.dll")
        if py27.is_file():
            run_cmd([str(out_test), str(py27)], cwd=tmp)
            print(f"[PASS] test_py27.exe passed against {py27}")


def run_py_patch_test(zig: Path, tmp: Path, py27: Path) -> None:
    """The patched interpreter must behave like the client's own; any other DLL is left alone."""
    if not py27.is_file():
        print(f"[SKIP] test_py_patch: {py27} not found")
        return
    binary = tmp / "test_py_patch.exe"
    run_cmd([str(zig), "c++", "-target", "x86_64-windows-gnu", "-O2", str(TESTS_DIR / "test_py_patch.cpp"),
             str(SRC_DIR / "py_patch.cpp"), "-o", str(binary)], cwd=PROJECT_DIR)
    for mode in ("-", "r", "c", "rc"):
        run_cmd([str(binary), str(py27), mode], cwd=tmp)
    print("[PASS] test_py_patch")


def run_profiler_test(zig: Path, tmp: Path) -> None:
    """The profile must be valid JSON while the process runs and after it is killed."""
    binary = tmp / "test_profiler.exe"
    run_cmd([str(zig), "c++", "-target", "x86_64-windows-gnu", "-O2", "-UNDEBUG", f"-I{PROXY_DIR}",
             str(TESTS_DIR / "test_profiler.cpp"), str(SRC_DIR / "profiler.cpp"), "-o", str(binary)], cwd=PROJECT_DIR)
    run_cmd([str(binary), "off"], cwd=tmp)
    out = tmp / "wot_cpu_opt_profile.json"
    if out.exists():
        raise RuntimeError("Profile=0 wrote a profile")
    process = subprocess.Popen([str(binary), "on"], cwd=tmp,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        deadline = time.monotonic() + 30
        reads = [0]
        while len(reads) < 3:  # empty or first save, then a replaced one
            if process.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError("test_profiler stopped or saved nothing")
            time.sleep(0.05)
            if out.exists():
                count = len(json.loads(out.read_bytes())["samples"])
                if count != reads[-1]:
                    reads.append(count)
    finally:
        process.kill()
        process.wait()
    profile = json.loads(out.read_bytes())
    samples = profile["samples"]
    if len(samples) != profile["sample_count"] or profile["qpc_freq"] <= 0:
        raise RuntimeError("bad profile header")
    frames: dict[int, list[dict]] = {}
    for sample in samples:
        frames.setdefault(sample["frame"], []).append(sample)
    if not any(sample["role"] == "worker" for sample in samples):
        raise RuntimeError("no TBB worker was sampled")
    if min(frames) < 60:
        raise RuntimeError("frames before ProfileFromFrame were sampled")
    for frame, items in frames.items():
        main = [s for s in items if s["role"] == "main"]
        if not main or max(s["elapsed_ms"] for s in items) < 8.5:
            raise RuntimeError(f"frame {frame} should have been dropped")
        if any(a["qpc"] >= b["qpc"] for a, b in zip(main, main[1:])):
            raise RuntimeError(f"frame {frame} has unordered times")
    # Loaded machines sample late, so judge the best-covered 90 ms hitch.
    if min(items[0]["elapsed_ms"] for items in frames.values()) > 4 or max(s["elapsed_ms"] for s in samples) < 80:
        raise RuntimeError("a 90 ms hitch is not covered from start to end")
    run_steady_profiler_test(binary, tmp)


def run_steady_profiler_test(binary: Path, tmp: Path) -> None:
    """Every frame sampled: readable lines while the process runs and after it is killed."""
    out = tmp / "wot_cpu_opt_profile.jsonl"
    process = subprocess.Popen([str(binary), "steady"], cwd=tmp,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        deadline = time.monotonic() + 30
        while not (out.exists() and out.read_bytes().count(b'"role": "main"') > 200):
            if process.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError("test_profiler steady stopped or saved nothing")
            time.sleep(0.1)
    finally:
        process.kill()
        process.wait()
    lines = out.read_text(encoding="utf-8").split("\n")[:-1]  # the last one may be cut off by the kill
    header, rows = json.loads(lines[0]), [json.loads(line) for line in lines[1:]]
    modules = {row["module"] for row in rows if "module" in row}
    samples = [row for row in rows if "module" not in row]
    if header["tsc_per_ms"] <= 0 or header["every_ms"] != 2 or "test_profiler.exe" not in modules:
        raise RuntimeError("bad steady profile header or modules")
    by_role = {role: [s for s in samples if s["role"] == role] for role in ("main", "worker")}
    if not all(by_role.values()) or any(s["stack"][0].split("+")[0] not in modules for s in samples):
        raise RuntimeError("steady profile lacks a role or a module line")
    main = by_role["main"]
    if min(s["frame"] for s in samples) < 60 or len({s["frame"] for s in main}) < 50:
        raise RuntimeError("steady samples are not spread over the frames")
    ms_cycles = header["tsc_per_ms"] * 1000 / header["qpc_freq"]

    def busy(rows: list) -> float:
        """Median share of the time between two samples that the thread was on a processor."""
        shares = sorted((b["cycles"] - a["cycles"]) / ((b["qpc"] - a["qpc"]) * ms_cycles) for a, b in zip(rows, rows[1:]))
        return shares[len(shares) // 2]

    # Suspending a sleeping thread wakes it for a moment, so its share is small but not zero.
    if busy(main) < 0.5 or busy(by_role["worker"]) > 0.2:
        raise RuntimeError(f"thread cycles do not tell the busy main thread ({busy(main):.2f}) "
                           f"from the sleeping worker ({busy(by_role['worker']):.2f})")
    # 2 running, 5 waiting: the busy thread and the sleeping one.
    if sum(s["state"] == 2 for s in main) < len(main) / 2 or sum(s["state"] == 5 for s in by_role["worker"]) < len(by_role["worker"]) / 2:
        raise RuntimeError("thread states in the steady profile are wrong")
    print(f"[PASS] steady profiler: {len(samples)} samples, main busy {busy(main):.2f}, sleeping worker {busy(by_role['worker']):.3f}")


def ensure_cpu_opt_dll_is_ours(dll: Path, action: str) -> None:
    r"""Refuse to touch a win64\version.dll that this project did not install."""
    if not dll.exists():
        return
    from shadows.profile_apply import cpu_opt_artifact_status

    if cpu_opt_artifact_status(dll)[1]:
        return
    if "wot_cpu_opt.ini".encode("utf-16-le") in dll.read_bytes():
        return
    raise ValueError(
        f"Refusing to {action} {dll}: it is not this project's CPU optimizer. "
        "Move it out of win64 first."
    )


def install_cpu_opt(client: Path, out_dll: Path, out_ini: Path, *, overwrite_ini: bool) -> None:
    ensure_wot_not_running()
    win64 = client / "win64"
    if not win64.is_dir():
        raise FileNotFoundError(f"Missing client win64 directory: {win64}")

    dst_dll = win64 / "version.dll"
    ensure_cpu_opt_dll_is_ours(dst_dll, "overwrite")
    dll_bytes = out_dll.read_bytes()
    write_atomic(dst_dll, dll_bytes)
    if dst_dll.read_bytes() != dll_bytes:
        raise ValueError(f"Installed DLL verification failed for {dst_dll}")
    print(f"Installed {dst_dll} ({len(dll_bytes)} bytes, SHA-256 {sha256(dll_bytes).hexdigest()})")

    dst_ini = win64 / "wot_cpu_opt.ini"
    if overwrite_ini or not dst_ini.exists():
        ini_bytes = out_ini.read_bytes()
        write_atomic(dst_ini, ini_bytes)
        if dst_ini.read_bytes() != ini_bytes:
            raise ValueError(f"Installed INI verification failed for {dst_ini}")
        print(f"Installed {dst_ini} ({len(ini_bytes)} bytes, SHA-256 {sha256(ini_bytes).hexdigest()})")
    else:
        print(f"Kept existing {dst_ini} (pass --overwrite-ini to replace)")


def uninstall_cpu_opt(client: Path) -> None:
    ensure_wot_not_running()
    win64 = client / "win64"
    ensure_cpu_opt_dll_is_ours(win64 / "version.dll", "delete")
    for filename in ("version.dll", "wot_cpu_opt.ini", "wot_cpu_opt.log"):
        target = win64 / filename
        if target.exists():
            target.unlink()
            print(f"Removed {target}")
        else:
            print(f"Not present: {target}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--client", type=Path, default=DEFAULT_CLIENT)
    parser.add_argument("--python27", type=Path, default=None, help="optional path to python27.dll for test_py27.exe")
    parser.add_argument("--install", action="store_true", help="install version.dll and ini into <client>\\win64")
    parser.add_argument("--overwrite-ini", action="store_true", help="overwrite existing win64\\wot_cpu_opt.ini")
    parser.add_argument("--uninstall", action="store_true", help="remove cpu_opt files from <client>\\win64")
    parser.add_argument("--skip-tests", action="store_true", help="skip automated smoke tests")
    args = parser.parse_args()

    try:
        client = args.client.resolve()
        if args.uninstall:
            uninstall_cpu_opt(client)
            return

        write_manifest_header()
        zig = find_zig()
        print(f"Using zig: {zig}")
        out_dll, out_ini, out_test = build_artifacts(zig)

        if not args.skip_tests:
            run_smoke_tests(out_dll, out_ini, out_test, client, python27=args.python27)
            with TemporaryDirectory(prefix="wot_cpu_tests_") as tmp:
                for name in ("test_playlist", "test_frame_clock", "test_ui_pacer", "test_hidden_ui", "test_sched",
                             "test_io_trace"):
                    binary = Path(tmp) / (name + ".exe")
                    sources = [TESTS_DIR / (name + ".cpp")]
                    if name == "test_frame_clock":
                        sources.extend(SRC_DIR / f"{unit}.cpp" for unit in ("config", "hook_utils", "os_sched", "io_trace"))
                    if name == "test_io_trace":
                        sources.extend(SRC_DIR / f"{unit}.cpp" for unit in ("config", "hook_utils"))
                    if name == "test_sched":
                        sources.append(SRC_DIR / "config.cpp")
                    run_cmd([str(zig), "c++", "-target", "x86_64-windows-gnu", "-O2", "-UNDEBUG",
                             f"-I{PROXY_DIR}", *map(str, sources), "-lavrt", "-luser32", "-lshell32",
                             "-o", str(binary)], cwd=PROJECT_DIR)
                    run_cmd([str(binary)], cwd=Path(tmp))
                    print(f"[PASS] {name}")
                run_py_patch_test(zig, Path(tmp), args.python27 or client / "win64" / "python27.dll")
                run_profiler_test(zig, Path(tmp))
                print("[PASS] test_profiler")

        if args.install:
            install_cpu_opt(client, out_dll, out_ini, overwrite_ini=args.overwrite_ini)
    except (FileNotFoundError, OSError, RuntimeError, ValueError) as err:
        parser.exit(1, f"Build failed: {err}\n")


if __name__ == "__main__":
    main()
