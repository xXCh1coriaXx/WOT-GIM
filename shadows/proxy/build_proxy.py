"""Build, verify, test, and install the Phase 2 d3d11.dll shadow-atlas proxy."""

import argparse
import csv
from hashlib import sha256
from io import BytesIO
import math
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory
from zipfile import ZipFile

PROJECT_DIR = Path(__file__).resolve().parent.parent
PROXY_DIR = PROJECT_DIR / "proxy"
DIST_PROXY_DIR = PROJECT_DIR / "dist" / "proxy"

def _detected_client() -> Path:
    """WOT_GAME_DIR, a detected client, or the Game Center default (textures/scripts/wot_locate.py)."""
    import sys  # noqa: PLC0415

    scripts = str(Path(__file__).resolve().parents[2] / "textures" / "scripts")
    if scripts not in sys.path:
        sys.path.append(scripts)
    from wot_locate import default_game_dir  # noqa: PLC0415

    return Path(default_game_dir())


DEFAULT_CLIENT = _detected_client()
SYSTEM32_D3D11 = Path(r"C:\Windows\System32\d3d11.dll")

STAGE7_FXO_PATH = "shaders/shadow/dynamic_shadows.11.dx11.fxo"
STAGE7_INDEX = 7

FORBIDDEN_IMPORT_PREFIXES = ("d3d11.dll", "libstdc++", "libgcc", "libwinpthread")


def write_atomic(destination: Path, contents: bytes) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    temp_path = None
    try:
        with NamedTemporaryFile(dir=destination.parent, delete=False, suffix=".tmp") as tmp:
            temp_path = Path(tmp.name)
            tmp.write(contents)
        temp_path.replace(destination)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def find_zig() -> Path:
    for candidate in ("zig.exe", "zig"):
        found = shutil.which(candidate)
        if found:
            return Path(found)

    local_appdata = os.environ.get("LOCALAPPDATA")
    if local_appdata:
        base = Path(local_appdata) / "Microsoft" / "WinGet"
        link = base / "Links" / "zig.exe"
        if link.is_file():
            return link
        packages = base / "Packages"
        if packages.is_dir():
            for match in sorted(packages.glob("zig.zig*/*/zig.exe")):
                if match.is_file():
                    return match

    raise FileNotFoundError(
        "Could not locate zig.exe in PATH or %LOCALAPPDATA%\\Microsoft\\WinGet"
    )


def _rva_to_offset(rva: int, sections: list[tuple[int, int, int, int]]) -> int:
    for virt_addr, virt_size, raw_ptr, raw_size in sections:
        span = max(virt_size, raw_size)
        if virt_addr <= rva < virt_addr + span:
            off = rva - virt_addr + raw_ptr
            return off
    raise ValueError(f"RVA {rva:#x} does not map to any PE section")


def _read_cstr(data: bytes, offset: int) -> str:
    end = data.find(b"\x00", offset)
    if end < 0:
        raise ValueError(f"Unterminated string at offset {offset:#x}")
    return data[offset:end].decode("ascii", errors="strict")


