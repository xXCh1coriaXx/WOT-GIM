import re
import unittest
from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "unified" / "gui_static"
CREATED_ID = re.compile(
    r"""\b(?P<element>\w+)\s*=\s*document\.createElement\(["'][\w-]+["']\);\s*"""
    r"""(?P=element)\.id\s*=\s*["'](?P<id>[\w-]+)["']"""
)


class GuiIdTests(unittest.TestCase):
    def test_created_ids_require_the_same_element(self):
        create = 'const hint = document.createElement("p");\n'
        self.assertEqual(CREATED_ID.search(create + 'hint.id = "empty";')["id"], "empty")
        for invalid in ('other.id = "empty";', 'hint.id === "empty"', 'hint.id = getName();'):
            self.assertIsNone(CREATED_ID.search(create + invalid))

    def test_every_id_the_scripts_look_up_exists(self):
        scripts = sorted((STATIC / "js").glob("*.js")) + [STATIC / "app.js"]
        known = set(re.findall(r'\bid="([\w-]+)"', (STATIC / "index.html").read_text(encoding="utf-8")))
        # Parts that scripts build as HTML strings carry their own ids.
        for script in scripts:
            text = script.read_text(encoding="utf-8")
            known.update(re.findall(r'\bid="([\w-]+)"', text))
            known.update(match["id"] for match in CREATED_ID.finditer(text))
        missing = {}
        for script in scripts:
            for name in re.findall(r'\$\("([\w-]+)"\)', script.read_text(encoding="utf-8")):
                if name not in known:
                    missing.setdefault(name, script.name)
        self.assertEqual(missing, {})

    def test_removed_apply_controls_are_gone(self):
        page = (STATIC / "index.html").read_text(encoding="utf-8")
        for gone in ("btnApplySync", "btnSaveConfig", "btnDiscardConfig", "btnSaveApplyCore", "chkApplyNative",
                     "btnDashboardApplySync", "syncPlanCard", "pillGit", "btnCancelJob"):
            self.assertNotIn(f'id="{gone}"', page)
        for kept in ("btnVerifyAll", "btnRebuildAll", "btnRestartGui", "btnShutdown", "btnRestoreStock"):
            self.assertIn(f'id="{kept}"', page)

    def test_tabs_and_panels_are_wired(self):
        page = (STATIC / "index.html").read_text(encoding="utf-8")
        tabs = re.findall(r'<button[^>]*role="tab"[^>]*data-tab="(\w+)"', page)
        self.assertEqual(tabs, ["tanks", "shadows", "replays", "settings", "development"])
        for tab in tabs:
            self.assertIn(f'id="tab-{tab}"', page)
            self.assertIn(f'id="panel-{tab}"', page)
        for panel, label in (("vehicles", "tab-tanks"), ("inspector", "tab-replays")):
            self.assertRegex(page, rf'id="panel-{panel}"[^>]*aria-labelledby="{label}"')


if __name__ == "__main__":
    unittest.main()
