"""Offline sampling ablation for the two mixed-purpose consumer groups."""

import json
import struct
import sys
from pathlib import Path
from inventory import audit, replay
from chain import controls, repo, root, v3, verify

sys.path.insert(0, str(repo))
from shadows import shadow_kernel as k  # noqa: E402


def disable(raw, label):
    chunks = {}
    for offset in struct.unpack_from("<5I", raw, 32):
        tag, length = struct.unpack_from("<4sI", raw, offset)
        chunks[tag] = raw[offset + 8 : offset + 8 + length]
    assert k._write_chunks(chunks) == raw
    r = chunks[b"RDEF"]
    count, start = struct.unpack_from("<II", r, 8)
    slots = []
    for i in range(count):
        off, ty, _, _, _, slot, _, _ = struct.unpack_from("<8I", r, start + 32 * i)
        if ty == 2 and r[off : r.index(0, off)] == label.encode():
            slots.append(slot)
    (slot,) = slots
    tag = b"SHEX" if b"SHEX" in chunks else b"SHDR"
    program = chunks[tag]
    version = struct.unpack_from("<I", program)[0]
    assert version in (0x40, 0x50)
    # SM5 uses the same instruction length field as SM4.
    _, ops = k._parse_program(struct.pack("<I", 0x40) + program[4:])
    changes = 0
    for i, op in enumerate(ops):
        if k._opcode(op) == 0x58:
            continue
        if not any(
            w & 0xFFFFF000 == 0x107000 and op[j + 1] == slot
            for j, w in enumerate(op[:-1])
        ):
            continue
        assert k._opcode(op) == k.SAMPLE_L, op
        dest = 3 if op[0] >> 31 else 1
        assert op[dest] & 0xFFFFF000 == 0x100000 and op[dest + 5] == slot
        ops[i] = k._instruction(0x36, op[dest : dest + 2], k._float_literal(0, 0, 0, 0))
        changes += 1
    assert changes
    chunks[tag] = k._write_program(version, ops)
    return k._write_chunks(chunks), changes


def jobs():
    verify()
    verified = set()
    for line in (audit / "files.txt").read_text().splitlines():
        p = Path(line)
        idx = p.with_name(p.stem + "_files") / "index.json"
        if "bc57808e" in p.name:
            folder = v3 / "captures" / p.stem.split("_frame")[-1]
            draws = json.loads((folder / "passes.json").read_text())["draws"]
            events = [
                (x["event"], x["shader"], [b[1] for b in x["bindings"]]) for x in draws
            ]
            found = json.loads((folder / "analysis.json").read_text())["found"]
            pair = [
                (found[key], str(controls / f"ssr10_s{s}_stock.dxbc"))
                for key, s in (("trace", 8), ("resolve", 2))
            ]
            shaders = root / "ssr-neon-high/captures/frame8659/shaders"
        elif idx.exists():
            d = json.loads(idx.read_text())
            events = [
                (x["event"], x.get("ps"), list(x.get("reads", {}).values()))
                for x in d["events"]
            ]
            if not {"430b4f0e3525194c", "9a208f5ed445957d"} <= {x[1] for x in events}:
                continue
            pair = []
            shaders = idx.parent / "shaders"
        else:
            continue
        groups = {}
        for eid, h, names in events:
            for group, label in [
                ("lighting", "g_SSRtextureSml"),
                ("water", "reflectionMapLINEARSampler"),
            ]:
                if label not in names or len(names) < 2:
                    continue
                ps = shaders / (h + ".dxbc")
                if not ps.exists():
                    ps = next(p.parent.glob("*_files/shaders/" + h + ".dxbc"))
                target = audit / (h + "-zero.dxbc")
                if h not in verified:
                    raw = ps.read_bytes()
                    fnv = 0xCBF29CE484222325
                    for b in raw:
                        fnv = ((fnv ^ b) * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
                    assert f"{fnv:016x}" == h
                    patch, count = disable(raw, label)
                    if target.exists():
                        assert target.read_bytes() == patch, target
                    else:
                        target.write_bytes(patch)
                    verified.add(h)
                    print(h, label, count, flush=True)
                groups.setdefault(group, []).append((eid, h, str(target)))
        assert len(groups["lighting"]) == 2
        yield p, pair, groups


if __name__ == "__main__":
    for p, pair, groups in jobs():
        if "--prepare" in sys.argv or (
            sys.argv[1:] and p.stem.split("_frame")[-1] not in sys.argv[1:]
        ):
            continue
        dest = audit / f"ablate-{p.stem}.json"
        if dest.exists() and "samples" in json.loads(dest.read_text()):
            continue
        result = replay(p, "ablate", pair=pair, groups=groups)
        print(p.name, result["changed"], flush=True)
