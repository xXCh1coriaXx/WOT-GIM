#!/usr/bin/env python3
"""Build, test, or benchmark the pure-Rust WOT G.I.M workspace (`rust/`).

Usage:
    python scripts/dev/build_rust.py            # cargo test + cargo build --release
    python scripts/dev/build_rust.py --test     # cargo test --workspace only
    python scripts/dev/build_rust.py --bench    # build release + run read-only benchmark
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
MANIFEST = REPO_ROOT / "rust" / "Cargo.toml"
RELEASE_EXE = REPO_ROOT / "rust" / "target" / "release" / "wot-gim.exe"


def release_env() -> dict[str, str]:
    """Keep local source and dependency paths out of Rust panic locations."""
    env = os.environ.copy()
    key = "CARGO_ENCODED_RUSTFLAGS"
    flags = env[key].split("\x1f") if env.get(key) else env.get("RUSTFLAGS", "").split()
    cargo_home = Path(env.get("CARGO_HOME") or Path.home() / ".cargo")
    for path, label in ((cargo_home, "cargo"), (REPO_ROOT, "product")):
        flags.append(f"--remap-path-prefix={path}={label}")
    env[key] = "\x1f".join(flags)
    return env


def _run(cmd: list[str]) -> int:
    print(f"[build_rust] > {' '.join(cmd)}")
    proc = subprocess.run(cmd, cwd=str(REPO_ROOT), env=release_env() if "--release" in cmd else None)
    return proc.returncode


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build/test/benchmark the Rust WOT G.I.M host")
    parser.add_argument("--test", action="store_true", help="Run workspace tests only")
    parser.add_argument("--debug", action="store_true", help="Build debug profile instead of release")
    parser.add_argument("--bench", action="store_true", help="Run read-only --bench after building")
    parser.add_argument("--config", default="", help="Optional config.json path for --bench")
    args = parser.parse_args(argv)

    if shutil.which("cargo") is None:
        print("[build_rust] ERROR: `cargo` not found on PATH.", file=sys.stderr)
        return 1

    rc = _run(["cargo", "test", "--manifest-path", str(MANIFEST), "--workspace"])
    if rc != 0:
        return rc
    if args.test:
        return 0

    build_cmd = ["cargo", "build", "--manifest-path", str(MANIFEST), "--workspace"]
    if not args.debug:
        build_cmd.append("--release")
    rc = _run(build_cmd)
    if rc != 0:
        return rc

    exe = REPO_ROOT / "rust" / "target" / ("debug" if args.debug else "release") / "wot-gim.exe"
    if exe.is_file():
        loader = exe.parent / "WebView2Loader.dll"
        if not loader.is_file():
            for cand in (exe.parent / "build").rglob("x64/WebView2Loader.dll"):
                shutil.copy2(cand, loader)
                break
        size_mb = exe.stat().st_size / (1024 * 1024)
        print(f"[build_rust] Built {exe} ({size_mb:.2f} MiB, WebView2Loader.dll={'OK' if loader.is_file() else 'MISSING'})")

    if args.bench and exe.is_file():
        bench_cmd = [str(exe), "--bench"]
        if args.config:
            bench_cmd.extend(["--config", os.path.abspath(args.config)])
        print(f"[build_rust] > {' '.join(bench_cmd)}")
        proc = subprocess.run(bench_cmd, cwd=str(REPO_ROOT), capture_output=True, text=True)
        if proc.stdout:
            print(proc.stdout, end="" if proc.stdout.endswith("\n") else "\n")
        if proc.stderr:
            print(proc.stderr, file=sys.stderr, end="" if proc.stderr.endswith("\n") else "\n")
        return proc.returncode
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
