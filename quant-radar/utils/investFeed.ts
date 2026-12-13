import { gunzipSync } from "node:zlib";
import { getSharedOrdsToken, invalidateSharedOrdsToken } from "@/utils/aurumFeed";
import { resultCache } from "@/utils/resultCache";

const MAX_BYTES = 1024 * 1024;
const INVEST_CACHE_TTL_MS = 300_000; // 5 minutes (EOD scanner, near-zero Vercel cost)

const snapCache = resultCache<string>({
  maxEntries: 6,
  maxBytes: 4 * 1024 * 1024,
  size: (s) => Buffer.byteLength(s),
});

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

export async function fetchLatestInvestSnapshot(): Promise<Record<string, unknown> | null> {
  const endpoint = process.env.PANTHER_SIGNALS_URL;
  if (!endpoint) throw new Error("ORDS endpoint unavailable");

  let token = await getSharedOrdsToken();
  let retriedAuth = false;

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
    url.searchParams.set("src", "invest_committee");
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

    const reader = res.body.getReader();
    const chunks: Uint8Array[] = [];
    let bytes = 0;
    try {
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        bytes += value.byteLength;
        if (bytes > MAX_BYTES) {
          await reader.cancel();
          throw new Error("Invest Committee payload exceeded byte limit");
        }
        chunks.push(value);
      }
    } finally {
      reader.releaseLock();
    }

    const bodyText = Buffer.concat(chunks, bytes).toString("utf-8");
    const parsed = JSON.parse(bodyText);
    const items: Record<string, unknown>[] = Array.isArray(parsed)
      ? parsed
      : Array.isArray(parsed?.items)
        ? parsed.items
        : [];

    let latest: Record<string, unknown> | null = null;
    let bestTs = -1;
    for (const rawRow of items) {
      let row: Record<string, unknown> = rawRow;
      if (rawRow && typeof rawRow === "object" && "doc" in rawRow) {
        const d = rawRow.doc;
        if (typeof d === "string") {
          try {
            row = JSON.parse(d) as Record<string, unknown>;
          } catch {
            continue;
          }
        } else if (d && typeof d === "object") {
          row = d as Record<string, unknown>;
        }
      }
      const ts = Number(row?.ts ?? 0);
      if (row?.payload_gz_b64 && ts >= bestTs) {
        bestTs = ts;
        latest = row;
      }
    }
    if (!latest?.payload_gz_b64) continue;

    const jsonText = gunzipSync(Buffer.from(String(latest.payload_gz_b64), "base64")).toString("utf-8");
    lastSuccessSigDate = sigDate;
    return JSON.parse(jsonText) as Record<string, unknown>;
  }

  return null;
}

let lastFreshAt = 0;
let lastFreshJson = "";
let inflightFresh: Promise<string> | null = null;
const FRESH_COOLDOWN_MS = 5_000;

export async function getInvestSnapshotCached(forceFresh = false): Promise<Record<string, unknown> | null> {
  if (forceFresh) {
    const now = Date.now();
    if (lastFreshJson && now - lastFreshAt < FRESH_COOLDOWN_MS) {
      try {
        return JSON.parse(lastFreshJson) as Record<string, unknown>;
      } catch {
        // fall through
      }
    }
    if (!inflightFresh) {
      inflightFresh = (async () => {
        const fresh = await fetchLatestInvestSnapshot();
        const s = fresh ? JSON.stringify(fresh) : "";
        if (s) {
          lastFreshJson = s;
          lastFreshAt = Date.now();
        }
        return s;
      })().finally(() => {
        inflightFresh = null;
      });
    }
    const rawFresh = await inflightFresh;
    if (!rawFresh) return null;
    try {
      return JSON.parse(rawFresh) as Record<string, unknown>;
    } catch {
      return null;
    }
  }

  const raw = await snapCache("invest_latest", INVEST_CACHE_TTL_MS, async () => {
    if (lastFreshJson && Date.now() - lastFreshAt < INVEST_CACHE_TTL_MS) {
      return lastFreshJson;
    }
    const fresh = await fetchLatestInvestSnapshot();
    const s = fresh ? JSON.stringify(fresh) : "";
    if (s) {
      lastFreshJson = s;
      lastFreshAt = Date.now();
    }
    return s;
  });
  if (!raw) return null;
  if (lastFreshAt > 0 && lastFreshJson && lastFreshJson !== raw && Date.now() - lastFreshAt < INVEST_CACHE_TTL_MS) {
    try {
      return JSON.parse(lastFreshJson) as Record<string, unknown>;
    } catch {
      // fall through
    }
  }
  try {
    return JSON.parse(raw) as Record<string, unknown>;
  } catch {
    return null;
  }
}
