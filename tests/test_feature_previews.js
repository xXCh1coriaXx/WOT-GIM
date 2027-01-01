import assert from "node:assert";
import fs from "node:fs";
import test from "node:test";

const STATIC = new URL("../unified/gui_static/", import.meta.url);

test("every feature preview points at pictures that exist", () => {
  const source = fs.readFileSync(new URL("js/workspaces.js", STATIC), "utf8");
  const pictures = [...source.matchAll(/"((?:ssr|taa|wakes)\/[^"]+)"/g)].map((m) => m[1]);
  assert.ok(pictures.length >= 4);
  for (const name of pictures) assert.ok(fs.existsSync(new URL(`${name}.webp`, STATIC)), name);
});
