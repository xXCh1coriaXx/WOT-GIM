"""Generate a compact .agents/CODE_MAP.md indexing modules, classes, and functions."""

from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT_PATH = ROOT / ".agents" / "CODE_MAP.md"
PY_DIRS = ("unified", "textures/scripts", "shadows", "frame_inspector")
JS_DIR = ROOT / "unified" / "gui_static"
RUST_DIR = ROOT / "rust" / "crates"
SKIP_PARTS = {"__pycache__", ".venv", "dist", "build", "proxy", "target"}
MAX_SYMS_PER_FILE = 2

_JS_FN_RE = re.compile(
    r"^(?:export\s+)?(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*\(|"
    r"^(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s+)?"
    r"(?:function\b|(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*=>)"
)
_RS_ITEM_RE = re.compile(
    r"^\s*(?:pub(?:\s*\([^)]*\))?\s+(?:async\s+)?(?:unsafe\s+)?"
    r"(?:fn|struct|enum|trait|type)\s+([A-Za-z_]\w*)|fn\s+(main)\b)"
)


def _index_py(path: Path) -> list[str]:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"), filename=str(path))
    except SyntaxError:
        return ["<syntax-error>"]
    items: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and not node.name.startswith("_"):
            items.append(f"{node.name}:{node.lineno}")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not node.name.startswith("_"):
            items.append(f"{node.name}:{node.lineno}")
    return items


def _index_js(path: Path) -> list[str]:
    items: list[str] = []
    for lineno, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        # Match declarations at column zero: this includes module exports while
        # naturally excluding helpers nested inside the app's outer IIFE.
        m = _JS_FN_RE.match(line)
        if m:
            name = m.group(1) or m.group(2)
            if name != "$":
                items.append(f"{name}:{lineno}")
    return items


def _index_rs(path: Path) -> list[str]:
    items: list[str] = []
    for lineno, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        m = _RS_ITEM_RE.match(line)
        if m:
            items.append(f"{m.group(1) or m.group(2)}:{lineno}")
    return items


def _format_entry(rel_name: str, items: list[str]) -> str:
    if not items:
        return f"{rel_name}: -"
    if len(items) > MAX_SYMS_PER_FILE:
        shown = ",".join(items[:MAX_SYMS_PER_FILE])
        return f"{rel_name}: {shown},+{len(items) - MAX_SYMS_PER_FILE}"
    return f"{rel_name}: {','.join(items)}"


def generate_code_map() -> str:
    lines = ["# CODE_MAP", ""]
    for rel_dir in PY_DIRS:
        base = ROOT / rel_dir
        if not base.is_dir():
            continue
        lines.append(f"## {rel_dir}/")
        for p in sorted(base.rglob("*.py")):
            if any(part in SKIP_PARTS for part in p.parts):
                continue
            items = _index_py(p)
            if p.name == "__init__.py" and not items:
                continue
            rel = p.relative_to(base).as_posix()
            lines.append(_format_entry(rel, items))
        lines.append("")

    if JS_DIR.is_dir():
        lines.append("## unified/gui_static/")
        for p in sorted(JS_DIR.rglob("*.js")):
            rel = p.relative_to(JS_DIR).as_posix()
            lines.append(_format_entry(rel, _index_js(p)))
        lines.append("")

    if RUST_DIR.is_dir():
        lines.append("## rust/crates/")
        for p in sorted(RUST_DIR.rglob("*.rs")):
            if any(part in SKIP_PARTS for part in p.parts):
                continue
            rel = p.relative_to(RUST_DIR).as_posix()
            lines.append(_format_entry(rel, _index_rs(p)))
        lines.append("")

    return "\n".join(lines)


def main() -> int:
    text = generate_code_map()
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(text, encoding="utf-8")
    size = OUT_PATH.stat().st_size
    print(f"Wrote {OUT_PATH.relative_to(ROOT).as_posix()} ({size} bytes, {len(text.splitlines())} lines)")
    if size > 8192:
        print("WARNING: CODE_MAP.md exceeds 8 KB!")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
