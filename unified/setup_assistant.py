"""Setup Assistant: detect what this PC needs for upscaling and install only that.

assess() inspects the PC and the config and returns a checklist; run_action() performs one
install step ("tools", "openvino", "models" or "renderdoc") as a GUI job. Downloads are pinned by URL and
SHA-256 (tools) or by pip --require-hashes (OpenVINO); models come from setup_models.py.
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
from typing import Any, Callable, Dict, List, Optional


from textures.scripts import app_paths  # noqa: E402
from textures.scripts import hw_compute
from textures.scripts.build_mod import BuildCancelled  # noqa: E402
from textures.scripts.build_mod import DEFAULT_REALESRGAN, DEFAULT_TEXCONV  # noqa: E402
from frame_inspector import engine as frame_engine  # noqa: E402
from textures.scripts.ov_upscaler import OV_MODELS_DIR  # noqa: E402
from textures.scripts.wot_discovery import detect_client_paths, vram_streaming_profile  # noqa: E402

ProgressCb = Callable[[Dict[str, Any]], None]

# Official releases, pinned (identical to the copies the mod was developed with).
TEXCONV_URL = "https://github.com/microsoft/DirectXTex/releases/download/may2026/texconv.exe"
TEXCONV_SHA256 = "dcfdec10244e02cf5037fba089c55fb7e1326b1c8181742d77d15fa5cb5eef06"
REALESRGAN_ZIP_URL = ("https://github.com/xinntao/Real-ESRGAN/releases/download/v0.2.5.0/"
                      "realesrgan-ncnn-vulkan-20220424-windows.zip")
REALESRGAN_ZIP_SHA256 = "abc02804e17982a3be33675e4d471e91ea374e65b70167abc09e31acb412802d"
REALESRGAN_MEMBERS = ("realesrgan-ncnn-vulkan.exe", "vcomp140.dll", "models/realesrgan-x4plus.param")
TEMPLATE_PARAM = "realesrgan-x4plus.param"

OPENVINO_REQUIREMENTS = os.path.join(app_paths.APP_ROOT, "requirements-openvino.txt")
VCREDIST_URL = "https://aka.ms/vs/17/release/vc_redist.x64.exe"
WEBVIEW2_URL = "https://go.microsoft.com/fwlink/p/?LinkId=2124703"
MIN_FREE_BYTES = 20 * (1 << 30)
ACTIONS = ("tools", "openvino", "models", "renderdoc")

_ACTION_LOCK = threading.Lock()


# --- detection ------------------------------------------------------------------------------

def _gib(n: int) -> str:
    return f"{n / (1 << 30):.0f} GB"


def openvino_version() -> Optional[str]:
    if importlib.util.find_spec("openvino") is None:
        return None
    try:
        return importlib.metadata.version("openvino")
    except importlib.metadata.PackageNotFoundError:
        return "unknown"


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


def webview2_version() -> Optional[str]:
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


def cpu_name() -> str:
    name = _registry_value("HKEY_LOCAL_MACHINE", r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
                           "ProcessorNameString")
    return name.strip() if isinstance(name, str) else ""


def _realesrgan_dir() -> str:
    return os.path.dirname(DEFAULT_REALESRGAN)


def missing_tools() -> List[str]:
    models = os.path.join(_realesrgan_dir(), "models")
    wanted = [DEFAULT_TEXCONV, DEFAULT_REALESRGAN, os.path.join(_realesrgan_dir(), "vcomp140.dll"),
              os.path.join(models, TEMPLATE_PARAM)]
    return [path for path in wanted if not os.path.isfile(path)]


def _pair_missing(base: str, exts: tuple) -> bool:
    return not all(os.path.isfile(base + ext) and os.path.getsize(base + ext) > 0 for ext in exts)


def missing_models(cfg: Dict[str, Any], *, openvino: bool) -> Dict[str, List[str]]:
    """Fixed 3-model inventory needed by WOT G.I.M: {"ncnn": [...], "openvino": [...], "unmanaged": []}."""
    from textures.scripts import setup_models  # noqa: PLC0415

    del cfg
    ncnn_dir = os.path.join(_realesrgan_dir(), "models")
    out: Dict[str, List[str]] = {"ncnn": [], "openvino": [], "unmanaged": []}

    span = setup_models.SPAN_MODEL_NAME
    if _pair_missing(os.path.join(OV_MODELS_DIR, span), (".xml", ".bin")):
        out["openvino"].append(span)

    for model_name in (setup_models.BLENDED_NORMAL_MODEL, setup_models.SRVGG_MODEL_NAME):
        if _pair_missing(os.path.join(ncnn_dir, model_name), (".param", ".bin")):
            out["ncnn"].append(model_name)
        if openvino and _pair_missing(os.path.join(OV_MODELS_DIR, model_name), (".xml", ".bin")):
            out["openvino"].append(model_name)

    return out


def _item(item_id: str, title: str, state: str, detail: str, **extra: Any) -> Dict[str, Any]:
    """state: ok | action (recommended install) | optional | warning | info."""
    return {"id": item_id, "title": title, "state": state, "detail": detail, **extra}


def _shadow_support(game_dir: str) -> Optional[str]:
    """None when the shadow/EXE features support this client, else the reason they don't."""
    try:
        from shadows import build as shadows_build  # noqa: PLC0415

        shadows_build.check_client(Path(game_dir))
        return None
    except Exception as err:
        return str(err)


