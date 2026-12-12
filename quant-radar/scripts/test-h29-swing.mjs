import assert from "node:assert/strict";
import fs from "node:fs";

const apiGet = fs.readFileSync("app/api/h29-swing/route.ts", "utf8");
const swingFeed = fs.readFileSync("utils/h29SwingFeed.ts", "utf8");
const apiCtrl = fs.readFileSync("app/api/h29-swing-control/route.ts", "utf8");
const page = fs.readFileSync("app/h29-swing/page.tsx", "utf8");
const client = fs.readFileSync("app/h29-swing/H29SwingClient.tsx", "utf8");
const nav = fs.readFileSync("components/NavSidebar.tsx", "utf8");

// Security & cache hygiene
assert(apiGet.includes("requireApiSession"), "GET /api/h29-swing must enforce session auth");
assert(swingFeed.includes("h29_swing"), "Shared Swing loader must query h29_swing source");
assert(swingFeed.includes("lastSuccessSigDate"), "Shared Swing loader must remember latest successful session");
assert(apiGet.includes("max-age=240"), "GET /api/h29-swing must use 4-min private browser cache");
assert(!page.includes("fetchInternalApi"), "Swing page must use shared server loader directly (no internal HTTP hop)");
assert(swingFeed.includes("retriedAuth"), "Shared Swing loader must re-mint token and retry on 401");
assert(apiCtrl.includes("requireApiSession"), "POST /api/h29-swing-control must enforce session auth");
assert(apiCtrl.includes('replace(/-/g, "")'), "POST /api/h29-swing-control must format sig_date as YYYYMMDD without dashes");
assert(apiCtrl.includes("CLOSE_POSITION") && apiCtrl.includes("CLOSE_ALL") && apiCtrl.includes("PAUSE_BOT") && apiCtrl.includes("RESUME_BOT"));
assert(client.includes("Retaining last loaded snapshot"), "Client must retain last loaded snapshot on transient refresh failure");

// UI completeness (Entry, Exit, Running Profit, Closed P&L, Full Dashboard)
assert(page.includes("H29SwingClient"));
assert(client.includes("H29"));
assert(client.includes("SWING TRADE"));
assert(client.includes("Running P&amp;L (Open Orders)"));
assert(client.includes("Closed P&amp;L (Realized)"));
assert(client.includes("Current Open Orders"));
assert(client.includes("Closed Trades (P&amp;L)"));
assert(client.includes("15:18 Ready Watchlist"));
assert(client.includes("Sector Momentum"));
assert(client.includes("3-Year Backtest"));
assert(client.includes("isIstMarketHours"), "Client polling must only run during IST market hours when visible");
assert(!client.includes("router.refresh"), "Client must not use router.refresh polling");
assert(nav.includes('href: "/h29-swing"'), "NavSidebar must link to /h29-swing");

console.log("PASS: test-h29-swing.mjs (auth, cache, controls, running/closed P&L dashboard, market-hours polling, nav link ALL PASS)");