def parse_pe_exports_and_imports(pe_path: Path) -> tuple[dict[int, str], list[str]]:
    data = pe_path.read_bytes()
    if len(data) < 0x40 or data[:2] != b"MZ":
        raise ValueError(f"{pe_path} is not a valid MZ executable")

    e_lfanew = struct.unpack_from("<I", data, 0x3C)[0]
    if data[e_lfanew : e_lfanew + 4] != b"PE\x00\x00":
        raise ValueError(f"{pe_path} is missing PE signature")

    coff_off = e_lfanew + 4
    _machine, num_sections, _ts, _sym_ptr, _num_syms, opt_size, _chars = struct.unpack_from(
        "<HHIIIHH", data, coff_off
    )
    opt_off = coff_off + 20
    magic = struct.unpack_from("<H", data, opt_off)[0]
    if magic != 0x20B:
        raise ValueError(f"{pe_path} is not PE32+ (magic={magic:#x})")

    num_rva_and_sizes = struct.unpack_from("<I", data, opt_off + 108)[0]
    data_dir_off = opt_off + 112
    sec_off = opt_off + opt_size

    sections: list[tuple[int, int, int, int]] = []
    for i in range(num_sections):
        s_off = sec_off + i * 40
        virt_size, virt_addr, raw_size, raw_ptr = struct.unpack_from("<IIII", data, s_off + 8)
        sections.append((virt_addr, virt_size, raw_ptr, raw_size))

    exports: dict[int, str] = {}
    if num_rva_and_sizes > 0:
        exp_rva, exp_size = struct.unpack_from("<II", data, data_dir_off)
        if exp_rva != 0 and exp_size != 0:
            exp_off = _rva_to_offset(exp_rva, sections)
            (
                _flags,
                _ts,
                _maj,
                _min,
                _name_rva,
                ordinal_base,
                _num_funcs,
                num_names,
                _addr_funcs_rva,
                addr_names_rva,
                addr_ords_rva,
            ) = struct.unpack_from("<IIHHIIIIIII", data, exp_off)
            names_off = _rva_to_offset(addr_names_rva, sections)
            ords_off = _rva_to_offset(addr_ords_rva, sections)
            for i in range(num_names):
                name_rva = struct.unpack_from("<I", data, names_off + i * 4)[0]
                ord_idx = struct.unpack_from("<H", data, ords_off + i * 2)[0]
                ordinal = ordinal_base + ord_idx
                name = _read_cstr(data, _rva_to_offset(name_rva, sections))
                exports[ordinal] = name

    imports: list[str] = []
    if num_rva_and_sizes > 1:
        imp_rva, imp_size = struct.unpack_from("<II", data, data_dir_off + 8)
        if imp_rva != 0 and imp_size != 0:
            imp_off = _rva_to_offset(imp_rva, sections)
            while True:
                orig_first_thunk, _ts, _fwd, name_rva, first_thunk = struct.unpack_from(
                    "<IIIII", data, imp_off
                )
                if orig_first_thunk == 0 and name_rva == 0 and first_thunk == 0:
                    break
                if name_rva != 0:
                    imports.append(_read_cstr(data, _rva_to_offset(name_rva, sections)))
                imp_off += 20

    return exports, imports


def verify_proxy_pe(proxy_dll: Path) -> None:
    if not SYSTEM32_D3D11.is_file():
        raise FileNotFoundError(f"Missing reference {SYSTEM32_D3D11}")

    sys_exports, _ = parse_pe_exports_and_imports(SYSTEM32_D3D11)
    proxy_exports, proxy_imports = parse_pe_exports_and_imports(proxy_dll)

    if len(sys_exports) != 51:
        raise ValueError(f"Expected 51 exports in {SYSTEM32_D3D11}, found {len(sys_exports)}")
    if proxy_exports != sys_exports:
        missing = set(sys_exports.items()) - set(proxy_exports.items())
        extra = set(proxy_exports.items()) - set(sys_exports.items())
        raise ValueError(f"Export mismatch vs System32 d3d11.dll: missing={missing}, extra={extra}")

    for dll_name in proxy_imports:
        lower = dll_name.casefold()
        if any(lower.startswith(prefix) for prefix in FORBIDDEN_IMPORT_PREFIXES):
            raise ValueError(f"Forbidden PE import in {proxy_dll}: {dll_name}")

    print(
        f"Verified PE headers: {len(proxy_exports)} exports match System32\\d3d11.dll "
        f"(@1..@51); imports={proxy_imports}"
    )


