"""Build and validate the shared attachment texture WOTMOD."""

import json
import os
import xml.etree.ElementTree as ET
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZIP_STORED, ZipFile

from build_mod import _check_cancel
from map_textures import (
    MODEL, _normal_map_model, _resolve_map_model, checked_dds,
    upscaled_companion, upscaled_top,
)
from wot_common import build_dds_header, calc_dxt_mip_size, parse_dds_header, write_wotmod_stored
from wot_discovery import is_map_normal, map_upscale_factor

ATTACHMENT_WOTMOD = "wotgim_attachments.wotmod"
_PREFIX = "WOT G.I.M attachment build\n"


def _dds_header(archive, member):
    info = archive.getinfo(member)
    with archive.open(info) as source:
        dds = parse_dds_header(source.read(128))
    if dds["fourcc"] not in {"DXT1", "DXT5"} or dds["expected_size"] != info.file_size:
        raise ValueError(f"Unsupported or invalid DDS layout: {member}")
    return info, dds


def _assets_and_recipe(assets, scale, model, *, verify_members=True):
    if type(scale) is not int or scale not in (2, 4):
        raise ValueError("Attachment scale must be 2× or 4×")
    records = {}
    for asset in assets:
        entry = asset["entry"]
        if (not entry or entry.startswith("/") or "\\" in entry
                or any(part in ("", ".", "..") for part in entry.split("/"))):
            raise ValueError(f"Invalid attachment texture entry: {entry}")
        if asset.get("companions") or asset.get("atlases"):
            raise ValueError(f"Unsupported attachment companions or atlas: {entry}")
        old = records.get(entry)
        if old is not None and old != asset:
            raise ValueError(f"Conflicting attachment sources: {entry}")
        records[entry] = asset
    if not records:
        raise ValueError("Select attachment textures to build")
    recipe = {"version": 1, "scale": scale, "model": _resolve_map_model(model),
              "normal_model": _normal_map_model(), "sources": {}}
    members = set()
    with ExitStack() as stack:
        packages = {}
        def source(record):
            package = os.path.normcase(os.path.abspath(os.fspath(record["package"])))
            archive = packages.get(package)
            if archive is None:
                archive = stack.enter_context(ZipFile(package))
                packages[package] = archive
            member = record["entry"]
            info, dds = _dds_header(archive, member)
            if verify_members:
                checked_dds(archive.read(info))
            if member in members:
                raise ValueError(f"Duplicate attachment output: {member}")
            members.add(member)
            return {"package": package, "entry": member, "crc": info.CRC,
                    "size": info.file_size, "width": dds["width"], "height": dds["height"],
                    "mips": dds["mips"], "fourcc": dds["fourcc"]}
        for entry, asset in sorted(records.items()):
            high = source(asset)
            if is_map_normal(entry) and high["fourcc"] != "DXT5":
                raise ValueError(f"Normal texture requires DXT5: {entry}")
            if (high["width"], high["height"]) != (asset["width"], asset["height"]):
                raise ValueError(f"Source dimensions changed: {entry}")
            factor = map_upscale_factor(entry, high["width"], high["height"], scale)
            low = asset.get("low")
            if bool(asset.get("split")) != bool(low):
                raise ValueError(f"Invalid split source: {entry}")
            low_info = source(low) if low else None
            if low_info and (high["mips"] != 1 or high["fourcc"] != low_info["fourcc"] or
                    (high["width"], high["height"]) != (2 * low_info["width"], 2 * low_info["height"])):
                raise ValueError(f"Invalid split mip chain: {entry}")
            recipe["sources"][entry] = {"high": high, "low": low_info, "factor": factor}
    return records, recipe


def _metadata(recipe):
    root = ET.Element("root")
    for key, value in (("id", "wotgim_attachments"), ("version", "1.1.0"),
                       ("name", "WOT G.I.M attachment textures"),
                       ("description", "Upscaled attachment textures")):
        ET.SubElement(root, key).text = value
    root.append(ET.Comment(_PREFIX + json.dumps(recipe, sort_keys=True, separators=(",", ":")).replace("--", r"\u002d\u002d")))
    return ET.tostring(root, encoding="utf-8") + b"\n"


def is_attachment_archive(path):
    """Recognize our archive even when its source recipe is no longer current."""
    try:
        with ZipFile(path) as archive:
            parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True))
            root = ET.fromstring(archive.read("meta.xml"), parser=parser)
            return (root.findtext("id") == "wotgim_attachments" and
                    any(child.tag is ET.Comment and (child.text or "").startswith(_PREFIX)
                        for child in root))
    except (OSError, KeyError, ET.ParseError, BadZipFile):
        return False


