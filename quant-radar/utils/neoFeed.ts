import { readFile } from "node:fs/promises";
import { gunzipSync } from "node:zlib";
import path from "node:path";
import { getSharedOrdsToken, invalidateSharedOrdsToken } from "@/utils/aurumFeed";
import { resultCache } from "@/utils/resultCache";

export interface NeoSignalItem {
  id: string;
  date: string;
  hm: string;
  sym: string;
  side: "BULL" | "BEAR";
  entry: number;
  last_px: number;
  ret_pct: number;
  rvol: number;
  slot_rf: number;
  slot_rf_rank: number;
  turn_cr: number;
  ema_atr?: number | null;
  breadth_pct?: number | null;
  atk_sum_pct?: number | null;
  opt_vol_oi_pct?: number | null;
  mfe: number;
  mae: number;
}

export interface NeoDayPayload {
  day: string;
  days: string[];
  cut: string;
  last_bar: string;
  ts: number;
  is_live_session: boolean;
  summary: {
    total: number;
    bulls: number;
    bears: number;
    oi_syms: number;
  };
  signals: NeoSignalItem[];
  source: "ords" | "seed" | "empty";
}

interface NeoSeed {
  days: string[];
  by_day: Record<string, any>;
}

let seedMemo: NeoSeed | null = null;
let seedPending: Promise<NeoSeed | null> | null = null;

const dayCache = resultCache<NeoDayPayload>({
  maxEntries: 20,
  maxBytes: 4 * 1024 * 1024,
  size: (p) => Buffer.byteLength(JSON.stringify(p)),
});

function currentIstParts(now = Date.now()) {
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
  };
}

async function loadSeed(): Promise<NeoSeed | null> {
  if (seedMemo) return seedMemo;
  if (seedPending) return seedPending;
  seedPending = (async () => {
    try {
      const fp = path.join(process.cwd(), "data", "neo-dec2026.json.gz");
      const rawGz = await readFile(fp);
      const parsed = JSON.parse(gunzipSync(rawGz, { maxOutputLength: 8 * 1024 * 1024 }).toString("utf8")) as NeoSeed;
      if (parsed && Array.isArray(parsed.days) && parsed.by_day) {
        seedMemo = parsed;
        return seedMemo;
      }
    } catch {
      // Seed optional
    }
    return null;
  })().finally(() => {
    seedPending = null;
  });
  return seedPending;
}

const NSE_HOLIDAYS = new Set(["2026-10-02", "2026-11-10", "2026-12-25"]);

function buildDayList(seedDays: string[], todayIso: string): string[] {
  const s = new Set<string>(seedDays.filter((d) => !NSE_HOLIDAYS.has(d)));
  if (todayIso >= "2026-12-14") {
    const start = new Date("2026-12-14T00:00:00Z");
    const end = new Date(`${todayIso}T00:00:00Z`);
    const cur = new Date(start);
    let guard = 0;
    while (cur <= end && guard < 120) {
      const dow = cur.getDay();
      const iso = cur.toISOString().slice(0, 10);
      if (dow !== 0 && dow !== 6 && !NSE_HOLIDAYS.has(iso)) s.add(iso);
      cur.setUTCDate(cur.getUTCDate() + 1);
      guard += 1;
    }
  }
  return Array.from(s).sort();
}

async function fetchLatestOrdsNeo(day: string): Promise<any | null> {
  const base = process.env.ORDS_BASE_URL || process.env.ORDS_URL;
  const sigUrl =
    process.env.PANTHER_SIGNALS_URL ||
    process.env.ORDS_SIGNALS_URL ||
    (base ? `${base.replace(/\/$/, "")}/signals` : "");
  if (!sigUrl) return null;
  const token = await getSharedOrdsToken();
  if (!token) return null;

  const u = new URL(sigUrl);
  u.searchParams.set("sig_date", day.replace(/-/g, ""));
  u.searchParams.set("src", "neo_signals");
  const r = await fetch(u.toString(), {
    headers: { Authorization: `Bearer ${token}` },
    cache: "no-store",
    signal: AbortSignal.timeout(8000),
  });
  if (r.status === 401) invalidateSharedOrdsToken();
  if (!r.ok) return null;
  const parsed = await r.json();
  const items = Array.isArray(parsed?.items) ? parsed.items : [];
  let best: any = null;
  for (const it of items) {
    let doc = it?.doc ?? it;
    if (typeof it?.doc === "string") {
      try { doc = JSON.parse(it.doc); } catch { continue; }
    }
    if (!doc || typeof doc !== "object") continue;
    if (String(doc.source || "") !== "neo_signals") continue;
    if (!best || Number(doc.ts || 0) >= Number(best.ts || 0)) best = doc;
  }
  return best;
}

