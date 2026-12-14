"""Replay-only blast prefabs: groundwave copies and the standalone flora blasts."""
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

from unified.replay_lab import blast_wave  # noqa: E402

PREFIX = "BW::variables::"


def const(value):
    return {"__ctype__": PREFIX + "ConstantFloatExpression", "__cvalue__": {"floatValue": value}}


def var(name):
    return {"__ctype__": PREFIX + "VariableExpression", "__cvalue__": {"variable/variableName": name}}


def op(kind, *args):
    return {"__ctype__": PREFIX + kind + "Expression", "__cvalue__": {f"arg{i}/expression": a for i, a in enumerate(args)}}


def enum(name, value):
    return {"__ctype__": PREFIX + "EnumExpression", "__cvalue__": {"enumName": name, "enumValueName": value}}


def node(name, size_expr):
    return {"name": name, "uuid": "x", "components": {
        "BW::Particle": {"startSpeed": {"x": 1.0, "y": 1.0}, "emissionRate": 2.0},
        "BW::EffectInitPropertyCalcComponent": {"calcs": [
            {"componentPropertyDest/propertyPath": "particleSize", "componentPropertyCalcExpr/expression": size_expr}]},
        "BW::EffectInitPreviewComponent": {},
    }}


def shot_prefab():
    scale = op("Divide", var("vehicle/gun/caliber"), const(100.0))
    big = {"__ctype__": PREFIX + "BetweenFloatsExpression", "__cvalue__": {
        "arg/expression": var("vehicle/gun/caliber"), "lCheck": "<", "rCheck": "<=", "leftBound": 120.0, "rightBound": 999.0}}
    quality = op("Equal", var("system/particleQuality"), enum("particleQuality", "maximum"))
    choose = {"__ctype__": PREFIX + "ChooseExpression", "__cvalue__": {"choices": [
        {"condition/expression": big, "result/expression": const(2.0)},
        {"condition/expression": quality, "result/expression": const(1.0)}]}}
    return json.dumps({"__type__": "cgf::PrefabResource::RawData", "version": 3, "objects": {
        "name": "simple_shot", "uuid": "00000000-0000-0000-0000-000000000000",
        "components": {"BW::EffectInitContextCalcComponent": {"calcs": [
            {"variableDest/variableName": "shot/scale", "variableCalcExpr/expression": scale},
            {"variableDest/variableName": "shot/big", "variableCalcExpr/expression": choose}]}},
        "children": [{"name": "muzzle", "children": [
            node("Impulses_Vector_Field_Forward", op("Multiply", var("shot/scale"), const(10.0))),
            node("CPU_Force_Fields", op("Add", var("shot/big"), const(0.5))),
            node("Smoke", const(1.0)),
        ]}],
    }}).encode("utf-8")


