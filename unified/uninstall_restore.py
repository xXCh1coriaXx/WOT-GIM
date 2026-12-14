"""Restore only the game configured for this installed copy before removing the app."""

import json
import os
from pathlib import Path


def main(app_dir: Path) -> int:
    marker = json.loads((app_dir / "install.json").read_text(encoding="utf-8-sig"))
    data_dir = Path(marker["data_dir"])
    if not data_dir.is_absolute():
        raise ValueError("The installed data folder must be an absolute path")
    config_path = data_dir / "config.json"
    try:
        saved = json.loads(config_path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return 0
    game_dir = saved.get("game_dir")
    if game_dir is None or game_dir == "":
        return 0
    if not isinstance(game_dir, str) or not Path(game_dir).is_absolute():
        raise ValueError("The configured game folder must be an absolute path")
    if not Path(game_dir).is_dir():
        return 0

    # app_paths reads this at import time. Uninstall uses this installation's own folder.
    os.environ["WOT_GIM_DATA_DIR"] = str(data_dir)
    from unified.unified_core import app_paths, ensure_unified_config, mutation_lock, restore_stock

    config = ensure_unified_config(str(config_path))
    out_dir = app_paths.resolve_storage_paths(config)["out_dir"]
    with mutation_lock(game_dir, out_dir):
        result = restore_stock(game_dir, config, out_dir=out_dir)
    for error in result["errors"]:
        print(error)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main(Path(__file__).resolve().parents[1]))
