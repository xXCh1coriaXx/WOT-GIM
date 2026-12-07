"""Build isolated map texture and Cruiser Mk IV comparison archives."""

import argparse
import json
from contextlib import ExitStack
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from zipfile import ZIP_STORED, ZipFile

import ov_upscaler
from build_mod import (
    DEFAULT_GAME_DIR,
    build_texture_wotmod,
)
from map_textures import (
    checked_dds,
    upscaled_top,
)
from wot_common import build_dds_header, write_wotmod_stored
from wot_discovery import get_tank_spec_dict


ROOT = Path(__file__).resolve().parents[2]
from app_paths import CACHE_DIR, CONFIG_PATH  # noqa: E402
OUTPUT = ROOT / "scratch" / "map_tank_pilot"
ROOF = "content/Buildings/hd_bld_SU_002_Cowshed/hd_bld_SU_002_Cowshed_roof_AM"
TERRAIN = (
    ("karelia_soil", "01_karelia.pkg", "maps/landscape/00_All_Outland_Tiles/Soil_Damaged_Big_10_AM.dds"),
    ("shared_rock", "shared_content_sandbox-part2.pkg", "maps/landscape/00_AllTerrain3_tiles/Rock_4_macro_AM.dds"),
)
TUNDRA_TERRAIN = (
    ("tundra_moss", "63_tundra.pkg", "maps/landscape/00_AllTerrain3_tiles/White_moss_02_AM.dds"),
    ("tundra_shared_ground", "shared_content_sandbox-part2.pkg", "maps/landscape/00_All_Outland_Tiles/PBS_Ground_59_macro_AM.dds"),
)
TUNDRA_SHED = "content/Buildings/hd_bld_SU_025_MineShed/hd_bld_SU_025_MineShed_AM"
TUNDRA_ROAD = (
    ("tundra_road", "maps/decals_pbs/PBS_Track_02_new_AM.dds"),
    ("tundra_road_soil", "maps/decals_pbs/PBS_Soil_Dark_AM.dds"),
)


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


def build_unsplit(packages, game_dir, work, asset, device, *, wrap, mark_badges=False):
    tag, package, entry = asset
    source, info, encoded, result = upscaled_top(
        packages, package, entry, game_dir, work, tag, wrap, device, mark_badges=mark_badges,
    )
    header = build_dds_header(result["width"], result["height"], info["mips"] + 1, info["fourcc"])
    data = header + encoded[128:] + source[128:]
    checked_dds(data)
    write_archive(tag, {f"res/{entry}": data})


def build_maps(game_dir, device, terrain=TERRAIN, prop=("malinovka_roof", "02_malinovka", ROOF)):
    package_dir = Path(game_dir) / "res" / "packages"
    prop_tag, map_name, prop_path = prop
    sd_package, hd_package = f"{map_name}.pkg", f"{map_name}_hd.pkg"
    with ExitStack() as stack:
        work = stack.enter_context(TemporaryDirectory(dir=OUTPUT))
        names = {package for _, package, _ in terrain} | {sd_package, hd_package}
        packages = {name: stack.enter_context(ZipFile(package_dir / name)) for name in names}
        for asset in terrain:
            build_unsplit(packages, game_dir, work, asset, device, wrap=True)

        hd_entry, sd_entry = f"{prop_path}_hd.dds", f"{prop_path}.dds"
        source, info, encoded, _ = upscaled_top(
            packages, hd_package, hd_entry, game_dir, work, prop_tag, False, device
        )
        sd = packages[sd_package].read(sd_entry)
        sd_info = checked_dds(sd)
        if (info["mips"] != 1 or info["fourcc"] != sd_info["fourcc"]
                or (info["width"], info["height"]) != (2 * sd_info["width"], 2 * sd_info["height"])):
            raise ValueError(f"Unexpected source split for {prop_path}")
        header = build_dds_header(info["width"], info["height"], sd_info["mips"] + 1, info["fourcc"])
        tail = header + source[128:] + sd[128:]
        checked_dds(tail)
        write_archive(prop_tag, {f"res/{hd_entry}": encoded, f"res/{sd_entry}": tail})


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
                source = Path(CACHE_DIR) / filename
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
    parser.add_argument("--device", choices=("gpu+npu", "gpu", "npu", "cpu"), default="gpu+npu")
    variants = parser.add_mutually_exclusive_group()
    variants.add_argument("--tundra", action="store_true", help="Only build environment variants for the Tundra replay")
    variants.add_argument("--tundra-road", action="store_true", help="Only build the Tundra road decal candidates")
    args = parser.parse_args()
    config = json.loads(Path(CONFIG_PATH).read_text(encoding="utf-8-sig"))
    game_dir = args.game_dir or config.get("game_dir", DEFAULT_GAME_DIR)
    OUTPUT.mkdir(parents=True, exist_ok=True)
    ov_upscaler.OV_CACHE_DIR = str(OUTPUT / "openvino_cache")
    if args.tundra_road:
        package = "shared_content-part3.pkg"
        mark_badges = bool(config.get("mark_badges", False))
        with (TemporaryDirectory(dir=OUTPUT) as work,
              ZipFile(Path(game_dir) / "res" / "packages" / package) as archive):
            for tag, entry in TUNDRA_ROAD:
                name = f"{tag}_marked" if mark_badges else tag
                build_unsplit({package: archive}, game_dir, work, (name, package, entry), args.device,
                              wrap=False, mark_badges=mark_badges)
        return
    if args.tundra:
        build_maps(game_dir, args.device, TUNDRA_TERRAIN, ("tundra_mine_shed", "63_tundra", TUNDRA_SHED))
        return
    build_tanks(game_dir, config)
    build_maps(game_dir, args.device)
    print("Vanilla comparison uses neither Cruiser Mk IV override.")


if __name__ == "__main__":
    main()