def run_cmd(cmd: list[str], *, env: dict[str, str] | None = None, cwd: Path | None = None) -> None:
    result = subprocess.run(
        cmd,
        env=env,
        cwd=cwd,
        text=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode != 0:
        raise RuntimeError(f"Command failed (exit {result.returncode}): {' '.join(cmd)}")


def build_artifacts(zig: Path) -> tuple[Path, Path, Path]:
    DIST_PROXY_DIR.mkdir(parents=True, exist_ok=True)
    out_dll = DIST_PROXY_DIR / "d3d11.dll"
    out_ini = DIST_PROXY_DIR / "eu_shadow_proxy.ini"
    out_test = DIST_PROXY_DIR / "test_proxy.exe"

    dll_sources = [
        PROXY_DIR / "dllmain.cpp",
        PROXY_DIR / "proxy_d3d11.cpp",
        PROXY_DIR / "config.cpp",
        PROXY_DIR / "trace.cpp",
        PROXY_DIR / "exports_fwd.S",
        PROXY_DIR / "d3d11.def",
    ]
    for src in dll_sources:
        if not src.is_file():
            raise FileNotFoundError(f"Missing proxy source file: {src}")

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
        *(str(s) for s in dll_sources),
        "-luser32",
        "-lshell32",
        "-lkernel32",
        "-o",
        str(out_dll),
    ]
    run_cmd(cmd_dll, cwd=PROJECT_DIR)
    verify_proxy_pe(out_dll)

    src_ini = PROXY_DIR / "eu_shadow_proxy.ini"
    write_atomic(out_ini, src_ini.read_bytes())

    test_src = PROXY_DIR / "test_proxy.cpp"
    if not test_src.is_file():
        raise FileNotFoundError(f"Missing test source file: {test_src}")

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
        str(test_src),
        "-luser32",
        "-lkernel32",
        "-ldxgi",
        "-o",
        str(out_test),
    ]
    run_cmd(cmd_test, cwd=PROJECT_DIR)

    for path in (out_dll, out_ini, out_test):
        digest = sha256(path.read_bytes()).hexdigest()
        print(f"Built {path} ({path.stat().st_size} bytes, SHA-256 {digest})")

    return out_dll, out_ini, out_test


def extract_patched_stage7_dxbc(client: Path) -> bytes:
    sys.path.insert(0, str(PROJECT_DIR))
    from effect import extract_stages
    from shadow_kernel import patch_dxbc

    shaders_pkg = client / "res" / "packages" / "shaders.pkg"
    if not shaders_pkg.is_file():
        raise FileNotFoundError(f"Missing {shaders_pkg} for Stage 7 DXBC extraction")

    with ZipFile(shaders_pkg) as pkg:
        fxo_bytes = pkg.read(STAGE7_FXO_PATH)
    with ZipFile(BytesIO(fxo_bytes)) as fxo:
        effect_bytes = fxo.read("effect")
    stages = extract_stages(effect_bytes)
    return patch_dxbc(stages[STAGE7_INDEX], STAGE7_INDEX)


