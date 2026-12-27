"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Download, ExternalLink, Plus, RefreshCw, Check } from "lucide-react";
import { buildTradingChartsUrl } from "@/utils/backend";
import {
  addChartWatchlistSymbol,
  CHART_WATCHLIST_STORAGE_KEY,
  CHART_WATCHLIST_UPDATED_EVENT,
  readChartWatchlist,
} from "@/utils/chartWatchlist";
import { sessionPollingDelay } from "@/utils/sessionPolling";
import { NavigationToggle } from "@/app/intraday-boost/tape-shell";
import type { NeoCarbonDayPayload } from "@/utils/neoCarbonFeed";

type SideFilter = "ALL" | "BULL" | "BEAR";
type WindowFilter = "ALL" | "PEAK";

function fmtPct(v: number | null | undefined, sign = true, nd = 2): string {
  if (typeof v !== "number" || !Number.isFinite(v)) return "—";
  return `${sign && v > 0 ? "+" : ""}${v.toFixed(nd)}%`;
}

export default function NeoCarbonClient({ initial }: { initial: NeoCarbonDayPayload }) {
  const [payload, setPayload] = useState<NeoCarbonDayPayload>(initial);
  const [loading, setLoading] = useState(false);
  const [staleErr, setStaleErr] = useState<string | null>(null);
  const [side, setSide] = useState<SideFilter>("ALL");
  const [winFilter, setWinFilter] = useState<WindowFilter>("ALL");
  const [search, setSearch] = useState("");
  const [watchlist, setWatchlist] = useState<string[]>([]);
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    const sync = () => setWatchlist(readChartWatchlist());
    sync();
    const onSt = (e: StorageEvent) => {
      if (e.key === CHART_WATCHLIST_STORAGE_KEY) sync();
    };
    window.addEventListener(CHART_WATCHLIST_UPDATED_EVENT, sync);
    window.addEventListener("storage", onSt);
    return () => {
      window.removeEventListener(CHART_WATCHLIST_UPDATED_EVENT, sync);
      window.removeEventListener("storage", onSt);
    };
  }, []);

  const fetchDay = useCallback(async (targetDay: string, silent = false) => {
    abortRef.current?.abort();
    const ac = new AbortController();
    abortRef.current = ac;
    if (!silent) setLoading(true);
    try {
      const res = await fetch(`/api/neo-carbon?day=${encodeURIComponent(targetDay)}`, {
        cache: "default",
        signal: ac.signal,
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const next = (await res.json()) as NeoCarbonDayPayload;
      setPayload(next);
      setStaleErr(null);
    } catch (err) {
      if ((err as Error)?.name === "AbortError") return;
      setStaleErr(err instanceof Error ? err.message : "Refresh failed");
    } finally {
      if (!silent) setLoading(false);
    }
  }, []);

  // Mandatory session- & visibility-aware 60s polling (0 req/hr when hidden/weekend/history)
  useEffect(() => {
    if (!payload.is_live_session) return;
    let timer: ReturnType<typeof setTimeout> | null = null;
    let dead = false;

    const schedule = () => {
      if (timer) clearTimeout(timer);
      timer = null;
      if (dead || document.hidden) return;
      const delay = sessionPollingDelay(payload.day, 60_000);
      if (delay === null) return;
      timer = setTimeout(() => {
        void fetchDay(payload.day, true).finally(schedule);
      }, delay);
    };

    const onVis = () => {
      if (!document.hidden) void fetchDay(payload.day, true);
      schedule();
    };

    schedule();
    document.addEventListener("visibilitychange", onVis);
    return () => {
      dead = true;
      if (timer) clearTimeout(timer);
      abortRef.current?.abort();
      document.removeEventListener("visibilitychange", onVis);
    };
  }, [payload.day, payload.is_live_session, fetchDay]);

  const recentDays = useMemo(() => payload.days.slice(-14).reverse(), [payload.days]);

  const filteredSignals = useMemo(() => {
    const q = search.trim().toUpperCase();
    return payload.signals.filter((s) => {
      if (side !== "ALL" && s.side !== side) return false;
      if (winFilter === "PEAK" && !s.is_peak) return false;
      if (q && !s.sym.includes(q)) return false;
      return true;
    });
  }, [payload.signals, side, winFilter, search]);

  const exportCsv = () => {
    const cols = ["date", "entry_hm", "trig_hm", "sym", "side", "setup", "is_peak", "entry", "sl_px", "ats_925", "voi_925", "ats_now", "ema_atr", "breadth_pct", "mfe", "mae", "ret_pct"];
    const lines = [cols.join(",")];
    for (const s of filteredSignals) {
      lines.push(cols.map((c) => JSON.stringify((s as any)[c] ?? "")).join(","));
    }
    const blob = new Blob([lines.join("\n")], { type: "text/csv;charset=utf-8;" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `neo-carbon-${payload.day}.csv`;
    a.click();
    URL.revokeObjectURL(a.href);
  };

  return (
    <div style={{ minHeight: "100vh", background: "#070b14", color: "#e2e8f0", padding: "14px 18px 40px", fontFamily: "Inter, system-ui, sans-serif" }}>
      <div style={{ maxWidth: 1580, margin: "0 auto" }}>
        {/* Header */}
        <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", justifyContent: "space-between", gap: 12, marginBottom: 12 }}>
          <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
            <NavigationToggle />
            <div>
              <div style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 18, fontWeight: 800 }}>
                <span>Neo Carbon</span>
                <span style={{ background: "linear-gradient(90deg,#10b981,#38bdf8)", color: "#041019", fontSize: 10, fontWeight: 800, padding: "2px 8px", borderRadius: 999 }}>
                  09:25 FLOW PULLBACK · ATS 60–250%
                </span>
              </div>
              <div style={{ fontSize: 12, color: "#8b9bb4", marginTop: 2 }}>
                Arms Top-5 Boost 2 movers at 09:25 (VOI ≥ 6%, ATS &gt; 0) &rarr; BULL EMA9 Wick-Break / BEAR VWAP OI-Flip · Peak Window 09:45–10:30
              </div>
            </div>
          </div>

          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <span style={{ fontSize: 11.5, color: "#94a3b8", fontFamily: "ui-monospace, monospace" }}>
              {payload.day} · Cut {payload.cut} · {payload.source.toUpperCase()}
            </span>
            <button
              type="button"
              onClick={() => void fetchDay(payload.day, false)}
              disabled={loading}
              style={{ display: "inline-flex", alignItems: "center", gap: 5, background: "#121b2f", color: "#e2e8f0", border: "1px solid #1e2a45", borderRadius: 7, padding: "5px 10px", cursor: "pointer", fontSize: 12, fontWeight: 600 }}
            >
              <RefreshCw size={13} className={loading ? "animate-spin" : ""} /> Refresh
            </button>
            <button
              type="button"
              onClick={exportCsv}
              style={{ display: "inline-flex", alignItems: "center", gap: 5, background: "#121b2f", color: "#38bdf8", border: "1px solid #1e2a45", borderRadius: 7, padding: "5px 10px", cursor: "pointer", fontSize: 12, fontWeight: 600 }}
            >
              <Download size={13} /> CSV
            </button>
          </div>
        </div>

        {staleErr && (
          <div style={{ background: "rgba(239,68,68,.14)", border: "1px solid rgba(239,68,68,.4)", color: "#fca5a5", borderRadius: 8, padding: "7px 12px", marginBottom: 10, fontSize: 12 }}>
            Showing cached snapshot — refresh error: {staleErr}
          </div>
        )}

        {/* Date Picker Pills */}
        <div style={{ display: "flex", flexWrap: "wrap", gap: 6, marginBottom: 12 }}>
          {recentDays.map((d) => (
            <button
              key={d}
              type="button"
              onClick={() => void fetchDay(d, false)}
              style={{
                background: d === payload.day ? "#065f46" : "#0d1424",
                color: d === payload.day ? "#ecfdf5" : "#94a3b8",
                border: `1px solid ${d === payload.day ? "#10b981" : "#1e2a45"}`,
                borderRadius: 7, padding: "4px 9px", cursor: "pointer", fontSize: 12, fontWeight: 600,
              }}
            >
              {d.slice(5)}
            </button>
          ))}
        </div>

        {/* Summary KPI Strip */}
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(145px, 1fr))", gap: 8, marginBottom: 12 }}>
          {[
            { l: "Armed at 09:25", v: `${payload.summary.armed} / 5`, c: "#38bdf8" },
            { l: "Pullback Signals", v: `${payload.summary.total} (${payload.summary.bulls}B / ${payload.summary.bears}S)`, c: "#f8fafc" },
            { l: "Peak (09:45–10:30)", v: `${payload.summary.peak}`, c: "#fbbf24" },
            { l: "Bull Breadth", v: `${payload.summary.bull_breadth.toFixed(1)}%`, c: payload.summary.bull_breadth >= 45 ? "#4ade80" : "#f87171" },
            { l: "Bear Breadth", v: `${payload.summary.bear_breadth.toFixed(1)}%`, c: payload.summary.bear_breadth >= 55 && payload.summary.bear_breadth <= 95 ? "#4ade80" : "#94a3b8" },
          ].map((k) => (
            <div key={k.l} style={{ background: "#0d1424", border: "1px solid #1e2a45", borderRadius: 9, padding: "9px 12px" }}>
              <div style={{ fontSize: 10.5, color: "#8b9bb4", textTransform: "uppercase", letterSpacing: ".04em" }}>{k.l}</div>
              <div style={{ fontSize: 16, fontWeight: 800, color: k.c, marginTop: 3, fontFamily: "ui-monospace, monospace" }}>{k.v}</div>
            </div>
          ))}
        </div>

        {/* 09:25 Armed Watchlist Strip */}
        <div style={{ background: "#0d1424", border: "1px solid #1e2a45", borderRadius: 10, padding: "10px 14px", marginBottom: 12 }}>
          <div style={{ fontSize: 11.5, fontWeight: 700, color: "#38bdf8", textTransform: "uppercase", letterSpacing: ".05em", marginBottom: 8 }}>
            09:25 Armed Watchlist (Top-5 by ATS% · VOI ≥ 6%)
          </div>
          {payload.armed.length === 0 ? (
            <div style={{ fontSize: 12, color: "#64748b" }}>Awaiting 09:25 cut (09:30:00 IST) or no qualifying armed stocks for {payload.day}.</div>
          ) : (
            <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(230px, 1fr))", gap: 8 }}>
              {payload.armed.map((a) => {
                const stColor = a.status === "TRIGGERED" ? "#34d399" : a.status === "DISARMED" ? "#f87171" : "#fbbf24";
                return (
                  <div key={`${a.sym}-${a.side}`} style={{ background: "#121b2f", border: "1px solid #1e2a45", borderRadius: 8, padding: "8px 10px", display: "flex", flexDirection: "column", gap: 4 }}>
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                      <a href={buildTradingChartsUrl(a.sym)} target="_blank" rel="noopener noreferrer" style={{ color: "#f8fafc", fontWeight: 800, textDecoration: "none", fontSize: 13 }}>
                        #{a.rk} {a.sym} <span style={{ fontSize: 10.5, color: a.side === "BULL" ? "#4ade80" : "#f87171" }}>{a.side}</span>
                      </a>
                      <span style={{ fontSize: 10, fontWeight: 800, color: stColor, border: `1px solid ${stColor}55`, padding: "1px 6px", borderRadius: 999 }}>
                        {a.status} {a.status !== "WATCHING" ? a.status_hm : ""}
                      </span>
                    </div>
                    <div style={{ display: "flex", justifyContent: "space-between", fontSize: 11.5, color: "#94a3b8", fontFamily: "ui-monospace, monospace" }}>
                      <span>ATS <b style={{ color: "#4ade80" }}>+{a.ats_925.toFixed(1)}%</b></span>
                      <span>VOI <b style={{ color: "#fbbf24" }}>{a.voi_925.toFixed(1)}%</b></span>
                      <span>₹{a.c_925.toFixed(1)}</span>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>

        {/* Filters */}
        <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 8, background: "#0d1424", border: "1px solid #1e2a45", borderRadius: 10, padding: "8px 12px", marginBottom: 12 }}>
          <div style={{ display: "flex", gap: 4 }}>
            {(["ALL", "PEAK"] as WindowFilter[]).map((w) => (
              <button
                key={w}
                type="button"
                onClick={() => setWinFilter(w)}
                style={{
                  background: winFilter === w ? "#b45309" : "#121b2f",
                  color: winFilter === w ? "#fff" : "#94a3b8",
                  border: "1px solid #1e2a45", borderRadius: 6, padding: "4px 9px", cursor: "pointer", fontSize: 12, fontWeight: 700,
                }}
              >
                {w === "ALL" ? `All Morning (${payload.signals.length})` : `Peak 09:45–10:30 (${payload.summary.peak})`}
              </button>
            ))}
          </div>
          <div style={{ display: "flex", gap: 4 }}>
            {(["ALL", "BULL", "BEAR"] as SideFilter[]).map((sf) => (
              <button
                key={sf}
                type="button"
                onClick={() => setSide(sf)}
                style={{
                  background: side === sf ? "#1d4ed8" : "#121b2f",
                  color: side === sf ? "#fff" : "#94a3b8",
                  border: "1px solid #1e2a45", borderRadius: 6, padding: "4px 9px", cursor: "pointer", fontSize: 12, fontWeight: 600,
                }}
              >
                {sf}
              </button>
            ))}
          </div>
          <input
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Search symbol..."
            style={{ background: "#070b14", color: "#e2e8f0", border: "1px solid #1e2a45", borderRadius: 7, padding: "4px 10px", fontSize: 12, width: 140 }}
          />
        </div>

        {/* Signals Table */}
        <div style={{ background: "#0d1424", border: "1px solid #1e2a45", borderRadius: 10, overflowX: "auto" }}>
          <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12.5 }}>
            <thead>
              <tr style={{ background: "#0f172a", color: "#8b9bb4", fontSize: 11, textTransform: "uppercase", letterSpacing: ".04em" }}>
                {["Entry", "Symbol", "Side", "Trigger", "Window", "Entry Px", "PB SL", "09:25 ATS%", "Trig ATS%", "VOI%", "EMA ATR", "Brd%", "MFE%", "MAE%", "Ret%", "Actions"].map((h, i) => (
                  <th key={h} style={{ padding: "9px 9px", textAlign: i < 5 ? "left" : "right", borderBottom: "1px solid #1e2a45", whiteSpace: "nowrap" }}>{h}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {filteredSignals.length === 0 ? (
                <tr>
                  <td colSpan={16} style={{ textAlign: "center", padding: 28, color: "#64748b" }}>
                    No Neo Carbon pullback signals for {payload.day} matching current filters.
                  </td>
                </tr>
              ) : (
                filteredSignals.map((s) => {
                  const inWl = watchlist.includes(s.sym);
                  return (
                    <tr key={s.id} style={{ borderBottom: "1px solid rgba(30,42,69,.65)", background: s.is_peak ? "rgba(251,191,36,.04)" : undefined }}>
                      <td style={{ padding: "8px 9px", fontFamily: "ui-monospace, monospace" }}>{s.entry_hm}</td>
                      <td style={{ padding: "8px 9px", fontWeight: 700 }}>
                        <a href={buildTradingChartsUrl(s.sym)} target="_blank" rel="noopener noreferrer" style={{ color: "#f8fafc", textDecoration: "none" }}>
                          {s.sym}
                        </a>
                      </td>
                      <td style={{ padding: "8px 9px" }}>
                        <span style={{ padding: "2px 6px", borderRadius: 5, fontSize: 10.5, fontWeight: 700, background: s.side === "BULL" ? "rgba(34,197,94,.16)" : "rgba(239,68,68,.16)", color: s.side === "BULL" ? "#4ade80" : "#f87171" }}>
                          {s.side}
                        </span>
                      </td>
                      <td style={{ padding: "8px 9px", color: "#94a3b8" }}>{s.setup}</td>
                      <td style={{ padding: "8px 9px" }}>
                        <span style={{ padding: "2px 6px", borderRadius: 5, fontSize: 10.5, fontWeight: 700, background: s.is_peak ? "rgba(251,191,36,.18)" : "rgba(148,163,184,.12)", color: s.is_peak ? "#fbbf24" : "#94a3b8" }}>
                          {s.is_peak ? "PEAK" : "MORNING"}
                        </span>
                      </td>
                      <td style={{ padding: "8px 9px", textAlign: "right", fontFamily: "ui-monospace, monospace" }}>{s.entry.toFixed(2)}</td>
                      <td style={{ padding: "8px 9px", textAlign: "right", fontFamily: "ui-monospace, monospace", color: "#f87171" }}>{s.sl_px.toFixed(2)}</td>
                      <td style={{ padding: "8px 9px", textAlign: "right", fontFamily: "ui-monospace, monospace", color: "#4ade80" }}>{fmtPct(s.ats_925, true, 1)}</td>
                      <td style={{ padding: "8px 9px", textAlign: "right", fontFamily: "ui-monospace, monospace", color: "#fbbf24", fontWeight: 700 }}>{fmtPct(s.ats_now, true, 1)}</td>
                      <td style={{ padding: "8px 9px", textAlign: "right", fontFamily: "ui-monospace, monospace" }}>{fmtPct(s.voi_925, false, 1)}</td>
                      <td style={{ padding: "8px 9px", textAlign: "right", fontFamily: "ui-monospace, monospace" }}>{s.ema_atr != null ? `${s.ema_atr.toFixed(2)}x` : "—"}</td>
                      <td style={{ padding: "8px 9px", textAlign: "right", fontFamily: "ui-monospace, monospace" }}>{s.breadth_pct != null ? `${s.breadth_pct.toFixed(1)}%` : "—"}</td>
                      <td style={{ padding: "8px 9px", textAlign: "right", fontFamily: "ui-monospace, monospace", color: s.mfe >= 1 ? "#4ade80" : "#e2e8f0", fontWeight: 700 }}>+{s.mfe.toFixed(2)}%</td>
                      <td style={{ padding: "8px 9px", textAlign: "right", fontFamily: "ui-monospace, monospace", color: s.mae <= 0.6 ? "#4ade80" : "#f87171" }}>-{s.mae.toFixed(2)}%</td>
                      <td style={{ padding: "8px 9px", textAlign: "right", fontFamily: "ui-monospace, monospace", color: s.ret_pct >= 0 ? "#4ade80" : "#f87171" }}>{fmtPct(s.ret_pct, true, 2)}</td>
                      <td style={{ padding: "8px 9px", textAlign: "right", whiteSpace: "nowrap" }}>
                        <button
                          type="button"
                          onClick={() => setWatchlist(addChartWatchlistSymbol(s.sym))}
                          title={inWl ? "In Charts Watchlist" : "Add to Charts Watchlist"}
                          style={{ background: "transparent", border: "1px solid #1e2a45", color: inWl ? "#4ade80" : "#94a3b8", borderRadius: 5, padding: "2px 5px", cursor: "pointer", marginRight: 5 }}
                        >
                          {inWl ? <Check size={12} /> : <Plus size={12} />}
                        </button>
                        <a
                          href={buildTradingChartsUrl(s.sym)}
                          target="_blank"
                          rel="noopener noreferrer"
                          style={{ color: "#38bdf8", textDecoration: "none", fontSize: 11, fontWeight: 700, padding: "2px 6px", border: "1px solid rgba(56,189,248,.35)", borderRadius: 5, display: "inline-flex", alignItems: "center", gap: 3 }}
                        >
                          TC <ExternalLink size={10} />
                        </a>
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
