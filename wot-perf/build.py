"""Builds WoT Perf. Needs Rust (the x86_64-pc-windows-gnu toolchain) and zig.

    python wot-perf/build.py          writes wot-perf/target/release/wotperf.exe
    python wot-perf/build.py test     runs the tests. Any other cargo command works too.
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
EXE = HERE / "target/release/wotperf.exe"


def cargo(*args: str) -> int:
    home = Path(os.environ.get("CARGO_HOME") or Path.home() / ".cargo")
    program = shutil.which("cargo") or str(home / "bin/cargo.exe")
    if not Path(program).is_file() or not shutil.which("zig"):
        sys.exit("WoT Perf needs Rust (https://rustup.rs, the x86_64-pc-windows-gnu toolchain) and zig to build.")
    # The remapping keeps this PC's folder names out of the EXE.
    flags = [f"-Cdlltool={(HERE / '.cargo/dlltool.cmd').as_posix()}", f"--remap-path-prefix={home}=cargo", f"--remap-path-prefix={HERE}=wot-perf"]
    config = f"target.x86_64-pc-windows-gnu.rustflags={json.dumps(flags)}"
    return subprocess.run([program, "--config", config, *args], cwd=HERE).returncode


if __name__ == "__main__":
    sys.exit(cargo(*(sys.argv[1:] or ["build", "--release", "--locked"])))
