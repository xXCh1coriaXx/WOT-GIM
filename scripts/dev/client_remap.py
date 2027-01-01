"""Draft a client_manifest.json for a new game client. Read-only: it writes only to --out.

    python scripts/dev/client_remap.py --old-exe <stock 2.4.2.2 WorldOfTanks.exe> --client <new game folder> --out <folder>

Every exe site in client_manifest.json is located in the new exe by the bytes around it in the old stock exe
(the same method as commit e06d1da, done by script), then checked against the stock bytes the patchers expect.
Anything it cannot place with confidence is listed as "manual" and left at its old value. The output is a
draft: re-run it on the real client before committing it, and read docs/CLIENT_UPDATE.md.
"""

from __future__ import annotations

import argparse
import io
import json
import re
import struct
import sys
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter
from hashlib import sha256
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from shadows.wet_shading import MEMBERS as WET_MEMBERS  # noqa: E402

WINDOW = 48  # bytes of context on each side of a site
ANCHOR = 12  # length of the exact-match slices used to find candidates
MAX_HITS = 64  # an anchor that occurs more often than this tells nothing
MIN_SCORE = 0.60  # share of equal context bytes needed to accept a site
MIN_MARGIN = 0.05  # the best place must beat the runner-up by this much

# manifest key -> length of the patched bytes at the site (only used to size the context)
SITE_LENGTHS = {
    "OFF_PATCH_A1": 21, "OFF_LEGACY_A2": 15, "OFF_PATCH_A2_HOOK": 8, "OFF_PATCH_B": 4, "OFF_PATCH_C": 0x20,
    "OFF_PATCH_D_MAIN": 24, "OFF_PATCH_D_STEP": 20, "OFF_PATCH_E_ASM": 108, "OFF_SPLIT_WEIGHT_PATCHES": 5,
    "OFF_SHADOW_FOCUS_PATCHES": 13, "OFF_SNIPER_CORNER_CALL": 5, "OFF_SNIPER_RANGE_CALL": 5, "OFF_FIT_CORNERS": 16,
    "OFF_ASM_RADIUS_LOAD": 8, "OFF_ASM_INDEX_FILL": 43, "OFF_ASM_INDEX_UPLOAD": 24, "OFF_ASM_ROOT_WALK": 64, "OFF_ASM_ROOT_SEARCH": 105,
    "OFF_ASM_BOX_TEST": 49,     "OFF_ASM_ONE_CONST": 4, "OFF_ASM_ATLAS_SIZE": 4, "OFF_ASM_SPLIT_TABLES": 8,
}
CAVE_KEY = "OFF_PATCH_A2_CAVE"
CAVE_LENGTH = 26
# Which section's RVA delta the manifest stores under each name, and a key whose site lies in that section.
DELTAS = {"text_rva_delta": "OFF_PATCH_A1", "preset_rva_delta": "OFF_PATCH_C", "data_rva_delta": "OFF_PATCH_E_ASM"}
# (manifest list, member path in shaders.pkg), in the order build.py / particle_kernel.py index them
FXO_MEMBERS = {
    "fxo_sha256": [
        "shaders/shadow/dynamic_shadows.10.dx11.fxo", "shaders/shadow/dynamic_shadows.11.dx11.fxo",
        "shaders/std_effects/ssr.10.dx11.fxo", "shaders/terrain/terrain2_5_adaptive_mesh.10.dx11.fxo",
        "shaders/shadow/asm.10.dx11.fxo", "shaders/shadow/asm.11.dx11.fxo",
        "shaders/anti_aliasing/taa.10.dx11.fxo", "shaders/anti_aliasing/taa.11.dx11.fxo",
        "shaders/shadow/volumetric_shadows.10.dx11.fxo", "shaders/shadow/volumetric_shadows.11.dx11.fxo",
    ],
    "particle_sha256": ["shaders/wg_particles/default_particles.10.dx11.fxo", "shaders/gpu_particles/six_way_r.10.dx11.fxo"],
    "wet_tank_sha256": list(WET_MEMBERS),
}


