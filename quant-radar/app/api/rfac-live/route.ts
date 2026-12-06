import { NextRequest, NextResponse } from "next/server";
import { requireApiSession } from "@/utils/auth";
import { getTodayIstDate } from "@/utils/backend";
import { resultCache } from "@/utils/resultCache";

export const dynamic = "force-dynamic";

let tokCache: { token: string | null; exp: number } = { token: null, exp: 0 };
let tokPending: Promise<string | null> | undefined;
const liveCache = resultCache<string>({
  maxEntries: 8,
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
    second: "2-digit",
    hourCycle: "h23",
  });
  const p = Object.fromEntries(fmt.formatToParts(new Date(now)).map((x) => [x.type, x.value]));
  return {
    date: `${p.year}-${p.month}-${p.day}`,
    weekday: p.weekday,
    hh: Number(p.hour),
    mm: Number(p.minute),
    ss: Number(p.second),
    hm: `${p.hour}:${p.minute}`,
  };
}

function bucketStr(hh: number, mm: number): string {
  const total = Math.max(9 * 60 + 20, hh * 60 + Math.floor(mm / 5) * 5);
  const h = Math.floor(total / 60);
  const m = total % 60;
  return `${String(h).padStart(2, "0")}${String(m).padStart(2, "0")}`;
}

async function fetchBucket(signalsUrl: string, token: string, sigDate: string, bucket: string): Promise<any | null> {
  const u = new URL(signalsUrl);
  u.searchParams.set("sig_date", sigDate);
  u.searchParams.set("src", `rfac_live_${bucket}`);
  const r = await fetch(u.toString(), {
    headers: { Authorization: `Bearer ${token}` },
    cache: "no-store",
    signal: AbortSignal.timeout(8000),
  });
  if (r.status === 401) tokCache = { token: null, exp: 0 };
  if (!r.ok) return null;
  const text = await r.text();
  if (text.length > 512 * 1024) return null;
  const parsed = JSON.parse(text);
  const items = Array.isArray(parsed?.items) ? parsed.items : [];
  let best: any = null;
  for (const it of items) {
    let doc = it;
    if (typeof it?.doc === "string") {
      try {
        doc = JSON.parse(it.doc);
      } catch {
        continue;
      }
    }
    if (!doc || !Array.isArray(doc.rows)) continue;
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
  // Historical dates, weekends, or outside market hours: zero ORDS calls
  if (date !== ist.date || ist.weekday === "Sat" || ist.weekday === "Sun" || ist.hm < "09:20" || ist.hm > "15:35") {
    return NextResponse.json(
      { date, live: null },
      { headers: { "Cache-Control": "private, max-age=60" } },
    );
  }

  const cacheKey = `${date}|${ist.hm}`;
  try {
    const body = await liveCache(cacheKey, 25_000, async () => {
      const signalsUrl = process.env.PANTHER_SIGNALS_URL;
      const token = await getToken();
      if (!signalsUrl || !token) return JSON.stringify({ date, live: null });

      const sigDate = date.replace(/-/g, "");
      const curBkt = bucketStr(ist.hh, ist.mm);
      let doc = await fetchBucket(signalsUrl, token, sigDate, curBkt);
      if (!doc && ist.mm % 5 === 0) {
        const prevMins = ist.hh * 60 + ist.mm - 5;
        if (prevMins >= 9 * 60 + 20) {
          const prevBkt = bucketStr(Math.floor(prevMins / 60), prevMins % 60);
          doc = await fetchBucket(signalsUrl, token, sigDate, prevBkt);
        }
      }
      return JSON.stringify({ date, live: doc });
    });
    return new NextResponse(body, {
      headers: { "Content-Type": "application/json", "Cache-Control": "private, max-age=25" },
    });
  } catch {
    return NextResponse.json({ date, live: null }, { headers: { "Cache-Control": "no-store" } });
  }
}
