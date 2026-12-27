import { readFile } from "node:fs/promises";
import { gunzipSync } from "node:zlib";
import path from "node:path";
import { getSharedOrdsToken, invalidateSharedOrdsToken } from "@/utils/aurumFeed";
import { resultCache } from "@/utils/resultCache";

export interface NeoCarbonArmedItem {
  rk: number;
  sym: string;
  side: "BULL" | "BEAR";
  c_925: number;
  pdc_pct: number;
  slot_rf: number;
  rvol: number;
  ats_925: number;
  voi_925: number;
  unw_925: number;
  flip_925: number;
  status: "WATCHING" | "TRIGGERED" | "DISARMED";
  status_hm: string;
}

export interface NeoCarbonSignalItem {
  id: string;
  date: string;
  trig_hm: string;
  entry_hm: string;
  sym: string;
  side: "BULL" | "BEAR";
  setup: string;
  is_peak: boolean;
  entry: number;
  sl_px: number;
  last_px: number;
  ret_pct: number;
  mfe: number;
  mae: number;
  rk_925: number;
  ats_925: number;
  voi_925: number;
  ats_now: number | null;
  unw_now: number | null;
  voi_now: number | null;
  flip_now: number;
  ema_atr: number | null;
  breadth_pct: number | null;
}

export interface NeoCarbonDayPayload {
  day: string;
  days: string[];
  cut: string;
  last_bar: string;
  ts: number;
  is_live_session: boolean;
  summary: {
    total: number;
    peak: number;
    bulls: number;
    bears: number;
    armed: number;
    bull_breadth: number;
    bear_breadth: number;
    oi_syms: number;
  };
  armed: NeoCarbonArmedItem[];
  signals: NeoCarbonSignalItem[];
  source: "ords" | "seed" | "empty";
}

interface NeoCarbonSeed {
  days: string[];
  by_day: Record<string, any>;
}

let seedMemo: NeoCarbonSeed | null = null;
let seedPending: Promise<NeoCarbonSeed | null> | null = null;

const dayCache = resultCache<NeoCarbonDayPayload>({
  maxEntries: 20,
  maxBytes: 4 * 1024 * 1024,
  size: (p) => Buffer.byteLength(JSON.stringify(p)),
});

const NSE_HOLIDAYS = new Set(["2026-10-02", "2026-11-10", "2026-12-25"]);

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

