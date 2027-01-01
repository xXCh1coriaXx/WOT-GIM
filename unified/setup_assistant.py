"""Setup Assistant: detect what this PC needs for upscaling and install only that.

assess() inspects the PC and the config and returns a checklist; run_action() performs one
install step ("tools", "directml", "models" or "renderdoc") as a GUI job. Downloads are pinned by URL and
SHA-256 (tools) or by pip --require-hashes (DirectML); models come from setup_models.py.
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib
import importlib.metadata
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.request
import zipfile
from pathlib import Path
from typing import Any, Callable


from textures.scripts import app_paths  # noqa: E402
from textures.scripts import hw_compute
from textures.scripts.build_mod import BuildCancelled  # noqa: E402
from textures.scripts.build_mod import DEFAULT_TEXCONV  # noqa: E402
from frame_inspector import engine as frame_engine  # noqa: E402
from textures.scripts.dml_upscaler import ONNX_MODELS_DIR  # noqa: E402
from textures.scripts.wot_discovery import detect_client_paths, vram_streaming_profile  # noqa: E402

ProgressCb = Callable[[dict[str, Any]], None]

# Official releases, pinned (identical to the copies the mod was developed with).
TEXCONV_URL = "https://github.com/microsoft/DirectXTex/releases/download/may2026/texconv.exe"
TEXCONV_SHA256 = "dcfdec10244e02cf5037fba089c55fb7e1326b1c8181742d77d15fa5cb5eef06"
DIRECTML_REQUIREMENTS = os.path.join(app_paths.APP_ROOT, "requirements-directml.txt")
VCREDIST_URL = "https://aka.ms/vs/17/release/vc_redist.x64.exe"
WEBVIEW2_URL = "https://go.microsoft.com/fwlink/p/?LinkId=2124703"
MIN_FREE_BYTES = 20 * (1 << 30)
ACTIONS = ("tools", "directml", "models", "renderdoc")

_ACTION_LOCK = threading.Lock()


# --- detection ------------------------------------------------------------------------------

def _gib(n: int) -> str:
    return f"{n / (1 << 30):.0f} GB"


def directml_version() -> str | None:
    try:
        version = importlib.metadata.version("onnxruntime-directml")
        importlib.metadata.version("onnx")
        return version
    except importlib.metadata.PackageNotFoundError:
        return None


def _registry_value(hive_name: str, path: str, name: str) -> Any:
    if sys.platform != "win32":
        return None
    import winreg  # noqa: PLC0415

    hive = getattr(winreg, hive_name)
    try:
        with winreg.OpenKey(hive, path) as key:
            return winreg.QueryValueEx(key, name)[0]
    except OSError:
        return None


def webview2_version() -> str | None:
    client = r"Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
    for hive, prefix in (("HKEY_LOCAL_MACHINE", r"SOFTWARE\WOW6432Node"), ("HKEY_LOCAL_MACHINE", "SOFTWARE"),
                         ("HKEY_CURRENT_USER", "Software")):
        version = _registry_value(hive, f"{prefix}\\{client}", "pv")
        if isinstance(version, str) and version and version != "0.0.0.0":
            return version
    return None


def vcredist_installed() -> bool:
    for path in (r"SOFTWARE\Microsoft\VisualStudio\14.0\VC\Runtimes\x64",
                 r"SOFTWARE\WOW6432Node\Microsoft\VisualStudio\14.0\VC\Runtimes\x64"):
        if _registry_value("HKEY_LOCAL_MACHINE", path, "Installed") == 1:
            return True
    system_root = os.environ.get("SystemRoot", r"C:\Windows")
    return os.path.isfile(os.path.join(system_root, "System32", "msvcp140.dll"))


def missing_tools() -> list[str]:
    return [] if os.path.isfile(DEFAULT_TEXCONV) else [DEFAULT_TEXCONV]


def missing_models(cfg):
    from textures.scripts.setup_models import MODELS, SPAN_MODEL_NAME

    mode = cfg.get("upscale_mode")
    if mode == "fast":
        return []
    required = (SPAN_MODEL_NAME,) if mode == "light" else MODELS
    installed = {p.stem for p in Path(ONNX_MODELS_DIR).glob("*.onnx") if p.is_file() and p.stat().st_size}
    return [name for name in required if name not in installed]


def _item(item_id: str, title: str, state: str, detail: str, **extra: Any) -> dict[str, Any]:
    """state: ok | action (recommended install) | optional | warning | info."""
    return {"id": item_id, "title": title, "state": state, "detail": detail, **extra}


def _shadow_support(game_dir: str) -> str | None:
    """None when the shadow/EXE features support this client, else the reason they don't."""
    try:
        from shadows import build as shadows_build  # noqa: PLC0415

        shadows_build.check_client(Path(game_dir))
        return None
    except Exception as err:
        return str(err)


