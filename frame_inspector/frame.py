"""Study a World of Tanks frame saved with F10. Start with AGENT_GUIDE.md in this folder.

  python frame_inspector/frame.py <command> <frame> ...

<frame> is a .rdc path or any unique part of its name. Answers are JSON. Pictures and shader
files land in a folder next to the frame, named <frame>_files.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# This checkout's own packages, not ones installed from another folder.
sys.path.insert(0, str(ROOT))

from frame_inspector import engine, shaders  # noqa: E402

INDEX_VERSION = 2
MAX_PICTURE = 1600
GRID = (32, 18)          # cells the screen check works in
MISMATCH = 8             # mean colour difference (0-255) that marks a cell; good frames stay near 1.5
CHANNELS = {"r": 0, "g": 1, "b": 2, "a": 3}
STAGES = ("vs", "hs", "ds", "gs", "ps", "cs")
ARROW = " -> "


class Problem(Exception):
    """Something the agent can fix. Shown as {"error": ...}."""


# --- finding and opening a frame ------------------------------------------------------------

def _config() -> dict:
    from textures.scripts import app_paths  # noqa: PLC0415

    try:
        config = json.loads(Path(app_paths.CONFIG_PATH).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        config = {}
    return config if isinstance(config, dict) else {}


def frames_folder() -> Path:
    from textures.scripts import app_paths  # noqa: PLC0415

    return Path(app_paths.resolve_storage_paths(_config())["storage_root"] or app_paths.DATA_ROOT) / "frame_captures"


def game_folder() -> Path:
    from textures.scripts.wot_locate import default_game_dir  # noqa: PLC0415

    return Path(os.environ.get("WOT_GAME_DIR") or _config().get("game_dir") or default_game_dir())


def find_frame(name: str) -> Path:
    path = Path(name)
    if path.suffix.casefold() == ".rdc" and path.is_file():
        return path.resolve()
    folder = frames_folder()
    found = [p for p in sorted(folder.glob("*.rdc")) if name.casefold() in p.name.casefold()]
    if len(found) != 1:
        raise Problem(f"{len(found)} frames match {name!r} in {folder}. Use `list` to see them.")
    return found[0]


class Capture:
    def __init__(self, name: str) -> None:
        self.path = find_frame(name)
        self.files = self.path.with_name(self.path.stem + "_files")
        self.files.mkdir(exist_ok=True)
        self._index: dict | None = None

    def ask(self, command: str, **job) -> dict:
        """Run one command of replay_side.py inside RenderDoc."""
        if not engine.ready():
            raise Problem("RenderDoc is not installed. Enable Developer mode in Settings > Advanced, then choose Replays > Save frames with F10.")
        engine.silence()
        with tempfile.TemporaryDirectory(prefix="frame-", ignore_cleanup_errors=True) as tmp:
            result, request = Path(tmp) / "result.json", Path(tmp) / "job.json"
            request.write_text(json.dumps({**job, "command": command, "capture": str(self.path), "result": str(result)}),
                               encoding="utf-8")
            try:
                subprocess.run([str(engine.APP), "--python", str(Path(__file__).with_name("replay_side.py"))],
                               env=dict(os.environ, FRAME_JOB=str(request)), cwd=engine.TOOL_DIR, timeout=600,
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except subprocess.TimeoutExpired:
                raise Problem("RenderDoc did not answer within 10 minutes.") from None
            if not result.is_file():
                raise Problem("RenderDoc stopped without an answer. The graphics driver may have reset: try again.")
            answer = json.loads(result.read_text(encoding="utf-8"))
        if "crash" in answer:
            last = answer["crash"].strip().splitlines()
            raise Problem(f"RenderDoc: {last[-1]} (at {last[-3].strip() if len(last) > 2 else '?'})")
        return answer

    @property
    def index(self) -> dict:
        if self._index is None:
            cache = self.files / "index.json"
            stat = self.path.stat()
            stamp = [INDEX_VERSION, stat.st_size, stat.st_mtime_ns]
            try:
                cached = json.loads(cache.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                cached = None
            if not isinstance(cached, dict) or cached.get("stamp") != stamp:
                from shadows.build import write_atomic  # noqa: PLC0415

                folder, screen = self.files / "shaders", self.files / "screen_replay.png"
                folder.mkdir(exist_ok=True)
                names = shaders.game_files(game_folder())
                index = self.ask("index", screen=str(screen), shaders=str(folder))
                for about in index["shaders"].values():
                    about.update(names.get(about.pop("checksum"), {"stock": [], "mod": []}))
                unread = {key: shaders.unread(shaders.listing((folder / f"{key}.dxbc").read_bytes())) for key in index["shaders"]}
                for e in index["events"]:
                    if "bound" in e:  # the game leaves textures bound that the shader never reads
                        skip = unread[e.get("ps") or e["cs"]] if e.get("ps") or e.get("cs") else set()
                        e["reads"] = {t: name for register, name, t in e.pop("bound") if register not in skip}
                index.update(stamp=stamp, mismatch=self._check_screen(screen))
                serialized = json.dumps(index)
                write_atomic(cache, serialized.encode("utf-8"))
                cached = json.loads(serialized)
            self._index = cached
        return self._index

    def _check_screen(self, replayed: Path) -> dict:
        """Compare the replayed frame with the picture RenderDoc took of the real screen."""
        from PIL import Image, ImageDraw, ImageFilter  # noqa: PLC0415
        import numpy as np  # noqa: PLC0415

        real_picture = io.BytesIO(engine.thumbnail(self.path))
        wide, high = GRID

        def load(path):
            with Image.open(path) as image:
                soft = image.convert("RGB").resize((wide * 20, high * 20), Image.BOX).filter(ImageFilter.GaussianBlur(2))
                return np.asarray(soft, dtype=np.float32), image.size

        (real, _), (replay, size) = load(real_picture), load(replayed)
        with Image.open(real_picture) as image:  # RenderDoc stores it smaller
            image.convert("RGB").resize(size, Image.BILINEAR).save(self.files / "screen_real.png")
        difference = np.abs(real - replay).max(axis=2).reshape(high, 20, wide, 20).mean(axis=(1, 3))
        cells = [(int(x), int(y)) for y, x in zip(*np.nonzero(difference > MISMATCH))]
        cell_w, cell_h = size[0] / wide, size[1] / high
        left, areas = set(cells), []
        while left:  # neighbouring cells become one area
            group, queue = [], [left.pop()]
            while queue:
                x, y = queue.pop()
                group.append((x, y))
                near = {(x + i, y + j) for i in (-1, 0, 1) for j in (-1, 0, 1)} & left
                left -= near
                queue += near
            xs, ys = [x for x, _ in group], [y for _, y in group]
            areas.append([round(min(xs) * cell_w), round(min(ys) * cell_h),
                          round((max(xs) - min(xs) + 1) * cell_w), round((max(ys) - min(ys) + 1) * cell_h)])
        if cells:
            with Image.open(replayed) as image:
                marked = image.convert("RGB")
            pen = ImageDraw.Draw(marked)
            for x, y in cells:
                pen.rectangle((x * cell_w, y * cell_h, (x + 1) * cell_w, (y + 1) * cell_h), outline=(255, 0, 0), width=4)
            marked.thumbnail((MAX_PICTURE, MAX_PICTURE))
            marked.save(self.files / "screen_mismatch.png")
        return {"areas": sorted(areas), "percent": round(100 * len(cells) / (wide * high), 1), "size": size, "cells": cells}

    # --- names ---

    def changed_by_mod(self, key: str) -> bool:
        about = self.index["shaders"][key]
        return bool(about["mod"] and not about["stock"])

    def places(self, key: str) -> list[str]:
        """Where the shader sits in the game files. A changed shader keeps the place it replaces."""
        about = self.index["shaders"][key]
        return about["stock"] or [label.split(": ", 1)[1] for label in about["mod"]]

    def shader_name(self, key: str | None) -> str:
        """A short name. A shader that many files share gets the shortest one, and says so."""
        if not key:
            return "none"
        places = self.places(key)
        if not places:
            return f"unnamed {key[:8]}"
        effects = {place.split("#")[0].split(".")[0] for place in places}
        return (min(places, key=lambda place: (len(place), place)).replace(".dx11.fxo", "")
                + (" [changed by mod]" if self.changed_by_mod(key) else "")
                + (f" (shared by {len(effects)} effects)" if len(effects) > 1 else ""))

    def effect(self, event: dict) -> str:
        return self.shader_name(event.get("ps") or event.get("cs") or event.get("vs"))

    def texture_name(self, texture) -> str:
        t = self.index["textures"].get(str(texture))
        if not t:
            return f"#{texture}"
        extra = (f" x{t['slices']} slices" if t["slices"] > 1 else "") + (f" x{t['depth']} deep" if t["depth"] > 1 else "")
        screen = " (the screen)" if texture == self.index["screen"] else ""
        return f"#{texture} {t['width']}x{t['height']}{extra} {t['format']}{screen}"

    def event(self, number: int) -> dict:
        found = next((e for e in self.index["events"] if e["event"] == number), None)
        if found is None or found["kind"] not in ("draw", "dispatch"):
            raise Problem(f"Event {number} is not a draw. Use `passes` or `find` to get draw numbers.")
        return found

    @staticmethod
    def targets(event: dict) -> list[int]:
        return [*event.get("outputs", []), *([event["depth"]] if event.get("depth") else [])]

    def last_writer(self, texture: int, before: int) -> dict | None:
        return next((e for e in reversed(self.index["events"]) if e["event"] < before and e["kind"] != "present"
                     and texture in self.targets(e)), None)

    def does(self, event: dict) -> str:
        return self.effect(event) if event["kind"] in ("draw", "dispatch") else event["kind"]

    def warning(self, x: int | None = None, y: int | None = None) -> dict:
        """What an answer says first when the replayed frame is not what the player saw."""
        bad = self.index["mismatch"]
        if not bad["areas"]:
            return {}
        marked = self.files / "screen_mismatch.png"
        if x is not None:
            cell = [x * GRID[0] // bad["size"][0], y * GRID[1] // bad["size"][1]]
            return {} if cell not in bad["cells"] else {
                "warning": "The replay does NOT match the real screen around this pixel. Don't trust the colours below. The list of "
                           f"draws is still useful. Compare screen_real.png with screen_replay.png in {marked.parent}"}
        return {"warning": f"{bad['percent']}% of the replay does NOT match the real screen. Don't trust these areas "
                           f"(x, y, width, height): {bad['areas']}. Marked in {marked}"}

    def passes(self) -> list[dict]:
        """Runs of draws into the same targets, with the copies between them."""
        out: list[dict] = []
        for e in self.index["events"]:
            if e["kind"] in ("copy", "resolve", "mips"):
                out.append({"kind": e["kind"], "events": [e]})
            elif e["kind"] in ("draw", "dispatch"):
                key = (tuple(e["outputs"]), e["depth"], e["kind"])
                if not out or out[-1].get("key") != key:
                    out.append({"kind": e["kind"], "key": key, "events": []})
                out[-1]["events"].append(e)
        return out


# --- pictures -------------------------------------------------------------------------------

def _finish_picture(path: Path, crop: list[int] | None = None) -> dict:
    """Crop and resize to a size that is easy to view. Says how picture pixels map to texture pixels."""
    from PIL import Image  # noqa: PLC0415

    with Image.open(path) as opened:
        image = opened.convert("RGB")
    if crop:
        x, y, w, h = crop
        if w < 1 or h < 1 or x < 0 or y < 0 or x + w > image.width or y + h > image.height:
            raise Problem(f"The crop does not fit: this picture is {image.width}x{image.height}.")
        image = image.crop((x, y, x + w, y + h))
    largest, scale = max(image.size), 1.0
    if largest > MAX_PICTURE:
        scale = MAX_PICTURE / largest
    elif crop and largest < 800:
        scale = 800 // largest
    if scale != 1:
        image = image.resize((max(1, round(image.width * scale)), max(1, round(image.height * scale))),
                             Image.NEAREST if scale > 1 else Image.LANCZOS)
    image.save(path)
    return {"picture": str(path), "size": list(image.size), **({"scale": round(scale, 4)} if scale != 1 else {}),
            **({"top_left": crop[:2]} if crop else {})}


def _compare_pictures(a: Path, b: Path, out: Path) -> dict:
    """Numbers for what changed between two pictures, and a picture of the change, 4x brighter."""
    from PIL import Image  # noqa: PLC0415
    import numpy as np  # noqa: PLC0415

    with Image.open(a) as first, Image.open(b) as second:
        x, y = (np.asarray(image.convert("RGB"), dtype=np.int16) for image in (first, second))
    change = y - x
    strongest = np.abs(change).max(axis=2)
    touched = strongest > 2
    Image.fromarray(np.clip(np.abs(change) * 4, 0, 255).astype(np.uint8)).save(out)
    result = {"changed_percent": round(float(touched.mean() * 100), 3), "biggest_change": int(strongest.max())}
    if touched.any():
        rows, columns = np.nonzero(touched.any(axis=1))[0], np.nonzero(touched.any(axis=0))[0]
        signed = change.mean(axis=2)[touched]
        result.update(area=[int(columns[0]), int(rows[0]), int(columns[-1] - columns[0] + 1), int(rows[-1] - rows[0] + 1)],
                      mean_change=round(float(signed.mean()), 2),
                      brighter_percent=round(float((signed > 0).mean() * 100), 1),
                      darker_percent=round(float((signed < 0).mean() * 100), 1))
    return result


def _legend(texture: dict, values: dict, channel: str | None) -> dict:
    grey = channel or ("r" if re.match(r"D\d|R24|R(8|16|32)_", texture["format"]) else None)
    return {"values": {"lowest": values["min"], "highest": values["max"]},
            **({"black_to_white": values["shown"]} if values["shown"] else {}),
            **({"shows": f"channel {grey} as grey"} if grey else {})}


# --- commands -------------------------------------------------------------------------------

def _about(path: Path) -> dict:
    try:
        about = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return about if isinstance(about, dict) else {}


def cmd_list(args) -> dict:
    folder = Path(args.folder) if args.folder else frames_folder()
    rows = []
    for path in sorted(folder.glob("*.rdc"), key=lambda p: p.stat().st_mtime, reverse=True):
        about, row = _about(path), {"frame": path.stem, "gigabytes": round(path.stat().st_size / 1e9, 2)}
        row.update({key: about[key] for key in ("replay", "mods", "fsr") if key in about})
        try:
            bad = json.loads((path.with_name(path.stem + "_files") / "index.json").read_text(encoding="utf-8"))["mismatch"]
            row["replay_matches_screen"] = f"all but {bad['percent']}%" if bad["areas"] else True
        except (OSError, ValueError, KeyError):
            row["replay_matches_screen"] = "not checked yet: run passes"
        rows.append(row)
    return {"folder": str(folder), "frames": rows, "next": ["passes <frame>: a map of the frame"] if rows else
            ["Ask the user to save one: Frame Inspector tab > Open for F10. Never start the game yourself."]}


def _fold_blurs(rows: list[dict]) -> list[dict]:
    """Chains of blur and resize steps become one row."""
    out: list[dict] = []
    chain: list[dict] = []
    for row in [*rows, {}]:
        if row.pop("_resize", False):
            chain.append(row)
            continue
        if len(chain) > 2:
            first, last = chain[0], chain[-1]
            out.append({"pass": f"{first['pass']}-{last['pass']}",
                        "events": f"{str(first['events']).split('-')[0]}-{str(last['events']).split('-')[-1]}",
                        "draws": sum(r["draws"] for r in chain), "does": ["blur and resize steps"], "into": last["into"],
                        "reads": first.get("reads", []), "gpu_ms": round(sum(r["gpu_ms"] for r in chain), 3)})
        else:
            out += chain
        chain = []
        if row:
            out.append(row)
    return out


def cmd_passes(args) -> dict:
    cap = Capture(args.frame)
    rows, written = [], {}
    for number, run in enumerate(cap.passes(), 1):
        events = run["events"]
        first, last = events[0], events[-1]
        row = {"pass": number, "events": f"{first['event']}-{last['event']}" if first is not last else first["event"]}
        if run["kind"] not in ("draw", "dispatch"):
            row.update(does=[run["kind"]], into=[cap.texture_name(t) for t in first.get("outputs", [])])
            if first.get("source"):
                row["from"] = cap.texture_name(first["source"])
        else:
            effects = Counter(cap.effect(e) for e in events)
            short = 1 < len(events) <= 8
            row.update(draws=len(events), does=[f"{e['event']}: {cap.effect(e)}" for e in events] if short else
                       [f"{name} x{n}" if n > 1 else name for name, n in effects.most_common(5)],
                       into=[cap.texture_name(t) for t in first["outputs"]])
            if len(effects) > 5 and not short:
                row["does"].append(f"and {len(effects) - 5} more")
            row["_resize"] = all(name.startswith(("auxiliary/bilateral_blur", "system/stretch_rect")) for name in effects)
            if first["depth"]:
                row["depth"] = cap.texture_name(first["depth"])
            reads = {int(t): name for e in events for t, name in e["reads"].items()}
            made = [f"{name} (#{t}, pass {written[t]})" for t, name in reads.items() if t in written]
            if made:
                row["reads"] = made[:8]
            row["gpu_ms"] = round(sum(e["ms"] for e in events), 3)
        for e in events:
            written.update(dict.fromkeys(cap.targets(e), number))
        rows.append(row)
    total = round(sum(r.get("gpu_ms", 0) for r in rows), 2)
    rows = _fold_blurs(rows)
    if args.slow:
        rows = sorted((r for r in rows if r.get("gpu_ms")), key=lambda r: -r["gpu_ms"])[:20]
    return {**cap.warning(), "frame": cap.path.stem, "gpu_ms_total": total,
            "screen_picture": str(cap.files / "screen_real.png"), "passes": rows,
            "next": ["draw <frame> <event>", "image <frame> <event>", "find <frame> <effect name>"]}


def _ranges(numbers: list[int], order: dict[int, int]) -> str:
    """Event numbers as ranges, where neighbours are neighbouring draws."""
    out: list[list[int]] = []
    for n in numbers:
        if out and order[n] == order[out[-1][1]] + 1:
            out[-1][1] = n
        else:
            out.append([n, n])
    words = [str(a) if a == b else f"{a}-{b}" for a, b in out]
    return ", ".join(words[:30]) + (f" and {len(words) - 30} more ranges" if len(words) > 30 else "")


def cmd_find(args) -> dict:
    cap = Capture(args.frame)
    text = args.name.casefold()
    draws = [e for e in cap.index["events"] if e["kind"] in ("draw", "dispatch")]
    order = {e["event"]: i for i, e in enumerate(draws)}
    rows = []
    for key, about in cap.index["shaders"].items():
        hits = [place for place in about["stock"] + about["mod"] if text in place.casefold()]
        users = [e["event"] for e in draws if e.get(about["stage"]) == key]
        if users and (hits or key.startswith(text)):
            rows.append({"shader": key, "stage": about["stage"], "name": cap.shader_name(key),
                         **({"matches": hits[:3]} if hits else {}), "draws": len(users), "events": _ranges(users, order)})
    uses: dict = {}
    for e in draws:
        for texture, name in e["reads"].items():
            if text in name.casefold():
                uses.setdefault((name, int(texture)), []).append(e["event"])
    textures = [] if len(uses) > 40 else [{"texture": cap.texture_name(t), "called": name, "read_by": _ranges(users, order)}
                for (name, t), users in list(uses.items())[:12]]
    if not rows and not textures:
        raise Problem(f"Nothing in this frame is called {args.name!r}. Try part of an effect name, such as 'shadow', "
                      "'ssao', 'tank' or 'terrain', a texture name, or the start of a shader hash.")
    note = {"note": "Shared shader: many game files hold the same code, so the name alone doesn't say which effect the draw "
                    "belongs to."} if any("shared by" in r["name"] for r in rows) else {}
    return {**cap.warning(), "shaders": sorted(rows, key=lambda r: -r["draws"])[:40], "textures": textures, **note,
            "next": ["draw <frame> <event>", "shader <frame> <hash>"]}


def _shader_text(cap: Capture, key: str) -> str:
    return shaders.listing((cap.files / "shaders" / f"{key}.dxbc").read_bytes())


def _samples(text: str, register: int | None) -> list[str] | str:
    """What the code samples through one sampler slot, with any bias, fixed LOD or gradients it adds."""
    names = {b["register"]: b["name"] for b in shaders.bindings(text)}
    found = shaders.sampler_uses(text).get(register, [])
    if not found:
        return "nothing: bound, but the code never samples through it"
    return [f"t{u['texture']} {names.get(f't{u['texture']}', '?')}"
            + ("" if u["op"] == "sample" else f" ({u['op']}{' ' + u['extra'] if 'extra' in u else ''})") for u in found]


def cmd_samplers(args) -> dict:
    """Every sampler object in the frame: its settings, and which shaders sample which textures through it."""
    cap = Capture(args.frame)
    cache, stamp = cap.files / "samplers.json", cap.index["stamp"]
    try:
        facts = json.loads(cache.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        facts = None
    if not isinstance(facts, dict) or facts.get("stamp") != stamp:
        from shadows.build import write_atomic  # noqa: PLC0415

        facts = {**cap.ask("samplers"), "stamp": stamp}
        write_atomic(cache, json.dumps(facts).encode("utf-8"))
    events = {e["event"]: e for e in cap.index["events"]}
    groups: dict[str, Counter] = {}
    for event, stage, register, obj, name in facts["uses"]:
        groups.setdefault(str(obj), Counter())[(events[event].get(stage), stage, register, name)] += 1
    texts: dict[str, str] = {}
    rows = []
    for obj, counter in groups.items():
        settings = facts["objects"][obj]
        if args.anisotropic and settings["filter"] != "Anisotropic":
            continue
        users = []
        for (key, stage, register, name), binds in counter.most_common(args.limit):
            if key not in texts:
                texts[key] = _shader_text(cap, key)
            users.append({"shader": cap.shader_name(key), "stage": stage, "slot": f"s{register}", "sampler_name": name,
                          "draws": binds, "samples": _samples(texts[key], register)})
        rows.append({"object": int(obj), **settings, "draws": sum(counter.values()),
                     "shaders": len({k for k, *_ in counter}), "users": users})
    rows.sort(key=lambda r: (-r["max_anisotropy"], -r["draws"]))
    return {**cap.warning(), "samplers": rows,
            "note": "One object can sit in many slots and serve many materials. D3D11 hands back the same object for "
                    "identical settings, so a change made where samplers are created reaches every user listed under it.",
            "next": ["draw <frame> <event>", "find <frame> <effect name>"]}


def _used(constants: dict, unused: set[str]) -> dict:
    """Leave out constants the shader never reads."""
    return {name: value for name, value in constants.items() if re.split(r"[.\[]", name)[0] not in unused}


def cmd_draw(args) -> dict:
    cap = Capture(args.frame)
    event = cap.event(args.event)
    facts = cap.ask("draw", event=args.event, limit=10000 if args.all else 4)
    stages = {}
    for name, stage in facts["stages"].items():
        key = event[name]
        text = _shader_text(cap, key)
        unused, unread = shaders.unused(text), shaders.unread(text)
        textures = []
        for register, label, texture, mip, piece in stage["textures"]:
            row = {"slot": f"t{register}", "name": label, "texture": cap.texture_name(texture)}
            if str(texture) in cap.index["textures"]:
                writer = cap.last_writer(texture, args.event)
                row["made_by"] = f"{writer['event']}: {cap.does(writer)}" if writer else "a file, or an earlier frame"
            if register in unread:
                row["used"] = "no: bound, but the code never reads it"
            if mip or piece:
                row["view"] = f"mip {mip}, slice {piece}"
            textures.append(row)
        stages[name] = {"shader": key, "name": cap.shader_name(key), "textures": textures,
                        "samplers": [{**s, "samples": _samples(text, s["register"])} for s in stage["samplers"]],
                        "constants": {buffer: used for buffer, values in stage["constants"].items()
                                      if (used := _used(values, unused))}}
    return {**cap.warning(), "event": args.event, "call": facts["name"], "gpu_ms": event["ms"],
            "writes": [cap.texture_name(t) for t in event["outputs"]],
            "depth": cap.texture_name(event["depth"]) if event["depth"] else None, "state": facts.get("state"),
            **{f"{name} shader": value for name, value in stages.items()},
            "next": [f"image {args.frame} {args.event} --before", f"image {args.frame} {args.event} --texture <number or name>",
                     f"shader {args.frame} {args.event}", f"source {args.frame} <texture number>"]}


def _pick_shader(cap: Capture, what: str, stage: str | None) -> tuple[str, str, int]:
    """(hash, stage, an event that uses it) from an event number or the start of a hash."""
    if what.isdecimal() and len(what) < 8:
        event = cap.event(int(what))
        stage = stage or next(s for s in ("cs", "ps", "vs") if event.get(s))
        if not event.get(stage):
            raise Problem(f"Draw {what} has no {stage} shader.")
        return event[stage], stage, event["event"]
    found = [k for k in cap.index["shaders"] if k.startswith(what.casefold())]
    if len(found) != 1:
        raise Problem(f"{len(found)} shaders start with {what!r}. Use `find` to look one up.")
    stage = cap.index["shaders"][found[0]]["stage"]
    return found[0], stage, next(e["event"] for e in cap.index["events"] if e.get(stage) == found[0])


def cmd_shader(args) -> dict:
    cap = Capture(args.frame)
    key, stage, user = _pick_shader(cap, args.shader, args.stage)
    about = cap.index["shaders"][key]
    folder = cap.files / "shaders"
    if args.stock:
        source, label = _replacement(cap, key, stage, "stock", folder)
        text, key = shaders.listing(source.read_bytes()), source.stem
        source.replace(folder / f"{key}.dxbc")
    else:
        text = _shader_text(cap, key)
    unread = {f"t{n}" for n in shaders.unread(text)}
    code = folder / f"{key}.asm.txt"
    code.write_text(text, encoding="utf-8")
    origin = (f"the game's own version of {args.shader}" if args.stock else "changed by a mod" if cap.changed_by_mod(key) else
              "stock game shader" if about["stock"] else
              "not in the installed game files. Either the game made it while running (interface shaders), or the game or the mod "
              "changed after this frame was saved")
    out = {"shader": key, "stage": stage, "origin": origin,
           "files": [place.split(": ", 1)[-1] for place in about["mod"]] if args.stock else about["stock"] + about["mod"],
           "draws": sum(e.get(stage) == key for e in cap.index["events"]), "example_draw": user, "code": str(code),
           "binary": str(folder / f"{key}.dxbc"),
           "code_starts_at_line": next((i for i, line in enumerate(text.splitlines(), 1) if re.match(r"[a-z]s_\d", line)), None),
           "reads": [f"{b['register']} {b['name']} ({b['type']})" for b in shaders.bindings(text) if b["register"] not in unread]}
    if unread:
        out["bound_but_never_read"] = [b["name"] for b in shaders.bindings(text) if b["register"] in unread]
    option = "" if stage == "ps" else f" --stage {stage}"
    if stage in ("vs", "ps", "cs"):
        template = folder / f"{key}_template.hlsl"
        template.write_text(shaders.template(text, stage), encoding="utf-8")
        out["template"] = str(template)
        out["next"] = [f"Read the code file. To test a change, copy the template, write main(), then: "
                       f"try {args.frame} {user} <file>{option}"]
        if not args.stock and cap.changed_by_mod(key):
            out["next"].append(f"shader {args.frame} {args.shader}{option} --stock: the code before the mod changed it")
            out["next"].append(f"try {args.frame} {user} stock{option}: the frame with the game's own version of this shader")
    return out


def _pick_texture(cap: Capture, event: dict | None, what: str | None) -> int:
    if what is None:
        options = cap.targets(event or {})
        if not options:
            raise Problem("This draw writes no texture.")
        return options[0]
    if what.lstrip("#").isdecimal():
        if what.lstrip("#") not in cap.index["textures"]:
            raise Problem(f"There is no texture {what} in this frame.")
        return int(what.lstrip("#"))
    if event is None:
        raise Problem("Give the texture's number. `draw` and `passes` show it after a #.")
    found = [int(t) for t, name in event["reads"].items() if name.casefold() == what.casefold()]
    if not found:
        raise Problem(f"Draw {event['event']} reads no texture called {what!r}. It reads: "
                      f"{', '.join(sorted(event['reads'].values())) or 'none'}.")
    return found[0]


def _numbers(text: str | None, count: int, what: str, kind=float) -> list | None:
    if text is None:
        return None
    try:
        values = [kind(x) for x in text.split(",")]
    except ValueError:
        values = []
    if len(values) != count:
        raise Problem(f"{what} needs {count} numbers separated by commas.")
    return values


def cmd_image(args) -> dict:
    cap = Capture(args.frame)
    event = cap.event(args.event)
    texture = _pick_texture(cap, event, args.texture)
    crop = _numbers(args.crop, 4, "--crop", int)
    when = args.event
    if args.before:
        when = max((e["event"] for e in cap.index["events"] if e["event"] < args.event), default=0)
        if not when:
            raise Problem("Nothing happens before this draw.")
    options = [("before", args.before), (f"mip{args.mip}", args.mip), (f"slice{args.slice}", args.slice), (args.channel, args.channel),
               (f"crop{args.crop}", args.crop), (f"range{args.range}", args.range)]
    png = cap.files / ("_".join([str(args.event), f"t{texture}", *(name for name, on in options if on)]) + ".png")
    answer = cap.ask("image", event=when, texture=texture, png=str(png), mip=args.mip, slice=args.slice,
                     shown=_numbers(args.range, 2, "--range"), channel=CHANNELS[args.channel] if args.channel else None)
    return {**cap.warning(), **_finish_picture(png, crop), "texture": cap.texture_name(texture),
            "moment": f"{'before' if args.before else 'after'} draw {args.event}",
            **_legend(cap.index["textures"][str(texture)], answer["range"], args.channel),
            "next": ["--crop x,y,w,h for detail, --range low,high for contrast, --channel r|g|b|a for one channel"]}


def cmd_pixel(args) -> dict:
    cap = Capture(args.frame)
    screen = cap.index["textures"][str(cap.index["screen"])]
    if not (0 <= args.x < screen["width"] and 0 <= args.y < screen["height"]):
        raise Problem(f"The screen is {screen['width']}x{screen['height']}, counted from the top left.")

    def screen_sized(texture):
        t = cap.index["textures"].get(str(texture))
        return bool(t) and [t["width"], t["height"], t["samples"]] == [screen["width"], screen["height"], 1] \
            and not re.match(r"D\d|R24", t["format"])

    place = cap.warning(args.x, args.y)
    targets = list(dict.fromkeys(t for e in cap.index["events"] for t in e.get("outputs", []) if screen_sized(t)))
    if args.texture:
        texture = _pick_texture(cap, None, args.texture)
        if texture not in targets:
            place = cap.warning()
        info, targets = cap.index["textures"][str(texture)], [texture]
        if not any(texture in e.get("outputs", []) for e in cap.index["events"]):
            raise Problem("No draw writes colour into that texture. Look at it with: image <frame> <event> --texture "
                          f"{texture} --crop x,y,w,h")
        if args.x >= info["width"] or args.y >= info["height"]:
            raise Problem(f"That texture is {info['width']}x{info['height']}. With --texture, x and y count its own pixels.")
    events = {e["event"]: e for e in cap.index["events"]}
    rows: dict[int, dict] = {}
    rejected: Counter = Counter()
    # Objects are drawn into the same three or more targets (the G-buffer), and have more corners than a full-screen step.
    solid = Counter(tuple(e["outputs"]) for e in cap.index["events"] if e["kind"] == "draw" and len(e["outputs"]) >= 3)
    gbuffer = list(solid.most_common(1)[0][0]) if solid else []
    surface, idle = None, 0
    for h in sorted(cap.ask("pixel", x=args.x, y=args.y, targets=targets)["history"], key=lambda h: h["event"]):
        event = events.get(h["event"], {"event": h["event"], "kind": "other"})
        if not h["drawn"]:
            rejected[(h["event"], cap.does(event), h["why"] or "rejected")] += 1
            continue
        if event["kind"] == "draw" and event["outputs"] == gbuffer and event["count"] > 6:
            surface = h["event"]
        if event["kind"] == "clear" or h["before"] == h["after"]:
            idle += 1
            continue
        row = rows.setdefault(h["event"], {"event": h["event"], "does": cap.does(event)})
        row[cap.texture_name(h["target"])] = ARROW.join(" ".join(f"{v:.4g}" for v in h[k]) for k in ("before", "after"))
    out = {**place, "pixel": [args.x, args.y]}
    if surface:
        out.update(surface_draw=surface, surface=cap.effect(events[surface]))
    return {**out, "drawn": list(rows.values()), "left_out": f"{idle} clears and draws that changed nothing here",
            "hidden_or_rejected": [f"{event}: {does} ({why})" for event, does, why in rejected][:20],
            "note": "Values are before -> after: red green blue alpha. surface_draw is the last draw that put an object here. Later "
                    "rows light it and add effects. Smaller targets, such as the first ambient shading steps, are not listed: use "
                    "--texture with their own x and y.",
            "next": [f"draw {args.frame} {surface or '<event>'}"]}


def cmd_source(args) -> dict:
    cap = Capture(args.frame)
    texture = _pick_texture(cap, None, args.texture)
    events = {e["event"]: e for e in cap.index["events"]}
    out: dict[str, list] = {"written_by": [], "read_by": []}
    for number, how, writes in cap.ask("source", texture=texture)["uses"]:
        does = cap.does(events[number]) if number in events else how
        if how == "PS_Resource" and number in events and str(texture) not in events[number].get("reads", {}):
            does += " (bound, but the code never reads it)"
        rows = out["written_by" if writes else "read_by"]
        if rows and rows[-1]["does"] == does and rows[-1]["how"] == how:
            rows[-1].update(last=number, times=rows[-1]["times"] + 1)
        else:
            rows.append({"first": number, "last": number, "times": 1, "does": does, "how": how})
    return {**cap.warning(), "texture": cap.texture_name(texture),
            "written_by": out["written_by"][:40] or ["Nothing in this frame. It comes from a file, or an earlier frame made it."],
            "read_by": out["read_by"][:40] or ["Nothing in this frame."],
            "next": [f"draw {args.frame} <event>", f"image {args.frame} <event> --texture {texture}"]}


def _replacement(cap: Capture, key: str, stage: str, wanted: str, folder: Path) -> tuple[Path, str]:
    """(shader file, short label) for `try`."""
    if wanted == "stock":
        if not cap.changed_by_mod(key):
            raise Problem("No mod changed this shader." if cap.places(key) else "This shader is not in the game files.")
        file = folder / f"{key}_stock.dxbc"
        file.write_bytes(shaders.stock_shader(game_folder(), cap.places(key)[0]))
        return file, f"{key[:8]}_stock"
    file = Path(wanted).resolve()
    if not file.is_file():
        raise Problem(f"There is no file {file}. Give an .hlsl or .dxbc file, or the word stock.")
    if file.read_bytes()[:4] != b"DXBC":
        errors = shaders.compile_errors(file.read_text(encoding="utf-8-sig"), f"{stage}_5_0")
        if errors:
            raise Problem(f"The shader does not compile: {errors.strip()}")
    return file, f"{key[:8]}_{file.stem}"


def cmd_try(args) -> dict:
    cap = Capture(args.frame)
    event = cap.event(args.event)
    key, stage, _ = _pick_shader(cap, str(args.event), args.stage)
    folder = cap.files / "try"
    folder.mkdir(exist_ok=True)
    file, label = _replacement(cap, key, stage, args.file, folder)
    texture = _pick_texture(cap, event, args.texture) if args.texture or cap.targets(event) else 0
    crop = _numbers(args.crop, 4, "--crop", int)
    label += f"_crop{args.crop}" if crop else ""
    result = cap.ask("attempt", event=args.event, stage=stage, file=str(file), entry="main", texture=texture,
                     png=str(folder / f"{label}_%s.png"), shown=_numbers(args.range, 2, "--range"),
                     channel=CHANNELS[args.channel] if args.channel else None)
    if "before" not in result:
        raise Problem(f"RenderDoc could not use the shader: {result['errors'].strip()}")
    out = {}
    for place, shown in (("draw", texture), ("screen", cap.index["screen"])):
        if not shown:
            continue
        info = cap.index["textures"][str(shown)]
        files = [folder / f"{label}_{place}_{when}.png" for when in ("before", "after", "difference")]
        numbers = _compare_pictures(*files)
        fits = crop and crop[0] + crop[2] <= info["width"] and crop[1] + crop[3] <= info["height"]
        made = [_finish_picture(path, crop if fits else None) for path in files]
        out[place] = {"texture": cap.texture_name(shown), **numbers, "before": made[0]["picture"], "after": made[1]["picture"],
                      "difference_x4": made[2]["picture"], **({"scale": made[0]["scale"]} if "scale" in made[0] else {})}
    if texture:
        legend = _legend(cap.index["textures"][str(texture)], result["before"], args.channel)
        legend["values"] = {"before": legend.pop("values"), "after": {"lowest": result["after"]["min"], "highest": result["after"]["max"]}}
        out["draw"].update(legend)
    return {**cap.warning(), "replaced": f"{stage} {key}: {cap.shader_name(key)}", "with": str(file),
            "draws_affected": sum(e.get(stage) == key for e in cap.index["events"]),
            "compiler": result["errors"].strip() or None, **out,
            "note": ("before = this frame with the mod, after = the game's own shader. " if args.file == "stock" else "")
                    + "draw = the texture right after this draw. screen = the finished frame. Numbers cover the whole texture, on a "
                    "0-255 scale. A pixel counts as changed above 2, and mean_change covers only those. Only this "
                    "one frame is replayed, so effects that build up over several frames keep their old history.",
            "next": ["Look at the pictures before you conclude anything.", "Guide: 'Turn a working test into a real change'"]}


def _camera(cap: Capture) -> dict:
    """The camera, from the first shader that was given a real one."""
    for buffers in cap.index["settings"].values():
        for values in buffers.values():
            if any(values.get("g_cameraPos", [0])) and any(values.get("g_viewProjMat", [0])):
                return {"position": values["g_cameraPos"][:3], "matrix": values["g_viewProjMat"]}
    return {}


def _same_moment(a: Capture, b: Capture, out: dict) -> list[str]:
    """Reasons why two frames can't be compared one to one. Adds the facts to `out`."""
    warnings = [f"{side}: {text}" for side, cap in (("a", a), ("b", b)) for text in cap.warning().values()]
    cameras = [_camera(a), _camera(b)]
    if all(cameras):
        old, new = cameras
        moved = sum((x - y) ** 2 for x, y in zip(old["position"], new["position"])) ** 0.5
        turned = max(abs(x - y) for x, y in zip(old["matrix"], new["matrix"])) / max(map(abs, old["matrix"]))
        out["camera"] = {"moved_metres": round(moved, 3), "view_changed_by": round(turned, 5)}
        if moved > 0.02 or turned > 0.001:
            warnings.append("The camera is NOT in the same place. Most differences in pictures and draw counts come from that.")
    else:
        warnings.append("The camera could not be read, so it is unknown if both frames show the same view.")
    about = [_about(a.path), _about(b.path)]
    if all(about):
        if about[0].get("replay") != about[1].get("replay"):
            warnings.append("The frames come from different replays.")
        old, new = about[0].get("proxy", {}), about[1].get("proxy", {})
        out["with_mods"] = [about[0].get("mods"), about[1].get("mods")]
        if isinstance(old, dict) and isinstance(new, dict):
            out["shadow_settings"] = {k: f"{old.get(k)}{ARROW}{new.get(k)}" for k in sorted({*old, *new})
                                      if old.get(k) != new.get(k)}
    return warnings


