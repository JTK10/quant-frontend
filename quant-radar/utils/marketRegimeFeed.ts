import { resultCache } from "@/utils/resultCache";

export type MarketRegimePayload = {
  date: string;
  available: boolean;
  evaluated_ist: string | null;
  window_complete: boolean;
  vix: {
    prev_close: number | null;
    open: number | null;
    at_10am: number | null;
    latest: number | null;
    chg_10am_pct: number | null;
    chg_latest_pct: number | null;
    first_bar_high: number | null;
    pinned: boolean;
  };
  nifty: {
    prev_close: number | null;
    open: number | null;
    latest: number | null;
    gap_pct: number | null;
    net_pct: number | null;
    am_range_pts: number | null;
    am_range_pct: number | null;
    first_bar_share_pct: number | null;
    efficiency: number | null;
    chop: boolean;
  };
};

type Bar = { date: string; hm: string; o: number; h: number; l: number; c: number };

const regimeCache = resultCache<string>({
  maxEntries: 16,
  maxBytes: 256 * 1024,
  size: (s) => Buffer.byteLength(s),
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
    hm: `${p.hour}:${p.minute}`,
  };
}

function tsToIst(sec: number): { date: string; hm: string } {
  const fmt = new Intl.DateTimeFormat("en-GB", {
    timeZone: "Asia/Kolkata",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  });
  const p = Object.fromEntries(fmt.formatToParts(new Date(sec * 1000)).map((x) => [x.type, x.value]));
  return { date: `${p.year}-${p.month}-${p.day}`, hm: `${p.hour}:${p.minute}` };
}

async function fetchYahoo5m(symbol: string): Promise<{ bars: Bar[]; chartPrevClose: number | null }> {
  const url = `https://query1.finance.yahoo.com/v8/finance/chart/${encodeURIComponent(symbol)}?interval=5m&range=5d`;
  const ctrl = new AbortController();
  const t = setTimeout(() => ctrl.abort(), 8000);
  try {
    const res = await fetch(url, {
      headers: { "User-Agent": "Mozilla/5.0", Accept: "application/json" },
      cache: "no-store",
      signal: ctrl.signal,
    });
    if (!res.ok) return { bars: [], chartPrevClose: null };
    const j = await res.json();
    const r = j?.chart?.result?.[0];
    const ts: number[] = Array.isArray(r?.timestamp) ? r.timestamp : [];
    const q = r?.indicators?.quote?.[0] || {};
    const opens: (number | null)[] = q.open || [];
    const highs: (number | null)[] = q.high || [];
    const lows: (number | null)[] = q.low || [];
    const closes: (number | null)[] = q.close || [];
    const bars: Bar[] = [];
    for (let i = 0; i < ts.length; i++) {
      const o = opens[i];
      const h = highs[i];
      const l = lows[i];
      const c = closes[i];
      if (typeof o !== "number" || typeof h !== "number" || typeof l !== "number" || typeof c !== "number") {
        continue;
      }
      if (!Number.isFinite(o) || !Number.isFinite(h) || !Number.isFinite(l) || !Number.isFinite(c) || c <= 0) {
        continue;
      }
      const { date, hm } = tsToIst(ts[i]);
      if (hm < "09:15" || hm > "15:35") continue;
      bars.push({ date, hm, o, h, l, c });
    }
    const prev = typeof r?.meta?.chartPreviousClose === "number" ? r.meta.chartPreviousClose : null;
    return { bars, chartPrevClose: prev };
  } catch {
    return { bars: [], chartPrevClose: null };
  } finally {
    clearTimeout(t);
  }
}

function sliceSession(bars: Bar[], targetDate: string, fallbackPrev: number | null) {
  const dayBars = bars.filter((b) => b.date === targetDate);
  const priorBars = bars.filter((b) => b.date < targetDate);
  const prevClose = priorBars.length > 0 ? priorBars[priorBars.length - 1].c : fallbackPrev;
  return { dayBars, prevClose };
}

function round2(n: number | null): number | null {
  return typeof n === "number" && Number.isFinite(n) ? Math.round(n * 100) / 100 : null;
}

