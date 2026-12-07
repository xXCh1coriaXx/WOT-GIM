"""Where WOT G.I.M keeps its code and its user data.

APP_ROOT holds the code, bundled tools and downloaded models. DATA_ROOT holds what belongs to
the user and grows: config.json, MOD/ (built packages) and cache_upscaled/ (several GB).

A git checkout keeps both in the repository folder, as before. The installer writes
APP_ROOT/install.json with the data folder chosen during setup; WOT_GIM_DATA_DIR overrides both.
Stdlib only.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

APP_ROOT = str(Path(__file__).resolve().parents[2])
INSTALL_MARKER = os.path.join(APP_ROOT, "install.json")
DATA_DIR_ENV = "WOT_GIM_DATA_DIR"


def _read_install_marker() -> dict:
    try:
        with open(INSTALL_MARKER, "r", encoding="utf-8-sig") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def is_installed() -> bool:
    """True for a copy laid down by the installer (as opposed to a git checkout)."""
    return os.path.isfile(INSTALL_MARKER)


def resolve_data_root() -> str:
    override = os.environ.get(DATA_DIR_ENV, "").strip()
    if override:
        return os.path.abspath(override)
    chosen = _read_install_marker().get("data_dir")
    if isinstance(chosen, str) and chosen.strip():
        return os.path.abspath(os.path.expandvars(chosen.strip()))
    return APP_ROOT


def app_version() -> str:
    try:
        with open(os.path.join(APP_ROOT, "VERSION"), "r", encoding="utf-8") as fh:
            return fh.read().strip() or "0.0.0"
    except OSError:
        return "0.0.0"


DATA_ROOT = resolve_data_root()
CONFIG_PATH = os.path.join(DATA_ROOT, "config.json")
OUT_DIR = os.path.join(DATA_ROOT, "MOD")
CACHE_DIR = os.path.join(DATA_ROOT, "cache_upscaled")
