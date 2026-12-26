import { getSharedOrdsToken, invalidateSharedOrdsToken } from "@/utils/aurumFeed";
import { getTodayIstDate } from "@/utils/backend";
import { resultCache } from "@/utils/resultCache";

export interface KairosNeoTracker {
  name: string;
  status: "OPEN" | "CLOSED";
  entry_bar_hm: string;
  last_eval_hm: string;
  bars_held: number;
  armed_above_ema: boolean;
  sl_streak: number;
  peak_bid: number;
  peak_pct: number;
  last_opt_bid: number;
  last_opt_ret_pct: number;
  exit_hm?: string;
  exit_bid?: number;
  exit_ask?: number | null;
  exit_spread_pct?: number | null;
  exit_reason?: string;
  charges_inr?: number;
  gross_inr?: number;
  net_inr?: number;
  net_pct?: number;
}

export interface KairosNeoPosition {
  id: string;
  neo_id?: string;
  date: string;
  sig_hm?: string;
  entry_hm: string;
  sym: string;
  side: "BULL" | "BEAR";
  leg: "CE" | "PE";
  trading_symbol: string;
  instrument_key: string;
  expiry: string;
  dte: number;
  strike: number;
  lot_size: number;
  entry_spot: number;
  entry_bid: number;
  entry_ask: number;
  entry_fill: number;
  entry_spread_pct: number;
  cap_inr: number;
  warnings: string[];
  in_trade_mae_pct: number;
  in_trade_mfe_pct: number;
  eod_mae_pct: number;
  eod_mfe_pct: number;
  primary: KairosNeoTracker;
  shadow_a: KairosNeoTracker;
  shadow_b: KairosNeoTracker;
  shadow_c: KairosNeoTracker;
}

export interface KairosNeoSkipped {
  id: string;
  hm: string;
  sym: string;
  contract?: string;
  dte?: number;
  reason: string;
}

export interface KairosNeoPayload {
  date: string;
  cut: string;
  ts: number;
  version: string;
  is_live_session: boolean;
  summary: {
    total: number;
    open: number;
    closed: number;
    skipped: number;
    wins: number;
    net_inr: number;
    circuit_breaker?: boolean;
    circuit_reason?: string | null;
  };
  positions: KairosNeoPosition[];
  skipped: KairosNeoSkipped[];
  source: "ords" | "empty";
  error: string | null;
}

const cache = resultCache<KairosNeoPayload>({
  maxEntries: 20,
  maxBytes: 4 * 1024 * 1024,
  size: (p) => Buffer.byteLength(JSON.stringify(p)),
});

function isLiveIstNow(dateStr: string): boolean {
  const today = getTodayIstDate();
  if (dateStr !== today) return false;
  const fmt = new Intl.DateTimeFormat("en-GB", {
    timeZone: "Asia/Kolkata",
    weekday: "short",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  });
  const p = Object.fromEntries(fmt.formatToParts(new Date()).map((x) => [x.type, x.value]));
  if (p.weekday === "Sat" || p.weekday === "Sun") return false;
  const mins = Number(p.hour) * 60 + Number(p.minute);
  return mins >= 9 * 60 + 15 && mins <= 15 * 60 + 35;
}

export async function getKairosNeoPayload(dateStr: string): Promise<KairosNeoPayload> {
  const isLive = isLiveIstNow(dateStr);
  const ttl = dateStr < getTodayIstDate() ? 600_000 : isLive ? 10_000 : 30_000;

  try {
    return await cache(dateStr, ttl, async () => {
      const endpoint = process.env.PANTHER_SIGNALS_URL;
      if (!endpoint) {
        return {
          date: dateStr,
          cut: "—",
          ts: 0,
          version: "kairos-neo-v2-paper",
          is_live_session: isLive,
          summary: { total: 0, open: 0, closed: 0, skipped: 0, wins: 0, net_inr: 0 },
          positions: [],
          skipped: [],
          source: "empty",
          error: null,
        };
      }

      let token = await getSharedOrdsToken();
      const url = new URL(endpoint);
      url.searchParams.set("sig_date", dateStr.replace(/-/g, ""));
      url.searchParams.set("src", "kairos_neo");

      let res = await fetch(url, {
        headers: { Authorization: `Bearer ${token}` },
        cache: "no-store",
        signal: AbortSignal.timeout(10_000),
      });
      if (res.status === 401) {
        invalidateSharedOrdsToken();
        token = await getSharedOrdsToken();
        res = await fetch(url, {
          headers: { Authorization: `Bearer ${token}` },
          cache: "no-store",
          signal: AbortSignal.timeout(10_000),
        });
      }
      if (!res.ok) throw new Error(`Kairos-Neo ORDS failed: ${res.status}`);

      const parsed = await res.json();
      const items = Array.isArray(parsed?.items) ? parsed.items : [];
      let best: Record<string, any> | null = null;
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
        if (String(doc.source || "") !== "kairos_neo") continue;
        if (!best || Number(doc.ts || 0) >= Number(best.ts || 0)) best = doc;
      }

      if (!best) {
        return {
          date: dateStr,
          cut: "—",
          ts: 0,
          version: "kairos-neo-v2-paper",
          is_live_session: isLive,
          summary: { total: 0, open: 0, closed: 0, skipped: 0, wins: 0, net_inr: 0 },
          positions: [],
          skipped: [],
          source: "empty",
          error: null,
        };
      }

      const positions = Array.isArray(best.positions) ? (best.positions as KairosNeoPosition[]) : [];
      const skipped = Array.isArray(best.skipped) ? (best.skipped as KairosNeoSkipped[]) : [];
      const s = best.summary || {};
      return {
        date: String(best.date || dateStr),
        cut: String(best.cut || "—"),
        ts: Number(best.ts || 0),
        version: String(best.version || "kairos-neo-v2-paper"),
        is_live_session: isLive,
        summary: {
          total: Number(s.total ?? positions.length),
          open: Number(s.open ?? positions.filter((p) => p.primary?.status === "OPEN").length),
          closed: Number(s.closed ?? positions.filter((p) => p.primary?.status === "CLOSED").length),
          skipped: Number(s.skipped ?? skipped.length),
          wins: Number(s.wins ?? 0),
          net_inr: Number(s.net_inr ?? 0),
          circuit_breaker: Boolean(s.circuit_breaker ?? false),
          circuit_reason: s.circuit_reason ? String(s.circuit_reason) : null,
        },
        positions,
        skipped,
        source: "ords",
        error: null,
      };
    });
  } catch (err) {
    console.error("Error fetching Kairos-Neo payload:", err);
    return {
      date: dateStr,
      cut: "—",
      ts: 0,
      version: "kairos-neo-v1-paper",
      is_live_session: isLive,
      summary: { total: 0, open: 0, closed: 0, skipped: 0, wins: 0, net_inr: 0 },
      positions: [],
      skipped: [],
      source: "empty",
      error: "Unable to refresh Kairos-Neo feed.",
    };
  }
}
