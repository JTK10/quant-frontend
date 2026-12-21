import { readFile } from "node:fs/promises";
import { gunzipSync } from "node:zlib";
import path from "node:path";
import { getSharedOrdsToken, invalidateSharedOrdsToken } from "@/utils/aurumFeed";
import { resultCache } from "@/utils/resultCache";

/**
 * Compact 17-element row tuple:
 * [0]  sym       : string
 * [1]  close     : number
 * [2]  mv_pdc    : number
 * [3]  mv_0915   : number (legacy compat; unused in UI)
 * [4]  mv_0920   : number
 * [5]  slot_rf   : number
 * [6]  old_curr  : number
 * [7]  old_peak  : number
 * [8]  fade      : number
 * [9]  mfe       : number | null   (hindsight only; null on live/forming)
 * [10] eod       : number | null   (hindsight only; null on live/forming)
 * [11] band      : string          ("G" | "R" | "")
 * [12] ch_pos    : string          ("IN" | "HALF" | "OUT" | "NA")
 * [13] pd_st     : string          ("PDH" | "PDL" | "IN" | "NA")
 * [14] pd_tip    : string          ("PDH X.XX / PDL Y.YY")
 * [15] ob_cnt    : number | null
 * [16] rvol      : number | null   (causal same-slot 5m RVOL)
 */
export type Boost2RowTuple = [
  string,
  number,
  number,
  number,
  number,
  number,
  number,
  number,
  number,
  number | null,
  number | null,
  string,
  string,
  string,
  string,
  number | null,
  number | null,
];

export interface Boost2DayPayload {
  day: string;
  days: string[];
  hms: string[];
  default_hm: string;
  data: Record<string, Boost2RowTuple[]>;
  hindsight_cuts: Record<string, boolean>;
  live_cut: string | null;
  forming_rows: Boost2RowTuple[] | null;
  forming_ts: number;
  ts: number;
  is_live_session: boolean;
  source: "ords" | "seed" | "ords+seed" | "empty";
}

interface SeedDataset {
  days: string[];
  hms: string[];
  data: Record<string, Record<string, Boost2RowTuple[]>>;
}

export const DEFAULT_CHECK_HMS = [
  "09:25", "09:30", "09:35", "09:40", "09:45", "09:50", "09:55",
  "10:00", "10:05", "10:10", "10:15", "10:20", "10:25", "10:30",
  "10:45", "11:00", "11:15", "11:30", "11:45", "12:00", "12:30",
  "13:00", "13:30", "14:00", "14:30", "15:00", "15:20",
];

let seedMemo: SeedDataset | null = null;
let seedPending: Promise<SeedDataset | null> | null = null;

const dayCache = resultCache<Boost2DayPayload>({
  maxEntries: 20,
  maxBytes: 12 * 1024 * 1024,
  size: (p) => Buffer.byteLength(JSON.stringify(p)),
});

export function currentIstParts(now = Date.now()) {
  const fmt = new Intl.DateTimeFormat("en-GB", {
    timeZone: "Asia/Kolkata",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    weekday: "short",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  });
  const p = Object.fromEntries(fmt.formatToParts(new Date(now)).map((x) => [x.type, x.value]));
  return {
    date: `${p.year}-${p.month}-${p.day}`,
    weekday: p.weekday,
    hh: Number(p.hour),
    mm: Number(p.minute),
    hm: `${p.hour}:${p.minute}`,
  };
}

function bucketStr(hh: number, mm: number): string {
  const total = Math.max(9 * 60 + 25, hh * 60 + Math.floor(mm / 5) * 5);
  return `${String(Math.floor(total / 60)).padStart(2, "0")}${String(total % 60).padStart(2, "0")}`;
}

async function loadSeedDataset(): Promise<SeedDataset | null> {
  if (seedMemo) return seedMemo;
  if (seedPending) return seedPending;
  seedPending = (async () => {
    try {
      const fp = path.join(process.cwd(), "data", "intraday-boost-2-dec2026.json.gz");
      const rawGz = await readFile(fp);
      const text = gunzipSync(rawGz, { maxOutputLength: 16 * 1024 * 1024 }).toString("utf8");
      const parsed = JSON.parse(text) as SeedDataset;
      if (parsed && Array.isArray(parsed.days) && parsed.data && typeof parsed.data === "object") {
        seedMemo = parsed;
        return seedMemo;
      }
    } catch {
      // Seed unavailable — rely strictly on ORDS
    }
    return null;
  })().finally(() => {
    seedPending = null;
  });
  return seedPending;
}

