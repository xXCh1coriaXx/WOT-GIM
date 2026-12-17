import io
import json
import struct
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from unittest import mock

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
from unified import web_gui as unified_web_gui
from textures.scripts import wot_common
from unified.web import game_art


def make_mo(messages: dict) -> bytes:
    """Smallest valid .mo file for gettext."""
    keys = sorted(messages)
    ids = b"".join(k.encode() + b"\0" for k in keys)
    strs = b"".join(messages[k].encode() + b"\0" for k in keys)
    n = len(keys)
    id_table, str_table, id_off, str_off = [], [], 0, 0
    for k in keys:
        id_table.append((len(k.encode()), 28 + 16 * n + id_off))
        id_off += len(k.encode()) + 1
    for k in keys:
        str_table.append((len(messages[k].encode()), 28 + 16 * n + len(ids) + str_off))
        str_off += len(messages[k].encode()) + 1
    out = struct.pack("<7I", 0x950412DE, 0, n, 28, 28 + 8 * n, 0, 0)
    out += b"".join(struct.pack("<2I", *e) for e in id_table)
    out += b"".join(struct.pack("<2I", *e) for e in str_table)
    return out + ids + strs


def vehicle_list(*vehicles) -> bytes:
    root = wot_common.BWNode("root", wot_common.TYPE_SECTION)
    for name, user, level, tags in vehicles:
        node = wot_common.BWNode(name, wot_common.TYPE_SECTION)
        node.children.append(wot_common.BWNode("userString", wot_common.TYPE_STRING, user))
        node.children.append(wot_common.BWNode("tags", wot_common.TYPE_STRING, tags))
        node.children.append(wot_common.BWNode("level", wot_common.TYPE_INT, level))
        root.children.append(node)
    return wot_common.encode_packed_xml(root)


def png(color) -> bytes:
    data = io.BytesIO()
    Image.new("RGBA", (4, 4), color).save(data, format="PNG")
    return data.getvalue()


def fake_game(root: Path) -> None:
    packages = root / "res" / "packages"
    packages.mkdir(parents=True)
    (root / "version.xml").write_text("<version.xml><version>v.2.4.2.1 #1</version></version.xml>")
    with zipfile.ZipFile(packages / "scripts.pkg", "w") as zf:
        zf.writestr("scripts/item_defs/vehicles/germany/list.xml", vehicle_list(
            ("G73_E50_Ausf_M", "#germany_vehicles:G73_E50_Ausf_M", 10, "mediumTank role_MT_assault HD"),
            ("G99_No_Name", "#germany_vehicles:G99_No_Name", 3, "AT-SPG"),
        ))
        zf.writestr("scripts/item_defs/vehicles/usa/list.xml", b"not packed xml")
    text = root / "res" / "text" / "lc_messages"
    text.mkdir(parents=True)
    (text / "germany_vehicles.mo").write_bytes(make_mo({
        "G73_E50_Ausf_M": "E 50 Ausf. M", "G73_E50_Ausf_M_short": "E 50 M"}))
    with zipfile.ZipFile(packages / "gui-part1.pkg", "w") as zf:
        zf.writestr("gui/maps/icons/hangar/carousel/cards/flags/x400x300/germany.png", png((1, 2, 3, 255)))
        zf.writestr("gui/maps/icons/filters/nations/germany.png", png((4, 5, 6, 255)))
    with zipfile.ZipFile(packages / "gui-part2.pkg", "w") as zf:
        zf.writestr("gui/maps/icons/vehicleTypes/white/36x36/heavyTank.png", png((9, 9, 9, 255)))
        zf.writestr("gui/maps/icons/secret.png", png((0, 0, 0, 255)))
        zf.writestr("gui/maps/vehicles/attachments/s180x135/Cus_7_Test_Lamp.png", png((7, 7, 7, 255)))
        zf.writestr("gui/maps/vehicles/attachments/big/Cus_8_Big_Only.png", png((8, 8, 8, 255)))