FOLLOWS_CAMERA = re.compile(r"mat(rix)?\d*(\[\d+\])?$|cam(era)?|view|proj|time|cascade|space|LS$|cull|vtParams|coverage", re.I)


def _same_value(a, b) -> bool:
    """Equal, or so close that only rounding or unused padding differs."""
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(map(_same_value, a, b))
    if isinstance(a, float) and isinstance(b, float):
        return a == b or abs(a - b) <= max(1e-8, 1e-5 * max(abs(a), abs(b)))
    return a == b


def _changed_constants(pairs: dict, a: Capture, b: Capture) -> list[dict]:
    """Constants with another value at the first use of each pixel shader, grouped over the shaders that share them."""
    grouped: dict = {}
    for place, (one, two) in sorted(pairs.items()):
        old, new = a.index["settings"].get(one), b.index["settings"].get(two)
        if not old or not new:
            continue
        unused = shaders.unused(_shader_text(a, one)) & shaders.unused(_shader_text(b, two))
        for buffer in sorted({*old} & {*new}):
            for name, value in _used(old[buffer], unused).items():
                if name in new[buffer] and not _same_value(value, new[buffer][name]):
                    row = grouped.setdefault((name, json.dumps(value), json.dumps(new[buffer][name])),
                                             {"constant": name, "a": value, "b": new[buffer][name], "shaders": []})
                    row["shaders"].append(place)
    rows = sorted(grouped.values(), key=lambda r: -len(r["shaders"]))
    for row in rows:
        more = len(row["shaders"]) - 3
        row["shaders"] = row["shaders"][:3] + ([f"and {more} more"] if more > 0 else [])
    return rows


