import { getSharedOrdsToken, invalidateSharedOrdsToken } from "@/utils/aurumFeed";
import { resultCache } from "@/utils/resultCache";
import { istSessionDate, sessionPollingDelay } from "@/utils/sessionPolling";

const scoutCache = resultCache<string>({
  maxEntries: 24,
  maxBytes: 2 * 1024 * 1024,
  size: (s) => Buffer.byteLength(s),
});

export interface ScoutV2Summary {
  total: number;
  bulls: number;
  bears: number;
  clean1_count: number;
  clean2_count: number;
  avg_mfe: number;
  avg_mae: number;
  sum_net: number;
  oi_syms: number;
  tracked_syms: number;
}

export interface ScoutV2Signal {
  id: string;
  sym: string;
  side: "BULL" | "BEAR";
  u_rank: number;
  u_rfac: number;
  date: string;
  body_bar: string;
  pb_bar: string;
  orig_trig: string;
  conf_bar: string;
  entry_bar: string;
  waited_wick: boolean;
  level: number;
  trigger: number;
  entry: number;
  ltp: number;
  sl_px: number;
  t1_px: number;
  t2_px: number;
  trig_atr: number;
  vwap: number;
  ob_all: number;
  wall_st: number | null;
  next_wall_dist: number | null;
  nw_mult: number | null;
  dir_pcr_shift: number | null;
  status: string;
  mtm_pct: number;
  mfe_pct: number;
  mae_pct: number;
  r_075: number;
  sl_hit: boolean;
  sl_bar: string | null;
  clean1: boolean;
  clean2: boolean;
  /** [hm, o, h, l, c, ema9, upper, lower, vwap] */
  bars: [string, number, number, number, number, number, number, number, number][];
}

export interface ScoutV2Payload {
  unavailable?: boolean;
  source: string;
  date: string;
  cut: string | null;
  last_bar: string | null;
  ts: number;
  summary: ScoutV2Summary;
  signals: ScoutV2Signal[];
}

export function emptyScoutV2Payload(date: string, unavailable = false): ScoutV2Payload {
  return {
    ...(unavailable ? { unavailable: true } : {}),
    source: "scout_v2",
    date,
    cut: null,
    last_bar: null,
    ts: 0,
    summary: {
      total: 0,
      bulls: 0,
      bears: 0,
      clean1_count: 0,
      clean2_count: 0,
      avg_mfe: 0,
      avg_mae: 0,
      sum_net: 0,
      oi_syms: 0,
      tracked_syms: 0,
    },
    signals: [],
  };
}

export function scoutV2CacheHeaders(date: string, now = Date.now()): { ttlMs: number; maxAgeSec: number; swrSec: number } {
  const today = istSessionDate(now);
  const delay = sessionPollingDelay(date, 60_000, now);
  if (date === today && delay === 60_000) {
    // Active weekday market hours (09:14-15:35 IST)
    return { ttlMs: 15_000, maxAgeSec: 15, swrSec: 30 };
  }
  if (date === today) {
    // Today outside market hours
    return { ttlMs: 45_000, maxAgeSec: 60, swrSec: 120 };
  }
  // Historical session
  return { ttlMs: 300_000, maxAgeSec: 3600, swrSec: 86400 };
}

async function fetchLatestScoutDoc(signalsUrl: string, token: string, sigDate: string): Promise<any | null> {
  const u = new URL(signalsUrl);
  u.searchParams.set("sig_date", sigDate);
  u.searchParams.set("src", "scout_v2");
  const r = await fetch(u.toString(), {
    headers: { Authorization: `Bearer ${token}` },
    cache: "no-store",
    signal: AbortSignal.timeout(8000),
  });
  if (r.status === 401) invalidateSharedOrdsToken();
  if (!r.ok || !r.body) {
    throw new Error(`ORDS HTTP ${r.status}`);
  }
  const reader = r.body.getReader();
  const chunks: Uint8Array[] = [];
  let bytes = 0;
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      bytes += value.byteLength;
      if (bytes > 4 * 1024 * 1024) {
        await reader.cancel();
        throw new Error("Scout V2 ORDS response exceeded 4 MiB ceiling");
      }
      chunks.push(value);
    }
  } finally {
    reader.releaseLock();
  }
  const parsed = JSON.parse(Buffer.concat(chunks).toString("utf8"));
  const items = Array.isArray(parsed?.items) ? parsed.items : [];
  let best: any = null;
  for (const it of items) {
    let doc = it?.doc ?? it;
    if (typeof it?.doc === "string") {
      try {
        doc = JSON.parse(it.doc);
      } catch {
        continue;
      }
    }
    if (!doc || typeof doc !== "object") continue;
    if (!best || Number(doc.ts || 0) > Number(best.ts || 0)) best = doc;
  }
  return best;
}

export async function getScoutV2Payload(date: string): Promise<{ body: string; maxAgeSec: number; swrSec: number }> {
  const policy = scoutV2CacheHeaders(date);
  const cacheKey = `scoutv2:${date}:${policy.maxAgeSec}`;
  const body = await scoutCache(cacheKey, policy.ttlMs, async () => {
    const signalsUrl = process.env.PANTHER_SIGNALS_URL;
    if (!signalsUrl) {
      return JSON.stringify(emptyScoutV2Payload(date, false));
    }
    const token = await getSharedOrdsToken();
    const sigDate = date.replaceAll("-", "");
    const doc = await fetchLatestScoutDoc(signalsUrl, token, sigDate);
    if (!doc) {
      return JSON.stringify(emptyScoutV2Payload(date, false));
    }
    const signals: ScoutV2Signal[] = Array.isArray(doc.signals) ? doc.signals.slice(0, 15) : [];
    const payload: ScoutV2Payload = {
      source: "scout_v2",
      date: String(doc.date || date),
      cut: doc.cut ? String(doc.cut) : null,
      last_bar: doc.last_bar ? String(doc.last_bar) : null,
      ts: Number(doc.ts || 0),
      summary: {
        total: Number(doc.summary?.total ?? signals.length),
        bulls: Number(doc.summary?.bulls ?? signals.filter((s) => s.side === "BULL").length),
        bears: Number(doc.summary?.bears ?? signals.filter((s) => s.side === "BEAR").length),
        clean1_count: Number(doc.summary?.clean1_count ?? signals.filter((s) => s.clean1).length),
        clean2_count: Number(doc.summary?.clean2_count ?? signals.filter((s) => s.clean2).length),
        avg_mfe: Number(doc.summary?.avg_mfe ?? 0),
        avg_mae: Number(doc.summary?.avg_mae ?? 0),
        sum_net: Number(doc.summary?.sum_net ?? 0),
        oi_syms: Number(doc.summary?.oi_syms ?? 0),
        tracked_syms: Number(doc.summary?.tracked_syms ?? 0),
      },
      signals,
    };
    return JSON.stringify(payload);
  });

  return { body, maxAgeSec: policy.maxAgeSec, swrSec: policy.swrSec };
}
