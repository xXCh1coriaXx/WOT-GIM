"""Builds zzz_wotperf_bridge.zip from mod_wotperf_bridge.py. Run by a developer (Python 3.12), then check the result in.
It is a .wotmod. It is called .zip here because .wotmod files never go into this repository.

The game only runs a Python 2.7 .pyc, and nothing here can compile Python 2.7. So the .pyc is a tiny stub that compiles
and runs the source text when the game loads it (the same trick as the G.I.M. mods). The output is deterministic:
the same source always gives the same bytes, which is how wotperf recognises its own file.

    python bridge/build.py          writes bridge/zzz_wotperf_bridge.zip
    python bridge/build.py --check  fails if the checked-in file is not what the source builds
"""

import ast
import io
import struct
import sys
import zipfile
from pathlib import Path
from typing import Iterable, Tuple

HERE = Path(__file__).resolve().parent
SOURCE = HERE / "mod_wotperf_bridge.py"
OUTPUT = HERE / "zzz_wotperf_bridge.zip"
MOD_NAME = "mod_wotperf_bridge"
META = (
    "<root><id>local.wotperf.bridge</id><version>1</version><name>WoT Perf bridge</name>"
    "<description>Temporary helper added by wotperf while it runs a replay. Safe to delete.</description></root>\n"
)

PY27_MAGIC = b"\x03\xf3\x0d\x0a"

# Python 2.7 opcodes used by the exec(compile(src, filename, "exec"), globals()) stub.
_OP_DUP_TOP = 4
_OP_RETURN_VALUE = 83
_OP_EXEC_STMT = 85
_OP_LOAD_CONST = 100
_OP_LOAD_NAME = 101
_OP_CALL_FUNCTION = 131


def check_py27_source_syntax(source_text: str) -> None:
    """Reject Python 3-only syntax so WoT's Python 2.7 interpreter can compile source_text."""
    tree = ast.parse(source_text, filename="source", mode="exec")
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            raise ValueError(f"f-string not allowed in Python 2.7 (line {node.lineno})")
        if isinstance(node, ast.AnnAssign):
            raise ValueError(f"type annotation not allowed in Python 2.7 (line {node.lineno})")
        if isinstance(node, (ast.AsyncFunctionDef, ast.Await, ast.AsyncFor, ast.AsyncWith)):
            raise ValueError(f"async/await not allowed in Python 2.7 (line {node.lineno})")
        if isinstance(node, ast.Nonlocal):
            raise ValueError(f"nonlocal not allowed in Python 2.7 (line {node.lineno})")
        if isinstance(node, ast.YieldFrom):
            raise ValueError(f"yield from not allowed in Python 2.7 (line {node.lineno})")
        if hasattr(ast, "NamedExpr") and isinstance(node, ast.NamedExpr):
            raise ValueError(f"walrus operator not allowed in Python 2.7 (line {node.lineno})")
        if hasattr(ast, "Match") and isinstance(node, ast.Match):
            raise ValueError(f"match/case not allowed in Python 2.7 (line {node.lineno})")
        if isinstance(node, ast.Starred):
            raise ValueError(f"starred expression not allowed in Python 2.7 (line {node.lineno})")
        if isinstance(node, (ast.FunctionDef, ast.Lambda)):
            if getattr(node.args, "kwonlyargs", None):
                raise ValueError(f"keyword-only args not allowed in Python 2.7 (line {node.lineno})")
            if getattr(node.args, "posonlyargs", None):
                raise ValueError(f"positional-only args not allowed in Python 2.7 (line {node.lineno})")
            if isinstance(node, ast.FunctionDef) and node.returns is not None:
                raise ValueError(f"return annotation not allowed in Python 2.7 (line {node.lineno})")
            for arg in list(node.args.args) + ([node.args.vararg] if node.args.vararg else []) + ([node.args.kwarg] if node.args.kwarg else []):
                if getattr(arg, "annotation", None) is not None:
                    raise ValueError(f"arg annotation not allowed in Python 2.7 (line {arg.lineno})")


def _m_bytes(data: bytes) -> bytes:
    return b"s" + struct.pack("<I", len(data)) + data


def _m_tuple(items: Iterable[bytes]) -> bytes:
    encoded = list(items)
    return b"(" + struct.pack("<I", len(encoded)) + b"".join(encoded)


def _m_code(
    *,
    code: bytes,
    consts: Tuple[bytes, ...],
    names: Tuple[bytes, ...],
    filename: bytes,
    name: bytes,
    stacksize: int = 5,
    flags: int = 0x40,
) -> bytes:
    return b"".join([
        b"c",
        struct.pack("<iiii", 0, 0, stacksize, flags),
        _m_bytes(code),
        _m_tuple(consts),
        _m_tuple(names),
        _m_tuple(()),  # varnames
        _m_tuple(()),  # freevars
        _m_tuple(()),  # cellvars
        _m_bytes(filename),
        _m_bytes(name),
        struct.pack("<i", 1),  # firstlineno
        _m_bytes(b""),         # lnotab
    ])


def build_py27_exec_pyc(
    source_text: str,
    filename: str,
) -> bytes:
    """Emit a deterministic Python 2.7 .pyc that executes source_text in module globals."""
    normalized = source_text.replace("\r\n", "\n").replace("\r", "\n")
    check_py27_source_syntax(normalized)
    src_bytes = normalized.encode("utf-8")
    fname_bytes = filename.encode("ascii")

    # globals_dict = globals(); exec compile(src, filename, "exec") in globals_dict, globals_dict
    bytecode = bytes([
        _OP_LOAD_NAME, 0, 0,      # compile
        _OP_LOAD_CONST, 0, 0,     # src_bytes
        _OP_LOAD_CONST, 1, 0,     # filename
        _OP_LOAD_CONST, 2, 0,     # "exec"
        _OP_CALL_FUNCTION, 3, 0,  # compile(...)
        _OP_LOAD_NAME, 1, 0,      # globals
        _OP_CALL_FUNCTION, 0, 0,  # globals()
        _OP_DUP_TOP,              # locals = globals()
        _OP_EXEC_STMT,            # exec code in globals(), globals()
        _OP_LOAD_CONST, 3, 0,     # None
        _OP_RETURN_VALUE,
    ])
    code_obj = _m_code(
        code=bytecode,
        consts=(_m_bytes(src_bytes), _m_bytes(fname_bytes), _m_bytes(b"exec"), b"N"),
        names=(_m_bytes(b"compile"), _m_bytes(b"globals")),
        filename=fname_bytes,
        name=_m_bytes(b"<module>"),
    )
    return PY27_MAGIC + struct.pack("<I", 0) + code_obj


def build() -> bytes:
    pyc = build_py27_exec_pyc(SOURCE.read_text(encoding="utf-8"), MOD_NAME + ".py")
    entries = [
        ("meta.xml", META.encode("utf-8")),
        (f"res/scripts/client/gui/mods/{MOD_NAME}.pyc", pyc),
    ]
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_STORED) as archive:
        for name, data in entries:
            info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_STORED
            info.create_system = 0  # the default depends on the OS running this
            archive.writestr(info, data)
    return out.getvalue()


if __name__ == "__main__":
    built = build()
    if sys.argv[1:] == ["--check"]:
        if not OUTPUT.is_file() or OUTPUT.read_bytes() != built:
            sys.exit("zzz_wotperf_bridge.zip is out of date: run python bridge/build.py")
        print("zzz_wotperf_bridge.zip matches the source")
    else:
        OUTPUT.write_bytes(built)
        print(f"Wrote {OUTPUT} ({len(built)} bytes)")
