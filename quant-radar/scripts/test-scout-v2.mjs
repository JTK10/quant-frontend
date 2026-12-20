import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { createRequire } from "node:module";
import ts from "typescript";

const require = createRequire(import.meta.url);
const root = path.resolve(import.meta.dirname, "..");

function loadTs(relPath, mocks = {}) {
  const full = path.join(root, relPath);
  const code = ts.transpileModule(fs.readFileSync(full, "utf8"), {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
      jsx: ts.JsxEmit.ReactJSX,
      esModuleInterop: true,
    },
  }).outputText;
  const exports = {};
  const module = { exports };
  const sandbox = {
    module,
    exports,
    require: (name) => (name in mocks ? mocks[name] : require(name)),
    Date,
    Intl,
    URL,
    URLSearchParams,
    Buffer,
    console,
    process: { env: {} },
    AbortSignal,
    setTimeout,
    clearTimeout,
  };
  vm.runInNewContext(code, sandbox);
  return module.exports;
}

const at = (s) => Date.parse(s + "+05:30");
const mondayLive = at("2026-12-21T10:15:00");
const mondayAfter = at("2026-12-21T16:00:00");
const sunday = at("2026-12-20T19:00:00");

const polling = loadTs("utils/sessionPolling.ts");
const resultCache = loadTs("utils/resultCache.ts");
const feed = loadTs("utils/scoutV2Feed.ts", {
  "@/utils/aurumFeed": { getSharedOrdsToken: async () => "tok", invalidateSharedOrdsToken: () => { } },
  "@/utils/resultCache": resultCache,
  "@/utils/sessionPolling": polling,
});

// 1. Session polling guard checks
assert.equal(polling.sessionPollingDelay("2026-12-21", 60_000, mondayLive), 60_000, "Live weekday must poll at 60s");
assert.equal(polling.sessionPollingDelay("2026-12-18", 60_000, mondayLive), null, "Historical date must not poll");
assert.equal(polling.sessionPollingDelay("2026-12-20", 60_000, sunday), null, "Weekend must not poll");

// 2. Private Cache-Control policy checks (spread copies cross-realm VM objects)
assert.deepEqual({ ...feed.scoutV2CacheHeaders("2026-12-21", mondayLive) }, { ttlMs: 15_000, maxAgeSec: 15, swrSec: 30 });
assert.deepEqual({ ...feed.scoutV2CacheHeaders("2026-12-21", mondayAfter) }, { ttlMs: 45_000, maxAgeSec: 60, swrSec: 120 });
assert.deepEqual({ ...feed.scoutV2CacheHeaders("2026-12-18", mondayLive) }, { ttlMs: 300_000, maxAgeSec: 3600, swrSec: 86400 });

// 3. Static contract checks on ScoutV2Client.tsx & API route
const clientSrc = fs.readFileSync(path.join(root, "app/scout-v2/ScoutV2Client.tsx"), "utf8");
assert.ok(clientSrc.includes("sessionPollingDelay(dateStr, 60_000)"), "Client must use sessionPollingDelay 60s");
assert.ok(clientSrc.includes("document.hidden"), "Client must pause polling when tab hidden");
assert.ok(clientSrc.includes("inFlightRef.current"), "Client must guard against concurrent in-flight requests");
assert.ok(clientSrc.includes("AbortController"), "Client must abort in-flight request on unmount/date change");
assert.ok(clientSrc.includes("Refresh failed"), "Client must surface stale/error banner on failure");
assert.ok(!clientSrc.includes("router.refresh"), "Client must never call router.refresh");
assert.ok(clientSrc.includes('cache: "default"'), "Client must honor private browser cache");
assert.ok(clientSrc.includes("#00e5ff"), "Chart must plot cyan Session VWAP");
assert.ok(clientSrc.includes("rgba(16,185,129,0.20)"), "Chart must plot green Pine Script shadow");
assert.ok(clientSrc.includes("rgba(239,68,68,0.20)"), "Chart must plot red Pine Script shadow");

assert.ok(clientSrc.includes("◈ SCOUT"), "Header must show Scout");
assert.ok(!clientSrc.includes("SCOUT V2"), "Header must not show V2");
assert.ok(!clientSrc.includes("EMA9 ± 1.25 ATR Shadow"), "Legend line must be removed");
assert.ok(clientSrc.includes("buildTradingChartsUrl(r.sym, r.sym)"), "Card must include TradingCharts link");
assert.ok(clientSrc.includes("addChartWatchlistSymbol(r.sym)"), "Card must include Charts watchlist button");
assert.ok(clientSrc.includes('href={`/charts?'), "Card must include Quant Radar Charts link");

const routeSrc = fs.readFileSync(path.join(root, "app/api/scout-v2/route.ts"), "utf8");
assert.ok(routeSrc.includes("requireApiSession(request)"), "API route must require session auth");
assert.ok(routeSrc.includes("private, max-age="), "API route must emit private Cache-Control");
assert.ok(routeSrc.includes("status: 502"), "API route must return 502 no-store on error");

const navSrc = fs.readFileSync(path.join(root, "components/NavSidebar.tsx"), "utf8");
assert.ok(navSrc.includes('href: "/scout-v2"') && navSrc.includes('label: "Scout"'), "NavSidebar must label Scout linking to /scout-v2");

console.log("PASS: Scout V2 frontend polling, caching, auth, and Pine Script overlay tests passed.");