def _target_sizes(cap: Capture) -> Counter:
    found: Counter = Counter()
    for e in cap.index["events"]:
        if e["kind"] == "draw":
            found.update(cap.texture_name(t).split(" ", 1)[1] for t in cap.targets(e) if str(t) in cap.index["textures"])
    return found


def _changed_pictures(a: Capture, b: Capture, replaced: list[dict], folder: Path) -> list[dict]:
    """The finished screens, and the output of each step whose code differs: where a change first becomes visible."""
    out = [{"what": "finished screen", **_compare_pictures(a.files / "screen_replay.png", b.files / "screen_replay.png",
                                                           folder / "screen_difference.png"),
            "a": str(a.files / "screen_replay.png"), "b": str(b.files / "screen_replay.png"),
            "difference_x4": str(folder / "screen_difference.png")}]
    _finish_picture(folder / "screen_difference.png")
    steps = []
    for row in replaced:
        users = [[e for e in cap.index["events"] if e.get("ps") == key and e["outputs"]] for cap, key in ((a, row["a"]), (b, row["b"]))]
        if all(1 <= len(u) <= 4 for u in users):  # full-screen steps, not objects
            one, two = users[0][-1], users[1][-1]
            sizes = [[cap.index["textures"][str(e["outputs"][0])][k] for k in ("width", "height")] for cap, e in ((a, one), (b, two))]
            if sizes[0] == sizes[1]:
                steps.append((row["shader"], one, two, [folder / f"{re.sub(r'[^A-Za-z0-9#]+', '_', row['shader'])}_{s}.png"
                                                        for s in ("a", "b", "difference")]))
    steps = steps[:8]
    if steps:
        shown = a.ask("pictures", items=[[one["event"], one["outputs"][0], str(files[0]), None] for _, one, _, files in steps])["shown"]
        b.ask("pictures", items=[[two["event"], two["outputs"][0], str(files[1]), span]
                                 for (_, _, two, files), span in zip(steps, shown)])
    for name, one, two, files in steps:
        numbers = _compare_pictures(*files)
        for path in files:
            _finish_picture(path)
        out.append({"what": f"output of {name}", "draws": [one["event"], two["event"]], **numbers,
                    "a": str(files[0]), "b": str(files[1]), "difference_x4": str(files[2])})
    return out


