import assert from "node:assert/strict";
import test from "node:test";
import fs from "node:fs";
import path from "node:path";

const guiDir = path.join(import.meta.dirname, "..", "unified", "gui_static");
const read = (file) => fs.readFileSync(path.join(guiDir, file), "utf8").replace(/\r\n/g, "\n");
const shell = read("js/shell.js");
const pageTab = shell.match(/export const PAGE_TAB = .*;/)[0].replace("export ", "");
const fn = shell.match(/export function availablePage[\s\S]*?\n\}\n/)[0].replace("export ", "");
const { PAGE_TAB, availablePage } = new Function("isLite", "state", `${pageTab}\n${fn}\nreturn { PAGE_TAB, availablePage };`)(false, {});
const html = read("index.html");

test("Lite opens Graphics for every page of the removed tab and for unknown pages", () => {
  for (const page of ["tanks", "vehicles", "camos", "attachments", "catalog", undefined]) {
    assert.equal(availablePage(page, { lite: true }), "shadows");
  }
  for (const page of ["shadows", "replays", "settings"]) assert.equal(availablePage(page, { lite: true }), page);
  assert.equal(availablePage("development", { lite: true }), "shadows");
  assert.equal(availablePage("development", { lite: true, developer: true }), "development");
});

test("the full app keeps every page", () => {
  for (const page of Object.keys(PAGE_TAB)) assert.equal(availablePage(page, { developer: true }), page);
  assert.equal(availablePage("catalog"), "tanks");
  assert.equal(availablePage("development"), "tanks");
  assert.equal(availablePage("inspector"), "replays");
});

test("the Garage tab and upscaling settings are marked full-only, the rest is not", () => {
  const tag = (re) => html.match(re)?.[0] ?? assert.fail(String(re));
  for (const id of ["tab-tanks", "panel-tanks", "btnCacheCheck", "hardwareRecCard", "btnMoveStorage", "foldersFold"]) {
    assert.match(tag(new RegExp(`<[^>]*id="${id}"[^>]*>`)), /full-only/, id);
  }
  for (const title of ["cfgUpscaleModeTitle", "cfgDefCamoScaleTitle", "computeTitle", "modelsTitle", "appAutomationTitle"]) {
    assert.match(tag(new RegExp(`<section[^>]*aria-labelledby="${title}"[^>]*>`)), /full-only/, title);
  }
  for (const id of ["tab-shadows", "tab-replays", "tab-settings", "panel-shadows", "btnReleaseNews", "enableAll"]) {
    assert.doesNotMatch(tag(new RegExp(`<[^>]*id="${id}"[^>]*>`)), /full-only/, id);
  }
  // Video memory also sets the game's texture budget in the graphics pack, so Lite keeps it.
  assert.doesNotMatch(tag(/<section[^>]*aria-labelledby="cfgProfileTitle"[^>]*>/), /full-only/);
  assert.match(read("css/base.css"), /\[data-edition="lite"\] \.full-only/);
});

test("Lite edits its own settings and leaves the full app's in the shared draft", () => {
  const sync = read("js/settings.js").match(/function syncSettingsFormToDraft[\s\S]*?\n\}\n/)[0];
  const full = {
    gpu_id: 1, gpu_pinned: true, upscale_mode: "light", compute_mode: "max", tanks: [{ key: "a_tank" }],
    camo_textures: ["a.dds"], attachment_ids: [3], defaults: { tank_am_scale: 2 }, paths: { cache_dir: "E:\\cache" },
  };
  const state = { draft: { ...structuredClone(full), game_dir: "C:\\old", profile: "high", ui: { developer_mode: false } } };
  const fields = { cfgGameDir: { value: " C:\\WoT " }, cfgStartupTab: { value: "vehicles" }, cfgMinimizeToTray: { checked: true }, cfgRememberWindow: { checked: false } };
  const none = () => {};
  new Function("state", "isLite", "$", "radioValue", "defaultScalesFor", "renderGameFolderStatus", "applyShadowDeps", "updateApplyArea",
    `${sync}\nsyncSettingsFormToDraft();`)(state, true, (id) => fields[id] ?? assert.fail(id), () => "enthusiast", none, none, none, none);
  assert.deepEqual(state.draft, {
    ...full, game_dir: "C:\\WoT", profile: "enthusiast",
    ui: { developer_mode: false, startup_tab: "vehicles", minimize_to_tray: true, remember_window: false },
  });
});
