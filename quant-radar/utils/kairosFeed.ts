import { getSharedOrdsToken, invalidateSharedOrdsToken } from "@/utils/aurumFeed";
import { getTodayIstDate, normalizePantherSignals } from "@/utils/backend";
import { compactKairosEvents, type KairosEngine, type KairosEvent } from "@/utils/kairos";
import { resultCache } from "@/utils/resultCache";

const MAX_BYTES = 2 * 1024 * 1024;

export type KairosDirectResult = {
  events: KairosEvent[];
  asOf: number;
  error: string | null;
};

const kairosCache = resultCache<KairosDirectResult>({
  maxEntries: 24,
  maxBytes: 8 * 1024 * 1024,
  size: (v) => Buffer.byteLength(JSON.stringify(v)),
});

/** Direct server-side loader for /kairos (eliminates fetchInternalApi HTTP loopback). */
export async function getKairosEventsDirect(dateStr: string, engine: KairosEngine): Promise<KairosDirectResult> {
  const historical = dateStr < getTodayIstDate();
  const ttl = historical ? 3_600_000 : 12_000;
  const sourcesQuery = engine === "manual" ? "kairos_h29,kairos_r29" : engine;
  const cacheKey = `${dateStr}|${engine}`;

  try {
    return await kairosCache(cacheKey, ttl, async () => {
      const endpoint = process.env.PANTHER_SIGNALS_URL;
      if (!endpoint) throw new Error("ORDS endpoint unavailable");

      let token = await getSharedOrdsToken();
      const url = new URL(endpoint);
      url.searchParams.set("sig_date", dateStr.replace(/-/g, ""));
      url.searchParams.set("src", sourcesQuery);

      let res = await fetch(url, {
        headers: { Authorization: `Bearer ${token}` },
        cache: "no-store",
        signal: AbortSignal.timeout(12_000),
      });
      if (res.status === 401) {
        invalidateSharedOrdsToken();
        token = await getSharedOrdsToken();
        res = await fetch(url, {
          headers: { Authorization: `Bearer ${token}` },
          cache: "no-store",
          signal: AbortSignal.timeout(12_000),
        });
      }
      if (!res.ok || !res.body) throw new Error(`Kairos upstream failed: ${res.status}`);

      const reader = res.body.getReader();
      const chunks: Uint8Array[] = [];
      let bytes = 0;
      try {
        for (;;) {
          const { done, value } = await reader.read();
          if (done) break;
          bytes += value.byteLength;
          if (bytes > MAX_BYTES) throw new Error("Kairos feed size exceeded");
          chunks.push(value);
        }
      } finally {
        await reader.cancel().catch(() => {});
        reader.releaseLock();
      }

      const parsed = JSON.parse(Buffer.concat(chunks).toString("utf8"));
      const items = Array.isArray(parsed?.items) ? parsed.items : [];
      const wanted = new Set(sourcesQuery.split(","));
      const docs = items
        .map((it: { doc?: unknown }) => {
          if (typeof it?.doc === "string") {
            try {
              return JSON.parse(it.doc);
            } catch {
              return null;
            }
          }
          return it?.doc ?? it;
        })
        .filter((d: Record<string, unknown> | null): d is Record<string, unknown> => Boolean(d && wanted.has(String(d.source ?? ""))));

      const normalized = normalizePantherSignals(docs) as unknown as KairosEvent[];
      return {
        events: compactKairosEvents(normalized, engine),
        asOf: Date.now(),
        error: null,
      };
    });
  } catch (err) {
    console.error("Error fetching KAIROS events directly:", err);
    return {
      events: [],
      asOf: Date.now(),
      error: "Unable to refresh this session. Previously received trades remain visible.",
    };
  }
}
