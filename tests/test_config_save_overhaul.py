"""Regression tests for Phase 1 config save overhaul (canonical config, PATCH 3-way merge, draft preview, dirty ui-state)."""

import http.client
import json
import tempfile
import threading
import unittest
from unittest.mock import patch
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
for rel in ("textures/scripts", "shadows", "unified"):
    p = str(REPO_ROOT / rel)

from unified import web_gui  # noqa: E402
from textures.scripts import wot_common  # noqa: E402
from textures.scripts import wot_discovery  # noqa: E402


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

    def _remove_tank_on_disk(self, key):
        disk = web_gui._load_canonical_config(self.cfg_path)
        disk["tanks"] = [t for t in disk["tanks"] if t["key"] != key]
        wot_discovery.save_config(disk, self.cfg_path)

    def test_forced_overwrite_restores_removed_vehicle_via_tanks_add(self):
        _, got = self._req("GET", "/api/config")
        base = got["config"]
        full = dict(next(t for t in base["tanks"] if t["key"] == "tank_a"), am_scale=4)
        self._remove_tank_on_disk("tank_a")
        disk = web_gui._load_canonical_config(self.cfg_path)
        disk["gpu_id"] = 3  # unrelated concurrent edit
        wot_discovery.save_config(disk, self.cfg_path)
        st, conflict = self._req("PATCH", "/api/config", {
            "base_revision": got["revision"], "base": base, "tanks_patch": {"tank_a": {"am_scale": 4}},
        }, auth=True)
        self.assertEqual(st, 409)
        # Overwrite: base_revision now equals disk, so the server sees a non-diverged forced save.
        st, res = self._req("PATCH", "/api/config", {
            "base_revision": conflict["server_revision"], "base": base,
            "tanks_add": [full], "force": True,
        }, auth=True)
        self.assertEqual(st, 200, res)
        saved = {t["key"]: t for t in res["config"]["tanks"]}
        self.assertEqual(saved["tank_a"]["am_scale"], 4)
        self.assertIn("tank_b", saved)
        self.assertEqual(res["config"]["gpu_id"], 3)

    def test_overwrite_does_not_replace_a_vehicle_restored_after_the_dialog(self):
        _, got = self._req("GET", "/api/config")
        base = got["config"]
        full = dict(next(t for t in base["tanks"] if t["key"] == "tank_a"), am_scale=4)
        self._remove_tank_on_disk("tank_a")
        disk = web_gui._load_canonical_config(self.cfg_path)
        revision = web_gui._config_revision(disk)
        restored = dict(full, enabled=False)
        disk["tanks"].append(restored)
        wot_discovery.save_config(disk, self.cfg_path)
        st, reply = self._req("PATCH", "/api/config", {
            "base_revision": revision, "base": base, "tanks_add": [full], "force": True,
        }, auth=True)
        self.assertEqual(st, 409, reply)
        self.assertIn(restored, web_gui._load_canonical_config(self.cfg_path)["tanks"])

    def test_forced_tanks_patch_for_missing_vehicle_is_explicit_conflict(self):
        _, got = self._req("GET", "/api/config")
        base = got["config"]
        self._remove_tank_on_disk("tank_a")
        # Repeated revision change: stale revision plus force must not silently skip the edit.
        for rev in (got["revision"], web_gui._config_revision(web_gui._load_canonical_config(self.cfg_path))):
            st, res = self._req("PATCH", "/api/config", {
                "base_revision": rev, "base": base,
                "tanks_patch": {"tank_a": {"am_scale": 4}}, "force": True,
            }, auth=True)
            self.assertEqual(st, 409, res)
            self.assertEqual(res["conflicts"][0]["path"], "tanks.tank_a")
        disk = web_gui._load_canonical_config(self.cfg_path)
        self.assertEqual([t["key"] for t in disk["tanks"]], ["tank_b"])

    def test_unforced_unknown_tank_key_without_divergence_still_errors(self):
        _, got = self._req("GET", "/api/config")
        st, res = self._req("PATCH", "/api/config", {
            "base_revision": got["revision"], "base": got["config"],
            "tanks_patch": {"nope": {"am_scale": 4}},
        }, auth=True)
        self.assertEqual(st, 400)
        self.assertIn("Unknown tank key", res["error"])

    def test_forced_overwrite_of_ordinary_tank_fields_keeps_other_edits(self):
        _, got = self._req("GET", "/api/config")
        base = got["config"]
        disk = web_gui._load_canonical_config(self.cfg_path)
        disk["tanks"][0]["am_scale"] = 3
        disk["tanks"][1]["enabled"] = False  # unrelated concurrent edit
        wot_discovery.save_config(disk, self.cfg_path)
        payload = {"base_revision": got["revision"], "base": base, "tanks_patch": {"tank_a": {"am_scale": 4}}}
        st, conflict = self._req("PATCH", "/api/config", payload, auth=True)
        self.assertEqual(st, 409)
        payload.update(base_revision=conflict["server_revision"], force=True)
        st, res = self._req("PATCH", "/api/config", payload, auth=True)
        self.assertEqual(st, 200, res)
        saved = {t["key"]: t for t in res["config"]["tanks"]}
        self.assertEqual(saved["tank_a"]["am_scale"], 4)
        self.assertFalse(saved["tank_b"]["enabled"])

    def test_tank_textures_draft_include_skins_chassis_override(self):
        snapshot = self.root / "garage.json"
        snapshot.write_text(json.dumps({"version": 1, "vehicles": [
            {"vehicle_dir": "GB99_Test", "styles": [{"models_set": self.skin_name}]}
        ]}), encoding="utf-8")
        self.enterContext(patch.dict("os.environ", WOT_GIM_GARAGE_SNAPSHOT=str(snapshot)))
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
        snapshot.unlink()
        st, unconfirmed = self._req("GET", "/api/tank-textures?nation=british&vehicle_dir=GB99_Test&include_chassis=1")
        self.assertEqual(st, 200)
        self.assertFalse(any(t.get("skin") for t in unconfirmed["textures"]))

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