def _upscaling_items(cfg: dict[str, Any], fast: bool) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    tools = missing_tools()
    items.append(_item("tools", "Texture converter", "action" if tools else "ok",
                       "Download texconv from Microsoft." if tools else "texconv is installed.",
                       action="tools" if tools else None, action_label="Download tools"))
    if fast:
        for key, title in (("directml", "AI upscaling"), ("models", "AI models")):
            items.append(_item(key, title, "optional", "Fast mode needs no AI downloads."))
    else:
        version = directml_version()
        blocked = None if os.path.isfile(DIRECTML_REQUIREMENTS) else "Missing requirements-directml.txt."
        items.append(_item("directml", "AI upscaling", "ok" if version else "action",
                           f"DirectML {version}" if version else "Install support for graphics card and CPU upscaling.",
                           action=None if version else "directml", action_label="Install DirectML", blocked=blocked if not version else None))
        if not vcredist_installed():
            items.append(_item("vcredist", "Microsoft Visual C++ runtime", "warning",
                               "DirectML and ONNX Runtime need Visual C++ 2015-2022 x64.",
                               link=VCREDIST_URL, link_label="Download from Microsoft"))
        needed = missing_models(cfg)
        blocked = "Download the texture converter first." if tools else "Install DirectML first." if not version else None
        items.append(_item("models", "AI models", "action" if needed else "ok",
                           ", ".join(needed) if needed else "All required models are installed.",
                           action="models" if needed else None, action_label="Download models", blocked=blocked if needed else None))
    return items


def assess(cfg: dict[str, Any]) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    adapters = hw_compute.list_gpu_adapters()
    fast = cfg.get("upscale_mode") == "fast"
    if adapters:
        gpu_text = ", ".join(f"{a['name']} ({_gib(a['vram_bytes'])})" for a in adapters)
        items.append(_item("gpu", "Graphics card", "ok", gpu_text))
    elif not fast and not app_paths.is_lite():
        items.append(_item("gpu", "Graphics card", "warning",
                           "No graphics card was found. Upscaling will run on the CPU and be slow."))

    lite = app_paths.is_lite()
    if not lite:
        items += _upscaling_items(cfg, fast)

    if frame_engine.ready():
        items.append(_item("renderdoc", "Frame Inspector (RenderDoc)", "ok", "Ready to save frames."))
    else:
        items.append(_item("renderdoc", "Frame Inspector (RenderDoc)", "optional",
                           "Only needed to save frames with F10. A free tool from renderdoc.org, 97 MB "
                           "(204 MB once installed).", action="renderdoc", action_label="Download RenderDoc"))

    webview = webview2_version()
    if webview:
        items.append(_item("webview2", "Desktop window (WebView2)", "ok", f"Microsoft Edge WebView2 {webview}"))
    else:
        items.append(_item("webview2", "Desktop window (WebView2)", "warning",
                           "WebView2 isn't installed, so the app opens in your browser instead.",
                           link=WEBVIEW2_URL, link_label="Get WebView2"))

    game_dir = str(cfg.get("game_dir") or "")
    client = detect_client_paths(game_dir) if game_dir else {"valid": False}
    if client.get("valid"):
        items.append(_item("game", "World of Tanks", "ok", f"{client.get('version') or '?'} at {game_dir}"))
        reason = _shadow_support(game_dir)
        if reason is None:
            items.append(_item("shadows", "Graphics patch", "ok", "Works with this game version."))
        else:
            items.append(_item("shadows", "Graphics patch", "info",
                               f"Not available for this game version until the mod is updated for it ({reason})."))
    else:
        items.append(_item("game", "World of Tanks", "warning",
                           f"World of Tanks isn't at {game_dir or '(no folder set)'}. Choose the game folder.",
                           action="set-game-dir", action_label="Set game folder"))

    vram = max((a["vram_bytes"] for a in adapters), default=0)
    profile = vram_streaming_profile(vram or None)
    current = str(cfg.get("profile") or "stock")
    note = f"{_gib(vram)} video memory → {profile} profile" if vram else \
        f"Video memory unknown → {profile} profile"
    if current != profile:
        note += f" (your setting: {current})"
    items.append(_item("vram", "Video memory", "info", note + "."))

    cache_dir = app_paths.resolve_storage_paths(cfg)["cache_dir"]
    free = None
    try:
        probe_dir = cache_dir
        while probe_dir and not os.path.exists(probe_dir):
            parent = os.path.dirname(probe_dir)
            if parent == probe_dir:
                break
            probe_dir = parent
        if probe_dir and os.path.exists(probe_dir):
            free = shutil.disk_usage(probe_dir).free
    except OSError:
        free = None
    if lite:
        pass  # nothing large is kept
    elif free is None:
        items.append(_item("disk", "Disk space", "warning", "Couldn't read the free space where finished upscales are kept."))
    elif free < MIN_FREE_BYTES:
        items.append(_item("disk", "Disk space", "warning",
                           f"Only {_gib(free)} free where finished upscales are kept. They can grow past 10 GB."))
    else:
        items.append(_item("disk", "Disk space", "ok", f"{_gib(free)} free at {cache_dir}."))

    pending = [i["id"] for i in items if i["state"] == "action" and i.get("action") in ACTIONS and not i.get("blocked")]
    return {"items": items, "pending": pending, "data_dir": app_paths.DATA_ROOT,
            "gpus": [{"name": a["name"], "vram_bytes": a["vram_bytes"]} for a in adapters],
            "streaming_profile": profile,
            "installed": app_paths.is_installed(), "version": app_paths.app_version()}


