import getpass
import json
import os
import re
import zipfile
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from textures.scripts import app_paths
from unified.unified_core import ensure_unified_config
from unified.web.desktop_shell import _runtime_paths
from unified.web.router import route

MAX_LOG_BYTES = 1024 * 1024
_SECRET_KEY_PARTS = ("token", "secret", "password", "session", "csrf")


def sanitizer() -> Any:
    """Returns text -> text replacing the home folder with %USERPROFILE% and the user name with <user>."""
    home = os.path.expanduser("~")
    parts = [p for p in re.split(r"[\\/]+", home) if p]
    patterns = []
    if parts:
        body = r"[\\/]+".join(re.escape(p) for p in parts)
        patterns.append(re.compile(body, re.IGNORECASE))
    names = {n for n in (os.path.basename(home.rstrip("\\/")), _username()) if n}
    # Whole words only, so a short user name doesn't rewrite other words in the logs.
    name_patterns = [re.compile(rf"(?<![A-Za-z0-9]){re.escape(n)}(?![A-Za-z0-9])", re.IGNORECASE)
                     for n in sorted(names, key=len, reverse=True)]

    def clean(text: str) -> str:
        for pattern in patterns:
            text = pattern.sub(lambda _m: "%USERPROFILE%", text)
        for pattern in name_patterns:
            text = pattern.sub(lambda _m: "<user>", text)
        return text

    return clean


def _username() -> str:
    try:
        return getpass.getuser()
    except Exception:
        return ""


def sanitize_config(value: Any, clean: Any) -> Any:
    """Copy of the config without secret-looking keys (at any depth), with every string cleaned."""
    if isinstance(value, dict):
        return {
            k: sanitize_config(v, clean)
            for k, v in value.items()
            if not any(part in str(k).lower() for part in _SECRET_KEY_PARTS)
        }
    if isinstance(value, list):
        return [sanitize_config(v, clean) for v in value]
    if isinstance(value, str):
        return clean(value)
    return value


def _read_tail(path: str) -> Optional[str]:
    try:
        with open(path, "rb") as fh:
            size = fh.seek(0, os.SEEK_END)
            fh.seek(max(0, size - MAX_LOG_BYTES))
            raw = fh.read(MAX_LOG_BYTES)
    except OSError:
        return None
    text = raw.decode("utf-8", errors="replace")
    return ("[truncated to the last 1 MiB]\n" + text) if size > MAX_LOG_BYTES else text


def _log_sources(game_dir: str) -> List[Tuple[str, str]]:
    from unified.replay_lab import fsr_replay  # noqa: PLC0415
    from unified.replay_lab.store import replay_lab_dir  # noqa: PLC0415

    return [
        ("studio.log", str(replay_lab_dir() / "studio.log")),
        ("eu_shadow_proxy.log", os.path.join(game_dir, "win64", "eu_shadow_proxy.log") if game_dir else ""),
        ("wot_cpu_opt.log", os.path.join(game_dir, "win64", "wot_cpu_opt.log") if game_dir else ""),
        ("fsr_replay.log", str(fsr_replay._log_path())),
    ]


def _verify_summary(cfg: Dict[str, Any], out_dir: str) -> str:
    try:
        from unified.verify_unified import run_unified_verification  # noqa: PLC0415

        result = run_unified_verification(out_dir=out_dir, game_dir=cfg.get("game_dir", ""), config=cfg)
        lines = [f"Overall: {'OK' if result.get('ok') else 'PROBLEMS FOUND'}"]
        lines += [f"[{'OK' if c.get('ok') else 'FAIL'}] {c.get('name')}: {c.get('detail')}" for c in result.get("checks", [])]
        return "\n".join(lines) + "\n"
    except Exception as err:  # a failing check must never fail the export
        return f"Verification could not run: {type(err).__name__}: {err}\n"


@route("POST", "/api/diagnostics/export")
def post_api_diagnostics_export(self, data):
    # Read-only on the game and cache; deliberately takes no mutation lock so it works during a job.
    clean = sanitizer()
    try:
        try:
            cfg = ensure_unified_config(self.config_file_path)
            paths = _runtime_paths(cfg)
            config_text = json.dumps(sanitize_config(cfg, clean), indent=2, ensure_ascii=False, default=str)
        except (OSError, ValueError) as err:
            cfg, paths = {}, {"out_dir": ""}
            config_text = clean(f"Config could not be read: {err}")
        members: List[Tuple[str, str]] = []
        missing: List[str] = []
        for name, path in _log_sources(cfg.get("game_dir", "")):
            text = _read_tail(path) if path else None
            if text is None:
                missing.append(name)
            else:
                members.append((name, clean(text)))
        members.append(("config.json", config_text))
        members.append(("verify.txt", clean(_verify_summary(cfg, paths["out_dir"]))))

        folder = os.path.join(app_paths.DATA_ROOT, "diagnostics")
        os.makedirs(folder, exist_ok=True)
        zip_path = os.path.abspath(os.path.join(folder, f"wotgim-diagnostics-{datetime.now():%Y%m%d-%H%M%S}.zip"))
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, text in members:
                archive.writestr(name, text.encode("utf-8"))
        self._send_json(200, {"ok": True, "path": zip_path, "files": [n for n, _t in members], "missing": missing})
    except OSError as err:
        self._send_json(500, {"error": f"Couldn't write the diagnostics file: {err}"})
    return
