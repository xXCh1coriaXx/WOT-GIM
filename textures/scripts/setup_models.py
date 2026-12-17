#!/usr/bin/env python3
"""
setup_models.py - Installer, pure-Python PyTorch->NCNN converter, smoke-tester,
and crop-comparison benchmark for World of Tanks 4K texture upscaling models.

Installs into tools/realesrgan/models/:
  Albedo / Mask pre-converted NCNN models:
    - ultrasharp-4x
    - remacri-4x
    - 4xNomos8kSC
    - 4x_NMKD-Siax_200k
    - 4xLSDIRCompactC3

  Tangent-Space Normal Map (.pth -> NCNN FP16 .bin + .param, zero PyTorch dep):
    - 4x-Normal-RG0-BC1
    - 4x-Normal-RG0
    - 4x-Normal-RG0-DXT5nm (50/50 float32 weight-space blend of BC1 + RG0)

  DirectML: --onnx re-exports the OpenVINO IR as dynamic-shape FP32 ONNX into tools/onnx_models/.
"""

from __future__ import annotations

import argparse
import collections
import io
import os
import pickle
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np
from PIL import Image

_script_path = Path(__file__).resolve()
REPO_ROOT = (
    _script_path.parents[2]
    if len(_script_path.parents) > 2
    and ((_script_path.parents[2] / "cache_upscaled").exists() or (_script_path.parents[2] / "textures" / "scripts").exists())
    else _script_path.parents[1]
)
DEFAULT_MODELS_DIR = REPO_ROOT / "tools" / "realesrgan" / "models"
DEFAULT_OV_MODELS_DIR = REPO_ROOT / "tools" / "openvino_models"
DEFAULT_REALESRGAN = REPO_ROOT / "tools" / "realesrgan" / "realesrgan-ncnn-vulkan.exe"
DEFAULT_INPUT_IMG = REPO_ROOT / "tools" / "realesrgan" / "input.jpg"
TEMPLATE_PARAM_NAME = "realesrgan-x4plus.param"

SPAN_MODEL_NAME = "4x-PBRify_UpscalerSPANV4"
SPAN_PTH_URLS: Tuple[str, ...] = (
    "https://huggingface.co/alexgenovese/upscalers/resolve/main/4x-PBRify_UpscalerSPANV4.pth",
    "https://github.com/Kim2091/PBRify_Remix/raw/main/Extras/Old_Models/4x-PBRify_UpscalerSPANV4.pth",
)
SRVGG_MODEL_NAME = "4xLSDIRCompactC3"

NCNN_FP16_TAG = b"\x47\x6b\x30\x01"  # 0x01306B47 little-endian FP16 weight block tag
EXPECTED_RRDB_CONVS = 351
EXPECTED_RRDB_KEYS = 702
EXPECTED_RRDB_BIN_SIZE = 33_424_520
EXPECTED_NORMAL_PTH_SIZE = 66_961_958

PRECONVERTED_MODELS: Dict[str, str] = {
    SRVGG_MODEL_NAME: "https://raw.githubusercontent.com/upscayl/custom-models/main/models/",
}

NORMAL_PTH_SOURCES: Dict[str, Tuple[str, int]] = {
    "4x-Normal-RG0-BC1": (
        "https://raw.githubusercontent.com/RunDevelopment/ESRGAN-models/main/normals/4x-Normal-RG0-BC1.pth",
        EXPECTED_NORMAL_PTH_SIZE,
    ),
    "4x-Normal-RG0": (
        "https://raw.githubusercontent.com/RunDevelopment/ESRGAN-models/main/normals/4x-Normal-RG0.pth",
        EXPECTED_NORMAL_PTH_SIZE,
    ),
}

BLENDED_NORMAL_MODEL = "4x-Normal-RG0-DXT5nm"

ALL_NEW_MODELS: List[str] = [SRVGG_MODEL_NAME, BLENDED_NORMAL_MODEL]


# ==============================================================================
# Pure-Python Legacy PyTorch .pth -> NCNN .bin/.param Converter
# ==============================================================================

class _StubStorage:
    """Placeholder for serialized PyTorch storage metadata inside pickle stream."""

    def __init__(self, dtype_name: str, key: str, location: str, numel: int) -> None:
        self.dtype_name = dtype_name
        self.key = key
        self.location = location
        self.numel = int(numel)


class _TensorRef:
    """Placeholder for serialized PyTorch tensor metadata referencing a storage."""

    def __init__(self, storage: _StubStorage, offset: int, size: Tuple[int, ...], stride: Tuple[int, ...]) -> None:
        self.storage = storage
        self.offset = int(offset)
        self.size = tuple(int(s) for s in size)
        self.stride = tuple(int(s) for s in stride)


def _stub_rebuild_tensor_v2(
    storage: _StubStorage,
    storage_offset: int,
    size: Sequence[int],
    stride: Sequence[int],
    requires_grad: bool,
    backward_hooks: object,
) -> _TensorRef:
    return _TensorRef(storage, storage_offset, tuple(size), tuple(stride))


def _stub_rebuild_tensor(
    storage: _StubStorage,
    storage_offset: int,
    size: Sequence[int],
    stride: Sequence[int],
) -> _TensorRef:
    return _TensorRef(storage, storage_offset, tuple(size), tuple(stride))


class _LegacyTorchUnpickler(pickle.Unpickler):
    """Custom Unpickler that parses legacy PyTorch state_dict without importing torch."""

    def find_class(self, module: str, name: str) -> object:
        if module == "torch._utils" and name == "_rebuild_tensor_v2":
            return _stub_rebuild_tensor_v2
        if module == "torch._utils" and name == "_rebuild_tensor":
            return _stub_rebuild_tensor
        if module == "torch" and name.endswith("Storage"):
            return name
        return super().find_class(module, name)

    def persistent_load(self, saved_id: object) -> _StubStorage:
        if not isinstance(saved_id, tuple) or len(saved_id) < 5 or saved_id[0] != "storage":
            raise ValueError(f"Unsupported persistent_load record in .pth: {saved_id!r}")
        _, dtype_name, key, location, numel = saved_id[:5]
        return _StubStorage(str(dtype_name), str(key), str(location), int(numel))


