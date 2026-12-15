import { getSharedOrdsToken, invalidateSharedOrdsToken } from "@/utils/aurumFeed";
import { resultCache } from "@/utils/resultCache";

const surgeCache = resultCache<string>({
  maxEntries: 16,
  maxBytes: 2 * 1024 * 1024,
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
    hh: Number(p.hour),
    mm: Number(p.minute),
    hm: `${p.hour}:${p.minute}`,
  };
}

function bucketStr(hh: number, mm: number): string {
  const total = Math.max(9 * 60 + 30, hh * 60 + Math.floor(mm / 5) * 5);
  return `${String(Math.floor(total / 60)).padStart(2, "0")}${String(total % 60).padStart(2, "0")}`;
}

async function fetchLatestFormingBucket(signalsUrl: string, token: string, sigDate: string, hh: number, mm: number): Promise<any | null> {
  const curBkt = bucketStr(hh, mm);
  const curDoc = await fetchLatestSrc(signalsUrl, token, sigDate, `rvol_surge_live_${curBkt}`);
  if (curDoc) return curDoc;
  if (mm % 5 === 0) {
    const prevMins = hh * 60 + mm - 5;
    if (prevMins >= 9 * 60 + 30) {
      const prevBkt = bucketStr(Math.floor(prevMins / 60), prevMins % 60);
      return await fetchLatestSrc(signalsUrl, token, sigDate, `rvol_surge_live_${prevBkt}`);
    }
  }
  return null;
}

async function fetchLatestSrc(signalsUrl: string, token: string, sigDate: string, src: string): Promise<any | null> {
  const u = new URL(signalsUrl);
  u.searchParams.set("sig_date", sigDate);
  u.searchParams.set("src", src);
  const r = await fetch(u.toString(), {
    headers: { Authorization: `Bearer ${token}` },
    cache: "no-store",
    signal: AbortSignal.timeout(8000),
  });
  if (r.status === 401) invalidateSharedOrdsToken();
  if (!r.ok || !r.body) throw new Error("R29 snapshot fetch failed");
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
        throw new Error("R29 session exceeds upstream byte budget");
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

export async function getRvolSurgePayload(date: string): Promise<{ body: string; maxAgeSec: number; swrSec: number }> {
  const ist = currentIstParts();
  const isToday = date === ist.date;
  const isMarket = isToday && ist.weekday !== "Sat" && ist.weekday !== "Sun" && ist.hm >= "09:20" && ist.hm <= "15:35";
  const isFormingWindow = isToday && ist.weekday !== "Sat" && ist.weekday !== "Sun" && ist.hm >= "09:30" && ist.hm <= "14:35";
  // R29 policy: 12s live, 30s rest of market day, 1h (3600s) for historical dates
  const ttlMs = !isToday ? 3_600_000 : isFormingWindow ? 12_000 : isMarket ? 30_000 : 120_000;
  const swrSec = !isToday ? 86400 : 30;
  const cacheKey = `${date}|${!isToday ? "hist" : isFormingWindow ? "live" : isMarket ? "mkt" : "closed"}`;

  const body = await surgeCache(cacheKey, ttlMs, async () => {
    const signalsUrl = process.env.PANTHER_SIGNALS_URL;
    const token = await getSharedOrdsToken();
    if (!signalsUrl || !token) throw new Error("R29 upstream unavailable");
    const sigDate = date.replace(/-/g, "");
    const [confDoc, liveDoc, kairosSqzDoc] = await Promise.all([
      fetchLatestSrc(signalsUrl, token, sigDate, "rvol_surge"),
      isFormingWindow ? fetchLatestFormingBucket(signalsUrl, token, sigDate, ist.hh, ist.mm) : Promise.resolve(null),
      fetchLatestSrc(signalsUrl, token, sigDate, "kairos_sqz").catch(() => null),
    ]);

    const confirmed = Array.isArray(confDoc?.confirmed) ? confDoc.confirmed : [];
    const on_deck = Array.isArray(confDoc?.on_deck) ? confDoc.on_deck : [];
    const sectors = Array.isArray(confDoc?.sectors) ? confDoc.sectors : [];
    const rawSqz = confDoc?.squeeze;
    const squeeze = {
      armed: Array.isArray(rawSqz?.armed) ? rawSqz.armed : [],
      confirmed: Array.isArray(rawSqz?.confirmed) ? rawSqz.confirmed : [],
    };
    const liveTs = Number(liveDoc?.ts || 0);
    const confTs = Number(confDoc?.ts || 0);
    const nowSec = Date.now() / 1000;
    const formingFresh = liveDoc && nowSec - liveTs <= 90 && liveTs >= confTs;
    const forming = formingFresh && Array.isArray(liveDoc?.forming) ? liveDoc.forming : [];
    const forming_meta = formingFresh ? liveDoc?.forming_meta || null : null;

    return JSON.stringify({
      date,
      ts: Math.max(confTs, liveTs),
      regime: confDoc?.regime || null,
      confirmed,
      forming,
      forming_meta,
      on_deck,
      sectors,
      squeeze,
      kairos_sqz: kairosSqzDoc
        ? {
            cut: kairosSqzDoc.cut || null,
            regime: kairosSqzDoc.regime || null,
            watchlist: kairosSqzDoc.watchlist || null,
            open_positions: Array.isArray(kairosSqzDoc.open_positions) ? kairosSqzDoc.open_positions : [],
            closed_today: Array.isArray(kairosSqzDoc.closed_today) ? kairosSqzDoc.closed_today : [],
            skips_today: Array.isArray(kairosSqzDoc.skips_today) ? kairosSqzDoc.skips_today : [],
            fund_manager: kairosSqzDoc.fund_manager || null,
          }
        : null,
    });
  });

  return { body, maxAgeSec: Math.floor(ttlMs / 1000), swrSec };
}