# --- actions --------------------------------------------------------------------------------

class _LineForwarder:
    """File-like sink that turns printed lines into job progress messages."""

    def __init__(self, emit: Callable[[str], None]) -> None:
        self._emit = emit
        self._buf = ""

    def write(self, text: str) -> int:
        self._buf += text
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            if line.strip():
                self._emit(line.strip())
        return len(text)

    def flush(self) -> None:
        if self._buf.strip():
            self._emit(self._buf.strip())
        self._buf = ""


def _download(url: str, sha256: str, dest: str, emit: Callable[[str], None],
              cancel_event: threading.Event | None) -> None:
    """Stream url to dest, verifying SHA-256 before the file appears at dest."""
    if cancel_event is not None and cancel_event.is_set():
        raise BuildCancelled("Cancelled")
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    request = urllib.request.Request(url, headers={"User-Agent": "WOT-GIM-Setup/1.0"})
    digest = hashlib.sha256()
    fd, tmp = tempfile.mkstemp(prefix=".dl-", dir=os.path.dirname(dest))
    try:
        with os.fdopen(fd, "wb") as out, urllib.request.urlopen(request, timeout=60) as resp:
            total = int(resp.headers.get("Content-Length") or 0)
            done = 0
            last_pct = -10
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    raise BuildCancelled("Cancelled")
                chunk = resp.read(1 << 20)
                if not chunk:
                    break
                out.write(chunk)
                digest.update(chunk)
                done += len(chunk)
                pct = int(done * 100 / total) if total else 0
                if pct >= last_pct + 10:
                    last_pct = pct
                    emit(f"{os.path.basename(dest)}: {done >> 20} MB" + (f" of {total >> 20} MB" if total else ""))
        if digest.hexdigest() != sha256:
            raise RuntimeError(f"Checksum mismatch: the download from {url} was thrown away. Try again.")
        if cancel_event is not None and cancel_event.is_set():
            raise BuildCancelled("Cancelled")
        os.replace(tmp, dest)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def _install_tools(emit: Callable[[str], None], cancel_event: threading.Event | None) -> str:
    if not os.path.isfile(DEFAULT_TEXCONV):
        emit("Downloading texconv (Microsoft DirectXTex)")
        _download(TEXCONV_URL, TEXCONV_SHA256, DEFAULT_TEXCONV, emit, cancel_event)
    return "Texture converter installed."


