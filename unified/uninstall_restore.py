"""Restore the game clients this installed copy applied mods to before removing the app."""

import json
import os
from pathlib import Path

APPLIED_CLIENTS_NAME = "applied_clients.json"  # in the data folder, written by Apply
APPLIED_CONFIG_NAME = "applied_config.json"  # the same: what automatic install adds to
CONFIG_UNREADABLE = 4  # exit code: no settings and no recorded client; installer/wot-gim.iss offers to continue without restoring


def read_applied_clients(data_dir: Path) -> list[str]:
    try:
        data = json.loads((data_dir / APPLIED_CLIENTS_NAME).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return []
    clients = data.get("clients") if isinstance(data, dict) else None
    if not isinstance(clients, list):
        raise ValueError(f"{APPLIED_CLIENTS_NAME} has no client list")
    return [item for item in clients if isinstance(item, str) and item]


def drop_undo_files(client: Path) -> None:
    """Delete the undo copies of the game program (about 160 MB): the restored game no longer needs them."""
    state = client.resolve() / ".shadow-port"
    for name in ("previous.zip", "WorldOfTanks.exe.bak"):
        for path in state.glob(f"*/{name}"):
            if path.resolve() != path:  # a link out of the client
                continue
            try:
                path.unlink()
            except OSError as err:
                print(f"[NOTE] Could not delete {path}: {err}")


def main(app_dir: Path) -> int:
    marker = json.loads((app_dir / "install.json").read_text(encoding="utf-8-sig"))
    data_dir = Path(marker["data_dir"])
    if not data_dir.is_absolute():
        raise ValueError("The installed data folder must be an absolute path")
    config_path = data_dir / "config.json"
    saved, damaged, game_dir = None, False, ""
    try:
        saved = json.loads(config_path.read_text(encoding="utf-8-sig"))
        if not isinstance(saved, dict):
            raise ValueError("it does not hold a settings object")
        game_dir = saved.get("game_dir") or ""
        if game_dir and (not isinstance(game_dir, str) or not Path(game_dir).is_absolute()):
            raise ValueError("the game folder must be an absolute path")
    except FileNotFoundError:
        pass
    except ValueError as err:
        print(f"The settings file {config_path} cannot be read: {err}")
        saved, damaged, game_dir = None, True, ""
    try:
        recorded = read_applied_clients(data_dir)
    except (OSError, ValueError) as err:
        print(f"[NOTE] Only the current game folder is restored: {err}")
        recorded = []

    clients: dict[str, str] = {}
    for client in (game_dir, *recorded):
        if not client or not Path(client).is_absolute():
            continue
        if not Path(client).is_dir():
            print(f"[NOTE] Skipped {client}: the folder no longer exists")
            continue
        clients.setdefault(os.path.normcase(os.path.realpath(client)), client)
    if not clients:
        return CONFIG_UNREADABLE if damaged else 0

    # app_paths reads this at import time. Uninstall uses this installation's own folder.
    os.environ["WOT_GIM_DATA_DIR"] = str(data_dir)
    from unified.unified_core import app_paths, ensure_unified_config, mutation_lock, restore_stock

    config = {}
    if saved is not None:
        try:
            config = ensure_unified_config(str(config_path))
        except (OSError, ValueError) as err:  # for example, settings from a newer version
            print(f"[NOTE] Restoring without the saved settings: {err}")
    out_dir = app_paths.resolve_storage_paths(config)["out_dir"]
    status = 0
    for client in clients.values():
        # A folder without the game is cleaned as far as possible but never blocks uninstall.
        present = (Path(client) / "win64" / "WorldOfTanks.exe").is_file()
        try:
            with mutation_lock(client, out_dir):
                result = restore_stock(client, config, out_dir=out_dir)
        except Exception as err:
            result = {"ok": False, "errors": [str(err)]}
        for error in result["errors"]:
            print(f"{client}: {error}")
        if present and not result["ok"]:
            status = 1
        elif present:
            drop_undo_files(Path(client))
    if status == 0:
        # The other edition shares this folder and must not add to mods that are gone from the game.
        (data_dir / APPLIED_CONFIG_NAME).unlink(missing_ok=True)
    return status


if __name__ == "__main__":
    raise SystemExit(main(Path(__file__).resolve().parents[1]))
