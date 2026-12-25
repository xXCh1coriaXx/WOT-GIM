"""Find World of Tanks installs on this PC.

Stdlib only, so both the texture tools and the standalone shadow tools can import it.
"""

from __future__ import annotations

import glob
import os
import sys

# Wargaming Game Center's default install folder; used only when nothing is found.
FALLBACK_GAME_DIR = r"C:\Games\World_of_Tanks_EU"
_UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
_COMMON_GLOB = r"C:\Games\World_of_Tanks*"


def is_game_dir(path: str) -> bool:
    """True for a WoT client root (launcher exe plus the files the tools read)."""
    if not path:
        return False
    return all(os.path.isfile(os.path.join(path, name)) for name in ("WorldOfTanks.exe", "version.xml", "paths.xml"))


def _registry_install_locations() -> list[str]:
    """InstallLocation of every "World of Tanks ..." uninstall entry (Game Center and Steam)."""
    if sys.platform != "win32":
        return []
    import winreg  # noqa: PLC0415

    found: list[str] = []
    views = (
        (winreg.HKEY_CURRENT_USER, 0),
        (winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_64KEY),
        (winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_32KEY),
    )
    for hive, view in views:
        access = winreg.KEY_READ | view
        try:
            root = winreg.OpenKey(hive, _UNINSTALL_KEY, 0, access)
        except OSError:
            continue
        with root:
            index = 0
            while True:
                try:
                    name = winreg.EnumKey(root, index)
                except OSError:
                    break
                index += 1
                try:
                    with winreg.OpenKey(root, name, 0, access) as key:
                        display = str(winreg.QueryValueEx(key, "DisplayName")[0])
                        if not display.lower().startswith("world of tanks"):
                            continue
                        location = str(winreg.QueryValueEx(key, "InstallLocation")[0])
                except OSError:
                    continue
                if location.strip():
                    found.append(location)
    return found


def _is_common_test(path: str) -> bool:
    try:
        with open(os.path.join(path, "version.xml"), encoding="utf-8", errors="replace") as file:
            return "common test" in file.read().lower()
    except OSError:
        return False


def find_game_dirs() -> list[str]:
    """Every valid client root found, registry entries first, Common Test clients last, without duplicates."""
    candidates = _registry_install_locations()
    if sys.platform == "win32":
        candidates += sorted(glob.glob(_COMMON_GLOB))
    result: list[str] = []
    seen = set()
    for candidate in candidates:
        path = os.path.normpath(candidate.strip().strip('"'))
        key = os.path.normcase(path)
        if key in seen:
            continue
        seen.add(key)
        if is_game_dir(path):
            result.append(path)
    return sorted(result, key=_is_common_test)


def find_game_dir() -> str:
    """The first client root found, or "" when there is none."""
    dirs = find_game_dirs()
    return dirs[0] if dirs else ""


def default_game_dir() -> str:
    """WOT_GAME_DIR, else a detected client, else the Game Center default path."""
    return os.environ.get("WOT_GAME_DIR") or find_game_dir() or FALLBACK_GAME_DIR
