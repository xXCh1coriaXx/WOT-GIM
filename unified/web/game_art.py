"""Facts and pictures read from the player's own game: tank names, tiers, classes, flags and class icons.

Nothing here is copied into the repository. Any missing or broken file gives fewer facts, never an error.
"""

import gettext
import os
import zipfile
from functools import lru_cache
from typing import Dict, Optional, Tuple

from textures.scripts import wot_common
from textures.scripts.wot_discovery import detect_client_paths

# App nation folder -> the game's own name.
GAME_NATIONS = {"american": "usa", "british": "uk", "german": "germany", "russian": "ussr", "french": "france",
                "chinese": "china"}
NATIONS = ("china", "czech", "france", "germany", "italy", "japan", "poland", "sweden", "uk", "usa", "ussr")
CLASSES = ("lightTank", "mediumTank", "heavyTank", "AT-SPG", "SPG")
ART_KINDS = {
    "flag": ("gui/maps/icons/hangar/carousel/cards/flags/x400x300/{}.png", NATIONS),  # faded, for tank cards
    "nation": ("gui/maps/icons/filters/nations/{}.png", NATIONS),  # small, for filter buttons
    "class": ("gui/maps/icons/vehicleTypes/white/36x36/{}.png", CLASSES),
}
# The game's own 180x135 attachment pictures, named after the definition's `name`.
ATTACHMENT_ICON_DIR = "gui/maps/vehicles/attachments/s180x135/"


def game_nation(name: str) -> str:
    """The game's name for a nation or app nation folder, in lower case."""
    low = str(name or "").strip().lower()
    return GAME_NATIONS.get(low, low)


def _stat(path: str) -> Optional[Tuple[int, int]]:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return st.st_size, st.st_mtime_ns


@lru_cache(maxsize=4)
def _all_nation_facts(
    scripts_pkg: str,
    scripts_stat: tuple,
    mo_entries: tuple[tuple[str, str, Optional[tuple]], ...],
) -> Dict[str, dict]:
    del scripts_stat  # Cache key only: it changes when scripts.pkg changes.
    facts: Dict[str, dict] = {}
    try:
        with zipfile.ZipFile(scripts_pkg) as zf:
            for nation, mo_path, mo_stat in mo_entries:
                try:
                    root = wot_common.decode_packed_xml(zf.read(f"scripts/item_defs/vehicles/{nation}/list.xml"))
                except (KeyError, ValueError):
                    continue
                translations = None
                if mo_stat is not None:
                    try:
                        with open(mo_path, "rb") as handle:
                            translations = gettext.GNUTranslations(handle)
                    except (OSError, ValueError, EOFError):
                        translations = None

                def lookup(ref, trans=translations) -> str:
                    if trans is None or not isinstance(ref, str) or ":" not in ref:
                        return ""
                    key = ref.split(":", 1)[1]
                    text = trans.gettext(key)
                    return "" if text == key else text

                for child in root.children:
                    values = {sub.name: sub.value for sub in child.children}
                    fact = {}
                    name = lookup(values.get("userString"))
                    if name:
                        fact["name"] = name
                        short_ref = values.get("shortUserString") or f"{values.get('userString')}_short"
                        fact["short"] = lookup(short_ref) or name
                    tags = values.get("tags")
                    if isinstance(tags, str) and tags.split():
                        fact["class"] = tags.split()[0]
                    if isinstance(values.get("level"), int):
                        fact["tier"] = values["level"]
                    if fact:
                        facts[child.name.lower()] = fact
    except (OSError, ValueError, zipfile.BadZipFile):
        return facts
    return facts


def vehicle_facts(game_dir: str) -> Dict[str, dict]:
    """`{vehicle folder in lower case: {"name", "short", "class", "tier"}}`; fields the game doesn't give are left out."""
    try:
        if not detect_client_paths(game_dir)["valid"]:
            return {}
    except (OSError, ValueError, KeyError):
        return {}
    scripts_pkg = os.path.join(game_dir, "res", "packages", "scripts.pkg")
    scripts_stat = _stat(scripts_pkg)
    if scripts_stat is None:
        return {}
    mo_entries = tuple(
        (nation, mo_path, _stat(mo_path))
        for nation in NATIONS
        for mo_path in (os.path.join(game_dir, "res", "text", "lc_messages", f"{nation}_vehicles.mo"),)
    )
    return dict(_all_nation_facts(scripts_pkg, scripts_stat, mo_entries))


@lru_cache(maxsize=8)
def _art_index(packages: tuple) -> dict:
    wanted = {template.format(name): (kind, name)
              for kind, (template, names) in ART_KINDS.items() for name in names}
    found = {}
    for pkg, _size, _mtime in packages:
        try:
            for entry in wot_common.get_zip_toc(pkg).namelist:
                if entry in wanted and wanted[entry] not in found:
                    found[wanted[entry]] = (pkg, entry)
                elif entry.startswith(ATTACHMENT_ICON_DIR) and entry.endswith(".png") and entry.count("/") == 5:
                    found.setdefault(("attachment", entry[len(ATTACHMENT_ICON_DIR):-4].lower()), (pkg, entry))
        except (OSError, zipfile.BadZipFile):
            continue
    return found


def game_art(game_dir: str, kind: str, name: str) -> Optional[Tuple[str, str]]:
    """`(archive, entry)` of a whitelisted picture, or None. The query never becomes a path."""
    if kind == "attachment":  # by definition id: looked up, never part of a path
        from unified.garage_sync.attachments import attachment_names  # noqa: PLC0415

        try:
            item_id = int(name)
        except (TypeError, ValueError):
            return None
        internal = attachment_names(game_dir).get(item_id)
        if not internal:
            return None
        name = internal.lower()
    elif kind not in ART_KINDS:
        return None
    else:
        name = game_nation(name) if kind in ("flag", "nation") else str(name or "")
        if name not in ART_KINDS[kind][1]:
            return None
    try:
        info = detect_client_paths(game_dir)
    except (OSError, ValueError):
        return None
    stamps = []
    for path in info.get("packages", []):
        if os.path.basename(path).lower().startswith("gui"):
            st = _stat(path)
            if st is not None:
                stamps.append((path, *st))
    return _art_index(tuple(stamps)).get((kind, name))