def cmd_diff(args) -> dict:
    a, b = Capture(args.first), Capture(args.second)
    if a.path == b.path:
        raise Problem("These are the same frame.")
    out: dict = {"a": a.path.stem, "b": b.path.stem}
    warnings = _same_moment(a, b, out)
    sides = [{min(cap.places(key)) if cap.places(key) else f"unnamed {key}": key for key in cap.index["shaders"]} for cap in (a, b)]
    pairs = {place: (sides[0][place], sides[1][place]) for place in sorted({*sides[0]} & {*sides[1]})}
    replaced = [{"shader": place, "a": one, "b": two, "changed_by_mod": [a.changed_by_mod(one), b.changed_by_mod(two)]}
                for place, (one, two) in pairs.items() if one != two]

    def alone(cap, mine, other):
        rows = []
        for place in sorted({*mine} - {*other}):
            stage = cap.index["shaders"][mine[place]]["stage"]
            rows.append(f"{place} ({stage}, {sum(e.get(stage) == mine[place] for e in cap.index['events'])} draws"
                        f"{', changed by mod' if cap.changed_by_mod(mine[place]) else ''})")
        return rows[:30] + ([f"and {len(rows) - 30} more"] if len(rows) > 30 else [])

    out["different_code"] = replaced[:40]
    out["only_in_a"], out["only_in_b"] = alone(a, *sides), alone(b, *sides[::-1])
    constants = _changed_constants(pairs, a, b)
    if any("camera is NOT" in text for text in warnings):
        follows = [row for row in constants if FOLLOWS_CAMERA.search(row["constant"])]
        constants = [row for row in constants if row not in follows]
        out["constants_that_follow_the_camera"] = ", ".join(sorted({row["constant"].split(".")[-1] for row in follows}))
    out["constants"] = constants[:args.limit] + ([{"left_out": len(constants) - args.limit}] if len(constants) > args.limit else [])
    ta, tb = _target_sizes(a), _target_sizes(b)
    out["targets"] = {name: f"{ta[name]}{ARROW}{tb[name]} draws" for name in sorted({*ta, *tb})
                      if abs(ta[name] - tb[name]) > 0.2 * max(ta[name], tb[name])}
    out["gpu_ms"] = [round(sum(e.get("ms", 0) for e in cap.index["events"]), 2) for cap in (a, b)]
    if a.index["mismatch"]["size"] == b.index["mismatch"]["size"]:
        folder = b.files / f"diff_{a.path.stem}"
        folder.mkdir(exist_ok=True)
        out["pictures"] = _changed_pictures(a, b, replaced, folder)
    else:
        warnings.append("The screens have different sizes, so the pictures were not compared.")
    return {**({"warning": warnings} if warnings else {}), **out,
            "next": ["find <frame> <effect name>, then draw <frame> <event>, on both frames", "try <frame> <event> stock"]}


