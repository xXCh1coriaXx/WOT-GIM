"""Build the diagnostic-only Python 2.7 module used for in-game resource readback."""

import ctypes
import os
from pathlib import Path


MOD_RESOURCE = "res/scripts/client/gui/mods/mod_eu_shadow_probe.pyc"

PROBE_SOURCE = b'''
from binascii import crc32
import ResMgr


def _report(path, expected_stock, expected_probe):
    try:
        section = ResMgr.openSection(path)
        if section is None:
            print("[eu-shadow-probe] %s missing" % path)
            return
        data = section.asBinary
        if not isinstance(data, str) or not data:
            print("[eu-shadow-probe] %s is not exposed as bytes" % path)
            return
        key = len(data), crc32(data) & 0xffffffff
        if key == expected_probe:
            result = "diagnostic bytes"
        elif key == expected_stock:
            result = "stock bytes"
        else:
            result = "different bytes"
        print("[eu-shadow-probe] %s: %s (%d bytes, CRC32 %08x)" % (path, result, key[0], key[1]))
    except Exception as error:
        print("[eu-shadow-probe] %s readback unavailable: %s" % (path, error))


def init():
    for path, expected_stock, expected_probe in EXPECTED:
        _report(path, expected_stock, expected_probe)
'''


def compile_resource_probe(client: Path, expected: list[tuple]) -> bytes:
    """Compile a sourceless mod with the target client's own Python version."""
    source = f"EXPECTED = {expected!r}\n".encode("ascii") + PROBE_SOURCE
    dll_path = client / "win64" / "python27.dll"
    with os.add_dll_directory(str(dll_path.parent)):
        runtime = ctypes.CDLL(str(dll_path))

    ctypes.c_int.in_dll(runtime, "Py_NoSiteFlag").value = 1
    ctypes.c_int.in_dll(runtime, "Py_IgnoreEnvironmentFlag").value = 1
    runtime.Py_InitializeEx.argtypes = (ctypes.c_int,)
    runtime.Py_InitializeEx.restype = None
    runtime.Py_Finalize.restype = None
    runtime.Py_CompileString.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int)
    runtime.Py_CompileString.restype = ctypes.c_void_p
    runtime.PyMarshal_WriteObjectToString.argtypes = (ctypes.c_void_p, ctypes.c_int)
    runtime.PyMarshal_WriteObjectToString.restype = ctypes.c_void_p
    runtime.PyString_AsStringAndSize.argtypes = (
        ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_ssize_t),
    )
    runtime.PyString_AsStringAndSize.restype = ctypes.c_int
    runtime.PyImport_GetMagicNumber.restype = ctypes.c_long
    runtime.Py_DecRef.argtypes = (ctypes.c_void_p,)
    runtime.Py_DecRef.restype = None

    objects = []
    runtime.Py_InitializeEx(0)
    try:
        # 257 is Py_file_input. Marshal version 2 is used by Python 2.7.
        code = runtime.Py_CompileString(source, b"mod_eu_shadow_probe.py", 257)
        if not code:
            runtime.PyErr_Print()
            raise ValueError("Could not compile the diagnostic Python module")
        objects.append(code)
        marshalled = runtime.PyMarshal_WriteObjectToString(code, 2)
        if not marshalled:
            raise ValueError("Could not serialize the diagnostic Python module")
        objects.append(marshalled)
        pointer = ctypes.c_void_p()
        size = ctypes.c_ssize_t()
        if runtime.PyString_AsStringAndSize(marshalled, ctypes.byref(pointer), ctypes.byref(size)):
            raise ValueError("Could not read the serialized diagnostic Python module")
        magic = runtime.PyImport_GetMagicNumber().to_bytes(4, "little")
        return magic + bytes(4) + ctypes.string_at(pointer, size.value)
    finally:
        for obj in reversed(objects):
            runtime.Py_DecRef(obj)
        runtime.Py_Finalize()
