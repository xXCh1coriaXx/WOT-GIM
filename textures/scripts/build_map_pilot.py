"""Build isolated map texture and Cruiser Mk IV comparison archives."""

import argparse
import json
from contextlib import ExitStack
from io import BytesIO
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from zipfile import ZIP_STORED, ZipFile

import numpy as np
from PIL import Image

import ov_upscaler
from build_mod import DEFAULT_GAME_DIR, DEFAULT_TEXCONV, _extract_pkg_dds_as_rgba, _texconv_encode, build_texture_wotmod
from wot_common import build_dds_header, parse_dds_header, write_wotmod_stored
from wot_discovery import get_tank_spec_dict


ROOT = Path(__file__).resolve().parents[2]
OUTPUT = ROOT / "scratch" / "map_tank_pilot"
MODEL = "4x-PBRify_UpscalerSPANV4"
ROOF = "content/Buildings/hd_bld_SU_002_Cowshed/hd_bld_SU_002_Cowshed_roof_AM"
TERRAIN = (
    ("karelia_soil", "01_karelia.pkg", "maps/landscape/00_All_Outland_Tiles/Soil_Damaged_Big_10_AM.dds"),
    ("shared_rock", "shared_content_sandbox-part2.pkg", "maps/landscape/00_AllTerrain3_tiles/Rock_4_macro_AM.dds"),
)


def checked_dds(data):
    info = parse_dds_header(data)
    if info["fourcc"] not in {"DXT1", "DXT5"} or info["expected_size"] != len(data):
        raise ValueError(f"Unsupported or invalid DDS layout: {info}")
    return info


def upscaled_top(packages, package, entry, game_dir, work, tag, wrap, device):
    source = packages[package].read(entry)
    info = checked_dds(source)
    size = (2 * info["width"], 2 * info["height"])
    if max(size) > 4096:
        raise ValueError(f"2x target exceeds 4096 pixels: {entry} -> {size}")
    rgba = _extract_pkg_dds_as_rgba(packages, package, [entry], game_dir, DEFAULT_TEXCONV, work, tag)
    rgb = ov_upscaler.upscale_rgb_openvino(rgba.convert("RGB"), MODEL, compute_mode=device, wrap=wrap)
    target = rgb.resize(size, Image.Resampling.LANCZOS)
    alpha = rgba.getchannel("A").resize(size, Image.Resampling.LANCZOS)
    target.putalpha(alpha)
    encoded = _texconv_encode(target, info["fourcc"], "1", DEFAULT_TEXCONV, work, tag, include_header=True)
    result = checked_dds(encoded)
    expected = (*size, 1, info["fourcc"])
    if (result["width"], result["height"], result["mips"], result["fourcc"]) != expected:
        raise ValueError(f"Unexpected encoded top mip for {entry}: {result}")
    with Image.open(BytesIO(encoded)) as dds:
        actual_alpha = dds.convert("RGBA").getchannel("A")
        alpha_error = np.abs(np.asarray(actual_alpha, dtype=np.int16) - np.asarray(alpha, dtype=np.int16))
    if alpha_error.mean() > 8 or (alpha.getextrema() == (255, 255) and alpha_error.max() != 0):
        raise ValueError(f"Unexpected encoded alpha error for {entry}: MAE {alpha_error.mean():.2f}")
    print(f"{entry}: {info['width']}x{info['height']} -> {size[0]}x{size[1]} {info['fourcc']}; "
          f"top alpha MAE {alpha_error.mean():.2f}", flush=True)
    return source, info, encoded, result


def write_archive(name, entries):
    path = OUTPUT / f"{name}.wotmod"
    size = write_wotmod_stored(str(path), entries, meta={
        "id": f"local.pilot.{name}",
        "name": name,
        "version": "1.0.0",
    })
    with ZipFile(path) as archive:
        if archive.namelist() != sorted(["meta.xml", *entries]):
            raise ValueError(f"Unexpected entries in {path}")
        metadata = archive.infolist()
        if archive.testzip() or any(item.compress_type != ZIP_STORED for item in metadata):
            raise ValueError(f"Invalid ZIP_STORED archive: {path}")
        for entry, data in entries.items():
            if archive.read(entry) != data:
                raise ValueError(f"Archive entry differs from expected data: {entry}")
    print(f"{path}: {len(entries)} DDS entries, {size:,} bytes", flush=True)
    return path