class VehicleFactsTests(unittest.TestCase):
    def test_names_tiers_and_classes_come_from_the_game_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_game(Path(tmp))
            facts = game_art.vehicle_facts(tmp)
        self.assertEqual(facts["g73_e50_ausf_m"],
                         {"name": "E 50 Ausf. M", "short": "E 50 M", "class": "mediumTank", "tier": 10})
        self.assertEqual(facts["g99_no_name"], {"class": "AT-SPG", "tier": 3})

    def test_missing_or_broken_files_give_fewer_facts_not_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(game_art.vehicle_facts(tmp), {})
            self.assertEqual(game_art.vehicle_facts(""), {})
            root = Path(tmp)
            fake_game(root)
            (root / "res" / "text" / "lc_messages" / "germany_vehicles.mo").write_bytes(b"broken")
            facts = game_art.vehicle_facts(tmp)
            self.assertEqual(facts["g73_e50_ausf_m"], {"class": "mediumTank", "tier": 10})
            (root / "res" / "packages" / "scripts.pkg").write_bytes(b"not a zip")
            self.assertEqual(game_art.vehicle_facts(tmp), {})

    def test_app_nation_folders_map_to_game_names(self):
        self.assertEqual([game_art.game_nation(n) for n in ("american", "British", "german", "russian", "french",
                                                              "chinese", "japan")],
                         ["usa", "uk", "germany", "ussr", "france", "china", "japan"])


class GameArtRouteTests(unittest.TestCase):
    def get(self, base, path):
        try:
            with urllib.request.urlopen(base + path, timeout=10) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as err:
            return err.code, err.read()

    def test_routes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_game(root)
            cfg = root / "config.json"
            cfg.write_text(json.dumps({"game_dir": tmp, "tanks": []}), encoding="utf-8")
            srv, port = unified_web_gui.start_server(port=0, config_path=str(cfg))
            threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
            base = f"http://127.0.0.1:{port}"
            try:
                status, body = self.get(base, "/api/vehicle-facts")
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(body)["g73_e50_ausf_m"]["tier"], 10)
                self.assertEqual(self.get(base, "/api/game-art?kind=flag&name=german"), (200, png((1, 2, 3, 255))))
                self.assertEqual(self.get(base, "/api/game-art?kind=flag&name=germany")[0], 200)
                self.assertEqual(self.get(base, "/api/game-art?kind=nation&name=german"), (200, png((4, 5, 6, 255))))
                self.assertEqual(self.get(base, "/api/game-art?kind=class&name=heavyTank"), (200, png((9, 9, 9, 255))))
                for query in ("kind=flag&name=usa",  # allowed name, not in the packages
                              "kind=class&name=../../secret",
                              "kind=flag&name=..%2Fsecret",
                              "kind=map&name=germany",
                              "kind=class",
                              ""):
                    with self.subTest(query=query):
                        self.assertEqual(self.get(base, "/api/game-art?" + query)[0], 404)
                names = {7: "Cus_7_Test_Lamp", 8: "Cus_8_Big_Only"}
                with mock.patch("unified.garage_sync.attachments.attachment_names", return_value=names):
                    self.assertEqual(self.get(base, "/api/game-art?kind=attachment&name=7"), (200, png((7, 7, 7, 255))))
                    for query in ("name=8",  # only another size exists
                                  "name=9",  # unknown id
                                  "name=Cus_7_Test_Lamp",  # names are never accepted, only ids
                                  "name=..%2F7"):
                        with self.subTest(query=query):
                            self.assertEqual(self.get(base, "/api/game-art?kind=attachment&" + query)[0], 404)
                for running in (True, False):
                    with mock.patch("unified.running_instances.is_process_running", return_value=running) as probe:
                        status, body = self.get(base, "/api/game-running")
                    self.assertEqual((status, json.loads(body)), (200, {"running": running}))
                    probe.assert_called_once_with("WorldOfTanks.exe")
                request = urllib.request.Request(base + "/api/vehicle-facts", headers={"Host": "evil.example"})
                with self.assertRaises(urllib.error.HTTPError) as caught:
                    urllib.request.urlopen(request, timeout=10)
                self.assertEqual(caught.exception.code, 403)
            finally:
                srv.shutdown()
                srv.server_close()


if __name__ == "__main__":
    unittest.main()
