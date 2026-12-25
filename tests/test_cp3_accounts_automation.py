"""End-to-end Checkpoint 3 tests against the rebuilt Rust host and isolated scratch fixtures."""

import json
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

import ast
from tests._rust_host import RustHostServer
from unified.garage_sync.py27_pyc import check_py27_source_syntax
from unified.garage_sync.reader import match_garage_snapshot, parse_account_identity

REPO_ROOT = Path(__file__).resolve().parents[1]


def _make_fake_game_dir(root: Path, version: str = "2.4.2.1") -> Path:
    game_dir = root / "game"
    mods_dir = game_dir / "mods" / version
    pkgs_dir = game_dir / "res" / "packages"
    mods_dir.mkdir(parents=True)
    pkgs_dir.mkdir(parents=True)
    (game_dir / "WorldOfTanks.exe").write_bytes(b"MZ" + b"\x00" * 64)
    (game_dir / "version.xml").write_text(
        f"<version.xml><version>v.{version} #1</version></version.xml>", encoding="utf-8"
    )
    (game_dir / "paths.xml").write_text(
        f'<Paths><Packages><Package>res/packages/scripts.pkg</Package></Packages>'
        f'<Path type="mods" mask="*.wotmod">mods/{version}</Path></Paths>',
        encoding="utf-8",
    )
    import zipfile

    with zipfile.ZipFile(pkgs_dir / "scripts.pkg", "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("placeholder.txt", b"ok")
    return game_dir


def _http_json(base_url: str, path: str, method: str = "GET", body=None, token: str = ""):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-Session-Token"] = token
    req = urllib.request.Request(f"{base_url}{path}", data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8", errors="replace")
        try:
            return err.code, json.loads(raw)
        except ValueError:
            return err.code, {"raw": raw}


class TestCheckpoint3AccountsAndAutomation(unittest.TestCase):
    def test_garage_exporter_py27_and_identity_without_credentials(self):
        src = (REPO_ROOT / "unified" / "garage_sync" / "mod_wotgim_garage.py").read_text(encoding="utf-8")
        check_py27_source_syntax(src)

        tree = ast.parse(src)
        func = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_collect_account_identity")
        fake_player = type("P", (), {"databaseID": 512345678, "name": "AceEU"})()
        fake_bw = type("BW", (), {"player": staticmethod(lambda: fake_player)})()
        fake_const = type("C", (), {"CURRENT_REALM": "eu"})()
        scope = {"BigWorld": fake_bw}
        exec(compile(ast.Module(body=[func], type_ignores=[]), "<exporter>", "exec"), scope)
        with mock.patch.dict("sys.modules", {"constants": fake_const}):
            ident = scope["_collect_account_identity"]()
        self.assertEqual(ident, {"account_id": "512345678", "account_realm": "EU", "account_name": "AceEU"})
        # Verify returned keys contain zero secrets/credentials
        for bad_key in ("token", "password", "secret", "email", "session"):
            self.assertFalse(any(bad_key in k.lower() for k in ident))

    def test_reader_identity_and_deduplication(self):
        self.assertFalse(parse_account_identity({"version": 1, "vehicles": []})["reliable"])
        self.assertEqual(parse_account_identity({"version": 1, "account_id": "123", "account_realm": "RU"})["status"], "unsupported_region")
        self.assertTrue(parse_account_identity({"version": 1, "account_id": "123", "account_realm": "EU"})["reliable"])

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game = _make_fake_game_dir(root)
            snap = root / "snap.json"
            now = int(time.time())
            snap.write_text(json.dumps({
                "version": 1,
                "account_id": "777",
                "account_realm": "EU",
                "account_name": "Cmdr",
                "updated_at": now,
                "vehicles": [
                    {"vehicle_dir": "G56_E-100", "display_name": "E 100", "tier": 10, "styles": [{"id": 1, "name": "S1", "is_3d": True, "models_set": "s1"}]},
                    {"vehicle_dir": "G56_E-100", "display_name": "E 100", "tier": 10, "styles": [{"id": 2, "name": "S2", "is_3d": True, "models_set": "s2"}]},
                ],
            }), encoding="utf-8")
            res = match_garage_snapshot(str(game), str(snap))
            self.assertEqual(res["ownership_state"], "known")
            self.assertEqual(res["vehicle_count"], 1)
            self.assertEqual(len(res["vehicles"]["G56_E-100"]["styles"]), 2)

            # Corrupt snapshot is unknown, never an empty known inventory
            snap.write_text("{bad json", encoding="utf-8")
            corrupt = match_garage_snapshot(str(game), str(snap))
            self.assertEqual(corrupt["snapshot_status"], "corrupt")
            self.assertEqual(corrupt["ownership_state"], "unknown")

    def test_host_multi_account_discovery_restart_and_isolation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game = _make_fake_game_dir(root, version="2.4.2.2")
            data_dir = root / "data"
            data_dir.mkdir()
            snap_path = root / "garage_snapshot.json"
            now = int(time.time())
            cfg_path = data_dir / "config.json"
            initial_cfg = {
                "schema_version": 1,
                "game_dir": str(game),
                "profile": "enthusiast",
                "am_model": "4x-PBRify_UpscalerSPANV4",
                "anm_model": "4x-Normal-RG0-DXT5nm",
                "gpu_id": 0,
                "e_cores_only": True,
                "upscale_mode": "ai",
                "compute_mode": "auto",
                "include_camos": True,
                "camo_mark_badges": False,
                "replay_cam_enabled": True,
                "defaults": {"tank_am_scale": 4, "tank_anm_scale": 2, "camo_scale": 4, "attachment_scale": 2},
                "shadows": {"dynamic_shadows": True, "water_effects": False},
                "paths": {"storage_root": "", "custom_folders": False, "cache_dir": "", "out_dir": ""},
                "ui": {"minimize_to_tray": False, "remember_window": True, "startup_tab": "tanks"},
                "tanks": [
                    {
                        "key": "maus",
                        "nation": "germany",
                        "vehicle_dir": "G42_Maus",
                        "display_name": "Maus",
                        "wotmod": "wotgim_tank_maus.wotmod",
                        "enabled": False,
                        "include_chassis": False,
                        "include_skins_chassis": [],
                        "mark_badges": False,
                    }
                ],
            }
            cfg_path.write_text(json.dumps(initial_cfg, indent=2), encoding="utf-8")

            env_override = {
                "WOT_GAME_DIR": str(game),
                "WOT_GIM_DATA_DIR": str(data_dir),
                "WOT_GIM_GARAGE_SNAPSHOT": str(snap_path),
                "WOT_GIM_GUI_STATE_PATH": str(data_dir / "gui_state.json"),
                "WOT_GIM_ACCOUNTS_STATE_PATH": str(data_dir / "accounts_state.json"),
                "WOT_GIM_AUTOMATION_STATE_PATH": str(data_dir / "automation_state.json"),
            }

            def write_snap(acc_id, realm, name, vehicles, updated_at=now):
                snap_path.write_text(json.dumps({
                    "version": 1,
                    "account_id": acc_id,
                    "account_realm": realm,
                    "account_name": name,
                    "updated_at": updated_at,
                    "vehicles": vehicles,
                }), encoding="utf-8")

            write_snap("1001", "EU", "Alpha", [
                {"vehicle_dir": "G42_Maus", "display_name": "Maus", "nation_tag": "germany", "tier": 10},
                {"vehicle_dir": "G89_Leopard1", "display_name": "Leopard 1", "nation_tag": "germany", "tier": 10},
                {"vehicle_dir": "G89_Leopard1", "display_name": "Leopard 1", "nation_tag": "germany", "tier": 10},
            ])

            with RustHostServer(cfg_path, data_dir=data_dir, game_dir=game, extra_env=env_override) as srv:
                base_url = f"http://127.0.0.1:{srv.port}"
                token = srv.token

                # 1. Default automation mode is manual; no applied baseline yet
                code, auto = _http_json(base_url, "/api/automation")
                self.assertEqual(code, 200)
                self.assertEqual(auto["mode"], "manual")
                self.assertFalse(auto["has_applied_baseline"])

                # 2. First reliable EU sync reports known (Maus excluded), new (Leopard 1 deduplicated)
                code, synced = _http_json(base_url, "/api/accounts/sync", "POST", {}, token)
                self.assertEqual(code, 200)
                acc = synced["accounts"]
                self.assertEqual(acc["ownership_state"], "known")
                self.assertEqual(acc["discovery_prompt"]["excluded_count"], 1)
                self.assertEqual(acc["discovery_prompt"]["new_count"], 1)

                # 3. Acknowledge Alpha with enable -> adds Leopard 1, keeps Maus disabled
                code, ack = _http_json(
                    base_url, "/api/accounts/discovery", "POST",
                    {"account_id": "eu:1001", "choice": "enable"}, token,
                )
                self.assertEqual(code, 200)
                self.assertEqual(ack["added_labels"], ["Leopard 1"])
                tanks = {t["vehicle_dir"]: t for t in ack["config"]["tanks"]}
                self.assertFalse(tanks["G42_Maus"]["enabled"])
                self.assertTrue(tanks["G89_Leopard1"]["enabled"])
                self.assertIsNone(ack["accounts"]["discovery_prompt"])

                # 4. Second overlapping EU account Bravo (Leopard 1 + E 100)
                write_snap("2002", "EU", "Bravo", [
                    {"vehicle_dir": "G89_Leopard1", "display_name": "Leopard 1", "nation_tag": "germany", "tier": 10},
                    {"vehicle_dir": "G56_E-100", "display_name": "E 100", "nation_tag": "germany", "tier": 10},
                ], updated_at=now + 5)
                _http_json(base_url, "/api/accounts/sync", "POST", {}, token)
                # Switch to Bravo ONLY changes view (no config change)
                _, cfg_before = _http_json(base_url, "/api/config")
                code, sel = _http_json(base_url, "/api/accounts/select", "POST", {"account_id": "eu:2002"}, token)
                self.assertEqual(code, 200)
                self.assertEqual(sel["accounts"]["active_account_id"], "eu:2002")
                self.assertEqual(sel["accounts"]["discovery_prompt"]["known_count"], 1)
                self.assertEqual(sel["accounts"]["discovery_prompt"]["new_count"], 1)
                _, cfg_after = _http_json(base_url, "/api/config")
                self.assertEqual(cfg_before["revision"], cfg_after["revision"])

                # 5. Skip Bravo -> baseline acknowledged persistently
                code, skip_res = _http_json(
                    base_url, "/api/accounts/discovery", "POST",
                    {"account_id": "eu:2002", "choice": "skip"}, token,
                )
                self.assertEqual(code, 200)
                self.assertIsNone(skip_res["accounts"]["discovery_prompt"])

                # 6. Auto-install without applied baseline pauses safely
                code, run_res = _http_json(
                    base_url, "/api/automation/run", "POST",
                    {"tank_keys": ["leopard_1"], "mode": "auto"}, token,
                )
                self.assertEqual(code, 200)
                self.assertEqual(run_res["job"]["status"], "paused")
                self.assertEqual(run_res["job"]["reason_code"], "missing_applied_baseline")

                # 6b. A game update since the last Apply pauses auto-install, so the old install record stays
                record = game / ".shadow-port" / "install_manifest.json"
                record.parent.mkdir()
                record.write_text(json.dumps({
                    "version": 1, "client": {"version": "v.2.4.2.2 #0", "build": ""},
                    "mods_folder": "2.4.2.2", "packages": {},
                }), encoding="utf-8")
                _, run_res = _http_json(
                    base_url, "/api/automation/run", "POST",
                    {"tank_keys": ["leopard_1"], "mode": "auto"}, token,
                )
                self.assertEqual(run_res["job"]["reason_code"], "game_updated")
                record.unlink()

                # 6c. The policy is applied to the snapshot's account (Bravo) while Alpha is selected,
                # and reading the accounts first does not use up the new vehicle
                cfg_now = json.loads(cfg_path.read_text(encoding="utf-8"))
                cfg_now["automation"] = {"mode": "manual", "new_vehicle_policy": "enable", "notifications": True}
                cfg_path.write_text(json.dumps(cfg_now), encoding="utf-8")
                _http_json(base_url, "/api/accounts/select", "POST", {"account_id": "eu:1001"}, token)
                write_snap("2002", "EU", "Bravo", [
                    {"vehicle_dir": "G56_E-100", "display_name": "E 100", "nation_tag": "germany", "tier": 10},
                    {"vehicle_dir": "G54_E-50", "display_name": "E 50", "nation_tag": "germany", "tier": 9},
                ], updated_at=now + 7)
                _http_json(base_url, "/api/accounts")
                _, res = _http_json(base_url, "/api/accounts/sync", "POST", {}, token)
                self.assertEqual(res["newly_seen"], ["G54_E-50"])
                self.assertIn("G54_E-50", [t["vehicle_dir"] for t in res["config"]["tanks"]])
                bravo = next(a for a in res["accounts"]["accounts"] if a["account_id"] == "eu:2002")
                self.assertEqual(bravo["pending_new_count"], 0)

                # 6d. Removing everything drops the baseline, so auto-install waits for the next Apply
                baseline = data_dir / "applied_config.json"
                baseline.write_text(cfg_path.read_text(encoding="utf-8"), encoding="utf-8")
                code, _ = _http_json(base_url, "/api/actions/stock", "POST", {}, token)
                self.assertEqual(code, 202)
                for _ in range(120):
                    _, auto = _http_json(base_url, "/api/automation")
                    if not auto["active_job_running"] and not auto["has_applied_baseline"]:
                        break
                    time.sleep(0.25)
                self.assertFalse(auto["has_applied_baseline"])

                # 7. Identity loss & corrupt snapshot preserve known accounts
                write_snap("", "", "NoId", [{"vehicle_dir": "R45_IS-7"}], updated_at=now + 10)
                code, loss = _http_json(base_url, "/api/accounts/sync", "POST", {}, token)
                self.assertEqual(code, 200)
                self.assertFalse(loss["accounts"]["identity"]["reliable"])
                self.assertEqual(len(loss["accounts"]["accounts"]), 2)

                snap_path.write_text("{corrupt", encoding="utf-8")
                code, bad = _http_json(base_url, "/api/accounts/sync", "POST", {}, token)
                self.assertEqual(code, 200)
                self.assertEqual(bad["accounts"]["snapshot_status"], "corrupt")
                self.assertEqual(len(bad["accounts"]["accounts"]), 2)

                # Simulate an interrupted running job on disk before restart
                auto_state_path = data_dir / "automation_state.json"
                auto_state = json.loads(auto_state_path.read_text(encoding="utf-8"))
                auto_state["jobs"].insert(0, {
                    "id": "interrupted-1", "kind": "prepare", "mode": "prepare",
                    "status": "running", "target_tanks": ["leopard_1"], "labels": ["Leopard 1"],
                    "percent": 40, "reason_code": None, "reason": None, "error": None,
                })
                auto_state_path.write_text(json.dumps(auto_state), encoding="utf-8")

            # 8. Restart recovers interrupted job as paused and keeps Skip acknowledgement
            with RustHostServer(cfg_path, data_dir=data_dir, game_dir=game, extra_env=env_override) as srv2:
                base_url2 = f"http://127.0.0.1:{srv2.port}"
                _, acc2 = _http_json(base_url2, "/api/accounts")
                self.assertEqual(len(acc2["accounts"]), 2)
                self.assertIsNone(acc2["discovery_prompt"])
                _, auto2 = _http_json(base_url2, "/api/automation")
                interrupted = next(j for j in auto2["jobs"] if j["id"] == "interrupted-1")
                self.assertEqual(interrupted["status"], "paused")
                self.assertEqual(interrupted["reason_code"], "interrupted")

            # 9. Incompatible client version pauses auto-install safely
            incompat_game = _make_fake_game_dir(root / "incompat", version="9.9.9.9")
            incompat_cfg = dict(initial_cfg, game_dir=str(incompat_game))
            incompat_cfg_path = data_dir / "incompat_config.json"
            incompat_cfg_path.write_text(json.dumps(incompat_cfg, indent=2), encoding="utf-8")
            write_snap("2002", "EU", "Bravo", [{"vehicle_dir": "G56_E-100", "display_name": "E 100", "tier": 10}], updated_at=now + 20)
            with RustHostServer(incompat_cfg_path, data_dir=data_dir, game_dir=incompat_game, extra_env=env_override) as srv3:
                code, inc_res = _http_json(
                    f"http://127.0.0.1:{srv3.port}", "/api/automation/run", "POST",
                    {"tank_keys": ["e_100"], "mode": "auto"}, srv3.token,
                )
                self.assertEqual(code, 200)
                self.assertEqual(inc_res["job"]["status"], "paused")
                self.assertEqual(inc_res["job"]["reason_code"], "client_incompatible")

    def test_worker_apply_delta_isolates_to_single_tank(self):
        import argparse
        import zipfile
        from unified import worker

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game = _make_fake_game_dir(root, version="2.4.2.2")
            out_dir = root / "out"
            out_dir.mkdir()
            data_dir = root / "data"
            data_dir.mkdir()
            iso_cfg_path = data_dir / "isolated.json"
            iso_cfg = {
                "schema_version": 1,
                "game_dir": str(game),
                "paths": {"storage_root": str(root), "custom_folders": True, "cache_dir": str(root / "cache"), "out_dir": str(out_dir)},
                "defaults": {"tank_am_scale": 4, "tank_anm_scale": 2, "camo_scale": 4, "attachment_scale": 2},
                "shadows": {"dynamic_shadows": True, "water_effects": False},
                "tanks": [
                    {"key": "e_100", "nation": "germany", "vehicle_dir": "G56_E-100", "display_name": "E 100", "wotmod": "wotgim_tank_e_100.wotmod", "enabled": True},
                    {"key": "leopard_1", "nation": "germany", "vehicle_dir": "G89_Leopard1", "display_name": "Leopard 1", "wotmod": "wotgim_tank_leopard_1.wotmod", "enabled": True},
                ],
            }
            iso_cfg_path.write_text(json.dumps(iso_cfg), encoding="utf-8")

            # Fake tank build writes a valid ZIP_STORED .wotmod with the right meta ID
            from textures.scripts.wot_common import tank_meta_id
            def fake_build_tank(t_key, pcb, ce, cpu_workers=0):
                pkg = out_dir / f"wotgim_tank_{t_key}.wotmod"
                meta = f"<root><id>{tank_meta_id(t_key)}</id><version>1.0</version><name>{t_key}</name></root>".encode("utf-8")
                with zipfile.ZipFile(pkg, "w", compression=zipfile.ZIP_STORED) as zf:
                    zf.writestr("meta.xml", meta)

            built_keys = []
            def track_build(t_key, pcb, ce, cpu_workers=0):
                built_keys.append(t_key)
                fake_build_tank(t_key, pcb, ce, cpu_workers=cpu_workers)

            events = []
            class _FakeEmitter:
                def emit(self, ev, **kw):
                    events.append((ev, kw))

            fake_ops = {
                "build_tank": track_build,
                "balanced_cpu": lambda _n: 0,
            }
            fake_specs = {
                "e_100": {"display_name": "E 100", "wotmod": "wotgim_tank_e_100.wotmod"},
                "leopard_1": {"display_name": "Leopard 1", "wotmod": "wotgim_tank_leopard_1.wotmod"},
            }
            args = argparse.Namespace(config=str(iso_cfg_path), tank=["e_100"])
            import threading
            from shadows import profile_apply

            with mock.patch.object(profile_apply, "ensure_game_closed"):
                self.assertEqual(worker._run_delta_job(args, _FakeEmitter(), threading.Event(), install=True), 1)
            self.assertEqual([(ev, kw["code"]) for ev, kw in events], [("error", "client_incompatible")])
            events.clear()

            with mock.patch.object(worker, "_build_runtime", return_value=fake_ops), \
                 mock.patch("unified.unified_core.resolve_albedo_tank_specs", return_value=fake_specs), \
                 mock.patch("unified.unified_core.ClientDeploymentTarget.refresh_vehicle_data", return_value=False), \
                 mock.patch("unified.unified_core.ClientDeploymentTarget.remember_vehicle_data", return_value=None), \
                 mock.patch.object(profile_apply, "check_client", return_value=None), \
                 mock.patch.object(profile_apply, "ensure_game_closed"):
                rc = worker._run_delta_job(args, _FakeEmitter(), threading.Event(), install=True)

            self.assertEqual(rc, 0, events)
            self.assertEqual(built_keys, ["e_100"])
            installed = sorted(p.name for p in (game / "mods" / "2.4.2.2").glob("*.wotmod"))
            self.assertEqual(installed, ["wotgim_tank_e_100.wotmod"])
            res_ev = next(kw for ev, kw in events if ev == "result")
            self.assertEqual(res_ev["delta_tanks"], ["e_100"])
            self.assertTrue(res_ev["installed"])


if __name__ == "__main__":
    unittest.main()