class Pe:
    """The few PE facts the remap needs: sections, timestamp, image size."""

    def __init__(self, data: bytes):
        self.data = data
        e = struct.unpack_from("<I", data, 0x3C)[0]
        count, opt = struct.unpack_from("<H", data, e + 6)[0], struct.unpack_from("<H", data, e + 20)[0]
        self.timestamp = struct.unpack_from("<I", data, e + 8)[0]
        self.image_size = struct.unpack_from("<I", data, e + 24 + 56)[0]
        table = e + 24 + opt
        self.sections = []  # (name, rva, virtual size, raw offset, raw size)
        for i in range(count):
            name, vsize, rva, rsize, raw = struct.unpack_from("<8sIIII", data, table + 40 * i)
            self.sections.append((name.rstrip(b"\0").decode(), rva, vsize, raw, rsize))

    def section_at_raw(self, raw: int):
        return next((s for s in self.sections if s[3] <= raw < s[3] + s[4]), None)

    def section_at_rva(self, rva: int):
        return next((s for s in self.sections if s[1] <= rva < s[1] + max(s[2], s[4])), None)

    def rva_of(self, raw: int) -> int:
        sec = self.section_at_raw(raw)
        if sec is None:
            raise ValueError(f"offset {raw:#x} is outside every section")
        return raw - sec[3] + sec[1]

    def raw_of(self, rva: int) -> int:
        sec = self.section_at_rva(rva)
        if sec is None:
            raise ValueError(f"RVA {rva:#x} is outside every section")
        return rva - sec[1] + sec[3]

    def delta_at(self, raw: int) -> int:
        return self.rva_of(raw) - raw


def _flat(manifest: dict) -> list[tuple[str, int | None, int]]:
    """(key, list index or None, exe file offset) for every exe site except the cave."""
    sites = []
    for key in SITE_LENGTHS:
        value = manifest[key]
        if isinstance(value, list):
            sites += [(key, i, v) for i, v in enumerate(value)]
        else:
            sites.append((key, None, value))
    return sites