class BlastWaveTests(unittest.TestCase):
    def test_flora_blast_pushes_every_way_without_a_gun_and_removes_itself(self):
        small = json.loads(blast_wave.flora_blast_prefab(shot_prefab(), 45.0))
        large = json.loads(blast_wave.flora_blast_prefab(shot_prefab(), 170.0))
        root = small["objects"]
        self.assertEqual(small["__type__"], "cgf::PrefabResource::RawData")
        self.assertEqual(root["components"]["BW::RemoveGoDelayedComponent"]["delay"], blast_wave.FLORA_LIFETIME)
        self.assertEqual(len(root["children"]), len(blast_wave.FLORA_TURNS) * len(blast_wave.FLORA_NODES))
        turns = {child["components"]["cgf::TransformComponent"].get("rotation", {}).get("y", 0) for child in root["children"]}
        self.assertEqual(turns, set(blast_wave.FLORA_TURNS))
        for child in root["children"]:
            self.assertEqual(set(child["components"]), {"BW::Particle", "cgf::TransformComponent"})  # nothing to calculate
        ids = [child["uuid"] for child in root["children"]] + [child["uuid"] for child in large["objects"]["children"]]
        self.assertEqual(len(set(ids)), len(ids))  # the game crashes on two nodes with one id
        self.assertTrue(all(len(i) == 36 and i != "ffffffff-ffff-ffff-ffff-ffffffffffff" for i in ids))
        self.assertEqual(root["uuid"], "00000000-0000-0000-0000-000000000000")
        sizes = {child["name"]: child["components"]["BW::Particle"]["particleSize"] for child in large["objects"]["children"]}
        forward = blast_wave.NODE_SCALES.get("Impulses_Vector_Field_Forward", {}).get("particleSize", 1.0)
        self.assertAlmostEqual(sizes["Impulses_Vector_Field_Forward_0"], round(17.0 * forward, 4))
        self.assertAlmostEqual(
            json.loads(blast_wave.flora_blast_prefab(shot_prefab(), 45.0))["objects"]["children"][0]
            ["components"]["BW::Particle"]["particleSize"], round(4.5 * forward, 4))
        force = blast_wave.NODE_SCALES.get("CPU_Force_Fields", {}).get("particleSize", 1.0)
        self.assertAlmostEqual(sizes["CPU_Force_Fields_90"], round(2.5 * force, 4))  # big gun: the first choice
        small_force = [c for c in root["children"] if c["name"] == "CPU_Force_Fields_0"][0]
        self.assertAlmostEqual(small_force["components"]["BW::Particle"]["particleSize"], round(1.5 * force, 4))

    def test_flora_blast_needs_the_vegetation_nodes(self):
        data = json.loads(shot_prefab())
        data["objects"]["children"][0]["children"].pop(0)
        with self.assertRaises(ValueError):
            blast_wave.flora_blast_prefab(json.dumps(data).encode("utf-8"), 100.0)

    def test_replay_paths_never_touch_stock_files(self):
        self.assertEqual(blast_wave.replay_path("content/EffectPrefabs/groundwave.prefab"),
                         "content/EffectPrefabs/wotgim_replay/groundwave.prefab")
        self.assertEqual(blast_wave.replay_path(blast_wave.GROUNDWAVE_FOLDER + "groundwave_medium.prefab"),
                         "content/CGFPrefabs/wotgim_replay/Vehicle/gun_effects/groundwaves/groundwave_medium.prefab")

    def test_entries_copy_groundwaves_from_any_package_and_build_the_flora_blasts(self):
        groundwave = json.dumps({"objects": {"name": "groundwave", "children": [{
            "name": "groundwave_large_ground", "components": {"BW::Particle": {"effect": "particles/Shot/groundwave/ground.xml",
                "startSpeed": {"x": 2.0, "y": 4.0}, "emissionRate": 10.0}}}]}})
        cgf_wave = blast_wave.GROUNDWAVE_FOLDER + "groundwave_medium.prefab"
        with tempfile.TemporaryDirectory() as game:
            packages = Path(game) / "res" / "packages"
            packages.mkdir(parents=True)
            with zipfile.ZipFile(packages / "particles-part1.pkg", "w") as archive:
                archive.writestr(blast_wave.FLORA_SOURCE, shot_prefab())
                archive.writestr("content/EffectPrefabs/groundwave.prefab", groundwave)
            with zipfile.ZipFile(packages / "vehicles_level_10-part2.pkg", "w") as archive:
                archive.writestr(cgf_wave, groundwave)
                archive.writestr("content/CGFPrefabs/Vehicle/other.prefab", "{}")
            entries = blast_wave.entries(game)
        self.assertIn("res/" + blast_wave.replay_path(cgf_wave), entries)
        self.assertNotIn("res/content/CGFPrefabs/wotgim_replay/Vehicle/other.prefab", entries)
        self.assertTrue(all("wotgim_replay/" in path for path in entries))
        for size in blast_wave.FLORA_SIZES:
            self.assertIn("res/" + blast_wave.flora_path(size), entries)
        wave = json.loads(entries["res/" + blast_wave.replay_path(cgf_wave)])["objects"]["children"][0]
        particle = wave["components"]["BW::Particle"]
        self.assertGreater(particle["startSpeed"]["y"], 4.0)
        self.assertGreater(particle["emissionRate"], 10.0)


if __name__ == "__main__":
    unittest.main()
