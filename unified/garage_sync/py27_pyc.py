"""Deterministic Python 2.7 .pyc emitter (stdlib-only) for WoT Hangar mods."""

import ast
import struct
from typing import Iterable, Tuple

PY27_MAGIC = b"\x03\xf3\x0d\x0a"

# Python 2.7 opcodes used by the minimal exec(compile(src, filename, "exec"), globals()) stub.
_OP_DUP_TOP = 4
_OP_RETURN_VALUE = 83
_OP_EXEC_STMT = 85
_OP_LOAD_CONST = 100
_OP_LOAD_NAME = 101
_OP_CALL_FUNCTION = 131


def check_py27_source_syntax(source_text: str) -> None:
    """Reject Python 3-only syntax so WoT's Python 2.7 interpreter can compile source_text."""
    tree = ast.parse(source_text, filename="mod_wotgim_garage.py", mode="exec")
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
    filename: str = "mod_wotgim_garage.py",
    timestamp: int = 0,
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
    return PY27_MAGIC + struct.pack("<I", int(timestamp)) + code_obj