function listRecentWeekdays(fromIso: string, toIso: string): string[] {
  if (toIso <= fromIso) return [];
  const out: string[] = [];
  const cur = new Date(`${fromIso}T12:00:00+05:30`);
  const end = new Date(`${toIso}T12:00:00+05:30`);
  cur.setDate(cur.getDate() + 1);
  let guard = 0;
  while (cur <= end && guard < 120) {
    const dow = cur.getDay();
    if (dow !== 0 && dow !== 6) {
      const y = cur.getFullYear();
      const m = String(cur.getMonth() + 1).padStart(2, "0");
      const d = String(cur.getDate()).padStart(2, "0");
      out.push(`${y}-${m}-${d}`);
    }
    cur.setDate(cur.getDate() + 1);
    guard += 1;
  }
  return out;
}

async function fetchOrdsItems(signalsUrl: string, token: string, sigDate: string, src: string): Promise<any[]> {
  const u = new URL(signalsUrl);
  u.searchParams.set("sig_date", sigDate);
  u.searchParams.set("src", src);
  const r = await fetch(u.toString(), {
    headers: { Authorization: `Bearer ${token}` },
    cache: "no-store",
    signal: AbortSignal.timeout(9000),
  });
  if (r.status === 401) invalidateSharedOrdsToken();
  if (!r.ok || !r.body) return [];
  const reader = r.body.getReader();
  const chunks: Uint8Array[] = [];
  let bytes = 0;
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      bytes += value.byteLength;
      if (bytes > 8 * 1024 * 1024) {
        await reader.cancel();
        return [];
      }
      chunks.push(value);
    }
  } finally {
    reader.releaseLock();
  }
  const parsed = JSON.parse(Buffer.concat(chunks).toString("utf8"));
  const items = Array.isArray(parsed?.items) ? parsed.items : [];
  const docs: any[] = [];
  for (const it of items) {
    let doc = it?.doc ?? it;
    if (typeof it?.doc === "string") {
      try {
        doc = JSON.parse(it.doc);
      } catch {
        continue;
      }
    }
    if (doc && typeof doc === "object") docs.push(doc);
  }
  return docs;
}

async function fetchLatestFormingDoc(
  signalsUrl: string,
  token: string,
  sigDate: string,
  hh: number,
  mm: number,
): Promise<any | null> {
  const curBkt = bucketStr(hh, mm);
  const curDocs = await fetchOrdsItems(signalsUrl, token, sigDate, `intraday_boost_2_live_${curBkt}`);
  const pickBest = (docs: any[]) =>
    docs.reduce<any | null>((best, d) => (!best || Number(d?.ts || 0) > Number(best?.ts || 0) ? d : best), null);
  const bestCur = pickBest(curDocs);
  if (bestCur) return bestCur;
  if (mm % 5 === 0) {
    const prevMins = hh * 60 + mm - 5;
    if (prevMins >= 9 * 60 + 25) {
      const prevBkt = bucketStr(Math.floor(prevMins / 60), prevMins % 60);
      const prevDocs = await fetchOrdsItems(signalsUrl, token, sigDate, `intraday_boost_2_live_${prevBkt}`);
      return pickBest(prevDocs);
    }
  }
  return null;
}

function sanitizeRow(r: unknown): Boost2RowTuple | null {
  if (!Array.isArray(r) || r.length < 16) return null;
  const sym = String(r[0] || "").trim().toUpperCase();
  if (!sym) return null;
  const num = (v: unknown) => (typeof v === "number" && Number.isFinite(v) ? v : 0);
  const optNum = (v: unknown) => (typeof v === "number" && Number.isFinite(v) ? v : null);
  return [
    sym,
    num(r[1]),
    num(r[2]),
    num(r[3]),
    num(r[4]),
    num(r[5]),
    num(r[6]),
    num(r[7]),
    num(r[8]),
    optNum(r[9]),
    optNum(r[10]),
    typeof r[11] === "string" ? r[11] : "",
    typeof r[12] === "string" ? r[12] : "NA",
    typeof r[13] === "string" ? r[13] : "NA",
    typeof r[14] === "string" ? r[14] : "",
    optNum(r[15]),
    r.length > 16 ? optNum(r[16]) : null,
  ];
}