def assess(cfg: Dict[str, Any]) -> Dict[str, Any]:
    items: List[Dict[str, Any]] = []
    adapters = hw_compute.list_gpu_adapters()
    vendors = {adapter["vendor"] for adapter in adapters}
    cpu = cpu_name()
    intel_cpu = "intel" in cpu.lower()

    if adapters:
        gpu_text = ", ".join(f"{a['name']} ({_gib(a['vram_bytes'])})" for a in adapters)
        items.append(_item("gpu", "Graphics card", "ok", gpu_text))
    else:
        items.append(_item("gpu", "Graphics card", "warning",
                           "No graphics card was found. Upscaling will run on the CPU and be slow."))

    ov = openvino_version()
    openvino_helps = bool(vendors & {"AMD", "Intel"}) or intel_cpu
    reqs_present = os.path.isfile(OPENVINO_REQUIREMENTS)
    if ov:
        devices = hw_compute.detect_compute_devices().get("openvino_devices") or []
        detail = f"OpenVINO {ov}" + (f" · devices: {', '.join(devices)}" if devices else "")
        items.append(_item("openvino", "Faster upscaling (OpenVINO)", "ok", detail))
    else:
        users = [a["name"] for a in adapters if a["vendor"] in ("AMD", "Intel")]
        if intel_cpu:
            users.append("your Intel CPU/NPU")
        via = f" ({' and '.join(users)})" if users else ""
        detail = f"Needed for colour detail{via}. About 250 MB."
        items.append(_item("openvino", "Faster upscaling (OpenVINO)", "action", detail,
                           action="openvino" if reqs_present else None,
                           action_label="Install OpenVINO", blocked=None if reqs_present else
                           "This copy of the app has no OpenVINO file list (requirements-openvino.txt)."))
    if (ov or openvino_helps) and not vcredist_installed():
        items.append(_item("vcredist", "Microsoft Visual C++ runtime", "warning",
                           "OpenVINO needs the Visual C++ 2015-2022 x64 runtime, which isn't installed.",
                           link=VCREDIST_URL, link_label="Download from Microsoft"))

    tools_missing = missing_tools()
    if tools_missing:
        items.append(_item("tools", "Upscaler tools", "action",
                           "texconv and Real-ESRGAN are missing. About 46 MB from their GitHub pages.",
                           action="tools", action_label="Download tools"))
    else:
        items.append(_item("tools", "Upscaler tools", "ok", "texconv and Real-ESRGAN are installed."))

    needed = missing_models(cfg, openvino=bool(ov))
    wanted = needed["ncnn"] + needed["openvino"]
    if wanted:
        blocked = "Download the upscaler tools first." if tools_missing else None
        if needed["openvino"] and not ov:
            blocked = blocked or "Install OpenVINO first. The colour model runs on it."
        items.append(_item("models", "AI models", "action",
                           "Still to download from the model authors. About 70 to 200 MB.",
                           action="models", action_label="Download models", blocked=blocked))
    else:
        from textures.scripts import setup_models  # noqa: PLC0415

        detail = f"{setup_models.SPAN_MODEL_NAME} (colour), {setup_models.BLENDED_NORMAL_MODEL} (surface)"
        items.append(_item("models", "AI models", "ok", detail))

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
    if free is None:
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
              cancel_event: Optional[threading.Event]) -> None:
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