def run_warp_tests(out_dll: Path, out_test: Path, client: Path) -> None:
    stage7_dxbc = extract_patched_stage7_dxbc(client)
    dll_bytes = out_dll.read_bytes()
    test_bytes = out_test.read_bytes()

    scenarios = [
        ("AtlasScale=2+D32", 1, 2, 2, 1, -1.0, 0.20, 1, 2, 2, 1, 1, True),
        ("AtlasScale=3+D32", 1, 3, 2, 1, -1.0, 0.20, 1, 3, 2, 1, 1, False),
        ("AtlasScale=4+D32", 1, 4, 2, 1, -1.0, 0.20, 1, 4, 2, 1, 1, False),
        ("AtlasScale=2+NoD32", 1, 2, 2, 0, 0.0, 0.0, 1, 2, 2, 0, 1, False),
        ("Enabled=0", 0, 3, 2, 1, -1.0, 0.20, 1, 1, 1, 0, 0, False),
    ]

    for (
        label,
        enabled,
        atlas_scale,
        tree_scale,
        upgrade_d32,
        depth_bias_scale,
        slope_bias_scale,
        max_latency,
        expected_scale,
        expected_tree_scale,
        expect_d32,
        expect_max_latency,
        test_log_rotation,
    ) in scenarios:
        with TemporaryDirectory(prefix="eu_shadow_proxy_test_") as tmp_dir:
            tmp = Path(tmp_dir)
            (tmp / "d3d11.dll").write_bytes(dll_bytes)
            (tmp / "test_proxy.exe").write_bytes(test_bytes)
            dxbc_path = tmp / "stage7.dxbc"
            dxbc_path.write_bytes(stage7_dxbc)
            ini_text = (
                "[ShadowProxy]\n"
                f"Enabled={enabled}\n"
                f"AtlasScale={atlas_scale}\n"
                f"TreeAtlasScale={tree_scale}\n"
                f"UpgradeDepth32={upgrade_d32}\n"
                f"DepthBiasScale={depth_bias_scale:.2f}\n"
                f"SlopeBiasScale={slope_bias_scale:.2f}\n"
                f"MaxFrameLatency={max_latency}\n"
                "WrapAllCallers=0\n"
                "LogLevel=2\n"
            )
            (tmp / "eu_shadow_proxy.ini").write_text(ini_text, encoding="ascii")
            log_path = tmp / "eu_shadow_proxy.log"
            if test_log_rotation:
                log_path.write_bytes(b"X" * 524288)

            env = os.environ.copy()
            env["EU_SHADOW_PROXY_TEST"] = "1"
            print(
                f"--- Running WARP test scenario: {label} "
                f"(expected_scale={expected_scale}, expected_tree_scale={expected_tree_scale}, "
                f"expect_d32={expect_d32}, "
                f"expect_max_latency={expect_max_latency}) ---"
            )
            run_cmd(
                [
                    str(tmp / "test_proxy.exe"),
                    "--expected-scale",
                    str(expected_scale),
                    "--expected-tree-scale",
                    str(expected_tree_scale),
                    "--expect-d32",
                    str(expect_d32),
                    "--expect-max-latency",
                    str(expect_max_latency),
                    *(["--expect-latency-only", str(max_latency)] if not enabled and max_latency > 0 else []),
                    "--stage7-dxbc",
                    str(dxbc_path),
                ],
                env=env,
                cwd=tmp,
            )
            if test_log_rotation:
                rotated_size = log_path.stat().st_size
                if rotated_size >= 524288 or rotated_size == 0:
                    raise RuntimeError(f"Log rotation failed: size={rotated_size}")
                print(f"[PASS] Startup log rotation verified (524288 -> {rotated_size} bytes)")
            if enabled and atlas_scale == 3:
                run_cmd([str(tmp / "test_proxy.exe"), "--check-atlas-fallback"], env=env, cwd=tmp)
                vs_hash = subprocess.run(
                    [str(tmp / "test_proxy.exe"), "--print-front-cull-vs-hash"],
                    env=env, cwd=tmp, check=True, capture_output=True, text=True,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                ).stdout.strip()
                (tmp / "eu_shadow_proxy.ini").write_text(
                    ini_text + f"FrontCullCasterVS=0123456789abcdef, {vs_hash}\n", encoding="ascii",
                )
                print(f"--- Running WARP test scenario: {label} + FrontCullCasterVS={vs_hash} ---")
                run_cmd(
                    [
                        str(tmp / "test_proxy.exe"), "--expected-scale", str(expected_scale),
                        "--expected-tree-scale", str(expected_tree_scale), "--expect-d32", str(expect_d32),
                        "--expect-max-latency", str(expect_max_latency),
                        "--stage7-dxbc", str(dxbc_path), "--expect-front-cull",
                    ],
                    env=env,
                    cwd=tmp,
                )
                if f"FrontCullCasterVS[1]={vs_hash}" not in log_path.read_text(encoding="ascii"):
                    raise RuntimeError("Proxy did not parse FrontCullCasterVS")
                (tmp / "eu_shadow_proxy.ini").write_text(ini_text, encoding="ascii")
            if not enabled:
                (tmp / "eu_shadow_proxy.ini").write_text(
                    ini_text.replace("Enabled=0", "Enabled=1"), encoding="ascii",
                )
                passthrough = ["--expected-scale", "1", "--expect-max-latency", "0"]
                run_cmd([str(tmp / "test_proxy.exe"), "-safe", *passthrough], env=env, cwd=tmp)
                if "Safe Mode (-safe)" not in log_path.read_text(encoding="ascii"):
                    raise RuntimeError("Proxy did not report Safe Mode passthrough")

                # Trace=1 observes only: Enabled=0 stays a passthrough and the capture lands on disk.
                (tmp / "eu_shadow_proxy.ini").write_text(
                    ini_text + "Trace=1\nTraceDraws=100\n", encoding="ascii",
                )
                trace_env = {**env, "EU_SHADOW_PROXY_TRACE_NOW": "1"}
                run_cmd([str(tmp / "test_proxy.exe"), *passthrough], env=trace_env, cwd=tmp)
                captures = list((tmp / "shadow_trace").glob("cap_*/draws.csv"))
                if len(captures) != 1 or captures[0].read_text(encoding="ascii").count("\n") < 3:
                    raise RuntimeError(f"Trace capture missing or empty: {captures}")
                dumps = sorted(p.name for p in captures[0].parent.glob("*.wtrc"))
                if not any(name.startswith("depth_") for name in dumps):
                    raise RuntimeError(f"Trace capture has no depth dump: {dumps}")
                with captures[0].open(encoding="ascii", newline="") as handle:
                    draw_rows = list(csv.DictReader(handle))
                if len(draw_rows) != 100 or draw_rows[-1]["ps_s1_filter"] != "0x95":
                    raise RuntimeError("Trace capture did not record 100 draws and the comparison filter on PS slot 1")
                capture_dir = captures[0].parent
                first_cmp_draw = next(row for row in draw_rows if row["ps"] == draw_rows[-1]["ps"])
                log_text = log_path.read_text(encoding="ascii")
                if f"Trace: selected pixel shader {first_cmp_draw['ps']} (TraceCapturePS)" not in log_text:
                    raise RuntimeError("The trace startup log did not confirm the selected shader from the INI")
                pair_suffix = f"d{int(first_cmp_draw['draw']):05d}_o0_{first_cmp_draw['ps']}.wtrc"
                before, after = capture_dir / f"rt_before_{pair_suffix}", capture_dir / f"rt_after_{pair_suffix}"
                if sorted(capture_dir.glob("rt_before_*.wtrc")) != [before] or sorted(capture_dir.glob("rt_after_*.wtrc")) != [after]:
                    raise RuntimeError("Expected exactly one selected RT0 snapshot pair for the first matching draw")
                header = (0x43525457, 1, 1, 1, 2, 16)
                before_data = struct.unpack("<6I4f", before.read_bytes())
                after_data = struct.unpack("<6I4f", after.read_bytes())
                if before_data != (*header, 0.25, 0.25, 0.25, 0.25) or after_data != (*header, 1.0, 0.0, 1.0, 1.0):
                    raise RuntimeError(f"Unexpected selected RT0 snapshots: before={before_data}, after={after_data}")
                sampler_logs = [line for line in log_text.splitlines() if "Comparison sampler " in line]
                if (len(sampler_logs) != 8 or "Filter=0x95" not in sampler_logs[0]
                        or any("Filter=0x80" not in line for line in sampler_logs[1:])):
                    raise RuntimeError(f"Expected eight capped comparison sampler logs: {sampler_logs}")
                with (captures[0].parent / "pass_timings.csv").open(encoding="ascii", newline="") as handle:
                    reader = csv.DictReader(handle)
                    if reader.fieldnames != ["segment", "first_draw", "draw_count", "ps_hash", "rt0_dim", "dsv_dim", "gpu_us"]:
                        raise RuntimeError(f"Unexpected GPU timings header: {reader.fieldnames}")
                    pass_rows = list(reader)
                next_draw = 1
                for row in pass_rows:
                    if int(row["first_draw"]) != next_draw or int(row["draw_count"]) < 1:
                        raise RuntimeError(f"Invalid GPU segment draw range: {row}")
                    if row["ps_hash"] != draw_rows[next_draw - 1]["ps"]:
                        raise RuntimeError(f"GPU segment shader does not match the first draw: {row}")
                    next_draw += int(row["draw_count"])
                    if row["gpu_us"] and (not math.isfinite(float(row["gpu_us"])) or float(row["gpu_us"]) < 0):
                        raise RuntimeError(f"Invalid GPU duration: {row}")
                if next_draw != len(draw_rows) + 1:
                    raise RuntimeError("GPU timing segments did not cover all captured draws")
                timed = sum(bool(row["gpu_us"]) for row in pass_rows)
                print(f"[PASS] Trace capture: {len(dumps)} texture dumps, "
                      f"{len(draw_rows)} draws, {timed}/{len(pass_rows)} GPU segments timed, selected RT0 pair verified")

                # The automatic signal is exercised in a fresh process and capture directory.
                auto = tmp / "automatic"
                auto.mkdir()
                (auto / "d3d11.dll").write_bytes(dll_bytes)
                (auto / "test_proxy.exe").write_bytes(test_bytes)
                (auto / "eu_shadow_proxy.ini").write_text(ini_text + "Trace=1\nTraceDraws=100\n", encoding="ascii")
                auto_env = {**env, "EU_SHADOW_PROXY_TRACE_TRIGGER_TEST": "1"}
                run_cmd([str(auto / "test_proxy.exe"), *passthrough], env=auto_env, cwd=auto)
                auto_log = (auto / "eu_shadow_proxy.log").read_text(encoding="ascii")
                auto_records = list((auto / "shadow_trace").glob("cap_*/draws.csv"))
                if ("Trace: automatic capture armed (TraceTriggerFile)" not in auto_log
                        or auto_log.count("Trace: capture started") != 1 or len(auto_records) != 1
                        or not (auto / "capture trigger.txt").is_file()):
                    raise RuntimeError("Expected the trigger to start a single automatic capture and retain its signal file")
                with auto_records[0].open(encoding="ascii", newline="") as handle:
                    auto_draws = list(csv.DictReader(handle))
                if len(auto_draws) != 1 or auto_draws[0]["ps"] != first_cmp_draw["ps"]:
                    raise RuntimeError("Automatic capture did not start at the trigger and end after the selected draw")
                auto_capture = auto_records[0].parent
                suffix = f"d00001_o0_{first_cmp_draw['ps']}.wtrc"
                if (auto_capture / f"rt_before_{suffix}").read_bytes() != before.read_bytes() or (
                    auto_capture / f"rt_after_{suffix}"
                ).read_bytes() != after.read_bytes():
                    raise RuntimeError("Automatic capture did not save the selected RT0 input and output")
                with (auto_capture / "pass_timings.csv").open(encoding="ascii", newline="") as handle:
                    auto_timings = list(csv.DictReader(handle))
                if (len(auto_timings) != 1 or auto_timings[0]["draw_count"] != "1"
                        or auto_timings[0]["ps_hash"] != first_cmp_draw["ps"]):
                    raise RuntimeError("Automatic capture did not complete the matching single-draw timing segment")
                print(f"[PASS] Automatic trigger: one selected draw, RT0 pair, GPU time {auto_timings[0]['gpu_us'] or 'unavailable'} µs")

                (tmp / "eu_shadow_proxy.ini").write_text(
                    ini_text.replace("Enabled=0", "Enabled=1"), encoding="ascii",
                )

                unsupported = tmp / "WorldOfTanks.exe"
                unsupported.write_bytes(test_bytes)
                run_cmd([str(unsupported), *passthrough], env=env, cwd=tmp)
                if "Unsupported WorldOfTanks.exe build" not in log_path.read_text(encoding="ascii"):
                    raise RuntimeError("Proxy did not report unsupported build passthrough")


