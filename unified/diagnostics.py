"""Sanitized diagnostics zip exporter (no web/server dependency)."""

from __future__ import annotations

import getpass
import json
import os
import re
import zipfile
from datetime import datetime
from typing import Any

from textures.scripts import app_paths
from unified.core.config import ensure_unified_config

MAX_LOG_BYTES = 1024 * 1024
_SECRET_KEY_PARTS = ("token", "secret", "password", "session", "csrf", "account", "api_key", "authorization", "cookie", "email")
_PRIVATE_FIELD = re.compile(
    r"""(?ix)(\b(?:authorization|cookie|(?:access[_-]?|refresh[_-]?)?token|secret|password|api[_-]?key|
        session(?:[_-]?id)?|account(?:[_-]?(?:db)?id)?|email)\b["']?[ \t]*[:=][ \t]*)
        (?:"[^"\r\n]*"|'[^'\r\n]*'|[^\r\n]+)"""
)
_EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}")


def _username() -> str:
    try:
        return getpass.getuser()
    except Exception:
        return ""


def sanitizer() -> Any:
    """Returns text -> text replacing the home folder with %USERPROFILE% and the user name with <user>."""
    home = os.path.expanduser("~")
    parts = [p for p in re.split(r"[\\/]+", home) if p]
    patterns = []
    if parts:
        body = r"[\\/]+".join(re.escape(p) for p in parts)
        patterns.append(re.compile(body, re.IGNORECASE))
    names = {n for n in (os.path.basename(home.rstrip("\\/")), _username()) if n}
    name_patterns = [
        re.compile(rf"(?<![A-Za-z0-9]){re.escape(n)}(?![A-Za-z0-9])", re.IGNORECASE)
        for n in sorted(names, key=len, reverse=True)
    ]

    def clean(text: str) -> str:
        text = _PRIVATE_FIELD.sub(r"\1<redacted>", text)
        if "@" in text:
            text = _EMAIL.sub("<email>", text)
        for pattern in patterns:
            text = pattern.sub(lambda _m: "%USERPROFILE%", text)
        for pattern in name_patterns:
            text = pattern.sub(lambda _m: "<user>", text)
        return text

    return clean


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


def _read_tail(path: str) -> str | None:
    try:
        with open(path, "rb") as fh:
            size = fh.seek(0, os.SEEK_END)
            fh.seek(max(0, size - MAX_LOG_BYTES))
            raw = fh.read(MAX_LOG_BYTES)
    except OSError:
        return None
    text = raw.decode("utf-8", errors="replace")
    return ("[truncated to the last 1 MiB]\n" + text) if size > MAX_LOG_BYTES else text


def _log_sources(game_dir: str) -> list[tuple[str, str]]:
    from unified.replay_lab.store import replay_lab_dir  # noqa: PLC0415

    return [
        ("studio.log", str(replay_lab_dir() / "studio.log")),
        ("eu_shadow_proxy.log", os.path.join(game_dir, "win64", "eu_shadow_proxy.log") if game_dir else ""),
        ("wot_cpu_opt.log", os.path.join(game_dir, "win64", "wot_cpu_opt.log") if game_dir else ""),
    ]


def _verify_summary(cfg: dict[str, Any], out_dir: str) -> str:
    try:
        from unified.verify_unified import run_unified_verification  # noqa: PLC0415

        result = run_unified_verification(out_dir=out_dir, game_dir=cfg.get("game_dir", ""), config=cfg)
        lines = [f"Overall: {'OK' if result.get('ok') else 'PROBLEMS FOUND'}"]
        lines += [f"[{'OK' if c.get('ok') else 'FAIL'}] {c.get('name')}: {c.get('detail')}" for c in result.get("checks", [])]
        return "\n".join(lines) + "\n"
    except Exception as err:
        return f"Verification could not run: {type(err).__name__}: {err}\n"


def _support_summary(cfg: dict[str, Any], last_job: str) -> str:
    """Best-effort hardware names without device identifiers or external processes."""
    from textures.scripts.wot_discovery import detect_client_paths

    lines = [f"WOT G.I.M. {'Lite ' if app_paths.is_lite() else ''}{app_paths.app_version()}", f"Latest job status: {last_job}"]
    if cfg.get("game_dir") and os.path.isfile(os.path.join(cfg["game_dir"], "version.xml")):
        try:
            lines.append(f"Game: {detect_client_paths(cfg['game_dir']).get('version') or 'unknown'}")
        except (OSError, ValueError, RuntimeError):
            lines.append("Game: unknown")
    if os.name == "nt":
        import winreg

        def read(key: str, name: str) -> str:
            try:
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key) as handle:
                    return str(winreg.QueryValueEx(handle, name)[0]).strip()
            except OSError:
                return ""

        cpu = read(r"HARDWARE\DESCRIPTION\System\CentralProcessor\0", "ProcessorNameString")
        lines.append(f"CPU: {cpu or 'unknown'}")
        display = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
        for index in range(16):
            key = display + "\\%04d" % index
            gpu = read(key, "DriverDesc")
            if gpu:
                lines.append(f"Display driver: {gpu} {read(key, 'DriverVersion')}")
    return "\n".join(lines) + "\n\n"


def export_diagnostics(config_path: str, last_job: str = "unknown") -> dict[str, Any]:
    """Create a sanitized diagnostics zip archive under DATA_ROOT/diagnostics and return metadata."""
    scrub = sanitizer()
    private_dirs: list[tuple[re.Pattern[str], str]] = []

    def clean(text: str) -> str:
        for pattern, label in private_dirs:
            text = pattern.sub(lambda _: label, text)
        return scrub(text)

    try:
        cfg = ensure_unified_config(config_path)
        paths = app_paths.runtime_paths(cfg)
        # Match normal and JSON-escaped paths before masking the Windows profile.
        for folder, label in ((cfg.get("game_dir"), "%GAME%"), (paths.get("out_dir"), "%OUTPUT%"),
                              (app_paths.DATA_ROOT, "%DATA%")):
            if folder and os.path.isabs(folder):
                parts = re.split(r"[\\/]+", str(folder).rstrip("\\/"))
                if len(parts) > 1:
                    body = r"[\\/]+".join(re.escape(part) for part in parts)
                    private_dirs.append((re.compile(body, re.IGNORECASE), label))
        private_dirs.sort(key=lambda pair: len(pair[0].pattern), reverse=True)
        config_text = json.dumps(sanitize_config(cfg, clean), indent=2, ensure_ascii=False, default=str)
    except Exception as err:
        cfg, paths = {}, {"out_dir": ""}
        config_text = clean(f"Config could not be read: {err}")

    members: list[tuple[str, str]] = []
    missing: list[str] = []
    for name, path in _log_sources(cfg.get("game_dir", "")):
        text = _read_tail(path) if path else None
        if text is None:
            missing.append(name)
        else:
            members.append((name, clean(text)))
    members.append(("config.json", config_text))
    members.append(("verify.txt", clean(_support_summary(cfg, last_job) + _verify_summary(cfg, paths["out_dir"]))))

    folder = os.path.join(app_paths.DATA_ROOT, "diagnostics")
    os.makedirs(folder, exist_ok=True)
    zip_path = os.path.abspath(os.path.join(folder, f"wotgim-diagnostics-{datetime.now():%Y%m%d-%H%M%S}.zip"))
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, text in members:
            archive.writestr(name, text.encode("utf-8"))
    return {"ok": True, "path": zip_path, "files": [n for n, _ in members], "missing": missing}