async function loadSeed(): Promise<NeoCarbonSeed | null> {
  if (seedMemo) return seedMemo;
  if (seedPending) return seedPending;
  seedPending = (async () => {
    try {
      const fp = path.join(process.cwd(), "data", "neo-carbon-dec2026.json.gz");
      const rawGz = await readFile(fp);
      const parsed = JSON.parse(gunzipSync(rawGz, { maxOutputLength: 8 * 1024 * 1024 }).toString("utf8")) as NeoCarbonSeed;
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

async function fetchLatestOrdsNeoCarbon(day: string): Promise<any | null> {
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
  u.searchParams.set("src", "neo_carbon_signals");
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
    if (String(doc.source || "") !== "neo_carbon_signals") continue;
    if (!best || Number(doc.ts || 0) >= Number(best.ts || 0)) best = doc;
  }
  return best;
}

export async function resolveDefaultNeoCarbonDay(): Promise<string> {
  const ist = currentIstParts();
  const seed = await loadSeed();
  const days = buildDayList(seed?.days || [], ist.date);
  const isWkday = ist.weekday !== "Sat" && ist.weekday !== "Sun" && !NSE_HOLIDAYS.has(ist.date);
  const mins = ist.hh * 60 + ist.mm;
  if (isWkday && mins >= 9 * 60 + 15) return ist.date;
  return days[days.length - 1] || ist.date;
}

export async function getNeoCarbonPayload(day: string): Promise<{ payload: NeoCarbonDayPayload; maxAgeSec: number; swrSec: number }> {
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
      doc = await fetchLatestOrdsNeoCarbon(day);
      if (doc) source = "ords";
    } catch {
      doc = null;
    }
    if (!doc && seed?.by_day?.[day]) {
      doc = seed.by_day[day];
      source = "seed";
    }

    const armed: NeoCarbonArmedItem[] = Array.isArray(doc?.armed)
      ? doc.armed.map((a: any, idx: number) => ({
          rk: Number(a.rk || idx + 1),
          sym: String(a.sym || "").toUpperCase(),
          side: String(a.side || "BULL").toUpperCase() === "BEAR" ? "BEAR" : "BULL",
          c_925: Number(a.c_925 || 0),
          pdc_pct: Number(a.pdc_pct || 0),
          slot_rf: Number(a.slot_rf || 0),
          rvol: Number(a.rvol || 0),
          ats_925: Number(a.ats_925 || 0),
          voi_925: Number(a.voi_925 || 0),
          unw_925: Number(a.unw_925 || 0),
          flip_925: Number(a.flip_925 || 0),
          status: a.status === "TRIGGERED" || a.status === "DISARMED" ? a.status : "WATCHING",
          status_hm: String(a.status_hm || "09:25"),
        }))
      : [];

    const signals: NeoCarbonSignalItem[] = Array.isArray(doc?.signals)
      ? doc.signals.map((s: any) => ({
          id: String(s.id || `${day}:${s.sym}:${s.side}`),
          date: String(s.date || day),
          trig_hm: String(s.trig_hm || ""),
          entry_hm: String(s.entry_hm || s.hm || ""),
          sym: String(s.sym || "").toUpperCase(),
          side: String(s.side || "BULL").toUpperCase() === "BEAR" ? "BEAR" : "BULL",
          setup: String(s.setup || (s.side === "BEAR" ? "VWAP OI-Flip" : "EMA9 Wick-Brk")),
          is_peak: Boolean(s.is_peak),
          entry: Number(s.entry || 0),
          sl_px: Number(s.sl_px || 0),
          last_px: Number(s.last_px || s.entry || 0),
          ret_pct: Number(s.ret_pct || 0),
          mfe: Number(s.mfe || 0),
          mae: Number(s.mae || 0),
          rk_925: Number(s.rk_925 || 0),
          ats_925: Number(s.ats_925 || 0),
          voi_925: Number(s.voi_925 || 0),
          ats_now: s.ats_now != null && Number.isFinite(Number(s.ats_now)) ? Number(s.ats_now) : null,
          unw_now: s.unw_now != null && Number.isFinite(Number(s.unw_now)) ? Number(s.unw_now) : null,
          voi_now: s.voi_now != null && Number.isFinite(Number(s.voi_now)) ? Number(s.voi_now) : null,
          flip_now: Number(s.flip_now || 0),
          ema_atr: s.ema_atr != null && Number.isFinite(Number(s.ema_atr)) ? Number(s.ema_atr) : null,
          breadth_pct: s.breadth_pct != null && Number.isFinite(Number(s.breadth_pct)) ? Number(s.breadth_pct) : null,
        }))
      : [];

    signals.sort((a, b) => (b.entry_hm > a.entry_hm ? 1 : b.entry_hm < a.entry_hm ? -1 : a.sym.localeCompare(b.sym)));

    return {
      day,
      days,
      cut: String(doc?.cut || (isLive ? `${String(ist.hh).padStart(2, "0")}:${String(ist.mm).padStart(2, "0")}` : "15:25")),
      last_bar: String(doc?.last_bar || ""),
      ts: Number(doc?.ts || 0),
      is_live_session: isLive,
      summary: {
        total: signals.length,
        peak: signals.filter((s) => s.is_peak).length,
        bulls: signals.filter((s) => s.side === "BULL").length,
        bears: signals.filter((s) => s.side === "BEAR").length,
        armed: armed.length,
        bull_breadth: Number(doc?.summary?.bull_breadth ?? 50),
        bear_breadth: Number(doc?.summary?.bear_breadth ?? 50),
        oi_syms: Number(doc?.summary?.oi_syms || 0),
      },
      armed,
      signals,
      source,
    };
  });

  return { payload, maxAgeSec, swrSec };
}
