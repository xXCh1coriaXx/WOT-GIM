"""Build-time checks for the Direct3D 11 shaders embedded in this mod."""

from contextlib import contextmanager
import ctypes
import struct


D3D_DRIVER_TYPE_WARP = 5
D3D11_SDK_VERSION = 7
D3D_FEATURE_LEVEL_10_0 = 0xA000
D3D_FEATURE_LEVEL_11_0 = 0xB000
IUNKNOWN_RELEASE_SLOT = 2
CREATE_VERTEX_SHADER_SLOT = 12
CREATE_PIXEL_SHADER_SLOT = 15
CREATE_HULL_SHADER_SLOT = 16
S_FALSE = 1


def _fixed_chunks(shader: bytes) -> dict[bytes, bytes]:
    # Program and statistics may change. Preserve reflection and signatures,
    # along with any other chunks that the stock effect contains.
    replaceable = {b"SHDR", b"SHEX", b"STAT"}
    count = struct.unpack_from("<I", shader, 28)[0]
    chunks = {}
    for index in range(count):
        offset = struct.unpack_from("<I", shader, 32 + 4 * index)[0]
        kind, size = struct.unpack_from("<4sI", shader, offset)
        if kind not in replaceable:
            chunks[kind] = shader[offset + 8 : offset + 8 + size]
    return chunks


def check_bindings(stock: bytes, patched: bytes, label: str) -> None:
    if _fixed_chunks(stock) != _fixed_chunks(patched):
        raise ValueError(f"Reflection or stage signature changed in {label}")


@contextmanager
def shader_validator(feature_level: int):
    """Yield a WARP-backed bytecode validator without drawing or starting WoT."""
    create_device = ctypes.WinDLL("d3d11.dll").D3D11CreateDevice
    create_device.argtypes = (
        ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint,
        ctypes.POINTER(ctypes.c_uint), ctypes.c_uint, ctypes.c_uint,
        ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p, ctypes.c_void_p,
    )
    create_device.restype = ctypes.c_long
    device = ctypes.c_void_p()
    requested_level = ctypes.c_uint(feature_level)
    result = create_device(
        None, D3D_DRIVER_TYPE_WARP, None, 0, ctypes.byref(requested_level),
        1, D3D11_SDK_VERSION, ctypes.byref(device), None, None,
    )
    if result != 0 or not device:
        raise ValueError(f"Could not create Direct3D WARP device (HRESULT {result & 0xffffffff:#010x})")

    vtable = ctypes.cast(device, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    release = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtable[IUNKNOWN_RELEASE_SLOT])
    create_shader = ctypes.WINFUNCTYPE(
        ctypes.c_long, ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t,
        ctypes.c_void_p, ctypes.c_void_p,
    )

    def validate(shader: bytes, label: str, slot: int = CREATE_PIXEL_SHADER_SLOT) -> None:
        # A null output requests validation only. Successful validation returns S_FALSE.
        result = create_shader(vtable[slot])(device, shader, len(shader), None, None)
        if result != S_FALSE:
            raise ValueError(f"Direct3D rejected {label} (HRESULT {result & 0xffffffff:#010x})")

    try:
        yield validate
    finally:
        release(device)
