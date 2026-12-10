"""Compare a matched pair of F10 render-target WTRC dumps.

  python -B shadows/compare_rt_dumps.py <baseline capture folder> <candidate capture folder>
  python -B shadows/compare_rt_dumps.py <baseline output.wtrc> <candidate output.wtrc>
  python -B shadows/compare_rt_dumps.py <base before.wtrc> <base after.wtrc> <candidate before.wtrc> <candidate after.wtrc>

Each capture folder must contain exactly one proxy-tagged before/after pair from
the same draw, target and pixel shader. Two folders compare the post-draw outputs
and first check that the pre-draw target inputs match. Two explicit files compare
post-draw outputs only; verify they are the same pass using draws.csv and the
shader index first. Four explicit paths preserve the pre-draw input check.
"""
from __future__ import annotations

import argparse
import re
import struct
import sys
from pathlib import Path

import numpy as np

WTRC_MAGIC = 0x43525457
WTRC_VERSION = 1
TOLERANCE = 1.0 / 255.0
BYTE_FORMATS = {27: ("RGBA8", "RGBA"), 28: ("RGBA8", "RGBA"), 29: ("RGBA8_SRGB", "RGBA"),
                61: ("R8", "R"), 87: ("BGRA8", "BGRA"), 91: ("BGRA8_SRGB", "BGRA")}
FLOAT_FORMATS = {2: ("RGBA32F", "<f4", "RGBA"), 10: ("RGBA16F", "<f2", "RGBA"),
                 16: ("RG32F", "<f4", "RG"), 34: ("RG16F", "<f2", "RG"),
                 41: ("R32F", "<f4", "R"), 54: ("R16F", "<f2", "R")}
PAIRED_NAME = re.compile(r"^rt_(before|after)_d(\d+)_o(\d+)_([0-9a-fA-F]{16})\.wtrc$")
LEGACY_NAME = re.compile(r"^rt_d(\d+)_o(\d+)_([0-9a-fA-F]{16})\.wtrc$")


def _read_header(path: Path) -> dict:
    with path.open("rb") as handle:
        header_bytes = handle.read(24)
    if len(header_bytes) < 24:
        raise ValueError(f"{path}: truncated WTRC header")
    magic, version, width, height, fmt, bpp = struct.unpack("<6I", header_bytes)
    if magic != WTRC_MAGIC:
        raise ValueError(f"{path}: not a WTRC dump (magic 0x{magic:08x})")
    if version != WTRC_VERSION:
        raise ValueError(f"{path}: unsupported WTRC version {version}")
    if not width or not height or not bpp:
        raise ValueError(f"{path}: invalid dimensions or bytes per pixel")
    expected = 24 + width * height * bpp
    actual = path.stat().st_size
    if actual != expected:
        raise ValueError(f"{path}: payload/file size is {actual} bytes; header requires {expected}")
    if fmt in BYTE_FORMATS:
        fmt_name, channels = BYTE_FORMATS[fmt]
        if len(channels) != bpp:
            raise ValueError(f"{path}: {fmt_name} expects {len(channels)} bytes per pixel, found {bpp}")
    elif fmt in FLOAT_FORMATS:
        fmt_name, dtype, channels = FLOAT_FORMATS[fmt]
        itemsize = np.dtype(dtype).itemsize
        if bpp % itemsize or bpp // itemsize != len(channels):
            raise ValueError(f"{path}: {fmt_name} has an unexpected {bpp}-byte pixel")
    else:
        raise ValueError(f"{path}: DXGI format {fmt} is not a supported color render target")
    return {"width": width, "height": height, "format": fmt, "format_name": fmt_name,
            "bpp": bpp, "channels": channels}