def _install_tools(emit: Callable[[str], None], cancel_event: Optional[threading.Event]) -> str:
    esr_dir = _realesrgan_dir()
    if not os.path.isfile(DEFAULT_TEXCONV):
        emit("Downloading texconv (Microsoft DirectXTex)")
        _download(TEXCONV_URL, TEXCONV_SHA256, DEFAULT_TEXCONV, emit, cancel_event)
    if any(not os.path.isfile(os.path.join(esr_dir, member)) for member in REALESRGAN_MEMBERS):
        emit("Downloading Real-ESRGAN ncnn-vulkan")
        with tempfile.TemporaryDirectory(prefix="wotgim-esr-") as tmp:
            archive = os.path.join(tmp, "realesrgan.zip")
            _download(REALESRGAN_ZIP_URL, REALESRGAN_ZIP_SHA256, archive, emit, cancel_event)
            with zipfile.ZipFile(archive) as zf:
                names = {name.replace("\\", "/").lstrip("/"): name for name in zf.namelist()}
                for member in REALESRGAN_MEMBERS:
                    source = names.get(member)
                    if source is None:
                        raise RuntimeError(f"The Real-ESRGAN download has no {member}. Try again later.")
                    target = os.path.join(esr_dir, *member.split("/"))
                    os.makedirs(os.path.dirname(target), exist_ok=True)
                    with zf.open(source) as src, open(target + ".tmp", "wb") as dst:
                        shutil.copyfileobj(src, dst)
                    os.replace(target + ".tmp", target)
    return "Upscaler tools installed"


def _install_renderdoc(emit: Callable[[str], None], cancel_event: Optional[threading.Event]) -> str:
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


def _install_openvino(emit: Callable[[str], None], cancel_event: Optional[threading.Event]) -> str:
    if not os.path.isfile(OPENVINO_REQUIREMENTS):
        raise RuntimeError("This copy of the app has no OpenVINO file list (requirements-openvino.txt).")
    python = sys.executable
    if os.path.basename(python).lower() == "pythonw.exe":
        console = os.path.join(os.path.dirname(python), "python.exe")
        python = console if os.path.isfile(console) else python
    cmd = [python, "-m", "pip", "install", "--disable-pip-version-check", "--no-input", "--require-hashes",
           "--only-binary=:all:", "--no-deps", "-r", OPENVINO_REQUIREMENTS]
    emit("Installing OpenVINO with pip (hash-verified)")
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
        raise RuntimeError(f"The OpenVINO install did not finish (pip exited with code {proc.returncode}).")
    importlib.invalidate_caches()
    clear_probe = getattr(hw_compute, "clear_compute_probe_cache", None)
    if clear_probe is not None:
        clear_probe()
    else:
        cached = getattr(hw_compute, "_detect_compute_devices_cached", None)
        if cached is not None and hasattr(cached, "cache_clear"):
            cached.cache_clear()
    return "OpenVINO installed. Restart the app to use it for upscaling."


def _install_models(cfg: Dict[str, Any], emit: Callable[[str], None],
                    cancel_event: Optional[threading.Event]) -> str:
    from textures.scripts import setup_models  # noqa: PLC0415

    if missing_tools():
        raise RuntimeError("Download the upscaler tools first.")
    ov = openvino_version() is not None
    needed = missing_models(cfg, openvino=ov)
    ncnn_dir = Path(_realesrgan_dir()) / "models"
    sink = _LineForwarder(emit)
    with contextlib.redirect_stdout(sink):
        preconverted = [m for m in needed["ncnn"] if m in setup_models.PRECONVERTED_MODELS]
        if preconverted:
            setup_models.install_preconverted_models(ncnn_dir, names=preconverted)
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("Cancelled")
        if setup_models.BLENDED_NORMAL_MODEL in needed["ncnn"]:
            setup_models.install_normal_models(ncnn_dir)
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("Cancelled")
        if needed["openvino"] or (ov and missing_models(cfg, openvino=True)["openvino"]):
            if not ov:
                raise RuntimeError("Install OpenVINO first.")
            setup_models.install_openvino_models(ncnn_dir, Path(OV_MODELS_DIR))
        if ov:
            setup_models.export_onnx_models(Path(OV_MODELS_DIR))  # no-op without the optional `onnx` package
    sink.flush()
    left = missing_models(cfg, openvino=ov)
    if left["ncnn"] or left["openvino"]:
        raise RuntimeError(f"Some AI models are still missing after the download: {', '.join(left['ncnn'] + left['openvino'])}")
    return "AI models ready"


def run_action(action: str, cfg: Dict[str, Any], progress_cb: Optional[ProgressCb] = None,
               cancel_event: Optional[threading.Event] = None) -> Dict[str, Any]:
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
        elif action == "openvino":
            message = _install_openvino(emit, cancel_event)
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