export async function getAvailableDays(): Promise<string[]> {
  const seed = await loadSeedDataset();
  const seedDays = seed?.days ? [...seed.days] : [];
  const ist = currentIstParts();
  const lastSeed = seedDays.at(-1) || "2026-12-21";
  const extraWeekdays = listRecentWeekdays(lastSeed, ist.date);
  return Array.from(new Set([...seedDays, ...extraWeekdays])).sort();
}

export async function resolveDefaultBoost2Day(): Promise<string> {
  const ist = currentIstParts();
  const seed = await loadSeedDataset();
  const seedDays = seed?.days || [];
  const isWeekday = ist.weekday !== "Sat" && ist.weekday !== "Sun";
  // If today is a trading day after 09:25 IST, check whether ORDS already has today's data
  if (isWeekday && ist.hm >= "09:25") {
    try {
      const todayPayload = await getIntradayBoost2Payload(ist.date);
      if (todayPayload.payload.hms.length > 0 || todayPayload.payload.forming_rows) {
        return ist.date;
      }
    } catch {
      // Fall through to latest seeded session
    }
  }
  return seedDays.at(-1) || ist.date;
}

export async function getIntradayBoost2Payload(
  requestedDay?: string,
): Promise<{ payload: Boost2DayPayload; maxAgeSec: number; swrSec: number }> {
  const seed = await loadSeedDataset();
  const days = await getAvailableDays();
  const ist = currentIstParts();

  const day = requestedDay && /^\d{4}-\d{2}-\d{2}$/.test(requestedDay)
    ? requestedDay
    : (seed?.days.at(-1) || ist.date);

  const isToday = day === ist.date;
  const isWeekday = ist.weekday !== "Sat" && ist.weekday !== "Sun";
  const isMarket = isToday && isWeekday && ist.hm >= "09:20" && ist.hm <= "15:35";
  const isFormingWindow = isToday && isWeekday && ist.hm >= "09:25" && ist.hm <= "15:25";

  const ttlMs = !isToday ? 3_600_000 : isFormingWindow ? 12_000 : isMarket ? 30_000 : 120_000;
  const swrSec = !isToday ? 86400 : 25;
  const cacheKey = `ib2:${day}:${!isToday ? "hist" : isFormingWindow ? "live" : isMarket ? "mkt" : "closed"}`;

  const payload = await dayCache(cacheKey, ttlMs, async () => {
    const seedDayData = seed?.data?.[day] || null;
    const cutsData: Record<string, Boost2RowTuple[]> = {};
    const hindsightCuts: Record<string, boolean> = {};
    let maxTs = 0;
    let hasOrds = false;
    let hasSeed = false;

    // 1. Pre-populate from compressed Dec 2026 seed if available for this day
    if (seedDayData) {
      hasSeed = true;
      for (const [hm, rawRows] of Object.entries(seedDayData)) {
        const clean = (Array.isArray(rawRows) ? rawRows : []).map(sanitizeRow).filter((x): x is Boost2RowTuple => Boolean(x));
        if (clean.length) {
          cutsData[hm] = clean;
          hindsightCuts[hm] = clean.some((r) => r[9] !== null && r[10] !== null);
        }
      }
    }

    // 2. Query Oracle ORDS for confirmed cuts + EOD hindsight + live forming bar
    let liveCut: string | null = null;
    let formingRows: Boost2RowTuple[] | null = null;
    let formingTs = 0;

    const signalsUrl = process.env.PANTHER_SIGNALS_URL;
    if (signalsUrl) {
      try {
        const token = await getSharedOrdsToken();
        const sigDate = day.replaceAll("-", "");
        const [cutDocs, eodDocs, formingDoc] = await Promise.all([
          fetchOrdsItems(signalsUrl, token, sigDate, "intraday_boost_2"),
          fetchOrdsItems(signalsUrl, token, sigDate, "intraday_boost_2_eod").catch(() => []),
          isFormingWindow ? fetchLatestFormingDoc(signalsUrl, token, sigDate, ist.hh, ist.mm).catch(() => null) : Promise.resolve(null),
        ]);

        // Deduplicate confirmed cuts by keeping highest ts per cut
        const bestByCut = new Map<string, any>();
        for (const doc of cutDocs) {
          const hm = typeof doc?.cut === "string" ? doc.cut.slice(0, 5) : "";
          if (!/^\d{2}:\d{2}$/.test(hm) || !Array.isArray(doc?.rows)) continue;
          const prev = bestByCut.get(hm);
          if (!prev || Number(doc.ts || 0) >= Number(prev.ts || 0)) {
            bestByCut.set(hm, doc);
          }
        }

        if (bestByCut.size > 0) {
          hasOrds = true;
          for (const [hm, doc] of bestByCut.entries()) {
            const clean = (doc.rows as unknown[]).map(sanitizeRow).filter((x): x is Boost2RowTuple => Boolean(x));
            if (clean.length) {
              cutsData[hm] = clean;
              hindsightCuts[hm] = Boolean(doc.hindsight) && clean.some((r) => r[9] !== null && r[10] !== null);
              maxTs = Math.max(maxTs, Number(doc.ts || 0));
            }
          }
        }

        // Apply EOD hindsight overlay if published for this session
        const bestEod = eodDocs.reduce<any | null>(
          (best, d) => (d?.hindsight_map && (!best || Number(d.ts || 0) > Number(best.ts || 0)) ? d : best),
          null,
        );
        if (bestEod?.hindsight_map && typeof bestEod.hindsight_map === "object") {
          for (const [hm, symMap] of Object.entries(bestEod.hindsight_map as Record<string, Record<string, [number, number]>>)) {
            const rows = cutsData[hm];
            if (!rows || !symMap) continue;
            let applied = false;
            for (const row of rows) {
              const pair = symMap[row[0]];
              if (Array.isArray(pair) && pair.length >= 2 && Number.isFinite(pair[0]) && Number.isFinite(pair[1])) {
                row[9] = pair[0];
                row[10] = pair[1];
                applied = true;
              }
            }
            if (applied) hindsightCuts[hm] = true;
          }
          maxTs = Math.max(maxTs, Number(bestEod.ts || 0));
        }

        // Attach live forming bar only if fresh (<= 90s old) and strictly without hindsight
        if (formingDoc && Array.isArray(formingDoc.rows)) {
          const fts = Number(formingDoc.ts || 0);
          const nowSec = Date.now() / 1000;
          if (nowSec - fts <= 90) {
            const cleanForming = (formingDoc.rows as unknown[])
              .map(sanitizeRow)
              .filter((x): x is Boost2RowTuple => Boolean(x))
              .map((r): Boost2RowTuple => [
                r[0], r[1], r[2], r[3], r[4], r[5], r[6], r[7], r[8],
                null, null, // NEVER hindsight on live forming bar
                r[11], r[12], r[13], r[14], r[15], r[16],
              ]);
            if (cleanForming.length) {
              liveCut = typeof formingDoc.cut === "string" ? formingDoc.cut.slice(0, 5) : ist.hm;
              formingRows = cleanForming;
              formingTs = fts;
              maxTs = Math.max(maxTs, fts);
              hasOrds = true;
            }
          }
        }
      } catch {
        // Fail-open to seed if ORDS is temporarily unavailable
      }
    }

    const hms = Object.keys(cutsData).sort();
    const defaultHm = isMarket
      ? (liveCut || hms.at(-1) || "10:00")
      : (hms.includes("10:00") ? "10:00" : (hms.at(-1) || "10:00"));

    const source: Boost2DayPayload["source"] =
      hasOrds && hasSeed ? "ords+seed" : hasOrds ? "ords" : hasSeed ? "seed" : "empty";

    return {
      day,
      days: days.includes(day) ? days : [...days, day].sort(),
      hms,
      default_hm: defaultHm,
      data: cutsData,
      hindsight_cuts: hindsightCuts,
      live_cut: liveCut,
      forming_rows: formingRows,
      forming_ts: formingTs,
      ts: maxTs,
      is_live_session: isMarket,
      source,
    };
  });

  return { payload, maxAgeSec: Math.floor(ttlMs / 1000), swrSec };
}
