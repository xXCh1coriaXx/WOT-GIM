"""Pure transformations for the unified core package. No filesystem or job state."""

from typing import Optional
from textures.scripts.wot_common import (
    TYPE_BOOL,
    TYPE_INT,
    TYPE_SECTION,
    TYPE_STRING,
    BWNode,
    bw_path_matches,
    decode_packed_xml,
    encode_packed_xml,
)


def _make_tdl_rule(
    pattern: str,
    allow_split: bool,
    lod_mode: int,
    category: Optional[str] = None,
    priority: Optional[int] = None,
) -> BWNode:
    rule = BWNode("rule", TYPE_SECTION)
    rule.children.append(BWNode("allowSplit", TYPE_BOOL, allow_split))
    if category is not None:
        rule.children.append(BWNode("category", TYPE_STRING, category))
    rule.children.append(BWNode("lodMode", TYPE_INT, lod_mode))
    if priority is not None:
        rule.children.append(BWNode("streamingPriority", TYPE_INT, priority))
    rule.children.append(BWNode("pattern", TYPE_STRING, pattern))
    return rule


def texture_rules(raw_tdl, active_specs):
    tdl_node = decode_packed_xml(raw_tdl)
    v_dir = next((c for c in tdl_node.children if c.name == "directory" and bw_path_matches(c, "vehicles")), None)
    if not v_dir:
        raise RuntimeError("Could not find <directory><path>vehicles in texture_detail_levels.xml")

    for spec in active_specs.values():
        nation = spec["nation"]
        vdir = spec["vehicle_dir"]
        nation_node = next((c for c in v_dir.children if c.name == "directory" and bw_path_matches(c, nation)), None)
        if not nation_node:
            nation_node = BWNode("directory", TYPE_SECTION)
            nation_node.children.append(BWNode("path", TYPE_STRING, nation))
            v_dir.children.append(nation_node)
        nation_node.children = [
            c for c in nation_node.children if not (c.name == "directory" and bw_path_matches(c, vdir))
        ]
        tank_node = BWNode("directory", TYPE_SECTION)
        tank_node.children.append(BWNode("path", TYPE_STRING, vdir))
        tank_node.children.append(_make_tdl_rule(".*", allow_split=True, lod_mode=0, category="tanks", priority=100))
        tank_node.children.append(_make_tdl_rule(r".*_HangarShadowMap\.dds$", allow_split=False, lod_mode=0))
        tank_node.children.append(_make_tdl_rule(r".*_ID\.dds$", allow_split=False, lod_mode=0))
        tank_node.children.append(_make_tdl_rule(r".*_T2DA\.dds$", allow_split=False, lod_mode=0))
        nation_node.children.append(tank_node)

    for dir_name in ("content", "maps", "vegetation"):
        target_dir = next((c for c in tdl_node.children if c.name == "directory" and bw_path_matches(c, dir_name)), None)
        if target_dir is None:
            continue
        for rule in target_dir.children:
            if rule.name != "rule":
                continue
            pat = rule.find_value("pattern")
            if pat == ".*" or (dir_name == "content" and pat == r".*_BAM\.dds"):
                rule.set_value("lodMode", 0, TYPE_INT)

    return encode_packed_xml(tdl_node)


def engine_settings(raw):
    e_node = decode_packed_xml(raw)
    streaming_node = e_node.find("renderer/streaming")
    if streaming_node is not None and streaming_node.children:
        for child in streaming_node.children:
            child.val_type = TYPE_INT
            child.value = 1
    else:
        for tier in ("MAX", "HIGH", "MEDIUM", "LOW", "MIN"):
            e_node.set_value(f"renderer/streaming/{tier}", 1, TYPE_INT)

    e_node.set_value("renderer/StreamedTexturePrecache/Mode", "OFF", TYPE_STRING)
    e_node.set_value("renderer/maxDetailDistance", 150, TYPE_INT)

    return encode_packed_xml(e_node)


def streaming_settings(raw, vram):
    s_node = decode_packed_xml(raw)
    s_node.set_value("enabled", True, TYPE_BOOL)
    s_node.set_value("flatteningFactor", vram["flatteningFactor"], TYPE_INT)
    s_node.set_value("nolimits", vram["nolimits"], TYPE_INT)
    s_node.set_value("loadrate", vram["loadrate"], TYPE_INT)
    s_node.set_value("textures/content", vram["textures_content"], TYPE_INT)
    s_node.set_value("textures/buildingTiles", 0, TYPE_INT)
    s_node.set_value("textures/tanks", vram["textures_tanks"], TYPE_INT)
    s_node.set_value("geometry/static", 0, TYPE_INT)
    s_node.set_value("geometry/tanks", vram["geometry_tanks"], TYPE_INT)
    mem_limits = s_node.find("memory_limits")
    if mem_limits is not None:
        for mem_prof in mem_limits.children:
            mem_prof.children = [c for c in mem_prof.children if c.name != "minScale"]
    s_node.children = [c for c in s_node.children if c.name != "minScale"]
    return encode_packed_xml(s_node)