def load_legacy_pth_state_dict(pth_bytes: bytes) -> "collections.OrderedDict[str, np.ndarray]":
    """Parses a legacy non-zip PyTorch .pth file into an OrderedDict of float32 numpy arrays."""
    f = io.BytesIO(pth_bytes)
    _magic = pickle.load(f)
    _proto = pickle.load(f)
    _sys_info = pickle.load(f)

    state_dict_refs = _LegacyTorchUnpickler(f).load()
    if not isinstance(state_dict_refs, dict):
        raise ValueError(f"Expected dict/OrderedDict state_dict, got {type(state_dict_refs)}")

    storage_keys = pickle.load(f)
    if not isinstance(storage_keys, list):
        raise ValueError(f"Expected storage_keys list, got {type(storage_keys)}")

    storages: Dict[str, np.ndarray] = {}
    for key in storage_keys:
        hdr = f.read(8)
        if len(hdr) != 8:
            raise EOFError(f"Truncated storage header for key {key}")
        num_elements = struct.unpack("<Q", hdr)[0]
        byte_len = num_elements * 4
        raw = f.read(byte_len)
        if len(raw) != byte_len:
            raise EOFError(f"Truncated storage payload for key {key}: got {len(raw)}, expected {byte_len}")
        storages[str(key)] = np.frombuffer(raw, dtype="<f4").copy()

    trailing = f.read()
    if trailing:
        raise ValueError(f"Unexpected {len(trailing)} trailing bytes after .pth storage blocks")

    arrays: "collections.OrderedDict[str, np.ndarray]" = collections.OrderedDict()
    for name, ref in state_dict_refs.items():
        if not isinstance(ref, _TensorRef):
            raise ValueError(f"Unexpected entry {name!r} type {type(ref)} in state_dict")
        if ref.storage.dtype_name != "FloatStorage":
            raise ValueError(f"Unsupported storage dtype {ref.storage.dtype_name!r} for {name!r}")
        buf = storages[ref.storage.key]
        numel = int(np.prod(ref.size)) if ref.size else 1
        arr = buf[ref.offset : ref.offset + numel]
        if len(arr) != numel:
            raise ValueError(f"Storage slice mismatch for {name!r}: {len(arr)} vs {numel}")
        arrays[name] = np.ascontiguousarray(arr.reshape(ref.size), dtype=np.float32)

    return arrays


