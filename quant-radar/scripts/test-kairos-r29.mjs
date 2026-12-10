import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

const root = path.resolve(import.meta.dirname, "..");

// 1. utils/kairos.ts & /api/panther-signals support kairos_r29
const kairosUtil = fs.readFileSync(path.join(root, "utils", "kairos.ts"), "utf8");
assert.ok(kairosUtil.includes('"kairos_r29"'), "utils/kairos.ts must include kairos_r29");
assert.ok(kairosUtil.includes('"KAIROS_R29"'), "utils/kairos.ts must include KAIROS_R29");

const pantherRoute = fs.readFileSync(path.join(root, "app", "api", "panther-signals", "route.ts"), "utf8");
assert.ok(pantherRoute.includes('"kairos_r29"'), "panther-signals route must bound kairos_r29");

// 2. /api/r29-control requires session auth & supports all 5 actions
const r29Ctrl = fs.readFileSync(path.join(root, "app", "api", "r29-control", "route.ts"), "utf8");
assert.ok(r29Ctrl.includes("requireApiSession"), "r29-control must require session auth");
assert.ok(r29Ctrl.includes('"r29_control"'), "r29-control must publish source r29_control");
for (const act of ["MANUAL_TRADE", "TAKE_PROFIT", "CLOSE_ALL", "KILL_BOT", "RESUME_BOT"]) {
  assert.ok(r29Ctrl.includes(act), `r29-control must allow ${act}`);
}

// 3. /api/rvol-surge passes through on_deck and sectors
const rvolRoute = fs.readFileSync(path.join(root, "app", "api", "rvol-surge", "route.ts"), "utf8");
assert.ok(rvolRoute.includes("on_deck") && rvolRoute.includes("sectors"), "/api/rvol-surge must pass through on_deck and sectors");

// 4. NavSidebar includes /r29-signals
const navSrc = fs.readFileSync(path.join(root, "components", "NavSidebar.tsx"), "utf8");
assert.ok(navSrc.includes('href: "/r29-signals"'), "NavSidebar must include /r29-signals link");

// 5. Kairos page & client wire kairos_r29 tab and /api/r29-control
const kPage = fs.readFileSync(path.join(root, "app", "kairos", "page.tsx"), "utf8");
assert.ok(kPage.includes("['kairos_r29','Kairos R29']"), "Kairos page must expose Kairos R29 tab");
assert.ok(kPage.includes("['kairos29','Kairos 29']"), "Kairos page must keep legacy Kairos 29 tab untouched");
const kClient = fs.readFileSync(path.join(root, "app", "kairos", "KairosClient.tsx"), "utf8");
assert.ok(kClient.includes('"/api/r29-control"'), "KairosClient must route kairos_r29 controls to /api/r29-control");

// 6. R29 Signals page & client wire Manual Trade -> /api/r29-control & live-only polling
const r29Client = fs.readFileSync(path.join(root, "app", "r29-signals", "R29SignalsClient.tsx"), "utf8");
assert.ok(r29Client.includes('"/api/r29-control"') && r29Client.includes("if (!isToday) return;"), "R29SignalsClient must guard live polling with isToday and wire /api/r29-control");

// 7. backend.ts preserves R29 fields
const backendSrc = fs.readFileSync(path.join(root, "utils", "backend.ts"), "utf8");
for (const field of ["rvol", "turn_cr", "sec_name", "sec_score"]) {
  assert.ok(backendSrc.includes(`${field}: row.${field}`), `normalizePantherSignals must preserve ${field}`);
}

console.log("PASS: test-kairos-r29.mjs (kairos_r29 bounded source, r29-control auth, R29 Signals UI, NavSidebar, backend fields)");