def _read_dump(path: Path) -> tuple[dict, np.ndarray]:
    info = _read_header(path)
    raw = path.read_bytes()
    if info["format"] in BYTE_FORMATS:
        pixels = np.frombuffer(raw, dtype=np.uint8, offset=24).reshape(info["height"], info["width"], info["bpp"])
    else:
        fmt_name, dtype, channels = FLOAT_FORMATS[info["format"]]
        pixels = np.frombuffer(raw, dtype=dtype, offset=24).reshape(info["height"], info["width"], len(channels)).astype(np.float64)
        if not np.isfinite(pixels).all():
            raise ValueError(f"{path}: {fmt_name} payload contains NaN or infinity")
    return info, pixels


def _pair_identity(path: Path) -> tuple | None:
    match = PAIRED_NAME.fullmatch(path.name)
    if match:
        return (match.group(1).lower(), int(match.group(2)), int(match.group(3)), match.group(4).lower())
    match = LEGACY_NAME.fullmatch(path.name)
    if match:
        return ("legacy", int(match.group(1)), int(match.group(2)), match.group(3).lower())
    return None


def _validate_capture_pair(a: Path, b: Path) -> str:
    ia, ib = _pair_identity(a), _pair_identity(b)
    if ia and ib and ia[0] in ("before", "after") and ib[0] in ("before", "after"):
        if ia[0] != "before" or ib[0] != "after" or ia[1:] != ib[1:]:
            raise ValueError("proxy-tagged files must be before/after dumps of the same draw, target slot and pixel shader")
        return f"proxy pair: draw {ia[1]}, target o{ia[2]}, PS {ia[3]}"
    elif ia and ib and ia[0] == ib[0] == "legacy" and ia[2:] == ib[2:]:
        return f"same output slot o{ia[2]} and pixel shader {ia[3]} (draw IDs may differ)"
    raise ValueError("capture-folder inputs need a tagged before/after pair with matching draw, target slot and pixel shader")


def _select_pair(folder: Path) -> tuple[Path, Path, str]:
    before = sorted(folder.glob("rt_before_d*_o*_*.wtrc"))
    after = sorted(folder.glob("rt_after_d*_o*_*.wtrc"))
    if len(before) != 1 or len(after) != 1:
        raise ValueError(f"{folder}: expected exactly one rt_before/rt_after pair, found {len(before)} and {len(after)}")
    return before[0], after[0], _validate_capture_pair(before[0], after[0])


def _output_slot(path: Path) -> int | None:
    identity = _pair_identity(path)
    return identity[2] if identity else None


def _compare_run_outputs(base_output: Path, candidate_output: Path,
                         base_input: Path | None = None, candidate_input: Path | None = None) -> int:
    if base_output.suffix.lower() != ".wtrc" or candidate_output.suffix.lower() != ".wtrc":
        raise ValueError("output inputs must be .wtrc files")
    base_slot, candidate_slot = _output_slot(base_output), _output_slot(candidate_output)
    if base_slot is not None and candidate_slot is not None and base_slot != candidate_slot:
        raise ValueError(f"render-target slots differ: baseline o{base_slot}, candidate o{candidate_slot}")
    if base_input and candidate_input:
        for label, inputs, outputs in (("baseline", base_input, base_output),
                                       ("candidate", candidate_input, candidate_output)):
            before_info, after_info = _read_header(inputs), _read_header(outputs)
            if any(before_info[key] != after_info[key] for key in ("width", "height", "format", "bpp")):
                raise ValueError(f"{label} before/after dumps do not describe the same render-target layout")
    output_result = compare(base_output, candidate_output)
    input_result = compare(base_input, candidate_input) if base_input and candidate_input else None
    target = output_result["header"]
    print(f"Baseline output:  {base_output}")
    print(f"Candidate output: {candidate_output}")
    if base_slot is not None and candidate_slot is not None:
        print(f"Output slot: o{base_slot}; baseline/candidate PS hashes may differ across shader builds")
    else:
        print("Output slot: explicit paths; confirm both dumps are the same pass")
    print(f"Target: {target['width']}x{target['height']} {target['format_name']} ({','.join(target['channels'])} stored order)")
    if input_result is None:
        print("Pre-draw input check: not supplied")
    else:
        print("Pre-draw input check:")
        _print_result(input_result)
        if not input_result["passed"]:
            print("Post-draw output comparison (informational):")
            _print_result(output_result)
            print("INCONCLUSIVE: pre-draw inputs differ beyond tolerance")
            return 2
    print("Post-draw output comparison:")
    _print_result(output_result)
    return 0 if output_result["passed"] else 1


