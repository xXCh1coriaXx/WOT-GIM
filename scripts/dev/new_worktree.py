"""Create a feature checkout from the integration folder and prepare local tests."""

import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[2]


def powershell_path(path: Path) -> str:
    return "'" + str(path).replace("'", "''") + "'"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("feature")
    feature = parser.parse_args().feature
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*", feature) or (ROOT / feature).is_reserved():
        parser.error("Use a single feature name with letters, digits, underscores or hyphens.")
    branch = subprocess.check_output(["git", "branch", "--show-current"], cwd=ROOT, text=True)
    if branch.strip() != "dev/2.0":
        parser.error("Run from the dev/2.0 integration checkout.")

    parent = ROOT.parent / "worktrees"
    target = parent / feature
    if parent.is_junction() or parent.is_symlink() or os.path.lexists(target):
        parser.error(f"Refusing a linked parent or existing destination: {target}")
    node = ROOT / "tools/node"
    texconv = ROOT / "tools/texconv.exe"
    dist = ROOT / "shadows/dist"
    for path in (node / "node.exe", texconv, dist / "proxy/d3d11.dll"):
        if not path.is_file():
            parser.error(f"Missing integration input: {path}")

    subprocess.run(["git", "worktree", "add", "-b", f"feat/{feature}", str(target), "dev/2.0"],
                   cwd=ROOT, check=True)
    shutil.copytree(dist, target / "shadows/dist")
    (target / "tools").mkdir(exist_ok=True)
    shutil.copy2(texconv, target / "tools/texconv.exe")
    print(f"Set-Location -LiteralPath {powershell_path(target)}")
    print(f"$env:Path = {powershell_path(node)} + ';' + $env:Path", flush=True)

    # The release host and its matching x64 loader are needed by the Python tests.
    subprocess.run([sys.executable, "scripts/dev/build_rust.py"], cwd=target, check=True)
    for name in ("wot-gim.exe", "WebView2Loader.dll"):
        if not (target / "rust/target/release" / name).is_file():
            raise SystemExit(f"Rust build did not stage {name} in {target}")


if __name__ == "__main__":
    main()
