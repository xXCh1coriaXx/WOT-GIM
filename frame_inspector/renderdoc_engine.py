"""Where RenderDoc lives, how to run it without a window, and how to read a saved frame's header."""

import json
import os
import struct
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL_DIR = ROOT / "tools" / "renderdoc"
DLL = TOOL_DIR / "renderdoc.dll"
APP = TOOL_DIR / "qrenderdoc.exe"  # must keep this name: it picks the settings folder below

# Official portable build, MIT licence, pinned.
URL = "https://renderdoc.org/stable/1.47/RenderDoc_1.47_64.zip"
SHA256 = "b51712e58d40066b34ca30c7869d15f72e4b5c001b2d92232f6783a636d5a3c1"
MAX_THUMBNAIL_BYTES = 64 * 1024 * 1024


def ready() -> bool:
    return DLL.is_file() and APP.is_file()


def silence() -> None:
    """Answer RenderDoc's first-start questions (usage statistics, update checks) with no.

    Without this it opens a window and waits. A choice the user already made is left alone.
    """
    path = Path(os.environ["APPDATA"]) / "qrenderdoc" / "UI.config"
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        config = {}
    # rdocConfigData is the format marker: RenderDoc ignores a settings file without it.
    wanted = {"rdocConfigData": 1, "Analytics_TotalOptOut": True, "CheckUpdate_AllowChecks": False}
    if not isinstance(config, dict) or wanted.keys() <= config.keys():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({**wanted, **config}, indent=4), encoding="utf-8")


def thumbnail(capture: Path) -> bytes:
    """The JPEG of the game's real screen that RenderDoc stores in the file header."""
    with capture.open("rb") as file:
        head = file.read(40)
        if len(head) < 40 or head[:4] != b"RDOC":
            raise ValueError(f"{capture.name} is not a RenderDoc capture")
        size = struct.unpack_from("<I", head, 36)[0]
        if not 0 < size <= min(MAX_THUMBNAIL_BYTES, os.fstat(file.fileno()).st_size - len(head)):
            raise ValueError(f"{capture.name} has an invalid screen picture size")
        data = file.read(size)
    if not data.startswith(b"\xff\xd8") or len(data) != size:
        raise ValueError(f"{capture.name} has no screen picture")
    return data
