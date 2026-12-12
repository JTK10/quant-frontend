import { gunzipSync } from "node:zlib";
import { getSharedOrdsToken, invalidateSharedOrdsToken } from "@/utils/aurumFeed";
import { resultCache } from "@/utils/resultCache";

const MAX_BYTES = 1024 * 1024;
const SWING_CACHE_TTL_MS = 240_000; // 4 minutes (aligned with 5-min live refresh)

const snapCache = resultCache<string>({
  maxEntries: 8,
  maxBytes: 4 * 1024 * 1024,
  size: (s) => Buffer.byteLength(s),
});

// Remember the most recent session date that returned a valid H29 Swing snapshot
// so we avoid sequentially probing up to 6 dates on weekends/holidays/mornings.
let lastSuccessSigDate: string | null = null;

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

export async function fetchLatestH29Swing(): Promise<Record<string, unknown> | null> {
  const endpoint = process.env.PANTHER_SIGNALS_URL;
  if (!endpoint) throw new Error("ORDS endpoint unavailable");

  let token = await getSharedOrdsToken();
  let retriedAuth = false;
  let sawOk = false;

  const todaySig = istDateShift(0);
  const candidates: string[] = [todaySig];
  if (lastSuccessSigDate && lastSuccessSigDate !== todaySig) {
    candidates.push(lastSuccessSigDate);
  }
  for (let back = 1; back < 6; back++) {
    const d = istDateShift(back);
    if (!candidates.includes(d)) candidates.push(d);
  }

  for (let idx = 0; idx < candidates.length; idx++) {
    const sigDate = candidates[idx];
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
      idx -= 1;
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
    lastSuccessSigDate = sigDate;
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

export async function getH29SwingPayloadJson(forceFresh = false): Promise<string | null> {
  const loader = async () => {
    const snap = await fetchLatestH29Swing();
    if (!snap) return null;
    return JSON.stringify({ available: true, ...snap });
  };
  if (forceFresh) return await loader();
  return await snapCache("latest", SWING_CACHE_TTL_MS, async () => {
    const hit = await loader();
    if (!hit) throw new Error("H29_SWING_EMPTY");
    return hit;
  }).catch((err) => {
    if (err instanceof Error && err.message === "H29_SWING_EMPTY") return null;
    throw err;
  });
}