def parse_ncnn_conv_specs(param_path: Path) -> List[Tuple[str, int, int]]:
    """Extracts (layer_name, num_output, weight_data_size) for every Convolution in a .param file."""
    specs: List[Tuple[str, int, int]] = []
    with open(param_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line.startswith("Convolution "):
                continue
            tokens = line.split()
            kv = dict(tok.split("=", 1) for tok in tokens[4:] if "=" in tok)
            specs.append((tokens[1], int(kv["0"]), int(kv["6"])))
    return specs


def extract_conv_pairs(
    state_dict: "collections.OrderedDict[str, np.ndarray]",
    conv_specs: List[Tuple[str, int, int]],
) -> List[Tuple[np.ndarray, np.ndarray]]:
    """Validates and pairs 702 state_dict entries into 351 (weight, bias) float32 tuples."""
    keys = list(state_dict.keys())
    if len(keys) != len(conv_specs) * 2:
        raise ValueError(f"Expected {len(conv_specs) * 2} keys in state_dict, found {len(keys)}")

    pairs: List[Tuple[np.ndarray, np.ndarray]] = []
    for idx, (layer_name, n_out, w_elems) in enumerate(conv_specs):
        w_key = keys[2 * idx]
        b_key = keys[2 * idx + 1]
        if not w_key.endswith(".weight") or not b_key.endswith(".bias"):
            raise ValueError(f"Unexpected key pair at conv #{idx} ({layer_name}): {w_key}, {b_key}")
        w = state_dict[w_key]
        b = state_dict[b_key]
        if w.size != w_elems or b.size != n_out or w.shape[0] != n_out:
            raise ValueError(
                f"Shape mismatch at conv #{idx} ({layer_name}): "
                f"weight={w.shape} (expected {w_elems}), bias={b.shape} (expected {n_out})"
            )
        pairs.append((w, b))
    return pairs


def write_ncnn_fp16_bin(
    pairs: List[Tuple[np.ndarray, np.ndarray]],
    out_bin_path: Path,
) -> int:
    """Writes NCNN FP16 .bin file from (weight, bias) float32 pairs and returns bytes written."""
    tmp_path = out_bin_path.with_suffix(".bin.tmp")
    total_bytes = 0
    with open(tmp_path, "wb") as f:
        for w, b in pairs:
            chunk_w = np.ascontiguousarray(w, dtype="<f2").tobytes()
            chunk_b = np.ascontiguousarray(b, dtype="<f4").tobytes()
            f.write(NCNN_FP16_TAG)
            f.write(chunk_w)
            f.write(chunk_b)
            total_bytes += 4 + len(chunk_w) + len(chunk_b)
    if total_bytes != EXPECTED_RRDB_BIN_SIZE:
        tmp_path.unlink(missing_ok=True)
        raise ValueError(f"Generated {out_bin_path.name} size {total_bytes} != {EXPECTED_RRDB_BIN_SIZE}")
    os.replace(tmp_path, out_bin_path)
    return total_bytes


# ==============================================================================
# Download & Installation
# ==============================================================================

def download_bytes(url: str, expected_size: Optional[int] = None, timeout: int = 60) -> bytes:
    """Downloads a URL into memory with optional exact byte-length verification."""
    req = urllib.request.Request(url, headers={"User-Agent": "WoT-4K-ModelSetup/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        if resp.status != 200:
            raise RuntimeError(f"HTTP {resp.status} downloading {url}")
        data = resp.read()
    if expected_size is not None and len(data) != expected_size:
        raise ValueError(f"Downloaded {url}: got {len(data)} bytes, expected {expected_size}")
    return data


def download_file_if_needed(url: str, dest: Path, force: bool = False) -> bool:
    """Downloads url to dest atomically if missing/empty or force=True. Returns True if downloaded."""
    if not force and dest.is_file() and dest.stat().st_size > 0:
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    data = download_bytes(url)
    if not data:
        raise ValueError(f"Downloaded empty file from {url}")
    tmp_path = dest.with_suffix(dest.suffix + ".tmp")
    with open(tmp_path, "wb") as f:
        f.write(data)
    os.replace(tmp_path, dest)
    return True


def install_preconverted_models(models_dir: Path, force: bool = False,
                                names: Optional[Sequence[str]] = None) -> None:
    """Downloads pre-converted NCNN .param and .bin files for Albedo/Mask models (all, or just names)."""
    print("[1/3] Installing pre-converted NCNN models...")
    wanted = PRECONVERTED_MODELS if names is None else {n: PRECONVERTED_MODELS[n] for n in names}
    for name, base_url in wanted.items():
        param_path = models_dir / f"{name}.param"
        bin_path = models_dir / f"{name}.bin"
        got_p = download_file_if_needed(base_url + f"{name}.param", param_path, force=force)
        got_b = download_file_if_needed(base_url + f"{name}.bin", bin_path, force=force)
        status = "downloaded" if (got_p or got_b) else "cached"
        print(
            f"  [OK] {name:<22} ({status}) "
            f"param={param_path.stat().st_size:,}B bin={bin_path.stat().st_size:,}B"
        )


def install_normal_models(models_dir: Path, force: bool = False) -> None:
    """Downloads .pth normal-map models in memory and writes the 50/50 DXT5nm NCNN FP16 blend."""
    print("[2/3] Installing & converting normal-map RRDB model (pure Python)...")
    template_param = models_dir / TEMPLATE_PARAM_NAME
    if not template_param.is_file():
        raise FileNotFoundError(f"Missing template param file: {template_param}")

    blend_param = models_dir / f"{BLENDED_NORMAL_MODEL}.param"
    blend_bin = models_dir / f"{BLENDED_NORMAL_MODEL}.bin"
    # Clean up any leftover intermediate BC1 / RG0 files from older setups.
    for old_name in NORMAL_PTH_SOURCES:
        for ext in (".param", ".bin"):
            (models_dir / f"{old_name}{ext}").unlink(missing_ok=True)

    if (
        not force
        and blend_param.is_file()
        and blend_bin.is_file()
        and blend_bin.stat().st_size == EXPECTED_RRDB_BIN_SIZE
    ):
        print(
            f"  [OK] {BLENDED_NORMAL_MODEL:<22} (cached) "
            f"param={blend_param.stat().st_size:,}B bin={blend_bin.stat().st_size:,}B"
        )
        return

    conv_specs = parse_ncnn_conv_specs(template_param)
    if len(conv_specs) != EXPECTED_RRDB_CONVS:
        raise ValueError(f"Expected {EXPECTED_RRDB_CONVS} Convs in {template_param}, got {len(conv_specs)}")

    parsed_pairs: Dict[str, List[Tuple[np.ndarray, np.ndarray]]] = {}
    for name, (url, expected_sz) in NORMAL_PTH_SOURCES.items():
        print(f"  [DL] Fetching {name}.pth ({expected_sz:,} bytes)...")
        pth_bytes = download_bytes(url, expected_size=expected_sz)
        state_dict = load_legacy_pth_state_dict(pth_bytes)
        if len(state_dict) != EXPECTED_RRDB_KEYS:
            raise ValueError(f"{name}.pth has {len(state_dict)} keys, expected {EXPECTED_RRDB_KEYS}")
        parsed_pairs[name] = extract_conv_pairs(state_dict, conv_specs)

    # 50/50 weight-space blend computed in float32 before writing FP16 weights + FP32 biases
    bc1_pairs = parsed_pairs["4x-Normal-RG0-BC1"]
    rg0_pairs = parsed_pairs["4x-Normal-RG0"]
    blended_pairs: List[Tuple[np.ndarray, np.ndarray]] = [
        (
            0.5 * w_bc1.astype(np.float32) + 0.5 * w_rg0.astype(np.float32),
            0.5 * b_bc1.astype(np.float32) + 0.5 * b_rg0.astype(np.float32),
        )
        for (w_bc1, b_bc1), (w_rg0, b_rg0) in zip(bc1_pairs, rg0_pairs)
    ]
    shutil.copy2(template_param, blend_param)
    blend_written = write_ncnn_fp16_bin(blended_pairs, blend_bin)
    print(f"  [OK] {BLENDED_NORMAL_MODEL:<22} blended (50/50 f32) param={blend_param.stat().st_size:,}B bin={blend_written:,}B")


# ==============================================================================
# NCNN Execution, Smoke Tests & Benchmark
# ==============================================================================

def run_ncnn_upscale(
    esr_exe: Path,
    models_dir: Path,
    model_name: str,
    in_path: Path,
    out_path: Path,
    gpu_id: int = 0,
    scale: int = 4,
    tile_size: int = 256,
) -> float:
    """Runs realesrgan-ncnn-vulkan.exe and validates PNG output. Returns elapsed seconds."""
    cmd = [
        str(esr_exe),
        "-g", str(gpu_id),
        "-i", str(in_path),
        "-o", str(out_path),
        "-m", str(models_dir),
        "-n", model_name,
        "-s", str(scale),
        "-t", str(tile_size),
        "-f", "png",
    ]
    t0 = time.perf_counter()
    res = subprocess.run(
        cmd,
        cwd=str(esr_exe.parent),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    elapsed = time.perf_counter() - t0
    if res.returncode != 0 or not out_path.is_file():
        raise RuntimeError(
            f"realesrgan failed for {model_name} (exit {res.returncode}):\n"
            f"STDERR: {res.stderr.strip()}\nSTDOUT: {res.stdout.strip()}"
        )
    with open(out_path, "rb") as f:
        sig = f.read(8)
    if sig != b"\x89PNG\r\n\x1a\n":
        raise ValueError(f"Output for {model_name} is not a valid PNG (sig={sig!r})")
    with Image.open(out_path) as im:
        im.verify()
    return elapsed


def smoke_test_models(
    esr_exe: Path,
    models_dir: Path,
    input_img: Path,
    models: Sequence[str] = ALL_NEW_MODELS,
    gpu_id: int = 0,
) -> None:
    """Smoke-tests every installed model on input_img using -g <gpu_id> and checks 4x PNG output."""
    print(f"[3/3] Smoke-testing {len(models)} models on GPU {gpu_id} using {input_img.name}...")
    if not esr_exe.is_file():
        raise FileNotFoundError(f"Missing executable: {esr_exe}")
    if not input_img.is_file():
        raise FileNotFoundError(f"Missing test input image: {input_img}")

    with Image.open(input_img) as src:
        in_w, in_h = src.size
    expected_size = (in_w * 4, in_h * 4)

    with tempfile.TemporaryDirectory(prefix="wot_model_smoke_") as tmp_dir:
        tmp_root = Path(tmp_dir)
        for model_name in models:
            out_png = tmp_root / f"{model_name}_smoke.png"
            elapsed = run_ncnn_upscale(
                esr_exe=esr_exe,
                models_dir=models_dir,
                model_name=model_name,
                in_path=input_img,
                out_path=out_png,
                gpu_id=gpu_id,
                scale=4,
                tile_size=256,
            )
            with Image.open(out_png) as out_im:
                out_size = out_im.size
                arr = np.asarray(out_im.convert("RGB"))
            if out_size != expected_size:
                raise ValueError(f"{model_name} output size {out_size} != expected {expected_size}")
            if arr.min() == arr.max():
                raise ValueError(f"{model_name} produced flat constant image ({arr.min()})")
            print(
                f"  [PASS] {model_name:<22} -> {out_size[0]}x{out_size[1]} PNG "
                f"({elapsed:.3f}s, range={int(arr.min())}..{int(arr.max())})"
            )


# ==============================================================================
# Pure-Python OpenVINO IR FP16 Converters (Zero PyTorch Dependency)
# ==============================================================================

_STORAGE_DTYPES: Dict[str, Tuple[str, int]] = {
    "FloatStorage": ("<f4", 4),
    "HalfStorage": ("<f2", 2),
    "DoubleStorage": ("<f8", 8),
    "LongStorage": ("<i8", 8),
    "IntStorage": ("<i4", 4),
}


def load_pth_state_dict(pth_path: Path) -> "collections.OrderedDict[str, np.ndarray]":
    """Loads a modern zip or legacy pickle PyTorch .pth file into float32 numpy arrays."""
    if zipfile.is_zipfile(pth_path):
        with zipfile.ZipFile(pth_path, "r") as zf:
            pkl_candidates = [n for n in zf.namelist() if n.endswith("data.pkl")]
            if not pkl_candidates:
                raise ValueError(f"No data.pkl found inside zip .pth: {pth_path}")
            pkl_name = pkl_candidates[0]
            prefix = pkl_name.rsplit("data.pkl", 1)[0]
            obj = _LegacyTorchUnpickler(io.BytesIO(zf.read(pkl_name))).load()
            if isinstance(obj, dict):
                for key in ("params_ema", "params", "state_dict", "model"):
                    if key in obj and isinstance(obj[key], dict):
                        obj = obj[key]
                        break
            if not isinstance(obj, dict):
                raise ValueError(f"Unsupported checkpoint root type {type(obj)} in {pth_path}")

            arrays: "collections.OrderedDict[str, np.ndarray]" = collections.OrderedDict()
            for name, ref in obj.items():
                if not isinstance(ref, _TensorRef):
                    continue
                dt_info = _STORAGE_DTYPES.get(ref.storage.dtype_name)
                if dt_info is None:
                    raise ValueError(f"Unsupported storage dtype {ref.storage.dtype_name!r} for {name!r}")
                np_dt, _ = dt_info
                raw = zf.read(f"{prefix}data/{ref.storage.key}")
                buf = np.frombuffer(raw, dtype=np_dt)
                if ref.size:
                    byte_strides = tuple(s * buf.dtype.itemsize for s in ref.stride)
                    arr = np.lib.stride_tricks.as_strided(
                        buf[ref.offset :], shape=ref.size, strides=byte_strides
                    )
                else:
                    arr = buf[ref.offset : ref.offset + 1].reshape(())
                arrays[name] = np.ascontiguousarray(arr, dtype=np.float32)
            return arrays

    return load_legacy_pth_state_dict(pth_path.read_bytes())


def _fold_span_conv3xc(
    sd: Dict[str, np.ndarray], prefix: str
) -> Tuple[np.ndarray, np.ndarray]:
    """Folds SPAN Conv3XC (sk 1x1 + conv.0 1x1 -> conv.1 3x3 -> conv.2 1x1) into one 3x3 conv."""
    sk_w = sd[f"{prefix}.sk.weight"]
    sk_b = sd[f"{prefix}.sk.bias"]
    c0_w = sd[f"{prefix}.conv.0.weight"]
    c0_b = sd[f"{prefix}.conv.0.bias"]
    c1_w = sd[f"{prefix}.conv.1.weight"]
    c1_b = sd[f"{prefix}.conv.1.bias"]
    c2_w = sd[f"{prefix}.conv.2.weight"]
    c2_b = sd[f"{prefix}.conv.2.bias"]

    w01 = np.einsum("oihw,ic->ochw", c1_w, c0_w[:, :, 0, 0])
    b01 = c1_b + np.einsum("oihw,i->o", c1_w, c0_b)
    w = np.einsum("om,mchw->ochw", c2_w[:, :, 0, 0], w01)
    b = c2_b + np.einsum("om,m->o", c2_w[:, :, 0, 0], b01)
    w[:, :, 1, 1] += sk_w[:, :, 0, 0]
    b = b + sk_b
    return np.ascontiguousarray(w, dtype=np.float32), np.ascontiguousarray(b, dtype=np.float32)


def _np_conv2d(x: np.ndarray, w: np.ndarray, b: np.ndarray, pad: int = 1) -> np.ndarray:
    """Reference float32 NCHW Conv2d using numpy sliding_window_view (batch=1)."""
    if pad > 0:
        xp = np.pad(x, ((0, 0), (0, 0), (pad, pad), (pad, pad)), mode="constant")
    else:
        xp = x
    kh, kw = w.shape[2], w.shape[3]
    win = np.lib.stride_tricks.sliding_window_view(xp[0], (kh, kw), axis=(1, 2))
    # win: (Cin, H, W, kh, kw), w: (Cout, Cin, kh, kw)
    out = np.einsum("chwjk,ocjk->ohw", win, w, optimize=True) + b[:, None, None]
    return out[None, :, :, :].astype(np.float32)


def _np_span_forward(sd: Dict[str, np.ndarray], x: np.ndarray) -> np.ndarray:
    """Pure-numpy reference forward pass for SPAN (4x, 6 SPAB blocks, no_norm)."""
    def _silu(t: np.ndarray) -> np.ndarray:
        return t / (1.0 + np.exp(-t))

    def _sigmoid(t: np.ndarray) -> np.ndarray:
        return 1.0 / (1.0 + np.exp(-t))

    def _spab(t: np.ndarray, idx: int) -> Tuple[np.ndarray, np.ndarray]:
        w1, b1 = _fold_span_conv3xc(sd, f"block_{idx}.c1_r")
        w2, b2 = _fold_span_conv3xc(sd, f"block_{idx}.c2_r")
        w3, b3 = _fold_span_conv3xc(sd, f"block_{idx}.c3_r")
        out1 = _np_conv2d(t, w1, b1, pad=1)
        out2 = _np_conv2d(_silu(out1), w2, b2, pad=1)
        out3 = _np_conv2d(_silu(out2), w3, b3, pad=1)
        sim_att = _sigmoid(out3) - 0.5
        return (out3 + t) * sim_att, out1

    w_c1, b_c1 = _fold_span_conv3xc(sd, "conv_1")
    out_feat = _np_conv2d(x, w_c1, b_c1, pad=1)
    b1, _ = _spab(out_feat, 1)
    b2, _ = _spab(b1, 2)
    b3, _ = _spab(b2, 3)
    b4, _ = _spab(b3, 4)
    b5, _ = _spab(b4, 5)
    b6, out_b5_2 = _spab(b5, 6)
    w_c2, b_c2 = _fold_span_conv3xc(sd, "conv_2")
    b6 = _np_conv2d(b6, w_c2, b_c2, pad=1)

    cat = np.concatenate([out_feat, b6, b1, out_b5_2], axis=1)
    out = _np_conv2d(cat, sd["conv_cat.weight"], sd["conv_cat.bias"], pad=0)
    up = _np_conv2d(out, sd["upsampler.0.weight"], sd["upsampler.0.bias"], pad=1)
    # PixelShuffle(4) CRD
    n, c, h, w = up.shape
    r = 4
    up = up.reshape(n, c // (r * r), r, r, h, w).transpose(0, 1, 4, 2, 5, 3).reshape(n, c // (r * r), h * r, w * r)
    return up


def _build_span_ov_model(sd: Dict[str, np.ndarray], tile_size: int = 256):
    """Builds exact SPAN graph in openvino.opset13 with static input [1, 3, tile_size, tile_size]."""
    import openvino as ov
    from openvino import opset13 as ops

    def _ov_conv(node, w: np.ndarray, b: np.ndarray, pad: int = 1):
        w_c = ops.constant(w.astype(np.float32))
        b_c = ops.constant(b.astype(np.float32).reshape(1, -1, 1, 1))
        conv = ops.convolution(
            node, w_c, strides=[1, 1], pads_begin=[pad, pad], pads_end=[pad, pad], dilations=[1, 1]
        )
        return ops.add(conv, b_c)

    def _ov_spab(node, idx: int):
        w1, b1 = _fold_span_conv3xc(sd, f"block_{idx}.c1_r")
        w2, b2 = _fold_span_conv3xc(sd, f"block_{idx}.c2_r")
        w3, b3 = _fold_span_conv3xc(sd, f"block_{idx}.c3_r")
        out1 = _ov_conv(node, w1, b1, pad=1)
        out2 = _ov_conv(ops.swish(out1), w2, b2, pad=1)
        out3 = _ov_conv(ops.swish(out2), w3, b3, pad=1)
        sim_att = ops.subtract(ops.sigmoid(out3), ops.constant(np.array(0.5, dtype=np.float32)))
        return ops.multiply(ops.add(out3, node), sim_att), out1

    inp = ops.parameter([1, 3, tile_size, tile_size], np.float32, name="input")
    w_c1, b_c1 = _fold_span_conv3xc(sd, "conv_1")
    out_feat = _ov_conv(inp, w_c1, b_c1, pad=1)
    b1, _ = _ov_spab(out_feat, 1)
    b2, _ = _ov_spab(b1, 2)
    b3, _ = _ov_spab(b2, 3)
    b4, _ = _ov_spab(b3, 4)
    b5, _ = _ov_spab(b4, 5)
    b6, out_b5_2 = _ov_spab(b5, 6)
    w_c2, b_c2 = _fold_span_conv3xc(sd, "conv_2")
    b6 = _ov_conv(b6, w_c2, b_c2, pad=1)

    cat = ops.concat([out_feat, b6, b1, out_b5_2], axis=1)
    out = _ov_conv(cat, sd["conv_cat.weight"], sd["conv_cat.bias"], pad=0)
    up = _ov_conv(out, sd["upsampler.0.weight"], sd["upsampler.0.bias"], pad=1)
    ps = ops.depth_to_space(up, mode="depth_first", block_size=4)
    res = ops.result(ps, name="output")
    return ov.Model([res], [inp], SPAN_MODEL_NAME)


def convert_span_to_openvino(
    pth_path: Path,
    out_xml: Path,
    tile_size: int = 256,
    verify: bool = True,
) -> float:
    """Converts SPAN .pth to static FP16 OpenVINO IR and optionally verifies against numpy."""
    import openvino as ov

    sd = load_pth_state_dict(pth_path)
    max_diff = 0.0
    if verify:
        rng = np.random.default_rng(42)
        test_in = rng.random((1, 3, 32, 32), dtype=np.float32)
        ref_out = _np_span_forward(sd, test_in)
        ov_test_model = _build_span_ov_model(sd, tile_size=32)
        compiled = ov.Core().compile_model(ov_test_model, "CPU")
        ov_out = next(iter(compiled.create_infer_request().infer({0: test_in}).values()))
        max_diff = float(np.max(np.abs(ref_out - ov_out)))
        if max_diff >= 1e-2:
            raise RuntimeError(f"SPAN OpenVINO verification failed: max_abs_diff={max_diff:.6f} >= 1e-2")

    out_xml.parent.mkdir(parents=True, exist_ok=True)
    model = _build_span_ov_model(sd, tile_size=tile_size)
    ov.save_model(model, str(out_xml), compress_to_fp16=True)
    return max_diff


def _read_ncnn_weight_array(f: io.BufferedReader, count: int) -> np.ndarray:
    """Reads one NCNN weight array (supports FP16 tag 0x01306B47 or raw FP32)."""
    pos = f.tell()
    tag = f.read(4)
    if tag == NCNN_FP16_TAG:
        raw = f.read(count * 2)
        return np.frombuffer(raw, dtype="<f2").astype(np.float32)
    if tag == b"\x00\x00\x00\x00":
        raw = f.read(count * 4)
        return np.frombuffer(raw, dtype="<f4").copy()
    f.seek(pos)
    raw = f.read(count * 4)
    return np.frombuffer(raw, dtype="<f4").copy()


def convert_srvgg_ncnn_to_openvino(
    param_path: Path,
    bin_path: Path,
    out_xml: Path,
    tile_size: int = 256,
    verify: bool = True,
    esr_exe: Path = DEFAULT_REALESRGAN,
    input_img: Path = DEFAULT_INPUT_IMG,
) -> Optional[float]:
    """Converts SRVGGNetCompact NCNN .param/.bin to static FP16 OpenVINO IR."""
    import openvino as ov
    from openvino import opset13 as ops

    layers: List[Tuple[str, Dict[str, str]]] = []
    with open(param_path, "r", encoding="utf-8") as pf:
        for line in pf:
            parts = line.strip().split()
            if len(parts) < 4 or parts[0] in ("7767517", "Input", "Split"):
                continue
            if parts[0].isdigit():
                continue
            kv = dict(tok.split("=", 1) for tok in parts[4:] if "=" in tok)
            layers.append((parts[0], kv))

    inp = ops.parameter([1, 3, tile_size, tile_size], np.float32, name="input")
    x = inp
    in_c = 3
    scale = 4

    with open(bin_path, "rb") as bf:
        for ltype, kv in layers:
            if ltype == "Convolution":
                out_c = int(kv["0"])
                k = int(kv.get("1", "3"))
                pad = int(kv.get("4", "1"))
                has_bias = int(kv.get("5", "0"))
                w_elems = int(kv["6"])
                w = _read_ncnn_weight_array(bf, w_elems).reshape(out_c, in_c, k, k)
                conv = ops.convolution(
                    x,
                    ops.constant(w),
                    strides=[1, 1],
                    pads_begin=[pad, pad],
                    pads_end=[pad, pad],
                    dilations=[1, 1],
                )
                if has_bias:
                    b = np.frombuffer(bf.read(out_c * 4), dtype="<f4").copy()
                    x = ops.add(conv, ops.constant(b.reshape(1, out_c, 1, 1)))
                else:
                    x = conv
                in_c = out_c
            elif ltype == "PReLU":
                num_slope = int(kv["0"])
                slope = np.frombuffer(bf.read(num_slope * 4), dtype="<f4").copy()
                x = ops.prelu(x, ops.constant(slope.reshape(1, num_slope, 1, 1)))
            elif ltype == "PixelShuffle":
                scale = int(kv["0"])
                x = ops.depth_to_space(x, mode="depth_first", block_size=scale)
            elif ltype == "Interp":
                pass
            elif ltype == "BinaryOp":
                pass

    # Nearest-neighbor 4x residual skip from input
    base = ops.interpolate(
        inp,
        ops.constant(np.array([tile_size * scale, tile_size * scale], dtype=np.int64)),
        mode="nearest",
        shape_calculation_mode="sizes",
        axes=ops.constant(np.array([2, 3], dtype=np.int64)),
        coordinate_transformation_mode="asymmetric",
        nearest_mode="floor",
    )
    out = ops.add(x, base)
    res = ops.result(out, name="output")
    model = ov.Model([res], [inp], param_path.stem)

    out_xml.parent.mkdir(parents=True, exist_ok=True)
    ov.save_model(model, str(out_xml), compress_to_fp16=True)

    if verify and esr_exe.is_file() and input_img.is_file():
        from textures.scripts.ov_upscaler import upscale_rgb_openvino

        with tempfile.TemporaryDirectory(prefix="wot_ov_verify_") as tmp_dir:
            ncnn_png = Path(tmp_dir) / "ncnn.png"
            run_ncnn_upscale(
                esr_exe=esr_exe,
                models_dir=param_path.parent,
                model_name=param_path.stem,
                in_path=input_img,
                out_path=ncnn_png,
                gpu_id=0,
                scale=4,
                tile_size=tile_size,
            )
            with Image.open(input_img) as src_im:
                ov_im = upscale_rgb_openvino(
                    src_im.convert("RGB"),
                    param_path.stem,
                    compute_mode="cpu",
                    tile_size=tile_size,
                    pad=16,
                    models_dir=str(out_xml.parent),
                )
            with Image.open(ncnn_png) as ref_im:
                a = np.asarray(ref_im.convert("RGB"), dtype=np.float32)
                b = np.asarray(ov_im.convert("RGB"), dtype=np.float32)
            mse = float(np.mean((a - b) ** 2))
            psnr = 100.0 if mse <= 1e-12 else float(10.0 * np.log10((255.0 ** 2) / mse))
            if psnr <= 35.0:
                raise RuntimeError(f"{param_path.stem} OpenVINO vs NCNN PSNR={psnr:.2f} dB <= 35 dB")
            return psnr
    return None


def convert_rrdb_ncnn_to_openvino(
    param_path: Path,
    bin_path: Path,
    out_xml: Path,
    tile_size: int = 256,
    verify: bool = True,
    input_img: Path = DEFAULT_INPUT_IMG,
) -> Optional[float]:
    """Converts RRDBNet (23x RRDB, 351 Convs) NCNN .param/.bin to static OpenVINO IR."""
    import openvino as ov
    from openvino import opset13 as ops

    conv_specs: List[Tuple[int, int, int, int, int]] = []
    with open(param_path, "r", encoding="utf-8") as pf:
        for line in pf:
            parts = line.strip().split()
            if len(parts) < 4 or parts[0] != "Convolution":
                continue
            kv = dict(tok.split("=", 1) for tok in parts[4:] if "=" in tok)
            conv_specs.append((
                int(kv["0"]),
                int(kv.get("1", "3")),
                int(kv.get("4", "1")),
                int(kv.get("5", "0")),
                int(kv["6"]),
            ))

    if len(conv_specs) != EXPECTED_RRDB_CONVS:
        raise ValueError(f"Expected {EXPECTED_RRDB_CONVS} Convs in {param_path}, got {len(conv_specs)}")

    conv_weights: List[Tuple[np.ndarray, Optional[np.ndarray], int, int, int]] = []
    with open(bin_path, "rb") as bf:
        for out_c, k, pad, has_bias, w_elems in conv_specs:
            w = _read_ncnn_weight_array(bf, w_elems)
            b = np.frombuffer(bf.read(out_c * 4), dtype="<f4").copy() if has_bias else None
            conv_weights.append((w, b, out_c, k, pad))

    conv_iter = iter(conv_weights)

    def _conv(node: ov.Node, in_c: int, leaky: bool = False) -> ov.Node:
        w, b, out_c, k, pad = next(conv_iter)
        expected = out_c * in_c * k * k
        if w.size != expected:
            raise ValueError(f"RRDB conv weight mismatch: got {w.size}, expected {expected} ({out_c}x{in_c}x{k}x{k})")
        c_node = ops.convolution(
            node,
            ops.constant(w.reshape(out_c, in_c, k, k)),
            strides=[1, 1],
            pads_begin=[pad, pad],
            pads_end=[pad, pad],
            dilations=[1, 1],
        )
        if b is not None:
            c_node = ops.add(c_node, ops.constant(b.reshape(1, out_c, 1, 1)))
        if leaky:
            c_node = ops.prelu(c_node, ops.constant(np.array([0.2], dtype=np.float32)))
        return c_node

    def _upsample2x(node: ov.Node, cur_h: int, cur_w: int) -> ov.Node:
        return ops.interpolate(
            node,
            ops.constant(np.array([cur_h * 2, cur_w * 2], dtype=np.int64)),
            mode="nearest",
            shape_calculation_mode="sizes",
            axes=ops.constant(np.array([2, 3], dtype=np.int64)),
            coordinate_transformation_mode="asymmetric",
            nearest_mode="floor",
        )

    inp = ops.parameter([1, 3, tile_size, tile_size], np.float32, name="input")
    feat = _conv(inp, 3, leaky=False)
    trunk = feat
    scale_02 = ops.constant(np.float32(0.2))

    for _ in range(23):
        rrdb_in = trunk
        for _ in range(3):
            rdb_in = trunk
            c1 = _conv(rdb_in, 64, leaky=True)
            c2 = _conv(ops.concat([rdb_in, c1], axis=1), 96, leaky=True)
            c3 = _conv(ops.concat([rdb_in, c1, c2], axis=1), 128, leaky=True)
            c4 = _conv(ops.concat([rdb_in, c1, c2, c3], axis=1), 160, leaky=True)
            c5 = _conv(ops.concat([rdb_in, c1, c2, c3, c4], axis=1), 192, leaky=False)
            trunk = ops.add(rdb_in, ops.multiply(c5, scale_02))
        trunk = ops.add(rrdb_in, ops.multiply(trunk, scale_02))

    body = _conv(trunk, 64, leaky=False)
    x = ops.add(feat, body)
    x = _upsample2x(x, tile_size, tile_size)
    x = _conv(x, 64, leaky=True)
    x = _upsample2x(x, tile_size * 2, tile_size * 2)
    x = _conv(x, 64, leaky=True)
    x = _conv(x, 64, leaky=True)
    out = _conv(x, 64, leaky=False)

    res = ops.result(out, name="output")
    model = ov.Model([res], [inp], param_path.stem)

    out_xml.parent.mkdir(parents=True, exist_ok=True)
    ov.save_model(model, str(out_xml), compress_to_fp16=True)

    if verify and input_img.is_file():
        from textures.scripts.ov_upscaler import upscale_rgb_openvino

        with Image.open(input_img) as src_im:
            src_rgb = src_im.convert("RGB")
            cpu_im = upscale_rgb_openvino(
                src_rgb,
                param_path.stem,
                compute_mode="cpu",
                tile_size=tile_size,
                pad=16,
                models_dir=str(out_xml.parent),
            )
            ov_im = upscale_rgb_openvino(
                src_rgb,
                param_path.stem,
                compute_mode="gpu",
                tile_size=tile_size,
                pad=16,
                models_dir=str(out_xml.parent),
            )
        a = np.asarray(cpu_im, dtype=np.float32)
        b = np.asarray(ov_im, dtype=np.float32)
        if b.min() == b.max():
            raise RuntimeError(f"{param_path.stem} OpenVINO GPU produced flat output")
        mse = float(np.mean((a - b) ** 2))
        psnr = 100.0 if mse <= 1e-12 else float(10.0 * np.log10((255.0 ** 2) / mse))
        if psnr <= 35.0:
            raise RuntimeError(f"{param_path.stem} OpenVINO GPU vs CPU PSNR={psnr:.2f} dB <= 35 dB")
        return psnr
    return None


def install_openvino_models(
    ncnn_models_dir: Path,
    ov_models_dir: Path = DEFAULT_OV_MODELS_DIR,
    force: bool = False,
    verify: bool = True,
) -> None:
    """Downloads SPAN .pth and converts SPAN + 4xLSDIRCompactC3 to static FP16 OpenVINO IR."""
    print("[OV] Installing & converting OpenVINO FP16 IR models...")
    ov_models_dir.mkdir(parents=True, exist_ok=True)

    # 1. SPAN (4x-PBRify_UpscalerSPANV4)
    span_pth = ov_models_dir / f"{SPAN_MODEL_NAME}.pth"
    span_xml = ov_models_dir / f"{SPAN_MODEL_NAME}.xml"
    if force or not span_pth.is_file() or span_pth.stat().st_size == 0:
        last_err: Optional[Exception] = None
        for url in SPAN_PTH_URLS:
            try:
                download_file_if_needed(url, span_pth, force=True)
                break
            except Exception as exc:
                last_err = exc
        else:
            raise RuntimeError(f"Failed to download {SPAN_MODEL_NAME}.pth: {last_err}")

    if force or not span_xml.is_file() or not span_xml.with_suffix(".bin").is_file():
        max_diff = convert_span_to_openvino(span_pth, span_xml, tile_size=256, verify=verify)
        print(
            f"  [OK] {SPAN_MODEL_NAME:<26} -> FP16 IR "
            f"(xml={span_xml.stat().st_size:,}B bin={span_xml.with_suffix('.bin').stat().st_size:,}B, "
            f"max_diff={max_diff:.2e})"
        )
    else:
        print(f"  [OK] {SPAN_MODEL_NAME:<26} (cached)")

    # 2. SRVGGNetCompact (4xLSDIRCompactC3)
    srvgg_param = ncnn_models_dir / f"{SRVGG_MODEL_NAME}.param"
    srvgg_bin = ncnn_models_dir / f"{SRVGG_MODEL_NAME}.bin"
    srvgg_xml = ov_models_dir / f"{SRVGG_MODEL_NAME}.xml"
    if srvgg_param.is_file() and srvgg_bin.is_file():
        if force or not srvgg_xml.is_file() or not srvgg_xml.with_suffix(".bin").is_file():
            psnr = convert_srvgg_ncnn_to_openvino(
                srvgg_param, srvgg_bin, srvgg_xml, tile_size=256, verify=verify
            )
            psnr_str = f", PSNR={psnr:.2f}dB" if psnr is not None else ""
            print(
                f"  [OK] {SRVGG_MODEL_NAME:<26} -> FP16 IR "
                f"(xml={srvgg_xml.stat().st_size:,}B bin={srvgg_xml.with_suffix('.bin').stat().st_size:,}B{psnr_str})"
            )
        else:
            print(f"  [OK] {SRVGG_MODEL_NAME:<26} (cached)")

    # 3. RRDBNet (4x-Normal-RG0-DXT5nm)
    rrdb_param = ncnn_models_dir / f"{BLENDED_NORMAL_MODEL}.param"
    rrdb_bin = ncnn_models_dir / f"{BLENDED_NORMAL_MODEL}.bin"
    rrdb_xml = ov_models_dir / f"{BLENDED_NORMAL_MODEL}.xml"
    if rrdb_param.is_file() and rrdb_bin.is_file():
        if force or not rrdb_xml.is_file() or not rrdb_xml.with_suffix(".bin").is_file():
            psnr = convert_rrdb_ncnn_to_openvino(
                rrdb_param, rrdb_bin, rrdb_xml, tile_size=256, verify=verify
            )
            psnr_str = f", PSNR={psnr:.2f}dB" if psnr is not None else ""
            print(
                f"  [OK] {BLENDED_NORMAL_MODEL:<26} -> FP16 IR "
                f"(xml={rrdb_xml.stat().st_size:,}B bin={rrdb_xml.with_suffix('.bin').stat().st_size:,}B{psnr_str})"
            )
        else:
            print(f"  [OK] {BLENDED_NORMAL_MODEL:<26} (cached)")


DEFAULT_ONNX_MODELS_DIR = REPO_ROOT / "tools" / "onnx_models"


def convert_openvino_to_onnx(xml_path: Path, onnx_path: Path) -> None:
    """Re-emits a static OpenVINO IR upscaler as dynamic-shape ONNX (needs `onnx`).

    I/O is uint8 NHWC [N,H,W,3] -> [N,4H,4W,3]: scaling, layout and rounding run on the GPU.
    """
    import onnx
    import openvino as ov
    from onnx import TensorProto, helper, numpy_helper

    model = ov.Core().read_model(str(xml_path))
    names: Dict[Tuple[str, int], str] = {}
    consts: Dict[Tuple[str, int], np.ndarray] = {}
    nodes: List = []
    inits: List = []
    counter = [0]

    def fresh(prefix: str) -> str:
        counter[0] += 1
        return f"{prefix}_{counter[0]}"

    def init(arr: np.ndarray, prefix: str = "c") -> str:
        name = fresh(prefix)
        inits.append(numpy_helper.from_array(np.ascontiguousarray(arr), name))
        return name

    def src(node, idx: int):
        out = node.input(idx).get_source_output()
        return out.get_node(), out.get_index()

    def inp(node, idx: int) -> str:
        sn, si = src(node, idx)
        key = (sn.get_friendly_name(), si)
        if key in names:
            return names[key]
        if key in consts:
            arr = consts[key]
            return init(arr.astype(np.float32) if arr.dtype.kind == "f" else arr)
        raise KeyError(key)

    for n in model.get_ordered_ops():
        t = n.get_type_name()
        key = (n.get_friendly_name(), 0)
        if t == "Parameter":
            nodes += [
                helper.make_node("Cast", ["input"], ["in_f"], to=TensorProto.FLOAT),
                helper.make_node("Mul", ["in_f", init(np.array(1.0 / 255.0, np.float32))], ["in_s"]),
                helper.make_node("Transpose", ["in_s"], ["in_nchw"], perm=[0, 3, 1, 2]),
            ]
            names[key] = "in_nchw"
            continue
        if t == "Constant":
            consts[key] = np.array(n.get_data())
            continue
        if t == "Convert":
            sn, si = src(n, 0)
            skey = (sn.get_friendly_name(), si)
            if skey in consts:
                consts[key] = consts[skey].astype(np.float32)
                continue
            raise NotImplementedError("non-constant Convert")
        if t == "Result":
            nodes += [
                helper.make_node("Transpose", [inp(n, 0)], ["o_nhwc"], perm=[0, 2, 3, 1]),
                helper.make_node("Mul", ["o_nhwc", init(np.array(255.0, np.float32))], ["o_s"]),
                helper.make_node("Add", ["o_s", init(np.array(0.5, np.float32))], ["o_r"]),
                helper.make_node("Clip", ["o_r", init(np.array(0.0, np.float32)), init(np.array(255.0, np.float32))], ["o_c"]),
                helper.make_node("Floor", ["o_c"], ["o_f"]),
                helper.make_node("Cast", ["o_f"], ["output"], to=TensorProto.UINT8),
            ]
            continue
        out = fresh(t)
        names[key] = out
        a = n.get_attributes()
        if t == "Convolution":
            pb, pe = list(a["pads_begin"]), list(a["pads_end"])
            nodes.append(helper.make_node(
                "Conv", [inp(n, 0), inp(n, 1)], [out],
                strides=list(a["strides"]), dilations=list(a["dilations"]), pads=pb + pe,
            ))
        elif t in ("Add", "Multiply", "Subtract"):
            op = {"Add": "Add", "Multiply": "Mul", "Subtract": "Sub"}[t]
            nodes.append(helper.make_node(op, [inp(n, 0), inp(n, 1)], [out]))
        elif t == "Sigmoid":
            nodes.append(helper.make_node("Sigmoid", [inp(n, 0)], [out]))
        elif t == "Swish":
            x = inp(n, 0)
            beta = 1.0
            if n.get_input_size() > 1:
                sn, si = src(n, 1)
                beta = float(consts[(sn.get_friendly_name(), si)].reshape(()))
            s_in = x
            if beta != 1.0:
                s_in = fresh("sb")
                nodes.append(helper.make_node("Mul", [x, init(np.array(beta, np.float32))], [s_in]))
            sig = fresh("sig")
            nodes.append(helper.make_node("Sigmoid", [s_in], [sig]))
            nodes.append(helper.make_node("Mul", [x, sig], [out]))
        elif t == "PRelu":
            sn, si = src(n, 1)
            slope = consts[(sn.get_friendly_name(), si)].astype(np.float32).reshape(-1, 1, 1)
            nodes.append(helper.make_node("PRelu", [inp(n, 0), init(slope)], [out]))
        elif t == "Concat":
            ins = [inp(n, i) for i in range(n.get_input_size())]
            nodes.append(helper.make_node("Concat", ins, [out], axis=int(a["axis"])))
        elif t == "DepthToSpace":
            mode = {"blocks_first": "DCR", "depth_first": "CRD"}[a["mode"]]
            nodes.append(helper.make_node("DepthToSpace", [inp(n, 0)], [out], blocksize=int(a["block_size"]), mode=mode))
        elif t == "Interpolate":
            assert a["mode"] == "nearest" and a["coordinate_transformation_mode"] == "asymmetric"
            in_shape = [d.get_length() for d in n.get_input_partial_shape(0)]
            sn, si = src(n, 1)
            sizes = consts[(sn.get_friendly_name(), si)].astype(np.int64)
            sn, si = src(n, 2)
            axes = consts[(sn.get_friendly_name(), si)].astype(np.int64)
            scales = np.ones(4, np.float32)
            for ax, sz in zip(axes, sizes):
                scales[int(ax)] = float(sz) / float(in_shape[int(ax)])
            nodes.append(helper.make_node(
                "Resize", [inp(n, 0), "", init(scales, "scales")], [out],
                mode="nearest", coordinate_transformation_mode="asymmetric", nearest_mode="floor",
            ))
        else:
            raise NotImplementedError(t)

    graph = helper.make_graph(
        nodes, model.get_friendly_name() or "upscaler",
        [helper.make_tensor_value_info("input", TensorProto.UINT8, ["N", "H", "W", 3])],
        [helper.make_tensor_value_info("output", TensorProto.UINT8, ["N", "H4", "W4", 3])],
        initializer=inits,
    )
    m = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 17)], producer_name="wot-gim")
    m.ir_version = 8
    onnx.checker.check_model(m)
    onnx.save(m, str(onnx_path))



def export_onnx_models(ov_models_dir: Path, onnx_dir: Path = DEFAULT_ONNX_MODELS_DIR, force: bool = False) -> None:
    """Exports the installed OpenVINO IR models to dynamic-shape ONNX for the DirectML backend."""
    try:
        import onnx  # noqa: F401
    except ImportError:
        print("[ONNX] Skipped: `pip install onnx` to export DirectML models.")
        return
    onnx_dir.mkdir(parents=True, exist_ok=True)
    for name in (SPAN_MODEL_NAME, SRVGG_MODEL_NAME, BLENDED_NORMAL_MODEL):
        xml = ov_models_dir / f"{name}.xml"
        if not xml.is_file():
            continue
        dest = onnx_dir / f"{name}.onnx"
        if force or not dest.is_file():
            tmp = dest.with_suffix(".tmp")
            convert_openvino_to_onnx(xml, tmp)
            os.replace(tmp, dest)
        print(f"  [OK] {name:<26} -> {dest.name} ({dest.stat().st_size:,}B)")


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Install, convert, and smoke-test World of Tanks NCNN & OpenVINO upscaling models."
    )
    parser.add_argument("--models-dir", type=Path, default=DEFAULT_MODELS_DIR, help="Target NCNN models directory")
    parser.add_argument("--ov-models-dir", type=Path, default=DEFAULT_OV_MODELS_DIR, help="Target OpenVINO IR directory")
    parser.add_argument("--realesrgan", type=Path, default=DEFAULT_REALESRGAN, help="Path to realesrgan-ncnn-vulkan.exe")
    parser.add_argument("--input", type=Path, default=DEFAULT_INPUT_IMG, help="Input image for smoke tests")
    parser.add_argument("--gpu-id", type=int, default=0, help="Vulkan GPU device index (default: 0)")
    parser.add_argument("--force", action="store_true", help="Re-download and reconvert models even if present")
    parser.add_argument("--openvino", action="store_true", help="Only install/convert OpenVINO FP16 IR models")
    parser.add_argument("--onnx", action="store_true", help="Only export DirectML ONNX models from the OpenVINO IR")
    parser.add_argument("--smoke-test", action="store_true", help="Only run smoke tests on already-installed models")
    parser.add_argument("--no-smoke-test", action="store_true", help="Skip smoke tests after installation")
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    models_dir = args.models_dir.resolve()
    ov_models_dir = args.ov_models_dir.resolve()
    esr_exe = args.realesrgan.resolve()
    input_img = args.input.resolve()

    if args.openvino:
        install_openvino_models(models_dir, ov_models_dir, force=args.force, verify=True)
        return 0

    if args.onnx:
        export_onnx_models(ov_models_dir, force=args.force)
        return 0

    if args.smoke_test:
        smoke_test_models(esr_exe, models_dir, input_img, gpu_id=args.gpu_id)
        return 0

    install_preconverted_models(models_dir, force=args.force)
    install_normal_models(models_dir, force=args.force)
    install_openvino_models(models_dir, ov_models_dir, force=args.force, verify=True)
    export_onnx_models(ov_models_dir, force=args.force)

    if not args.no_smoke_test:
        smoke_test_models(esr_exe, models_dir, input_img, gpu_id=args.gpu_id)

    return 0


if __name__ == "__main__":
    sys.exit(main())