async function computeRegime(dateStr: string): Promise<MarketRegimePayload> {
  const [vixRaw, nifRaw] = await Promise.all([fetchYahoo5m("^INDIAVIX"), fetchYahoo5m("^NSEI")]);
  const { dayBars: vBars, prevClose: vPrev } = sliceSession(vixRaw.bars, dateStr, vixRaw.chartPrevClose);
  const { dayBars: nBars, prevClose: nPrev } = sliceSession(nifRaw.bars, dateStr, nifRaw.chartPrevClose);

  if (vBars.length === 0 && nBars.length === 0) {
    return {
      date: dateStr,
      available: false,
      evaluated_ist: null,
      window_complete: false,
      vix: {
        prev_close: null, open: null, at_10am: null, latest: null,
        chg_10am_pct: null, chg_latest_pct: null, first_bar_high: null, pinned: false,
      },
      nifty: {
        prev_close: null, open: null, latest: null, gap_pct: null, net_pct: null,
        am_range_pts: null, am_range_pct: null, first_bar_share_pct: null, efficiency: null, chop: false,
      },
    };
  }

  const vAm = vBars.filter((b) => b.hm <= "09:55");
  const nAm = nBars.filter((b) => b.hm <= "09:55");
  const lastHm = nBars.length > 0 ? nBars[nBars.length - 1].hm : vBars[vBars.length - 1].hm;
  const windowComplete = lastHm >= "09:55";

  // VIX metrics
  const vOpen = vBars[0]?.o ?? null;
  const vFirstHi = vBars[0]?.h ?? null;
  const v10 = (vAm.length > 0 ? vAm[vAm.length - 1].c : vBars[vBars.length - 1]?.c) ?? null;
  const vLatest = vBars[vBars.length - 1]?.c ?? null;
  const vChg10 = vPrev && v10 ? ((v10 / vPrev) - 1) * 100 : null;
  const vChgLat = vPrev && vLatest ? ((vLatest / vPrev) - 1) * 100 : null;
  // Pinned VIX: within [-1.5%, +1.5%] vs prev close at 10:00 AM (not crashing for bull trend, not expanding for bear trend)
  const vPinned = vChg10 !== null && Math.abs(vChg10) <= 1.5;

  // Nifty 50 morning structure metrics (09:15 - 10:00 IST)
  const nOpen = nBars[0]?.o ?? null;
  const nLatest = nBars[nBars.length - 1]?.c ?? null;
  const nGap = nPrev && nOpen ? ((nOpen / nPrev) - 1) * 100 : null;
  const nNet = nPrev && nLatest ? ((nLatest / nPrev) - 1) * 100 : null;

  let amRangePts: number | null = null;
  let amRangePct: number | null = null;
  let firstBarSharePct: number | null = null;
  let efficiency: number | null = null;
  let nChop = false;

  if (nAm.length >= 3) {
    const amHi = Math.max(...nAm.map((b) => b.h));
    const amLo = Math.min(...nAm.map((b) => b.l));
    amRangePts = amHi - amLo;
    amRangePct = nPrev && nPrev > 0 ? (amRangePts / nPrev) * 100 : null;
    const bar0Rng = nAm[0].h - nAm[0].l;
    firstBarSharePct = amRangePts > 0 ? (bar0Rng / amRangePts) * 100 : null;
    const sumRanges = nAm.reduce((acc, b) => acc + Math.max(0, b.h - b.l), 0);
    const netAm = Math.abs(nAm[nAm.length - 1].c - nAm[0].o);
    efficiency = sumRanges > 0 ? netAm / sumRanges : null;
    nChop = (efficiency !== null && efficiency < 0.25) || (firstBarSharePct !== null && firstBarSharePct >= 65);
  }

  return {
    date: dateStr,
    available: true,
    evaluated_ist: lastHm,
    window_complete: windowComplete,
    vix: {
      prev_close: round2(vPrev),
      open: round2(vOpen),
      at_10am: round2(v10),
      latest: round2(vLatest),
      chg_10am_pct: round2(vChg10),
      chg_latest_pct: round2(vChgLat),
      first_bar_high: round2(vFirstHi),
      pinned: vPinned,
    },
    nifty: {
      prev_close: round2(nPrev),
      open: round2(nOpen),
      latest: round2(nLatest),
      gap_pct: round2(nGap),
      net_pct: round2(nNet),
      am_range_pts: round2(amRangePts),
      am_range_pct: round2(amRangePct),
      first_bar_share_pct: round2(firstBarSharePct),
      efficiency: round2(efficiency),
      chop: nChop,
    },
  };
}

export async function getMarketRegimePayload(dateStr: string): Promise<{
  body: string;
  maxAgeSec: number;
  swrSec: number;
}> {
  const ist = currentIstParts();
  const isToday = dateStr === ist.date;
  const isMarketHours =
    isToday && ist.weekday !== "Sat" && ist.weekday !== "Sun" && ist.hm >= "09:14" && ist.hm <= "15:35";

  const ttlMs = isMarketHours ? 240_000 : 3_600_000;
  const maxAgeSec = isMarketHours ? 240 : 3600;
  const swrSec = isMarketHours ? 60 : 86400;

  const cacheKey = isMarketHours ? `${dateStr}:${ist.hm.slice(0, 4)}` : dateStr;
  const body = await regimeCache(cacheKey, ttlMs, async () => {
    const payload = await computeRegime(dateStr);
    return JSON.stringify(payload);
  });
  return { body, maxAgeSec, swrSec };
}