def build_maps(game_dir, device):
    package_dir = Path(game_dir) / "res" / "packages"
    with ExitStack() as stack:
        work = stack.enter_context(TemporaryDirectory(dir=OUTPUT))
        names = [package for _, package, _ in TERRAIN] + ["02_malinovka.pkg", "02_malinovka_hd.pkg"]
        packages = {name: stack.enter_context(ZipFile(package_dir / name)) for name in names}
        for tag, package, entry in TERRAIN:
            source, info, encoded, result = upscaled_top(packages, package, entry, game_dir, work, tag, True, device)
            header = build_dds_header(result["width"], result["height"], info["mips"] + 1, info["fourcc"])
            data = header + encoded[128:] + source[128:]
            checked_dds(data)
            write_archive(tag, {f"res/{entry}": data})

        hd_entry, sd_entry = f"{ROOF}_hd.dds", f"{ROOF}.dds"
        source, info, encoded, _ = upscaled_top(
            packages, "02_malinovka_hd.pkg", hd_entry, game_dir, work, "malinovka_roof", False, device
        )
        sd = packages["02_malinovka.pkg"].read(sd_entry)
        sd_info = checked_dds(sd)
        if (info["mips"] != 1 or info["fourcc"] != sd_info["fourcc"]
                or (info["width"], info["height"]) != (2 * sd_info["width"], 2 * sd_info["height"])):
            raise ValueError("Unexpected Malinovka source split")
        header = build_dds_header(info["width"], info["height"], sd_info["mips"] + 1, info["fourcc"])
        tail = header + source[128:] + sd[128:]
        checked_dds(tail)
        write_archive("malinovka_roof", {f"res/{hd_entry}": encoded, f"res/{sd_entry}": tail})


def build_tanks(game_dir, config):
    entry = next(entry for entry in config["tanks"] if entry["key"] == "cruiser_iv")
    spec = get_tank_spec_dict(entry, game_dir)
    am_model, anm_model = config["am_model"], config["anm_model"]
    with TemporaryDirectory(dir=OUTPUT) as work:
        cache = Path(work) / "cache"
        cache.mkdir()
        for name, _, _, _, width, height, _, kind in spec["textures"]:
            stem = Path(name).name
            model = anm_model if kind == "ANM" else am_model
            candidates = [f"{stem}_{model}_{width}x{height}.png"]
            if model in {"4x-Normal-RG0-DXT5nm", "ultrasharp-4x"}:
                candidates.append(f"{stem}_{width}x{height}.png")
            for filename in candidates:
                source = ROOT / "cache_upscaled" / filename
                if source.is_file():
                    copyfile(source, cache / filename)
                    break
        clean_archive = build_texture_wotmod(
            "cruiser_iv", game_dir=game_dir, out_dir=work, cache_dir=str(cache),
            am_model=am_model, anm_model=anm_model, mark_badges=False, tank_spec=spec,
            gpu_id=config["gpu_id"], use_npu=config["use_npu"], compute_mode=config["compute_mode"],
            cpu_workers=1,
        )
        split_tank_archive(clean_archive)


def split_tank_archive(clean_archive):
    prefix = "res/vehicles/british/GB59_Cruiser_Mk_IV/"
    stems = ("chassis_01", "guns", "hull_01", "turret_01")
    with ZipFile(clean_archive) as source:
        groups = {}
        for kind in ("AM", "ANM"):
            group = {}
            for stem in stems:
                base = f"{prefix}Cruiser_Mk_IV_{stem}_{kind}"
                sd, hd = f"{base}.dds", f"{base}_hd.dds"
                group[sd], group[hd] = source.read(sd), source.read(hd)
                a, b = checked_dds(group[sd]), checked_dds(group[hd])
                if (b["mips"] != 1 or a["fourcc"] != b["fourcc"]
                        or (b["width"], b["height"]) != (2 * a["width"], 2 * a["height"])):
                    raise ValueError(f"Unexpected Cruiser Mk IV source split: {base}")
            groups[kind] = group
    am_path = write_archive("cruiser_iv_am", groups["AM"])
    anm_path = write_archive("cruiser_iv_anm", groups["ANM"])
    both_path = write_archive("cruiser_iv_am_anm", {**groups["AM"], **groups["ANM"]})
    with ZipFile(both_path) as both:
        for kind, archive in (("AM", am_path), ("ANM", anm_path)):
            with ZipFile(archive) as single:
                if any(single.read(path) != both.read(path) for path in groups[kind]):
                    raise ValueError(f"Cruiser Mk IV {kind} payloads differ across comparison archives")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--game-dir")
    parser.add_argument("--device", choices=("gpu", "npu", "cpu"), default="gpu")
    args = parser.parse_args()
    config = json.loads((ROOT / "config.json").read_text(encoding="utf-8-sig"))
    game_dir = args.game_dir or config.get("game_dir", DEFAULT_GAME_DIR)
    OUTPUT.mkdir(parents=True, exist_ok=True)
    ov_upscaler.OV_CACHE_DIR = str(OUTPUT / "openvino_cache")
    build_tanks(game_dir, config)
    build_maps(game_dir, args.device)
    print("Vanilla comparison uses neither Cruiser Mk IV override.")


if __name__ == "__main__":
    main()