def compare(before: Path, after: Path) -> dict:
    a_info, a = _read_dump(before)
    b_info, b = _read_dump(after)
    for key in ("width", "height", "format", "bpp"):
        if a_info[key] != b_info[key]:
            raise ValueError(f"captures differ in {key}: before={a_info[key]} after={b_info[key]}")
    if a.dtype == np.uint8:
        diff = np.abs(a.astype(np.int16) - b.astype(np.int16))
        maxima = diff.max(axis=(0, 1))
        passed = bool(np.all(maxima <= 1))
        max_delta = float(maxima.max()) / 255.0
        changed_pixels = int(np.count_nonzero(np.any(diff > 1, axis=2)))
        channel_deltas = {name: float(value) / 255.0 for name, value in zip(a_info["channels"], maxima)}
    else:
        diff = np.abs(a - b)
        maxima = diff.max(axis=(0, 1))
        passed = bool(np.all(maxima <= TOLERANCE))
        max_delta = float(maxima.max())
        changed_pixels = int(np.count_nonzero(np.any(diff > TOLERANCE, axis=2)))
        channel_deltas = {name: float(value) for name, value in zip(a_info["channels"], maxima)}
    return {"passed": passed, "max_delta": max_delta, "channel_deltas": channel_deltas,
            "changed_pixels": changed_pixels, "header": a_info}


def _delta_text(value: float, is_byte: bool) -> str:
    return f"{round(value * 255):g}/255 ({value:.9g})" if is_byte else f"{value:.9g}"


def _print_result(result: dict) -> None:
    is_byte = result["header"]["format"] in BYTE_FORMATS
    for channel, delta in result["channel_deltas"].items():
        print(f"  Max |delta| {channel}: {_delta_text(delta, is_byte)}")
    print(f"  Max |delta|: {_delta_text(result['max_delta'], is_byte)}; tolerance: 1/255")
    print(f"  Pixels over tolerance: {result['changed_pixels']}")
    print("  PASS" if result["passed"] else "  FAIL")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="+", type=Path,
                        help="two capture folders, two exact post-output files, or four before/after files")
    args = parser.parse_args(argv)
    try:
        if len(args.paths) == 2 and all(path.is_dir() for path in args.paths):
            base_before, base_after, base_match = _select_pair(args.paths[0])
            candidate_before, candidate_after, candidate_match = _select_pair(args.paths[1])
            print(f"Baseline capture match: {base_match}")
            print(f"Candidate capture match: {candidate_match}")
            return _compare_run_outputs(base_after, candidate_after, base_before, candidate_before)
        if len(args.paths) == 2 and all(path.is_file() for path in args.paths):
            for path in args.paths:
                identity = _pair_identity(path)
                if identity and identity[0] == "before":
                    raise ValueError("two-file mode compares post-draw outputs; use two capture folders or four paths for before/after pairs")
            return _compare_run_outputs(args.paths[0], args.paths[1])
        if len(args.paths) == 4 and all(path.is_file() for path in args.paths):
            base_before, base_after, candidate_before, candidate_after = args.paths
            base_match = _validate_capture_pair(base_before, base_after)
            candidate_match = _validate_capture_pair(candidate_before, candidate_after)
            print(f"Baseline capture match: {base_match}")
            print(f"Candidate capture match: {candidate_match}")
            return _compare_run_outputs(base_after, candidate_after, base_before, candidate_before)
        raise ValueError("use two capture folders, two exact post-output files, or four exact before/after files")
    except (OSError, ValueError, struct.error) as exc:
        print(f"Cannot compare RT dumps: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
