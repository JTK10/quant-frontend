import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

const root = path.resolve(import.meta.dirname, "..");

// 1. Verify archive JSON schema & Nov 16 ITC #1 PICK (INDUSTOWER rejected)
const archive = JSON.parse(fs.readFileSync(path.join(root, "data", "kairos-h29-replay.json"), "utf8"));
assert.equal(archive.version, "kairos-h29-v2");
assert.equal(archive.launch_date, "2026-11-30");
const nov16 = archive.dates["2026-11-16"];
assert.ok(Array.isArray(nov16) && nov16.length >= 2, "Expected >=2 passing H29 signals on 2026-11-16");
assert.equal(nov16[0].sym, "ITC", "Expected ITC as #1 PICK on 2026-11-16");
assert.equal(nov16[0].picked, 1);
assert.ok(!nov16.some((r) => r.sym === "INDUSTOWER"), "INDUSTOWER must be rejected on 2026-11-16");

// 2. Verify NO TRADE skip day (2026-11-23) is explicitly present with 0 rows
assert.ok(Array.isArray(archive.dates["2026-11-23"]) && archive.dates["2026-11-23"].length === 0, "Expected 2026-11-23 NO TRADE");

// 3. Verify utils/kairos.ts & /api/panther-signals support kairos_h29
const kairosUtil = fs.readFileSync(path.join(root, "utils", "kairos.ts"), "utf8");
assert.ok(kairosUtil.includes('"kairos_h29"'), "utils/kairos.ts must include kairos_h29");
assert.ok(kairosUtil.includes('"KAIROS_H29"'), "utils/kairos.ts must include KAIROS_H29");

const routeSrc = fs.readFileSync(path.join(root, "app", "api", "panther-signals", "route.ts"), "utf8");
assert.ok(routeSrc.includes('"kairos_h29"'), "panther-signals route must bound kairos_h29");

// 4. Verify /h29-signals uses 60s AutoRefresh only on live dates (no historical polling)
const h29Page = fs.readFileSync(path.join(root, "app", "h29-signals", "page.tsx"), "utf8");
assert.ok(h29Page.includes("{!isReplay && <AutoRefresh interval={60000} />}"), "H29 Signals must guard AutoRefresh with !isReplay and 60s cadence");
assert.ok(h29Page.includes("sources=h29_signals&lastN=1"), "H29 Signals must push sources=h29_signals&lastN=1 upstream");

// 5. Verify NavSidebar links to /h29-signals
const navSrc = fs.readFileSync(path.join(root, "components", "NavSidebar.tsx"), "utf8");
assert.ok(navSrc.includes('href: "/h29-signals"'), "NavSidebar must include /h29-signals link");

console.log("PASS: test-kairos-h29.mjs (archive, Nov 16 ITC #1 PICK, Nov 23 NO TRADE, 60s live-only polling, nav link)");
