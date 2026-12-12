import { NextRequest, NextResponse } from "next/server";
import { requireApiSession } from "@/utils/auth";
import { getTodayIstDate } from "@/utils/backend";
import { resultCache } from "@/utils/resultCache";

export const dynamic = "force-dynamic";

let tokCache: { token: string | null; exp: number } = { token: null, exp: 0 };
let tokPending: Promise<string | null> | undefined;
const surgeCache = resultCache<string>({
  maxEntries: 16,
  maxBytes: 2 * 1024 * 1024,
  size: (s) => Buffer.byteLength(s),
});

async function getToken(): Promise<string | null> {
  if (tokCache.token && Date.now() < tokCache.exp) return tokCache.token;
  if (tokPending) return tokPending;
  tokPending = (async () => {
    const clientId = process.env.PANTHER_CLIENT_ID;
    const clientSecret = process.env.PANTHER_CLIENT_SECRET;
    const tokenUrl = process.env.PANTHER_TOKEN_URL;
    if (!clientId || !clientSecret || !tokenUrl) return null;
    const basic = Buffer.from(`${clientId}:${clientSecret}`).toString("base64");
    const r = await fetch(tokenUrl, {
      method: "POST",
      headers: { Authorization: `Basic ${basic}`, "Content-Type": "application/x-www-form-urlencoded" },
      body: "grant_type=client_credentials",
      cache: "no-store",
      signal: AbortSignal.timeout(8000),
    });
    if (!r.ok) return null;
    const j = await r.json();
    tokCache = { token: j.access_token, exp: Date.now() + (Number(j.expires_in || 3600) - 60) * 1000 };
    return tokCache.token;
  })().finally(() => {
    tokPending = undefined;
  });
  return tokPending;
}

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

async function fetchLatestSrc(signalsUrl: string, token: string, sigDate: string, src: string): Promise<any | null> {
  const u = new URL(signalsUrl);
  u.searchParams.set("sig_date", sigDate);
  u.searchParams.set("src", src);
  const r = await fetch(u.toString(), {
    headers: { Authorization: `Bearer ${token}` },
    cache: "no-store",
    signal: AbortSignal.timeout(8000),
  });
  if (r.status === 401) tokCache = { token: null, exp: 0 };
  if (!r.ok || !r.body) throw new Error("R29 snapshot fetch failed");
  // ORDS returns the whole session. Bound the upstream bytes while streaming;
  // only the newest snapshot is included in the dashboard response.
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

export async function GET(request: NextRequest) {
  const denied = await requireApiSession(request);
  if (denied) return denied;

  const date = request.nextUrl.searchParams.get("date") || getTodayIstDate();
  if (!/^\d{4}-\d{2}-\d{2}$/.test(date)) {
    return NextResponse.json({ error: "Invalid date" }, { status: 400, headers: { "Cache-Control": "no-store" } });
  }

  const ist = currentIstParts();
  const isToday = date === ist.date;
  const isMarket = isToday && ist.weekday !== "Sat" && ist.weekday !== "Sun" && ist.hm >= "09:20" && ist.hm <= "15:35";
  const isFormingWindow = isToday && ist.weekday !== "Sat" && ist.weekday !== "Sun" && ist.hm >= "09:30" && ist.hm <= "12:35";
  const ttlMs = isFormingWindow ? 12_000 : isMarket ? 30_000 : 120_000;
  const cacheKey = `${date}|${isFormingWindow ? "live" : isMarket ? "mkt" : "hist"}`;

  try {
    const body = await surgeCache(cacheKey, ttlMs, async () => {
      const signalsUrl = process.env.PANTHER_SIGNALS_URL;
      const token = await getToken();
      if (!signalsUrl || !token) {
        throw new Error("R29 upstream unavailable");
      }
      const sigDate = date.replace(/-/g, "");
      const [confDoc, liveDoc] = await Promise.all([
        fetchLatestSrc(signalsUrl, token, sigDate, "rvol_surge"),
        isFormingWindow ? fetchLatestSrc(signalsUrl, token, sigDate, "rvol_surge_live") : Promise.resolve(null),
      ]);

      const confirmed = Array.isArray(confDoc?.confirmed) ? confDoc.confirmed : [];
      const on_deck = Array.isArray(confDoc?.on_deck) ? confDoc.on_deck : [];
      const sectors = Array.isArray(confDoc?.sectors) ? confDoc.sectors : [];
      const liveTs = Number(liveDoc?.ts || 0);
      const confTs = Number(confDoc?.ts || 0);
      // Only show forming bars if liveDoc is fresh (< 90s old) and newer than last 5m confirmation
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
      });
    });

    return new NextResponse(body, {
      headers: { "Content-Type": "application/json", "Cache-Control": `private, max-age=${Math.floor(ttlMs / 1000)}` },
    });
  } catch {
    return NextResponse.json(
      { date, error: "Unable to load R29 snapshots" },
      { status: 502, headers: { "Cache-Control": "no-store" } },
    );
  }
}
