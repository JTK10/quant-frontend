import { getSharedOrdsToken, invalidateSharedOrdsToken } from "@/utils/aurumFeed";
import { resultCache } from "@/utils/resultCache";

const blastCache = resultCache<string>({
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
  const total = Math.max(10 * 60, hh * 60 + Math.floor(mm / 5) * 5);
  return `${String(Math.floor(total / 60)).padStart(2, "0")}${String(total % 60).padStart(2, "0")}`;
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
  if (!r.ok || !r.body) return null;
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
        return null;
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

async function fetchLatestFormingBucket(signalsUrl: string, token: string, sigDate: string, hh: number, mm: number): Promise<any | null> {
  const curBkt = bucketStr(hh, mm);
  const curDoc = await fetchLatestSrc(signalsUrl, token, sigDate, `intraday_blast_live_${curBkt}`);
  if (curDoc) return curDoc;
  if (mm % 5 === 0) {
    const prevMins = hh * 60 + mm - 5;
    if (prevMins >= 10 * 60) {
      const prevBkt = bucketStr(Math.floor(prevMins / 60), prevMins % 60);
      return await fetchLatestSrc(signalsUrl, token, sigDate, `intraday_blast_live_${prevBkt}`);
    }
  }
  return null;
}

export async function getIntradayBlastPayload(date: string): Promise<{ body: string; maxAgeSec: number; swrSec: number }> {
  const ist = currentIstParts();
  const isToday = date === ist.date;
  const isMarket = isToday && ist.weekday !== "Sat" && ist.weekday !== "Sun" && ist.hm >= "09:30" && ist.hm <= "15:35";
  const isFormingWindow = isToday && ist.weekday !== "Sat" && ist.weekday !== "Sun" && ist.hm >= "10:00" && ist.hm <= "14:35";

  const ttlMs = isMarket ? 10_000 : isToday ? 45_000 : 120_000;
  const cacheKey = `iblast:${date}:${isFormingWindow ? "live" : "eod"}`;
  const body = await blastCache(cacheKey, ttlMs, async () => {
    const signalsUrl = process.env.PANTHER_SIGNALS_URL;
    if (!signalsUrl) {
      return JSON.stringify({
        date,
        oi_date: null,
        cut: null,
        ts: 0,
        summary: { confirmed_total: 0, pure_orb_count: 0, orb_coil_count: 0, forming_count: 0, on_deck_count: 0, oi_syms: 0 },
        confirmed: [],
        forming: [],
        on_deck: [],
      });
    }

    const token = await getSharedOrdsToken();
    const sigDate = date.replaceAll("-", "");
    const [confDoc, liveDoc] = await Promise.all([
      fetchLatestSrc(signalsUrl, token, sigDate, "intraday_blast"),
      isFormingWindow ? fetchLatestFormingBucket(signalsUrl, token, sigDate, ist.hh, ist.mm) : Promise.resolve(null),
    ]);

    const base = confDoc || liveDoc || {
      date,
      oi_date: null,
      cut: null,
      ts: 0,
      summary: { confirmed_total: 0, pure_orb_count: 0, orb_coil_count: 0, forming_count: 0, on_deck_count: 0, oi_syms: 0 },
      confirmed: [],
      forming: [],
      on_deck: [],
    };

    const merged = {
      date: base.date || date,
      oi_date: base.oi_date || liveDoc?.oi_date || null,
      cut: liveDoc?.cut || base.cut || null,
      ts: Math.max(Number(base.ts || 0), Number(liveDoc?.ts || 0)),
      summary: {
        confirmed_total: (base.confirmed || []).length,
        pure_orb_count: (base.confirmed || []).filter((x: any) => x?.is_pure_orb).length,
        orb_coil_count: (base.confirmed || []).filter((x: any) => !x?.is_pure_orb).length,
        forming_count: (liveDoc?.forming || []).length,
        on_deck_count: (base.on_deck || []).length,
        oi_syms: Number(base.summary?.oi_syms || liveDoc?.summary?.oi_syms || 0),
      },
      confirmed: Array.isArray(base.confirmed) ? base.confirmed : [],
      forming: Array.isArray(liveDoc?.forming) ? liveDoc.forming : [],
      on_deck: Array.isArray(base.on_deck) ? base.on_deck : [],
    };

    return JSON.stringify(merged);
  });

  return { body, maxAgeSec: isMarket ? 8 : 30, swrSec: isMarket ? 20 : 120 };
}