def ensure_wot_not_running() -> None:
    result = subprocess.run(
        ["tasklist", "/FI", "IMAGENAME eq WorldOfTanks.exe", "/NH"],
        capture_output=True,
        text=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode == 0 and "WorldOfTanks.exe" in result.stdout:
        raise RuntimeError("WorldOfTanks.exe is currently running; close the game first")


def ensure_dll_is_ours(dll: Path, action: str) -> None:
    r"""Refuse to touch a win64\d3d11.dll that this project did not install (ReShade, DXVK, ...)."""
    if not dll.exists():
        return
    sys.path.insert(0, str(PROJECT_DIR))
    from shadow_patcher_gui import proxy_artifact_status

    if proxy_artifact_status(dll)[1]:
        return
    # A previous local build is no longer in dist/ once rebuilt, so also accept any DLL that
    # carries this proxy's own INI name (UTF-16 literal); third-party wrappers do not.
    if "eu_shadow_proxy.ini".encode("utf-16-le") in dll.read_bytes():
        return
    raise ValueError(
        f"Refusing to {action} {dll}: it is not this project's proxy (ReShade/DXVK/other mod?). "
        "Move it out of win64 first."
    )


def install_proxy(client: Path, out_dll: Path, out_ini: Path, *, overwrite_ini: bool) -> None:
    ensure_wot_not_running()
    win64 = client / "win64"
    if not win64.is_dir():
        raise FileNotFoundError(f"Missing client win64 directory: {win64}")

    dst_dll = win64 / "d3d11.dll"
    ensure_dll_is_ours(dst_dll, "overwrite")
    dll_bytes = out_dll.read_bytes()
    write_atomic(dst_dll, dll_bytes)
    if dst_dll.read_bytes() != dll_bytes:
        raise ValueError(f"Installed DLL verification failed for {dst_dll}")
    print(f"Installed {dst_dll} ({len(dll_bytes)} bytes, SHA-256 {sha256(dll_bytes).hexdigest()})")

    dst_ini = win64 / "eu_shadow_proxy.ini"
    if overwrite_ini or not dst_ini.exists():
        ini_bytes = out_ini.read_bytes()
        write_atomic(dst_ini, ini_bytes)
        if dst_ini.read_bytes() != ini_bytes:
            raise ValueError(f"Installed INI verification failed for {dst_ini}")
        print(f"Installed {dst_ini} ({len(ini_bytes)} bytes, SHA-256 {sha256(ini_bytes).hexdigest()})")
    else:
        print(f"Kept existing {dst_ini} (pass --overwrite-ini to replace)")


def uninstall_proxy(client: Path) -> None:
    ensure_wot_not_running()
    win64 = client / "win64"
    ensure_dll_is_ours(win64 / "d3d11.dll", "delete")
    for filename in ("d3d11.dll", "eu_shadow_proxy.ini", "eu_shadow_proxy.log"):
        target = win64 / filename
        if target.exists():
            target.unlink()
            print(f"Removed {target}")
        else:
            print(f"Not present: {target}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--client", type=Path, default=DEFAULT_CLIENT)
    parser.add_argument("--install", action="store_true", help="install d3d11.dll and ini into <client>\\win64")
    parser.add_argument("--overwrite-ini", action="store_true", help="overwrite existing win64\\eu_shadow_proxy.ini")
    parser.add_argument("--uninstall", action="store_true", help="remove proxy files from <client>\\win64")
    parser.add_argument("--skip-tests", action="store_true", help="skip automated WARP tests")
    args = parser.parse_args()

    try:
        client = args.client.resolve()
        if args.uninstall:
            uninstall_proxy(client)
            return

        zig = find_zig()
        print(f"Using zig: {zig}")
        out_dll, out_ini, out_test = build_artifacts(zig)

        if not args.skip_tests:
            run_warp_tests(out_dll, out_test, client)

        if args.install:
            install_proxy(client, out_dll, out_ini, overwrite_ini=args.overwrite_ini)
    except (FileNotFoundError, OSError, RuntimeError, ValueError) as err:
        parser.exit(1, f"Build failed: {err}\n")


if __name__ == "__main__":
    main()
