import { NextRequest, NextResponse } from "next/server";
import { gunzipSync } from "node:zlib";
import { requireApiSession } from "@/utils/auth";
import { getSharedOrdsToken, invalidateSharedOrdsToken } from "@/utils/aurumFeed";
import { resultCache } from "@/utils/resultCache";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";
export const maxDuration = 20;

const MAX_BYTES = 1024 * 1024;
const snapCache = resultCache<string>({ maxEntries: 8, maxBytes: 4 * 1024 * 1024, size: (s) => Buffer.byteLength(s) });
const noStore = { "Cache-Control": "private, no-store" };

function istDateShift(daysBack: number): string {
  const d = new Date(Date.now() - daysBack * 86400_000);
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Kolkata",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).formatToParts(d);
  const y = parts.find((p) => p.type === "year")?.value ?? "2026";
  const m = parts.find((p) => p.type === "month")?.value ?? "01";
  const day = parts.find((p) => p.type === "day")?.value ?? "01";
  return `${y}${m}${day}`;
}

async function fetchLatestH29Swing(): Promise<Record<string, unknown> | null> {
  const endpoint = process.env.PANTHER_SIGNALS_URL;
  if (!endpoint) throw new Error("ORDS endpoint unavailable");

  let token = await getSharedOrdsToken();
  let retriedAuth = false;
  let sawOk = false;

  // Check today and walk back up to 5 days (handles weekends, holidays, pre-09:16 IST)
  for (let back = 0; back < 6; back++) {
    const sigDate = istDateShift(back);
    const url = new URL(endpoint);
    url.searchParams.set("src", "h29_swing");
    url.searchParams.set("sig_date", sigDate);

    const res = await fetch(url, {
      headers: { Authorization: `Bearer ${token}` },
      cache: "no-store",
      signal: AbortSignal.timeout(8000),
      redirect: "error",
    });
    if (res.status === 401 && !retriedAuth) {
      invalidateSharedOrdsToken();
      token = await getSharedOrdsToken();
      retriedAuth = true;
      back -= 1;
      continue;
    }
    if (res.status === 401) invalidateSharedOrdsToken();
    if (!res.ok || !res.body) continue;
    sawOk = true;

    const reader = res.body.getReader();
    const chunks: Uint8Array[] = [];
    let bytes = 0;
    try {
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        bytes += value.byteLength;
        if (bytes > MAX_BYTES) throw new Error("H29 Swing payload too large");
        chunks.push(value);
      }
    } finally {
      await reader.cancel().catch(() => {});
      reader.releaseLock();
    }

    const body = JSON.parse(Buffer.concat(chunks).toString("utf8"));
    const items = Array.isArray(body?.items) ? body.items : [];
    if (!items.length) continue;

    const docs = items
      .map((item: { doc?: unknown }) => (typeof item?.doc === "string" ? JSON.parse(item.doc) : item?.doc ?? item))
      .filter((d: Record<string, unknown>) => d && d.source === "h29_swing" && d.kind === "SNAPSHOT")
      .sort((a: Record<string, unknown>, b: Record<string, unknown>) => Number(b.ts ?? 0) - Number(a.ts ?? 0));

    if (!docs.length) continue;
    const latest = docs[0];
    if (latest.encoding === "gzip+base64" && typeof latest.payload === "string") {
      const raw = gunzipSync(Buffer.from(latest.payload, "base64"), { maxOutputLength: 1024 * 1024 }).toString("utf8");
      return JSON.parse(raw);
    }
    return latest;
  }
  if (!sawOk) throw new Error("H29 Swing ORDS upstream failed");
  return null;
}

export async function GET(req: NextRequest) {
  const denied = await requireApiSession(req);
  if (denied) return denied;

  const forceFresh = req.nextUrl.searchParams.get("fresh") === "1";
  try {
    const loader = async () => {
      const snap = await fetchLatestH29Swing();
      if (!snap) return null;
      return JSON.stringify({ available: true, ...snap });
    };
    const cached = forceFresh
      ? await loader()
      : await snapCache("latest", 45_000, async () => {
          const hit = await loader();
          if (!hit) throw new Error("H29_SWING_EMPTY");
          return hit;
        }).catch((err) => {
          if (err instanceof Error && err.message === "H29_SWING_EMPTY") return null;
          throw err;
        });
    if (!cached) {
      return NextResponse.json({ available: false, brand: "H29 SWING TRADE" }, { status: 200, headers: noStore });
    }
    return new NextResponse(cached, {
      status: 200,
      headers: {
        "Content-Type": "application/json",
        "Cache-Control": forceFresh ? "private, no-store" : "private, max-age=45",
      },
    });
  } catch (err) {
    console.error("H29 Swing GET error:", err);
    return NextResponse.json({ error: "H29 Swing Trade feed unavailable" }, { status: 503, headers: noStore });
  }
}