def _anchors(window: bytes):
    for start in range(0, max(1, len(window) - ANCHOR + 1), ANCHOR // 2):
        piece = window[start:start + ANCHOR]
        if len(set(piece)) >= 4:  # zero runs and padding match everywhere
            yield start, piece


def _score(old: bytes, new: bytes, old_start: int, new_start: int, length: int) -> float:
    a, b = old[old_start:old_start + length], new[new_start:new_start + length]
    return sum(x == y for x, y in zip(a, b)) / length if len(a) == len(b) == length else 0.0


def locate(old: bytes, new: bytes, offset: int, length: int) -> dict:
    """Find where the bytes around `offset` in `old` went in `new`."""
    start = max(0, offset - WINDOW)
    window = old[start:offset + length + WINDOW]
    votes: Counter[int] = Counter()
    for pos, piece in _anchors(window):
        at, hits = new.find(piece), 0
        while at != -1 and hits < MAX_HITS:
            votes[at - (start + pos)] += 1
            hits += 1
            at = new.find(piece, at + 1)
    ranked = sorted(((_score(old, new, start, start + d, len(window)), d) for d in votes), reverse=True)[:5]
    if not ranked:
        return {"status": "manual", "why": "no context bytes found in the new exe"}
    best_score, best = ranked[0]
    runner = ranked[1][0] if len(ranked) > 1 else 0.0
    status = "ok" if best_score >= MIN_SCORE and best_score - runner >= MIN_MARGIN else "manual"
    result = {"status": status, "offset": offset + best, "delta": best, "score": round(best_score, 3),
              "runner_up": round(runner, 3)}
    if status == "manual":
        result["why"] = "context match too weak or ambiguous"
        result["candidates"] = [{"offset": offset + d, "score": round(s, 3)} for s, d in ranked]
    return result


def locate_cave(old_pe: Pe, new_pe: Pe, new: bytes, old_offset: int) -> dict:
    """The A2 trampoline cave is 26 zero bytes in the padding after .text's code; keep its distance to the section end."""
    old_sec, new_sec = old_pe.section_at_raw(old_offset), new_pe.sections[0]
    if old_sec is None or old_sec[0] != ".text" or new_sec[0] != ".text":
        return {"status": "manual", "why": "cave is not in .text"}
    old_end, new_end = old_sec[3] + old_sec[4], new_sec[3] + new_sec[4]
    want = new_end - (old_end - old_offset)
    code_end = new_sec[3] + new_sec[2]  # file offset where the code ends
    limit = min(new_end, new_sec[3] + new_pe.sections[1][1] - new_sec[1])  # and where the mapped pages end
    for candidate in (want, *range((code_end + 15) & ~15, limit - CAVE_LENGTH + 1, 16)):
        if code_end <= candidate and candidate + CAVE_LENGTH <= limit and not any(new[candidate:candidate + CAVE_LENGTH]):
            how = "same distance from the section end" if candidate == want else "first free 16-byte slot"
            return {"status": "ok", "offset": candidate, "why": how}
    return {"status": "manual", "why": "no 26 zero bytes of padding after .text"}


def _sha(path: Path) -> str | None:
    if not path.is_file():
        return None
    digest = sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def read_client(client: Path) -> dict:
    version = ET.parse(client / "version.xml").getroot()
    info = {"CLIENT_VERSION": (version.findtext("version") or "").strip(),
            "CLIENT_BUILD": (version.findtext("meta/client") or "").strip(),
            "realm": (version.findtext("meta/realm") or "").strip()}
    paths = client / "paths.xml"
    if paths.is_file():
        node = ET.parse(paths).getroot().find("Paths/Path")
        info["MOD_DIRECTORY"] = Path((node.text or "").strip()).name if node is not None else ""
    return info


_DX_VARIANT = re.compile(r"\.(10|11)\.dx11\.fxo$")


def read_member(archive: zipfile.ZipFile, member: str) -> tuple[str, bytes] | None:
    """The effect file, or (Common Test 2.4.3 renamed them) the single `.1.dx11.fxo` that replaced the .10/.11 pair."""
    names = set(archive.namelist())
    for name in (member, _DX_VARIANT.sub(".1.dx11.fxo", member)):
        if name in names:
            return name, archive.read(name)
    return None


def stage_hashes(fxo: bytes) -> list[str] | None:
    sys.path.insert(0, str(REPO_ROOT))
    try:
        from shadows.effect import extract_stages

        with zipfile.ZipFile(io.BytesIO(fxo)) as effect:
            return [sha256(stage).hexdigest() for stage in extract_stages(effect.read("effect"))]
    except Exception:  # noqa: BLE001 - a diagnostic only
        return None


def shader_report(old_pkg: Path | None, new_pkg: Path, base: dict, manifest: dict, report: dict) -> None:
    """Hash every effect the builders patch, and compare its stages with the old client's when one is given."""
    if not new_pkg.is_file():
        report["manual"].append(f"{new_pkg} not found")
        return
    new_zip = zipfile.ZipFile(new_pkg)
    old_zip = zipfile.ZipFile(old_pkg) if old_pkg and old_pkg.is_file() else None
    report["shaders"] = []
    for list_key, members in FXO_MEMBERS.items():
        for i, member in enumerate(members):
            row = {"list": list_key, "index": i, "member": member}
            report["shaders"].append(row)
            got = read_member(new_zip, member)
            if got is None:
                row["status"] = "missing"
                report["manual"].append(f"{list_key}[{i}] {member}: not in the new shaders.pkg")
                continue
            name, data = got
            digest = sha256(data).hexdigest()
            row.update(status="unchanged" if digest == base[list_key][i] else "changed", resolved=name)
            manifest[list_key][i] = digest
            if old_zip is not None and (old := read_member(old_zip, member)) is not None:
                before, after = stage_hashes(old[1]), stage_hashes(data)
                if before is not None and after is not None:
                    row.update(old_stages=len(before), new_stages=len(after),
                               same_stages=len(set(before) & set(after)))
    renamed = sorted({r["member"] for r in report["shaders"] if r.get("resolved") not in (None, r["member"])})
    if renamed:
        report["notes"].append(
            f"{len(renamed)} effect files are now '.1.dx11.fxo' (the .10/.11 pair is gone): EffectSpec paths in "
            "shadows/build.py, particle_kernel.py and the proxy/recipe code that name .10/.11 files need updating")
    report["shaders_changed"] = [r["member"] for r in report["shaders"] if r.get("status") == "changed"]


def stock_checks(manifest: dict, new: bytes) -> list[dict]:
    """Compare the new offsets with the stock bytes the patchers expect there (independent of the context match)."""
    sys.path.insert(0, str(REPO_ROOT))
    try:
        from shadows import exe_patches as ep
    except Exception as error:  # noqa: BLE001 - optional extra check
        return [{"name": "import exe_patches", "ok": False, "why": str(error)}]
    sp = [("A1", manifest["OFF_PATCH_A1"], ep.STOCK_PATCH_A1), ("LEGACY_A2", manifest["OFF_LEGACY_A2"], ep.STOCK_LEGACY_A2),
          ("A2_HOOK", manifest["OFF_PATCH_A2_HOOK"], ep.STOCK_PATCH_A2_HOOK),
          ("D_MAIN", manifest["OFF_PATCH_D_MAIN"], ep.STOCK_PATCH_D_MAIN), ("D_STEP", manifest["OFF_PATCH_D_STEP"], ep.STOCK_PATCH_D_STEP),
          ("E_ASM", manifest["OFF_PATCH_E_ASM"], ep.STOCK_PATCH_E_ASM)]
    sp += [(f"B[{i}]", o, ep.STOCK_PATCH_B) for i, o in enumerate(manifest["OFF_PATCH_B"])]
    sp += [(f"SPLIT_WEIGHT[{i}]", o, s) for i, (o, s, _) in enumerate(_pair(manifest["OFF_SPLIT_WEIGHT_PATCHES"], ep.SPLIT_WEIGHT_PATCHES))]
    sp += [(f"SHADOW_FOCUS[{i}]", o, s) for i, (o, s, _) in enumerate(_pair(manifest["OFF_SHADOW_FOCUS_PATCHES"], ep.SHADOW_FOCUS_PATCHES))]
    for i, off in enumerate(manifest["OFF_PATCH_C"]):  # the 16 values after the header; the flag word is at +0
        sp.append((f"C[{i}] header", off, struct.pack("<I", 1)))
        sp.append((f"C[{i}] values", off + 0x0C, ep.STOCK_PATCH_C_01 if i < 2 else ep.STOCK_PATCH_C_2))
    return [{"name": n, "ok": new[o:o + (4 if n == "SHADOW_FOCUS[0]" else len(s))] == s[:4 if n == "SHADOW_FOCUS[0]" else None],
             "offset": o} for n, o, s in sp]  # SHADOW_FOCUS[0] ends in a rip-relative displacement that moves


def _pair(offsets, patches):
    return [(o, patch[1], patch[2]) for o, patch in zip(offsets, patches)]


def _infer_from_siblings(old: bytes, new: bytes, found_sites: list) -> None:
    """Tables and neighbouring patches move together: a weak entry takes the shift its placed siblings agree on."""
    for key in {k for k, i, _, _ in found_sites if i is not None}:
        group = [entry for entry in found_sites if entry[0] == key]
        shifts = Counter(f["delta"] for _, _, _, f in group if f["status"] == "ok")
        if not shifts:
            continue
        delta = shifts.most_common(1)[0][0]
        for entry in group:
            _, _, offset, found = entry
            length = SITE_LENGTHS[key]
            if found["status"] == "manual" and _score(old, new, offset - WINDOW, offset - WINDOW + delta, 2 * WINDOW + length) >= 0.5:
                found.update(status="inferred", offset=offset + delta, delta=delta)


    placed = [(o, f["delta"]) for _, _, o, f in found_sites if f["status"] == "ok"]
    for key, index, offset, found in found_sites:  # a weak site right next to a placed one moved with it
        near = min(((abs(o - offset), d) for o, d in placed if o != offset), default=None)
        if found["status"] == "manual" and near and near[0] <= 0x100:
            if _score(old, new, offset - WINDOW, offset - WINDOW + near[1], 2 * WINDOW + SITE_LENGTHS[key]) >= 0.2:
                found.update(status="inferred", offset=offset + near[1], delta=near[1])


def remap(old_exe: Path, client: Path, base: dict, new_exe: Path | None = None, old_client: Path | None = None) -> tuple[dict, dict]:
    old, new = old_exe.read_bytes(), (new_exe or client / "win64" / "WorldOfTanks.exe").read_bytes()
    old_pe, new_pe = Pe(old), Pe(new)
    manifest = json.loads(json.dumps(base))
    report: dict = {"sites": [], "notes": [], "manual": []}

    found_sites = [(key, index, offset, locate(old, new, offset, SITE_LENGTHS[key])) for key, index, offset in _flat(base)]
    _infer_from_siblings(old, new, found_sites)
    for key, index, offset, found in found_sites:
        report["sites"].append({"key": key, "index": index, "old": offset, **found})
        if found["status"] in ("ok", "inferred"):
            if index is None:
                manifest[key] = found["offset"]
            else:
                manifest[key][index] = found["offset"]
            if found["status"] == "inferred":
                report["notes"].append(f"{key}{'' if index is None else f'[{index}]'} placed with its neighbours' shift; confirm it with the stock-byte checks")
        else:
            report["manual"].append(f"{key}{'' if index is None else f'[{index}]'}: {found['why']}")

    cave = locate_cave(old_pe, new_pe, new, base[CAVE_KEY])
    report["sites"].append({"key": CAVE_KEY, "index": None, "old": base[CAVE_KEY], **cave})
    if cave["status"] == "ok":
        manifest[CAVE_KEY] = cave["offset"]
    else:
        report["manual"].append(f"{CAVE_KEY}: {cave['why']}")

    for name, rva in base["cpu_opt_rva"].items():  # RVAs: map through the sections, then locate like the others
        try:
            found = locate(old, new, old_pe.raw_of(rva), 16)
        except ValueError as error:
            found = {"status": "manual", "why": str(error)}
        if found["status"] == "ok":
            found["offset"] = new_pe.rva_of(found["offset"])  # shown as RVAs, like the manifest
            manifest["cpu_opt_rva"][name] = found["offset"]
        report["sites"].append({"key": f"cpu_opt_rva.{name}", "index": None, "old": rva, **found})
        if found["status"] != "ok":
            report["manual"].append(f"cpu_opt_rva.{name}: {found['why']}")

    for name, key in DELTAS.items():
        site = manifest[key][0] if isinstance(manifest[key], list) else manifest[key]
        manifest[name] = new_pe.delta_at(site)
    focus = manifest["OFF_SHADOW_FOCUS_PATCHES"][0]
    manifest["SHADOW_FOCUS_LOAD_DISP"] = struct.unpack_from("<i", new, focus + 4)[0]
    manifest["ASM_RADIUS_STOCK_DISP"] = struct.unpack_from("<i", new, manifest["OFF_ASM_RADIUS_LOAD"] + 4)[0]
    manifest["pe_timestamp"], manifest["image_size"] = new_pe.timestamp, new_pe.image_size
    manifest["STOCK_EXE_SHA256"] = sha256(new).hexdigest()
    manifest["STOCK_ENGINE_SHA256"] = _sha(client / "res/engine_config.xml") or base["STOCK_ENGINE_SHA256"]
    manifest["STOCK_STREAMING_SHA256"] = _sha(client / "res/streaming_config.xml") or base["STOCK_STREAMING_SHA256"]

    info = read_client(client)
    for key in ("CLIENT_VERSION", "CLIENT_BUILD", "MOD_DIRECTORY"):
        if info.get(key):
            manifest[key] = info[key]
    report["client"] = info

    pkg = client / "res/packages/shaders.pkg"
    shader_report(old_client / "res/packages/shaders.pkg" if old_client else None, pkg, base, manifest, report)
    report["checks"] = stock_checks(manifest, new)
    for name, key in (("engine_config.xml", "STOCK_ENGINE_SHA256"), ("streaming_config.xml", "STOCK_STREAMING_SHA256")):
        if manifest[key] != base[key]:
            report["notes"].append(f"{name} changed: the config patcher's stock baseline needs a review")
    return manifest, report


def render(report: dict) -> str:
    lines = [f"Client: {report['client']}", ""]
    ok = [s for s in report["sites"] if s["status"] in ("ok", "inferred")]
    moved = [s for s in ok if s.get("offset") != s["old"]]
    lines.append(f"Exe sites placed: {len(ok)}/{len(report['sites'])}, moved: {len(moved)}")
    for s in report["sites"]:
        tag = f"[{s['index']}]" if s["index"] is not None else ""
        where = f"{s['old']:#x} -> {s['offset']:#x}" if s["status"] != "manual" else f"{s['old']:#x} -> ?"
        lines.append(f"  {s['status']:6} {s['key']}{tag} {where} {s.get('score', '')}".rstrip())
    bad = [c for c in report["checks"] if not c["ok"]]
    lines += ["", f"Stock-byte checks: {len(report['checks']) - len(bad)}/{len(report['checks'])} match"]
    lines += [f"  MISMATCH {c['name']} at {c.get('offset', 0):#x} {c.get('why', '')}" for c in bad]
    lines += ["", "Shader effects (old .10/.11 files vs the new package):"]
    for row in report.get("shaders", []):
        stages = f" stages {row['old_stages']}->{row['new_stages']}, identical {row['same_stages']}" if "old_stages" in row else ""
        name = row["member"].split("/")[-1] + ("" if row.get("resolved") in (None, row["member"]) else f" (now {row['resolved'].split('/')[-1]})")
        lines.append(f"  {row['status']:9} {name}{stages}")
    lines += [f"Shaders changed: {len(report['shaders_changed'])} of {len(report.get('shaders', []))}"]
    lines += ["", "Needs manual work:"] + [f"  {m}" for m in report["manual"]] if report["manual"] else ["", "Needs manual work: none"]
    lines += [f"Note: {n}" for n in report["notes"]]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--old-exe", required=True, type=Path, help="stock WorldOfTanks.exe the current manifest was made from")
    parser.add_argument("--client", required=True, type=Path, help="the new game folder (read only)")
    parser.add_argument("--out", required=True, type=Path, help="scratch folder for the draft manifest and report")
    parser.add_argument("--new-exe", type=Path, help="exe to read instead of <client>/win64/WorldOfTanks.exe (self-tests)")
    parser.add_argument("--old-client", type=Path, help="the old game folder, to compare shader stages with")
    parser.add_argument("--manifest", type=Path, default=REPO_ROOT / "client_manifest.json")
    args = parser.parse_args(argv)
    base = json.loads(args.manifest.read_text("utf-8"))
    if _sha(args.old_exe) != base["STOCK_EXE_SHA256"]:
        print("WARNING: --old-exe is not the stock exe in the manifest; contexts may include patched bytes", file=sys.stderr)
    manifest, report = remap(args.old_exe, args.client, base, args.new_exe, args.old_client)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "client_manifest.draft.json").write_text(json.dumps(manifest, indent=2) + "\n", "utf-8")
    (args.out / "remap_report.json").write_text(json.dumps(report, indent=2) + "\n", "utf-8")
    text = render(report)
    (args.out / "remap_report.txt").write_text(text, "utf-8")
    print(text)
    return 1 if report["manual"] or any(not c["ok"] for c in report["checks"]) else 0


if __name__ == "__main__":
    raise SystemExit(main())