export async function resolveDefaultNeoDay(): Promise<string> {
  const ist = currentIstParts();
  const seed = await loadSeed();
  const days = buildDayList(seed?.days || [], ist.date);
  const isWkday = ist.weekday !== "Sat" && ist.weekday !== "Sun" && !NSE_HOLIDAYS.has(ist.date);
  const mins = ist.hh * 60 + ist.mm;
  if (isWkday && mins >= 9 * 60 + 15) return ist.date;
  return days[days.length - 1] || ist.date;
}

export async function getNeoPayload(day: string): Promise<{ payload: NeoDayPayload; maxAgeSec: number; swrSec: number }> {
  const ist = currentIstParts();
  const isToday = day === ist.date;
  const isWkday = ist.weekday !== "Sat" && ist.weekday !== "Sun";
  const mins = ist.hh * 60 + ist.mm;
  const isLive = isToday && isWkday && mins >= 9 * 60 + 15 && mins <= 15 * 60 + 35;
  const ttlMs = isLive ? 15_000 : isToday ? 30_000 : 300_000;
  const maxAgeSec = isLive ? 15 : isToday ? 30 : 3600;
  const swrSec = isLive ? 30 : 86400;

  const payload = await dayCache(day, ttlMs, async () => {
    const seed = await loadSeed();
    const days = buildDayList(seed?.days || [], ist.date);

    let doc: any = null;
    let source: "ords" | "seed" | "empty" = "empty";
    try {
      doc = await fetchLatestOrdsNeo(day);
      if (doc) source = "ords";
    } catch {
      doc = null;
    }
    if (!doc && seed?.by_day?.[day]) {
      doc = seed.by_day[day];
      source = "seed";
    }

    const signals: NeoSignalItem[] = Array.isArray(doc?.signals)
      ? doc.signals.map((s: any) => ({
          id: String(s.id || `${day}:${s.sym}:${s.side}`),
          date: String(s.date || day),
          hm: String(s.hm || ""),
          sym: String(s.sym || "").toUpperCase(),
          side: String(s.side || "BULL").toUpperCase() === "BEAR" ? "BEAR" : "BULL",
          entry: Number(s.entry || 0),
          last_px: Number(s.last_px || s.entry || 0),
          ret_pct: Number(s.ret_pct || 0),
          rvol: Number(s.rvol || 0),
          slot_rf: Number(s.slot_rf || 0),
          slot_rf_rank: Number(s.slot_rf_rank || 0),
          turn_cr: Number(s.turn_cr || 0),
          ema_atr: s.ema_atr != null && Number.isFinite(Number(s.ema_atr)) ? Number(s.ema_atr) : null,
          breadth_pct: s.breadth_pct != null && Number.isFinite(Number(s.breadth_pct)) ? Number(s.breadth_pct) : null,
          atk_sum_pct: s.atk_sum_pct != null && Number.isFinite(Number(s.atk_sum_pct)) ? Number(s.atk_sum_pct) : null,
          opt_vol_oi_pct: s.opt_vol_oi_pct != null && Number.isFinite(Number(s.opt_vol_oi_pct)) ? Number(s.opt_vol_oi_pct) : null,
          mfe: Number(s.mfe || 0),
          mae: Number(s.mae || 0),
        }))
      : [];

    signals.sort((a, b) => (b.hm > a.hm ? 1 : b.hm < a.hm ? -1 : a.sym.localeCompare(b.sym)));

    const bulls = signals.filter((s) => s.side === "BULL").length;
    const bears = signals.filter((s) => s.side === "BEAR").length;

    return {
      day,
      days,
      cut: String(doc?.cut || (isLive ? `${String(ist.hh).padStart(2, "0")}:${String(ist.mm).padStart(2, "0")}` : "15:25")),
      last_bar: String(doc?.last_bar || ""),
      ts: Number(doc?.ts || 0),
      is_live_session: isLive,
      summary: {
        total: signals.length,
        bulls,
        bears,
        oi_syms: Number(doc?.summary?.oi_syms || 0),
      },
      signals,
      source,
    };
  });

  return { payload, maxAgeSec, swrSec };
}
