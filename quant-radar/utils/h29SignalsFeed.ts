import { getSharedOrdsToken, invalidateSharedOrdsToken } from "@/utils/aurumFeed";
import { getTodayIstDate } from "@/utils/backend";
import { resultCache } from "@/utils/resultCache";
import type { H29SignalRow } from "@/app/h29-signals/H29SignalsClient";

const MAX_BYTES = 2 * 1024 * 1024;

export type H29SignalsSnapshot = {
  rows: H29SignalRow[];
  lastCut: string;
  vixChg: number | null;
  asOf: number;
  error: string | null;
};

const h29Cache = resultCache<H29SignalsSnapshot>({
  maxEntries: 12,
  maxBytes: 4 * 1024 * 1024,
  size: (v) => Buffer.byteLength(JSON.stringify(v)),
});

/** Direct server-side loader for H29 Signals (no internal HTTP loopback). */
export async function getLiveH29SignalsDirect(dateStr: string): Promise<H29SignalsSnapshot> {
  const historical = dateStr < getTodayIstDate();
  const ttl = historical ? 3_600_000 : 30_000;

  try {
    return await h29Cache(dateStr, ttl, async () => {
      const endpoint = process.env.PANTHER_SIGNALS_URL;
      if (!endpoint) throw new Error("ORDS endpoint unavailable");

      const token = await getSharedOrdsToken();
      const url = new URL(endpoint);
      url.searchParams.set("sig_date", dateStr.replace(/-/g, ""));
      url.searchParams.set("src", "h29_signals");

      const res = await fetch(url, {
        headers: { Authorization: `Bearer ${token}` },
        cache: "no-store",
        signal: AbortSignal.timeout(10_000),
      });
      if (res.status === 401) invalidateSharedOrdsToken();
      if (!res.ok || !res.body) throw new Error(`H29 signals upstream failed: ${res.status}`);

      const reader = res.body.getReader();
      const chunks: Uint8Array[] = [];
      let bytes = 0;
      try {
        for (;;) {
          const { done, value } = await reader.read();
          if (done) break;
          bytes += value.byteLength;
          if (bytes > MAX_BYTES) throw new Error("H29 signals payload too large");
          chunks.push(value);
        }
      } finally {
        await reader.cancel().catch(() => {});
        reader.releaseLock();
      }

      const parsed = JSON.parse(Buffer.concat(chunks).toString("utf8"));
      const items = Array.isArray(parsed?.items) ? parsed.items : [];
      const snaps = items
        .map((it: { doc?: unknown }) => (typeof it?.doc === "string" ? JSON.parse(it.doc) : it?.doc ?? it))
        .filter((d: Record<string, unknown>) => d && (d.source === "h29_signals" || d.cap === "H29_SIGNALS"))
        .sort((a: Record<string, unknown>, b: Record<string, unknown>) => Number(b.ts ?? 0) - Number(a.ts ?? 0));

      const latest = snaps[0] as Record<string, unknown> | undefined;
      const rows = Array.isArray(latest?.rows) ? (latest.rows as H29SignalRow[]) : [];
      return {
        rows,
        lastCut: typeof latest?.cut === "string" ? latest.cut : "",
        vixChg: typeof latest?.vix_chg_open === "number" ? latest.vix_chg_open : null,
        asOf: Date.now(),
        error: null,
      };
    });
  } catch (err) {
    console.error("Error fetching H29 signals directly:", err);
    return {
      rows: [],
      lastCut: "",
      vixChg: null,
      asOf: Date.now(),
      error: "Unable to refresh live H29 signals. Previously loaded signals remain visible.",
    };
  }
}