# --- command line ---------------------------------------------------------------------------

def show(value, depth: int = 0) -> str:
    """JSON that breaks long lists and objects over lines, and keeps short ones on one line."""
    flat = json.dumps(value, ensure_ascii=False)
    if depth and (len(flat) <= 200 or depth > 3) or not isinstance(value, (dict, list)):
        return flat
    pad = " " * (depth + 1)
    if isinstance(value, dict):
        rows = [f"{json.dumps(k, ensure_ascii=False)}: {show(v, depth + 1)}" for k, v in value.items()
                if depth or v not in (None, [], {})]
        return "{\n" + ",\n".join(pad + r for r in rows) + "}"
    if all(isinstance(v, (int, float)) for v in value):
        return flat
    return "[\n" + ",\n".join(pad + (json.dumps(v, ensure_ascii=False)) for v in value) + "]"


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True, metavar="<command>")

    def add(name, function, text, *positional):
        command = commands.add_parser(name, help=text, description=text)
        for item, kind, about in positional:
            command.add_argument(item, type=kind, help=about)
        command.set_defaults(run=function)
        return command

    frame, draw = ("frame", str, "frame path, or part of its name"), ("event", int, "draw number")
    add("list", cmd_list, "saved frames").add_argument("--folder")
    add("passes", cmd_passes, "a map of the frame: every step, what it reads and writes", frame).add_argument(
        "--slow", action="store_true", help="only the 20 slowest steps")
    add("find", cmd_find, "draws that use an effect, shader or texture", frame, ("name", str, "part of a name, or a shader hash"))
    add("draw", cmd_draw, "everything about one draw", frame, draw).add_argument(
        "--all", action="store_true", help="every entry of long constant arrays")
    shader = add("shader", cmd_shader, "a shader's code, its game files and a template to edit", frame,
        ("shader", str, "shader hash or draw number"))
    shader.add_argument("--stage", choices=STAGES)
    shader.add_argument("--stock", action="store_true", help="the game's own version of a shader the mod changed")
    add("pixel", cmd_pixel, "every draw that touched a screen pixel", frame, ("x", int, "from the left"), ("y", int, "from the top")
        ).add_argument("--texture", help="this texture instead of the screen-sized ones. x and y are then its own pixels")
    add("source", cmd_source, "which draws wrote and read a texture", frame, ("texture", str, "texture number"))
    image = add("image", cmd_image, "a picture after a draw, or --before it", frame, draw)
    image.add_argument("--before", action="store_true")
    image.add_argument("--mip", type=int, default=0)
    image.add_argument("--slice", type=int, default=0)
    attempt = add("try", cmd_try, "replay the frame with another shader", frame, draw,
                  ("file", str, ".hlsl or .dxbc file, or the word stock"))
    attempt.add_argument("--stage", choices=("vs", "ps", "cs"))
    for command in (image, attempt):
        command.add_argument("--texture", help="texture number, or the name the shader gives it (default: what the draw writes)")
        command.add_argument("--crop", metavar="X,Y,W,H", help="part of the texture, in its own pixels")
        command.add_argument("--range", metavar="LOW,HIGH", help="values shown as black and white")
        command.add_argument("--channel", choices=tuple(CHANNELS))
    samplers = add("samplers", cmd_samplers, "every sampler object, its filtering, and what samples through it", frame)
    samplers.add_argument("--anisotropic", action="store_true", help="only anisotropic samplers")
    samplers.add_argument("--limit", type=int, default=12, help="users listed per sampler")
    add("diff", cmd_diff, "what changed between two frames", ("first", str, "frame a"), ("second", str, "frame b")
        ).add_argument("--limit", type=int, default=40, help="constants to list")
    args = parser.parse_args(arguments)
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        print(show(args.run(args)))
        return 0
    except (Problem, OSError, ValueError) as error:
        print(json.dumps({"error": str(error)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
