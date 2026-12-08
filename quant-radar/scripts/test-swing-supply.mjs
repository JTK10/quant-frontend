import assert from "node:assert/strict";
import { computeSwingSupply } from "../app/charts/swingSupply.ts";
import { projectRustySnapshot } from "../utils/rustyHistory.ts";

// Build synthetic 5m bars across 2 sessions (day 1 = 35 bars with a clear L=5 swing high at bar 15 @ 110, day 2 = breakout above 110)
const day1Start = Math.floor(Date.parse("2026-12-04T09:15:00+05:30") / 1000);
const day2Start = Math.floor(Date.parse("2026-12-07T09:15:00+05:30") / 1000);

const bars = [];
for (let i = 0; i < 35; i += 1) {
  const peak = i === 15 ? 110 : 100 + Math.sin(i / 4) * 3;
  const trough = i === 25 ? 90 : 97 + Math.sin(i / 4) * 2;
  bars.push({
    time: day1Start + i * 300,
    open: 100,
    high: peak,
    low: trough,
    close: 100,
  });
}
// Day 2: price stays below 110 first
const preBreak = [
  ...bars,
  { time: day2Start, open: 101, high: 105, low: 100, close: 104 },
];
const resPre = computeSwingSupply(preBreak, "5m", 5);
assert.equal(resPre.overheadRCount, 1, "Expected 1 active overhead R line at 110 before breakout");
assert.equal(resPre.nextRPrice, 110);
assert.equal(resPre.underlyingSCount, 1, "Expected 1 active underlying S line at 90");
assert.equal(resPre.nextSPrice, 90);

// Day 2 bar 2 breaks above 110 -> overheadRCount drops to 0 (CLEAR), and 110 R line terminates at bar 2
const postBreak = [
  ...preBreak,
  { time: day2Start + 300, open: 104, high: 112, low: 104, close: 111.5 },
];
const resPost = computeSwingSupply(postBreak, "5m", 5);
assert.equal(resPost.overheadRCount, 0, "Expected 0 overhead R after breaking 110");
const brokenR = resPost.levels.find((lv) => lv.kind === "R" && lv.price === 110);
assert.ok(brokenR && brokenR.brokenTime === day2Start + 300, "Expected broken R line to terminate at breakout bar");

// Verify unfilled bearish gap / OB zone (>= 0.20%) above close is counted as overhead supply
const gapBars = [];
for (let i = 0; i < 30; i += 1) {
  gapBars.push({ time: day1Start + i * 300, open: 100, high: 101, low: 99, close: 100 });
}
gapBars[10] = { time: day1Start + 10 * 300, open: 105, high: 106, low: 104, close: 105 };
gapBars[11] = { time: day1Start + 11 * 300, open: 104, high: 104.5, low: 99.5, close: 100 };
gapBars[12] = { time: day1Start + 12 * 300, open: 100, high: 101, low: 99, close: 100 };
const resGap = computeSwingSupply(gapBars, "5m", 5);
assert.ok(resGap.zones.some((z) => z.kind === "BEAR_OB" && z.top === 104 && z.bottom === 101), "Expected bearish OB gap [101..104]");
assert.ok(resGap.overheadRCount >= 1);

// Regression test: projectRustySnapshot must preserve ob_r (including 0!), ob_s, ob_rp, ob_sp, and ob_v
const proj = projectRustySnapshot({
  cut: "10:00",
  time: "10:00",
  cs_v: 1,
  ob_v: 1,
  pb_v: 2,
  bull: [
    { s: "DATAPATTNS", mv: 2.99, cs_b: 5, ob_r: 0, ob_s: 12, ob_sp: 4336.0 },
    { s: "PERSISTENT", mv: 2.50, ob_r: 1, ob_rp: 6420.5, ob_s: 2, ob_sp: 6144.5 },
  ],
  bear: [
    { s: "TESTBEAR", mv: -2.1, ob_r: 3, ob_rp: 520.0, ob_s: 0 },
  ],
});
assert.equal(proj.ob_v, 1);
assert.equal(proj.bull[0].ob_r, 0, "ob_r=0 must survive projection");
assert.equal(proj.bull[0].ob_s, 12);
assert.equal(proj.bull[0].ob_sp, 4336.0);
assert.equal(proj.bull[1].ob_r, 1);
assert.equal(proj.bull[1].ob_rp, 6420.5);
assert.equal(proj.bear[0].ob_s, 0, "ob_s=0 must survive projection");

console.log("PASS: test-swing-supply (L=5 swing R/S, breakout termination, 0-OB clear sky, bearish OB gap, projectRustySnapshot ob_r/ob_s)");
