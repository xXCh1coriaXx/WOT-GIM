"""Regression tests for Phase 1 config save overhaul (canonical config, PATCH 3-way merge, draft preview, dirty ui-state)."""

import http.client
import json
import os
import sys
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
for rel in ("textures/scripts", "shadows", "unified"):
    p = str(REPO_ROOT / rel)
    if p not in sys.path:
        sys.path.insert(0, p)

import web_gui  # noqa: E402
import wot_common  # noqa: E402
import wot_discovery  # noqa: E402


def _make_fake_client(root: Path) -> tuple[str, str]:
    """Create a minimal fake WoT client with one tank (base + 3D style) and one camo."""
    packages = root / "res" / "packages"
    packages.mkdir(parents=True, exist_ok=True)
    (root / "version.xml").write_text("<version.xml><version> v.2.4.3.0 #1 </version></version.xml>", encoding="utf-8")

    camo_entry = "vehicles/russian/Camouflage/test_camo.dds"
    camo_dds = wot_common.build_dds_header(512, 512, 1, "DXT5") + b"\x00" * 256
    with zipfile.ZipFile(packages / "vehicles_level_01_hd.pkg", "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr(camo_entry, camo_dds)

    tank_dds_am = wot_common.build_dds_header(16, 16, 1, "DXT1") + b"\x00" * 128
    skin_name = "Style3D_Alpha"
    with zipfile.ZipFile(packages / "vehicles_level_08_hd.pkg", "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("vehicles/british/GB99_Test/Hull_AM_hd.dds", tank_dds_am)
        zf.writestr(f"vehicles/british/GB99_Test/_skins/{skin_name}/Chassis_AM_hd.dds", tank_dds_am)
    return camo_entry, skin_name


class ConfigSaveOverhaulTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.camo_entry, self.skin_name = _make_fake_client(self.root)
        self.cfg_path = str(self.root / "config.json")
        init_cfg = wot_discovery.default_config(str(self.root))
        init_cfg["tanks"] = [
            {
                "key": "tank_a",
                "wotmod": "wotgim_tank_tank_a.wotmod",
                "nation": "british",
                "vehicle_dir": "GB99_Test",
                "enabled": True,
                "am_scale": 2,
                "include_skins_chassis": [self.skin_name],
            },
            {
                "key": "tank_b",
                "wotmod": "wotgim_tank_tank_b.wotmod",
                "nation": "british",
                "vehicle_dir": "GB99_Test",
                "enabled": True,
            },
        ]
        wot_discovery.save_config(init_cfg, self.cfg_path)
        self.server, self.port = web_gui.start_server(port=0, config_path=self.cfg_path)
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop_server)

    def _stop_server(self):
        self.server.shutdown()
        self.thread.join(5)
        self.server.RequestHandlerClass.job_manager.shutdown()
        self.server.server_close()

    def _req(self, method: str, path: str, body=None, auth: bool = False):
        headers = {"Content-Type": "application/json"}
        if auth:
            _, session = self._req("GET", "/api/session")
            headers["X-Session-Token"] = session["token"]
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            raw = json.dumps(body).encode("utf-8") if body is not None else None
            conn.request(method, path, body=raw, headers=headers)
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read() or b"{}")
        finally:
            conn.close()

    def test_sequential_post_and_patch_saves_never_409_and_strip_mark_badges(self):
        st, got = self._req("GET", "/api/config")
        self.assertEqual(st, 200)
        self.assertNotIn("mark_badges", got["config"])
        self.assertNotIn("camo_textures", got["config"])

        cfg = got["config"]
        rev = got["revision"]
        for i in range(1, 4):
            cfg = {**cfg, "gpu_id": i, "mark_badges": True}
            st, res = self._req("POST", "/api/config", {"config": cfg, "revision": rev}, auth=True)
            self.assertEqual(st, 200)
            self.assertNotIn("mark_badges", res["config"])
            self.assertNotIn("mark_badges", json.loads(Path(self.cfg_path).read_text(encoding="utf-8")))
            cfg = res["config"]
            rev = res["revision"]

        for i in range(4, 7):
            st, res = self._req("PATCH", "/api/config", {
                "base_revision": rev,
                "base": cfg,
                "patch": {"gpu_id": i},
            }, auth=True)
            self.assertEqual(st, 200)
            self.assertFalse(res["merged"])
            self.assertEqual(res["config"]["gpu_id"], i)
            self.assertNotIn("mark_badges", res["config"])
            cfg = res["config"]
            rev = res["revision"]

    def test_atomic_multi_section_patch(self):
        _, got = self._req("GET", "/api/config")
        base = got["config"]
        rev = got["revision"]

        payload = {
            "base_revision": rev,
            "base": base,
            "patch": {
                "profile": "midrange",
                "include_camos": False,
                "camo_mark_badges": True,
                "camo_textures": [self.camo_entry],
                "camo_scale": 2,
                "attachment_ids": [105, 42, 105],
                "defaults": {"tank_am_scale": 2, "tank_anm_scale": 1},
                "shadows": {"atlas_scale": 4, "water_effects": False},
            },
            "tanks_patch": {
                "tank_a": {"am_scale": None, "enabled": False},
            },
            "tanks_add": [
                {
                    "key": "tank_c",
                    "wotmod": "wotgim_tank_tank_c.wotmod",
                    "nation": "british",
                    "vehicle_dir": "GB99_Test",
                    "enabled": True,
                    "am_scale": None,
                },
            ],
            "tanks_remove": ["tank_b"],
        }
        st, res = self._req("PATCH", "/api/config", payload, auth=True)
        self.assertEqual(st, 200, res)
        saved = res["config"]
        self.assertEqual(saved["profile"], "midrange")
        self.assertFalse(saved["include_camos"])
        self.assertTrue(saved["camo_mark_badges"])
        self.assertEqual(saved["camo_textures"], [self.camo_entry])
        self.assertEqual(saved["camo_scale"], 2)
        self.assertEqual(saved["attachment_ids"], [42, 105])
        self.assertEqual(saved["defaults"]["tank_am_scale"], 2)
        self.assertEqual(saved["defaults"]["tank_anm_scale"], 1)
        self.assertEqual(saved["shadows"]["atlas_scale"], 4)
        self.assertFalse(saved["shadows"]["water_effects"])

        by_key = {t["key"]: t for t in saved["tanks"]}
        self.assertEqual(set(by_key.keys()), {"tank_a", "tank_c"})
        self.assertNotIn("am_scale", by_key["tank_a"])
        self.assertFalse(by_key["tank_a"]["enabled"])
        self.assertNotIn("am_scale", by_key["tank_c"])

    def test_stateless_three_way_merge_conflict_and_force(self):
        _, got = self._req("GET", "/api/config")
        base = got["config"]
        rev0 = got["revision"]

        # External edit to unrelated field (gpu_id) on disk
        disk = web_gui._load_canonical_config(self.cfg_path)
        disk["gpu_id"] = 2
        wot_discovery.save_config(disk, self.cfg_path)

        st, merged_res = self._req("PATCH", "/api/config", {
            "base_revision": rev0,
            "base": base,
            "patch": {"shadows": {"atlas_scale": 4}},
        }, auth=True)
        self.assertEqual(st, 200)
        self.assertTrue(merged_res["merged"])
        self.assertEqual(merged_res["config"]["gpu_id"], 2)
        self.assertEqual(merged_res["config"]["shadows"]["atlas_scale"], 4)

        # External edit to the SAME field -> 409 config_conflict
        base2 = merged_res["config"]
        rev2 = merged_res["revision"]
        disk2 = web_gui._load_canonical_config(self.cfg_path)
        disk2["shadows"]["atlas_scale"] = 2
        wot_discovery.save_config(disk2, self.cfg_path)

        st, conflict_res = self._req("PATCH", "/api/config", {
            "base_revision": rev2,
            "base": base2,
            "patch": {"shadows": {"atlas_scale": 3}},
        }, auth=True)
        self.assertEqual(st, 409)
        self.assertEqual(conflict_res["code"], "config_conflict")
        self.assertEqual(conflict_res["conflicts"][0]["path"], "shadows.atlas_scale")
        self.assertEqual(conflict_res["conflicts"][0]["yours"], 3)
        self.assertEqual(conflict_res["conflicts"][0]["disk"], 2)
        self.assertEqual(conflict_res["server_config"]["shadows"]["atlas_scale"], 2)
        self.assertTrue(conflict_res["server_revision"])

        # force=True overwrites cleanly
        st, forced_res = self._req("PATCH", "/api/config", {
            "base_revision": conflict_res["server_revision"],
            "base": base2,
            "patch": {"shadows": {"atlas_scale": 3}},
            "force": True,
        }, auth=True)
        self.assertEqual(st, 200)
        self.assertFalse(forced_res["merged"])
        self.assertEqual(forced_res["config"]["shadows"]["atlas_scale"], 3)

    def test_tank_textures_draft_include_skins_chassis_override(self):
        # Absent query param falls back to saved tank.include_skins_chassis ([Style3D_Alpha])
        st, saved_res = self._req("GET", "/api/tank-textures?nation=british&vehicle_dir=GB99_Test")
        self.assertEqual(st, 200)
        self.assertTrue(any(t.get("skin") == self.skin_name for t in saved_res["textures"]))

        # Empty string override clears 3D style chassis immediately for draft preview
        st, empty_res = self._req(
            "GET",
            "/api/tank-textures?nation=british&vehicle_dir=GB99_Test&include_skins_chassis=",
        )
        self.assertEqual(st, 200)
        self.assertFalse(any(t.get("skin") == self.skin_name for t in empty_res["textures"]))
        self.assertEqual(empty_res["include_skins_chassis"], [])

        # Non-empty override includes specified skin
        st, explicit_res = self._req(
            "GET",
            f"/api/tank-textures?nation=british&vehicle_dir=GB99_Test&include_skins_chassis={self.skin_name}",
        )
        self.assertEqual(st, 200)
        self.assertTrue(any(t.get("skin") == self.skin_name for t in explicit_res["textures"]))
        self.assertEqual(explicit_res["include_skins_chassis"], [self.skin_name])

    def test_ui_state_dirty_flag_without_tab_and_invalid_tab_rejected(self):
        self.assertFalse(self.server.has_unsaved_edits)
        st, _ = self._req("POST", "/api/ui-state", {"dirty": True}, auth=True)
        self.assertEqual(st, 200)
        self.assertTrue(self.server.has_unsaved_edits)

        st, _ = self._req("POST", "/api/ui-state", {"dirty": False}, auth=True)
        self.assertEqual(st, 200)
        self.assertFalse(self.server.has_unsaved_edits)

        st, _ = self._req("POST", "/api/ui-state", {"tab": "<invalid>", "dirty": True}, auth=True)
        self.assertEqual(st, 400)
        self.assertFalse(self.server.has_unsaved_edits)


if __name__ == "__main__":
    unittest.main()
