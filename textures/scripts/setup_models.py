"""Build the three dynamic 4x ONNX texture models directly from source weights."""
import argparse
import collections
import hashlib
import io
import pickle
import struct
import tempfile
import urllib.request
import zipfile
from pathlib import Path
from typing import Sequence

import numpy as np


DEFAULT_ONNX_MODELS_DIR = Path(__file__).resolve().parents[2] / "tools" / "onnx_models"
SPAN_MODEL_NAME = "4x-PBRify_UpscalerSPANV4"
SPAN_PTH_URLS: tuple[str, ...] = (
    "https://huggingface.co/alexgenovese/upscalers/resolve/main/4x-PBRify_UpscalerSPANV4.pth",
    "https://github.com/Kim2091/PBRify_Remix/raw/main/Extras/Old_Models/4x-PBRify_UpscalerSPANV4.pth",
)
SRVGG_MODEL_NAME = "4xLSDIRCompactC3"

NCNN_FP16_TAG = b"\x47\x6b\x30\x01"  # 0x01306B47 little-endian FP16 weight block tag
EXPECTED_NORMAL_PTH_SIZE = 66_961_958

SRVGG_URL = "https://raw.githubusercontent.com/upscayl/custom-models/4b6d2cfa59c7442af115dfc6e50fd8d7d40b96ef/models/"
SRVGG_SHA256 = {
    ".param": "6e3795fb5b6c68b2c39822e78bf83b575c918f96e9db6c36934a79e7d491d5e1",
    ".bin": "692aa5e70c86522ce2d72b94f372751339a2fee65f515d06da5d496d8cf93667",
}
NORMAL_PTH_SOURCES: dict[str, tuple[str, int]] = {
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

MODELS = (SPAN_MODEL_NAME, BLENDED_NORMAL_MODEL, SRVGG_MODEL_NAME)


class _StubStorage:
    """Placeholder for serialized PyTorch storage metadata inside pickle stream."""

    def __init__(self, dtype_name: str, key: str, location: str, numel: int) -> None:
        self.dtype_name = dtype_name
        self.key = key
        self.location = location
        self.numel = int(numel)


class _TensorRef:
    """Placeholder for serialized PyTorch tensor metadata referencing a storage."""

    def __init__(self, storage: _StubStorage, offset: int, size: tuple[int, ...], stride: tuple[int, ...]) -> None:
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
        if (module, name) == ("collections", "OrderedDict"):
            return collections.OrderedDict
        raise pickle.UnpicklingError(f"Unexpected checkpoint type {module}.{name}")

    def persistent_load(self, saved_id: object) -> _StubStorage:
        if not isinstance(saved_id, tuple) or len(saved_id) < 5 or saved_id[0] != "storage":
            raise ValueError(f"Unsupported persistent_load record in .pth: {saved_id!r}")
        _, dtype_name, key, location, numel = saved_id[:5]
        return _StubStorage(str(dtype_name), str(key), str(location), int(numel))


def load_legacy_pth_state_dict(pth_bytes: bytes) -> "collections.OrderedDict[str, np.ndarray]":
    """Parses a legacy non-zip PyTorch .pth file into an OrderedDict of float32 numpy arrays."""
    f = io.BytesIO(pth_bytes)
    _magic = _LegacyTorchUnpickler(f).load()
    _proto = _LegacyTorchUnpickler(f).load()
    _sys_info = _LegacyTorchUnpickler(f).load()

    state_dict_refs = _LegacyTorchUnpickler(f).load()
    if not isinstance(state_dict_refs, dict):
        raise ValueError(f"Expected dict/OrderedDict state_dict, got {type(state_dict_refs)}")

    storage_keys = _LegacyTorchUnpickler(f).load()
    if not isinstance(storage_keys, list):
        raise ValueError(f"Expected storage_keys list, got {type(storage_keys)}")

    storages: dict[str, np.ndarray] = {}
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


def download_bytes(url: str, expected_size: int | None = None, timeout: int = 60,
                   sha256: str | None = None) -> bytes:
    """Downloads a URL into memory with optional exact byte-length and SHA-256 verification."""
    req = urllib.request.Request(url, headers={"User-Agent": "WoT-4K-ModelSetup/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        if resp.status != 200:
            raise RuntimeError(f"HTTP {resp.status} downloading {url}")
        data = resp.read()
    if expected_size is not None and len(data) != expected_size:
        raise ValueError(f"Downloaded {url}: got {len(data)} bytes, expected {expected_size}")
    if sha256 is not None and hashlib.sha256(data).hexdigest() != sha256:
        raise ValueError(f"SHA-256 mismatch for {url}: the download does not match the pinned model file and was discarded")
    return data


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
                np_dt = {"FloatStorage": "<f4", "HalfStorage": "<f2"}.get(ref.storage.dtype_name)
                if np_dt is None:
                    raise ValueError(f"Unsupported storage dtype {ref.storage.dtype_name!r} for {name!r}")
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
    sd: dict[str, np.ndarray], prefix: str
) -> tuple[np.ndarray, np.ndarray]:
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


def _np_span_forward(sd: dict[str, np.ndarray], x: np.ndarray) -> np.ndarray:
    """Pure-numpy reference forward pass for SPAN (4x, 6 SPAB blocks, no_norm)."""
    def _silu(t: np.ndarray) -> np.ndarray:
        return t / (1.0 + np.exp(-t))

    def _sigmoid(t: np.ndarray) -> np.ndarray:
        return 1.0 / (1.0 + np.exp(-t))

    def _spab(t: np.ndarray, idx: int) -> tuple[np.ndarray, np.ndarray]:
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


class _Graph:
    def __init__(self):
        self.nodes = []
        self.weights = []
        self.rgb = self.op("Div", self.op("Cast", self.op("Transpose", "input", perm=[0, 3, 1, 2]), to=1), 255)

    def op(self, kind, *args, **attrs):
        from onnx import helper, numpy_helper

        inputs = []
        for arg in args:
            if isinstance(arg, str):
                inputs.append(arg)
            else:
                name = f"w{len(self.weights)}"
                self.weights.append(numpy_helper.from_array(np.asarray(arg, dtype=np.float32), name))
                inputs.append(name)
        result = f"x{len(self.nodes)}"
        self.nodes.append(helper.make_node(kind, inputs, [result], **attrs))
        return result

    def conv(self, x, w, b):
        return self.op("Conv", x, w, b, pads=[w.shape[-1] // 2] * 4)

    def resize(self, x, scale):
        return self.op("Resize", x, "", [1, 1, scale, scale], mode="nearest",
                       coordinate_transformation_mode="asymmetric", nearest_mode="floor")

    def save(self, x, path, verify, reference=None):
        import onnx
        from onnx import TensorProto, helper

        x = self.op("Round", self.op("Mul", self.op("Clip", x, 0, 1), 255))
        self.op("Cast", self.op("Transpose", x, perm=[0, 2, 3, 1]), to=TensorProto.UINT8)
        self.nodes[-1].output[0] = "output"
        graph = helper.make_graph(self.nodes, path.stem,
            [helper.make_tensor_value_info("input", TensorProto.UINT8, ["N", "H", "W", 3])],
            [helper.make_tensor_value_info("output", TensorProto.UINT8, ["N", "4H", "4W", 3])], self.weights)
        model = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 17)], ir_version=8)
        onnx.checker.check_model(model)
        if verify:
            import onnxruntime as ort

            inp = np.random.default_rng(42).integers(256, size=(1, 5, 7, 3), dtype=np.uint8)
            sess = ort.InferenceSession(model.SerializeToString(), providers=["CPUExecutionProvider"])
            actual = sess.run(None, {"input": inp})[0]
            if reference:
                ref = reference(inp.transpose(0, 3, 1, 2).astype(np.float32) / 255)
                expected = np.rint(ref.transpose(0, 2, 3, 1).clip(0, 1) * 255)
            else:
                from onnx.reference import ReferenceEvaluator

                expected = ReferenceEvaluator(model).run(None, {"input": inp})[0]
            diff = np.abs(actual.astype(np.int16) - expected).max()
            if actual.shape != (1, 20, 28, 3) or diff > 1:
                raise ValueError(f"{path.name} verification failed: {actual.shape}, difference {diff}")
            print(f"{path.name}: max_abs_diff={diff}/255")
        onnx.save(model, path)


def build_span_onnx(pth_path, out_onnx, verify=True):
    sd = load_pth_state_dict(pth_path)
    g = _Graph()
    op = g.op
    x = feat = g.conv(g.rgb, *_fold_span_conv3xc(sd, "conv_1"))
    for i in range(1, 7):
        residual = x
        for j in range(1, 4):
            x = g.conv(x, *_fold_span_conv3xc(sd, f"block_{i}.c{j}_r"))
            if j == 1:
                first = x
            if j < 3:
                x = op("Mul", x, op("Sigmoid", x))
        x = op("Mul", op("Add", residual, x), op("Sub", op("Sigmoid", x), 0.5))
        if i == 1:
            block1 = x
    x = g.conv(x, *_fold_span_conv3xc(sd, "conv_2"))
    x = op("Concat", feat, x, block1, first, axis=1)
    for key in ("conv_cat", "upsampler.0"):
        x = g.conv(x, sd[key + ".weight"], sd[key + ".bias"])
    g.save(op("DepthToSpace", x, mode="CRD", blocksize=4), out_onnx, verify, lambda a: _np_span_forward(sd, a))


def build_rrdb_onnx(state_dict, out_onnx, verify=True):
    g = _Graph()
    op = g.op
    keys = list(state_dict)
    if len(keys) != 702 or any(not k.endswith(".weight") or k[:-6] + "bias" != b
                               for k, b in zip(keys[::2], keys[1::2])):
        raise ValueError("Expected 351 RRDB weight/bias pairs")
    weights = iter(state_dict.values())

    def conv(x):
        return g.conv(x, next(weights), next(weights))

    def activated(x):
        return op("LeakyRelu", conv(x), alpha=0.2)

    x = feat = conv(g.rgb)
    for _ in range(23):
        residual = x
        for _ in range(3):
            layers = [x]
            for _ in range(4):
                layers.append(activated(x))
                x = op("Concat", *layers, axis=1)
            x = op("Add", layers[0], op("Mul", conv(x), 0.2))
        x = op("Add", residual, op("Mul", x, 0.2))
    x = op("Add", feat, conv(x))
    for _ in range(2):
        x = activated(g.resize(x, 2))
    g.save(conv(activated(x)), out_onnx, verify)


def build_srvgg_onnx(param_path, bin_path, out_onnx, verify=True):
    g = _Graph()
    x = g.rgb
    with bin_path.open("rb") as f:
        for line in param_path.read_text().splitlines():
            parts = line.split()
            if not parts:
                continue
            kv = dict(t.split("=", 1) for t in parts[4:] if "=" in t)
            if parts[0] == "Convolution":
                channels, k = int(kv["0"]), int(kv["1"])
                w = _read_ncnn_weight_array(f, int(kv["6"])).reshape(channels, -1, k, k)
                x = g.conv(x, w, np.frombuffer(f.read(channels * 4), dtype="<f4"))
            elif parts[0] == "PReLU":
                slope = np.frombuffer(f.read(int(kv["0"]) * 4), dtype="<f4")
                x = g.op("PRelu", x, slope.reshape(-1, 1, 1))
        if f.read(1):
            raise ValueError("Unexpected trailing SRVGG weights")
    x = g.op("DepthToSpace", x, mode="CRD", blocksize=4)
    g.save(g.op("Add", x, g.resize(g.rgb, 4)), out_onnx, verify)


def install_onnx_models(onnx_dir, models=None, force=False, verify=True):
    onnx_dir = Path(onnx_dir)
    onnx_dir.mkdir(parents=True, exist_ok=True)
    for name in MODELS if models is None else models:
        if name not in MODELS:
            raise ValueError(f"Unknown model: {name}")
        target = onnx_dir / (name + ".onnx")
        if target.is_file() and target.stat().st_size and not force:
            continue
        with tempfile.TemporaryDirectory(dir=onnx_dir) as tmp:
            out = Path(tmp) / target.name
            if name == SPAN_MODEL_NAME:
                pth = out.with_suffix(".pth")
                try:
                    data = download_bytes(SPAN_PTH_URLS[0])
                except OSError:
                    data = download_bytes(SPAN_PTH_URLS[1])
                pth.write_bytes(data)
                build_span_onnx(pth, out, verify)
            elif name == BLENDED_NORMAL_MODEL:
                a, b = [load_legacy_pth_state_dict(download_bytes(url, size))
                        for url, size in NORMAL_PTH_SOURCES.values()]
                if a.keys() != b.keys():
                    raise ValueError("Incompatible normal model checkpoints")
                build_rrdb_onnx({k: (v + b[k]) * 0.5 for k, v in a.items()}, out, verify)
            else:
                param, binary = out.with_suffix(".param"), out.with_suffix(".bin")
                for path in (param, binary):
                    path.write_bytes(download_bytes(SRVGG_URL + path.name, sha256=SRVGG_SHA256[path.suffix]))
                build_srvgg_onnx(param, binary, out, verify)
            out.replace(target)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--onnx-dir", type=Path, default=DEFAULT_ONNX_MODELS_DIR)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--verify", action=argparse.BooleanOptionalAction, default=True)
    args = parser.parse_args()
    install_onnx_models(args.onnx_dir, force=args.force, verify=args.verify)
