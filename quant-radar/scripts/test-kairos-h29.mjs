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

// 4. Verify /h29-signals uses direct server loader (no internal HTTP hop / no full-page AutoRefresh)
//    and refreshes only the signal table every 60s via guarded sessionPollingDelay
const h29Page = fs.readFileSync(path.join(root, "app", "h29-signals", "page.tsx"), "utf8");
assert.ok(!h29Page.includes("fetchInternalApi"), "H29 Signals must not make internal HTTP loopback calls");
assert.ok(!h29Page.includes("<AutoRefresh"), "H29 Signals must refresh only the signal table, not full-page router.refresh");
assert.ok(h29Page.includes("getLiveH29SignalsDirect"), "H29 Signals must use shared direct server loader");
const sigClientCheck = fs.readFileSync(path.join(root, "app", "h29-signals", "H29SignalsClient.tsx"), "utf8");
assert.ok(sigClientCheck.includes("sessionPollingDelay(dateStr, 60_000)"), "H29SignalsClient must guard 60s table refresh with sessionPollingDelay");
assert.ok(sigClientCheck.includes("sources=h29_signals&lastN=1"), "H29SignalsClient must push sources=h29_signals&lastN=1 upstream");

// 5. Verify NavSidebar links to /h29-signals
const navSrc = fs.readFileSync(path.join(root, "components", "NavSidebar.tsx"), "utf8");
assert.ok(navSrc.includes('href: "/h29-signals"'), "NavSidebar must include /h29-signals link");

// 6. Verify authenticated /api/h29-control route & UI buttons
const ctrlRoute = fs.readFileSync(path.join(root, "app", "api", "h29-control", "route.ts"), "utf8");
assert.ok(ctrlRoute.includes("requireApiSession"), "h29-control must require session auth");
for (const act of ["MANUAL_TRADE", "TAKE_PROFIT", "CLOSE_ALL", "KILL_BOT", "RESUME_BOT"]) {
  assert.ok(ctrlRoute.includes(act), `h29-control must allow ${act}`);
}
const sigClient = fs.readFileSync(path.join(root, "app", "h29-signals", "H29SignalsClient.tsx"), "utf8");
assert.ok(sigClient.includes("Manual Trade") && sigClient.includes("/api/h29-control"), "H29SignalsClient must expose Manual Trade button");
const kClient = fs.readFileSync(path.join(root, "app", "kairos", "KairosClient.tsx"), "utf8");
assert.ok(kClient.includes("Take Profit") && kClient.includes("Close All Positions") && kClient.includes("Kill Bot"), "KairosClient must expose Take Profit, Close All Positions, and Kill Bot buttons");

// 7. Verify normalizePantherSignals preserves H29 Signals & Kairos H29 fields
const backendSrc = fs.readFileSync(path.join(root, "utils", "backend.ts"), "utf8");
for (const field of ["vix_chg_open", "killed", "passing_count", "origin", "rfac", "rfac_rank", "oi_wall_pct", "oi_flow"]) {
  assert.ok(backendSrc.includes(`${field}: row.${field}`), `normalizePantherSignals must preserve ${field}`);
}

console.log("PASS: test-kairos-h29.mjs (archive, Nov 16 ITC #1 PICK, Nov 23 NO TRADE, 60s live-only polling, nav link, manual/kill controls, backend field preservation)");
