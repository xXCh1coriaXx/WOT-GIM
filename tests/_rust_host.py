"""Reusable headless Rust host (`wot-gim.exe --headless`) fixture for Python integration tests."""

from __future__ import annotations

import http.client
import json
import os
import subprocess
import sys
import tempfile
import urllib.parse
import warnings
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]


def write_version_xml(game: Path, version: str = "") -> None:
    """Write version.xml for the supported client, or for another game version."""
    supported = json.loads((REPO_ROOT / "client_manifest.json").read_text(encoding="utf-8"))
    (game / "version.xml").write_text(
        f"<version.xml><version> {version or supported['CLIENT_VERSION']} </version><meta>"
        f"<client>{supported['CLIENT_BUILD']}</client><realm>EU</realm></meta></version.xml>", encoding="utf-8")


def _newest_rust_source(exe_mtime: float) -> Path | None:
    rust_root = REPO_ROOT / "rust"
    candidates = [rust_root / "Cargo.toml"]
    crates_dir = rust_root / "crates"
    if crates_dir.is_dir():
        candidates.extend(crates_dir.rglob("*.rs"))
    newest_path: Path | None = None
    newest_mtime = exe_mtime + 1.0
    for src in candidates:
        try:
            mtime = src.stat().st_mtime
        except OSError:
            continue
        if mtime > newest_mtime:
            newest_mtime = mtime
            newest_path = src
    return newest_path


def find_wot_gim_exe() -> Path:
    candidates = [
        REPO_ROOT / "rust" / "target" / profile / "wot-gim.exe"
        for profile in ("release", "debug")
    ]
    existing = [p for p in candidates if p.is_file()]
    if not existing:
        raise FileNotFoundError("wot-gim.exe not built; run `cargo build --manifest-path rust/Cargo.toml --release`")
    chosen = max(existing, key=lambda p: (p.stat().st_mtime, 1 if p.parent.name == "release" else 0))
    newest_src = _newest_rust_source(chosen.stat().st_mtime)
    if newest_src is not None:
        msg = (
            f"wot-gim.exe ({chosen}) is older than Rust source {newest_src}; "
            "rebuild with dev_build(target='app') or cargo build --manifest-path rust/Cargo.toml --release"
        )
        if os.environ.get("WOT_GIM_STRICT_RUST_FRESH") == "1":
            raise RuntimeError(msg)
        warnings.warn(msg, RuntimeWarning, stacklevel=2)
    return chosen


class RustHostServer:
    """Manages an isolated `wot-gim.exe --headless --port 0` instance."""

    def __init__(
        self,
        config_path: str | Path,
        *,
        data_dir: str | Path | None = None,
        game_dir: str | Path | None = None,
        extra_env: dict[str, str] | None = None,
    ) -> None:
        self.config_path = str(config_path)
        self._own_tmp = None
        if data_dir is None:
            self._own_tmp = tempfile.TemporaryDirectory()
            self.data_dir = self._own_tmp.name
        else:
            self.data_dir = str(data_dir)
        self.game_dir = str(game_dir) if game_dir is not None else ""
        self.extra_env = dict(extra_env or {})
        self.proc: subprocess.Popen[str] | None = None
        self.port: int = 0
        self.token: str = ""

    def start(self) -> "RustHostServer":
        exe = find_wot_gim_exe()
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        env["WOT_GIM_DATA_DIR"] = self.data_dir
        # The host's caches and garage snapshot are under LOCALAPPDATA: a rescan or restart
        # in a test would delete the ones of the installed app.
        env["LOCALAPPDATA"] = self.data_dir
        env["WOT_GIM_PYTHON"] = sys.executable
        if self.game_dir:
            env["WOT_GAME_DIR"] = self.game_dir
        else:
            env.pop("WOT_GAME_DIR", None)
        env.update(self.extra_env)

        self.proc = subprocess.Popen(
            [str(exe), "--headless", "--port", "0", "--config", self.config_path],
            cwd=str(REPO_ROOT),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        assert self.proc.stdout is not None
        line = self.proc.stdout.readline().strip()
        if not line.startswith("http://127.0.0.1:"):
            err = self.proc.stderr.read() if self.proc.stderr else ""
            self.stop()
            raise RuntimeError(f"Rust host failed to start: {line!r} stderr={err!r}")
        parsed = urllib.parse.urlparse(line)
        self.port = int(parsed.port or 0)
        status, data, _ = self.request("GET", "/api/session")
        if status != 200 or not isinstance(data, dict) or not data.get("token"):
            self.stop()
            raise RuntimeError(f"Failed to acquire session token: {status} {data}")
        self.token = str(data["token"])
        return self

    def stop(self) -> None:
        if self.proc is not None:
            if self.proc.poll() is None:
                try:
                    self.request("POST", "/api/shutdown", body={}, auth=True)
                except Exception:
                    pass
                try:
                    self.proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    self.proc.wait(timeout=3)
            for pipe in (self.proc.stdout, self.proc.stderr):
                if pipe is not None:
                    try:
                        pipe.close()
                    except OSError:
                        pass
            self.proc = None
        if self._own_tmp is not None:
            self._own_tmp.cleanup()
            self._own_tmp = None

    def __enter__(self) -> "RustHostServer":
        return self.start()

    def __exit__(self, *args: Any) -> None:
        self.stop()

    def request(
        self,
        method: str,
        path: str,
        body: Any = None,
        *,
        auth: bool = False,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, Any, dict[str, str]]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        req_headers: dict[str, str] = dict(headers or {})
        raw_body: bytes | None = None
        if body is not None:
            if isinstance(body, (bytes, bytearray)):
                raw_body = bytes(body)
            elif isinstance(body, str):
                raw_body = body.encode("utf-8")
            else:
                raw_body = json.dumps(body).encode("utf-8")
                req_headers.setdefault("Content-Type", "application/json")
        if auth:
            req_headers["X-Session-Token"] = self.token
        try:
            conn.request(method, path, body=raw_body, headers=req_headers)
            resp = conn.getresponse()
            raw = resp.read()
            resp_headers = {k.lower(): v for k, v in resp.getheaders()}
            ctype = resp_headers.get("content-type", "")
            if "application/json" in ctype:
                try:
                    return resp.status, json.loads(raw.decode("utf-8")), resp_headers
                except ValueError:
                    return resp.status, raw, resp_headers
            return resp.status, raw, resp_headers
        finally:
            conn.close()