def attachment_archive_matches(path, assets, *, scale=2, model=MODEL, verify_members=True):
    """Check recipe and headers; deep validation also checks full preserved mip tails."""
    try:
        _, recipe = _assets_and_recipe(assets, scale, model, verify_members=verify_members)
        with ZipFile(path) as archive, ExitStack() as stack:
            if archive.comment:
                raise ValueError("Unexpected ZIP comment")
            parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True))
            root = ET.fromstring(archive.read("meta.xml"), parser=parser)
            comments = [child.text[len(_PREFIX):] for child in root
                        if child.tag is ET.Comment and (child.text or "").startswith(_PREFIX)]
            if root.findtext("id") != "wotgim_attachments" or len(comments) != 1 or json.loads(comments[0]) != recipe:
                raise ValueError("Attachment source recipe changed")
            expected = {"meta.xml"}
            packages = {}
            def read_source(info):
                package = info["package"]
                if package not in packages:
                    packages[package] = stack.enter_context(ZipFile(package))
                return packages[package].read(info["entry"])
            def validate(entry, dimensions, mips, fourcc, tail):
                name = "res/" + entry
                _, dds = _dds_header(archive, name)
                data = archive.read(name) if verify_members else None
                if ((dds["width"], dds["height"], dds["mips"], dds["fourcc"]) != (*dimensions, mips, fourcc)
                        or (verify_members and not data[128:].endswith(tail))):
                    raise ValueError(f"Invalid attachment texture: {entry}")
                expected.add("res/" + entry)
            for entry, item in recipe["sources"].items():
                high, low, factor = item["high"], item["low"], item["factor"]
                dims = (high["width"] * factor, high["height"] * factor)
                extra = factor.bit_length() - 1
                vanilla = read_source(high)[128:] if verify_members else b""
                if low:
                    if verify_members:
                        vanilla += read_source(low)[128:]
                    validate(entry, dims, 1, high["fourcc"], b"")
                    validate(low["entry"], (dims[0] // 2, dims[1] // 2), low["mips"] + extra,
                             high["fourcc"], vanilla)
                else:
                    validate(entry, dims, high["mips"] + extra, high["fourcc"], vanilla)
            infos = archive.infolist()
            if (len(infos) != len(expected) or set(archive.namelist()) != expected
                    or any(info.compress_type != ZIP_STORED for info in infos)):
                raise ValueError("Unexpected attachment archive members or compression")
    except (OSError, ValueError, KeyError, TypeError, ET.ParseError, BadZipFile, NotImplementedError) as err:
        return False, f"Attachment verification failed: {err}"
    return True, f"Verified {len(recipe['sources'])} attachment textures"


def build_attachment_wotmod(game_dir, out_dir, assets, *, compute_mode="auto", e_cores_only=True,
                            progress_cb=None, cancel_event=None, scale=2, model=MODEL, cache_dir=None):
    """Build one shared archive and atomically replace it only after validation."""
    records, recipe = _assets_and_recipe(assets, scale, model)
    output = Path(out_dir) / ATTACHMENT_WOTMOD
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists() and not is_attachment_archive(output):
        raise ValueError(f"Refusing to overwrite an unrecognized archive: {output}")
    def entries(work):
        with ExitStack() as stack:
            packages = {}
            def package(path):
                if path not in packages:
                    packages[path] = stack.enter_context(ZipFile(path))
                return packages[path]
            for index, (entry, asset) in enumerate(sorted(records.items()), 1):
                _check_cancel(cancel_event)
                package(asset["package"])
                item = recipe["sources"][entry]
                factor = item["factor"]
                low = asset.get("low")
                low_data = package(low["package"]).read(low["entry"]) if low else b""
                tag = f"attachment_{index}"
                if is_map_normal(entry):
                    original, info, top_data, top = upscaled_companion(
                        packages, asset["package"], entry, "nm", game_dir, work, tag, compute_mode, scale,
                        e_cores_only=e_cores_only, cancel_event=cancel_event, eff_scale_override=factor,
                        cache_dir=cache_dir)
                else:
                    original, info, top_data, top = upscaled_top(
                        packages, asset["package"], entry, game_dir, work, tag, False, compute_mode, scale,
                        e_cores_only=e_cores_only, cancel_event=cancel_event, model=model, eff_scale_override=factor,
                        cache_dir=cache_dir)
                extra = factor.bit_length() - 1
                width, height, fourcc = top["width"], top["height"], info["fourcc"]
                payload = top_data[128:] + original[128:] + low_data[128:]
                if low:
                    size = calc_dxt_mip_size(width, height, fourcc)
                    high_data = build_dds_header(width, height, 1, fourcc, is_hd=True) + payload[:size]
                    lower_data = build_dds_header(width // 2, height // 2, item["low"]["mips"] + extra, fourcc) + payload[size:]
                    checked_dds(high_data)
                    checked_dds(lower_data)
                    yield "res/" + entry, high_data
                    yield "res/" + low["entry"], lower_data
                else:
                    data = build_dds_header(width, height, info["mips"] + extra, fourcc) + payload
                    checked_dds(data)
                    yield "res/" + entry, data
                if progress_cb:
                    progress_cb({"phase": "attachments", "current": index, "total": len(records), "message": Path(entry).stem})
            yield "meta.xml", _metadata(recipe)
    with TemporaryDirectory(dir=output.parent) as work:
        staged = Path(work) / ATTACHMENT_WOTMOD
        write_wotmod_stored(str(staged), entries(work))
        valid, detail = attachment_archive_matches(staged, records.values(), scale=scale, model=model)
        if not valid:
            raise ValueError(detail)
        _check_cancel(cancel_event)
        if output.exists() and not is_attachment_archive(output):
            raise ValueError(f"Refusing to overwrite an unrecognized archive: {output}")
        os.replace(staged, output)
    return output
