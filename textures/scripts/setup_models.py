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
DEFAULT_REALESRGAN = REPO_ROOT / "tools" / "realesrgan" / "realesrgan-ncnn-vulkan.exe"
DEFAULT_INPUT_IMG = REPO_ROOT / "tools" / "realesrgan" / "input.jpg"
TEMPLATE_PARAM_NAME = "realesrgan-x4plus.param"

NCNN_FP16_TAG = b"\x47\x6b\x30\x01"  # 0x01306B47 little-endian FP16 weight block tag
EXPECTED_RRDB_CONVS = 351
EXPECTED_RRDB_KEYS = 702
EXPECTED_RRDB_BIN_SIZE = 33_424_520
EXPECTED_NORMAL_PTH_SIZE = 66_961_958

PRECONVERTED_MODELS: Dict[str, str] = {
    "ultrasharp-4x": "https://raw.githubusercontent.com/upscayl/upscayl/main/resources/models/",
    "remacri-4x": "https://raw.githubusercontent.com/upscayl/upscayl/main/resources/models/",
    "4xNomos8kSC": "https://raw.githubusercontent.com/upscayl/custom-models/main/models/",
    "4x_NMKD-Siax_200k": "https://raw.githubusercontent.com/upscayl/custom-models/main/models/",
    "4xLSDIRCompactC3": "https://raw.githubusercontent.com/upscayl/custom-models/main/models/",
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

ALL_NEW_MODELS: List[str] = list(PRECONVERTED_MODELS.keys()) + list(NORMAL_PTH_SOURCES.keys()) + [BLENDED_NORMAL_MODEL]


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


def install_preconverted_models(models_dir: Path, force: bool = False) -> None:
    """Downloads pre-converted NCNN .param and .bin files for Albedo/Mask models."""
    print("[1/3] Installing pre-converted NCNN models...")
    for name, base_url in PRECONVERTED_MODELS.items():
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
    """Downloads .pth normal-map models, converts to NCNN FP16, and builds 50/50 DXT5nm blend."""
    print("[2/3] Installing & converting normal-map RRDB models (pure Python)...")
    template_param = models_dir / TEMPLATE_PARAM_NAME
    if not template_param.is_file():
        raise FileNotFoundError(f"Missing template param file: {template_param}")

    target_names = list(NORMAL_PTH_SOURCES.keys()) + [BLENDED_NORMAL_MODEL]
    all_present = all(
        (models_dir / f"{m}.param").is_file()
        and (models_dir / f"{m}.bin").is_file()
        and (models_dir / f"{m}.bin").stat().st_size == EXPECTED_RRDB_BIN_SIZE
        for m in target_names
    )
    if not force and all_present:
        for m in target_names:
            p_sz = (models_dir / f"{m}.param").stat().st_size
            b_sz = (models_dir / f"{m}.bin").stat().st_size
            print(f"  [OK] {m:<22} (cached) param={p_sz:,}B bin={b_sz:,}B")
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
        pairs = extract_conv_pairs(state_dict, conv_specs)
        parsed_pairs[name] = pairs

        out_param = models_dir / f"{name}.param"
        out_bin = models_dir / f"{name}.bin"
        shutil.copy2(template_param, out_param)
        written = write_ncnn_fp16_bin(pairs, out_bin)
        print(f"  [OK] {name:<22} converted param={out_param.stat().st_size:,}B bin={written:,}B")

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
    blend_param = models_dir / f"{BLENDED_NORMAL_MODEL}.param"
    blend_bin = models_dir / f"{BLENDED_NORMAL_MODEL}.bin"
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


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Install, convert, and smoke-test World of Tanks NCNN upscaling models."
    )
    parser.add_argument("--models-dir", type=Path, default=DEFAULT_MODELS_DIR, help="Target NCNN models directory")
    parser.add_argument("--realesrgan", type=Path, default=DEFAULT_REALESRGAN, help="Path to realesrgan-ncnn-vulkan.exe")
    parser.add_argument("--input", type=Path, default=DEFAULT_INPUT_IMG, help="Input image for smoke tests")
    parser.add_argument("--gpu-id", type=int, default=0, help="Vulkan GPU device index (default: 0)")
    parser.add_argument("--force", action="store_true", help="Re-download and reconvert models even if present")
    parser.add_argument("--smoke-test", action="store_true", help="Only run smoke tests on already-installed models")
    parser.add_argument("--no-smoke-test", action="store_true", help="Skip smoke tests after installation")
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    models_dir = args.models_dir.resolve()
    esr_exe = args.realesrgan.resolve()
    input_img = args.input.resolve()

    if args.smoke_test:
        smoke_test_models(esr_exe, models_dir, input_img, gpu_id=args.gpu_id)
        return 0

    install_preconverted_models(models_dir, force=args.force)
    install_normal_models(models_dir, force=args.force)

    if not args.no_smoke_test:
        smoke_test_models(esr_exe, models_dir, input_img, gpu_id=args.gpu_id)

    return 0


if __name__ == "__main__":
    sys.exit(main())