def _install_renderdoc(emit: Callable[[str], None], cancel_event: threading.Event | None) -> str:
    target = str(frame_engine.TOOL_DIR)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    emit("Downloading RenderDoc")
    # Unpacked next to the target, then renamed: a half-finished copy never looks installed.
    with tempfile.TemporaryDirectory(prefix=".renderdoc-", dir=os.path.dirname(target)) as tmp:
        archive = os.path.join(tmp, "RenderDoc.zip")
        _download(frame_engine.URL, frame_engine.SHA256, archive, emit, cancel_event)
        unpacked = os.path.join(tmp, "unpacked")
        with zipfile.ZipFile(archive) as zf:
            zf.extractall(unpacked)
        top = os.listdir(unpacked)
        source = os.path.join(unpacked, top[0]) if len(top) == 1 else unpacked
        for required in (frame_engine.APP.name, frame_engine.DLL.name):
            if not os.path.isfile(os.path.join(source, required)):
                raise RuntimeError(f"The RenderDoc download has no {required}. Try again later.")
        if not os.path.isdir(target):
            os.rename(source, target)
        else:
            backup_dir = tempfile.mkdtemp(prefix=".renderdoc-backup-", dir=os.path.dirname(target))
            backup = os.path.join(backup_dir, "old")
            try:
                os.rename(target, backup)
                try:
                    os.rename(source, target)
                except OSError:
                    try:
                        os.rename(backup, target)
                    except OSError as error:
                        raise RuntimeError(f"RenderDoc could not be restored. Its previous files are in {backup}") from error
                    raise
                else:
                    shutil.rmtree(backup)
            finally:
                if not os.path.exists(backup):
                    os.rmdir(backup_dir)
    return "RenderDoc installed"


def _install_directml(emit: Callable[[str], None], cancel_event: threading.Event | None) -> str:
    if not os.path.isfile(DIRECTML_REQUIREMENTS):
        raise RuntimeError("This copy of the app has no DirectML file list (requirements-directml.txt).")
    try:
        importlib.metadata.version("onnxruntime")
    except importlib.metadata.PackageNotFoundError:
        pass
    else:
        raise RuntimeError("Remove the plain onnxruntime package before installing DirectML.")
    python = sys.executable
    if os.path.basename(python).lower() == "pythonw.exe":
        console = os.path.join(os.path.dirname(python), "python.exe")
        python = console if os.path.isfile(console) else python
    cmd = [python, "-m", "pip", "install", "--disable-pip-version-check", "--no-input", "--require-hashes",
           "--only-binary=:all:", "--no-deps", "-r", DIRECTML_REQUIREMENTS]
    emit("Installing DirectML with pip (hash-verified)")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            encoding="utf-8", errors="replace", creationflags=flags)
    assert proc.stdout is not None
    for line in proc.stdout:
        if cancel_event is not None and cancel_event.is_set():
            proc.kill()
            proc.wait()
            raise BuildCancelled("Cancelled")
        if line.strip():
            emit(line.strip()[:300])
    if proc.wait() != 0:
        raise RuntimeError(f"The DirectML install did not finish (pip exited with code {proc.returncode}).")
    importlib.invalidate_caches()
    return "DirectML installed."


def _install_models(cfg, emit, cancel_event):
    from textures.scripts import setup_models

    needed = missing_models(cfg)
    if needed and (missing_tools() or not directml_version()):
        raise RuntimeError("Install the texture converter and DirectML first.")
    with contextlib.redirect_stdout(_LineForwarder(emit)):
        for name in needed:
            if cancel_event is not None and cancel_event.is_set():
                raise BuildCancelled("Cancelled")
            emit(f"Downloading {name}")
            setup_models.install_onnx_models(ONNX_MODELS_DIR, models=[name])
    if missing_models(cfg):
        raise RuntimeError("Some AI models are still missing.")
    return "AI models installed."


def run_action(action: str, cfg: dict[str, Any], progress_cb: ProgressCb | None = None,
               cancel_event: threading.Event | None = None) -> dict[str, Any]:
    if action not in ACTIONS:
        raise ValueError(f"Unknown setup action: {action}")

    # Captured before any redirect_stdout below, so forwarded lines are not printed back into it.
    log_stream = sys.stdout

    def emit(message: str) -> None:
        if log_stream is not None:
            print(f"[SETUP] {message}", file=log_stream)
        if progress_cb is not None:
            progress_cb({"phase": f"setup:{action}", "current": 0, "total": 1, "message": message})

    if not _ACTION_LOCK.acquire(blocking=False):
        raise RuntimeError("Another setup step is running")
    try:
        if action == "tools":
            message = _install_tools(emit, cancel_event)
        elif action == "directml":
            message = _install_directml(emit, cancel_event)
        elif action == "renderdoc":
            message = _install_renderdoc(emit, cancel_event)
        else:
            message = _install_models(cfg, emit, cancel_event)
    finally:
        _ACTION_LOCK.release()
    emit(message)
    if progress_cb is not None:
        progress_cb({"phase": f"setup:{action}", "current": 1, "total": 1, "message": message})
    return {"ok": True, "message": message}
