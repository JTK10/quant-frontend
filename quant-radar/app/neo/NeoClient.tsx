"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Download, PanelLeft, Plus, Radar, RefreshCw } from "lucide-react";
import { useChartsNavigation } from "@/components/ChartsNavigation";
import { addChartWatchlistSymbol } from "@/utils/chartWatchlist";
import { buildTradingChartsUrl } from "@/utils/backend";
import { sessionPollingDelay } from "@/utils/sessionPolling";
import { stockSector, TAPE_SECTOR_MEMBERS } from "@/app/intraday-boost/tape-components";
import type { NeoDayPayload } from "@/utils/neoFeed";

type SideFilter = "ALL" | "BULL" | "BEAR";

const SECTORS = ["ALL", ...Object.keys(TAPE_SECTOR_MEMBERS).sort()];

function fmtPct(v: number): string {
  return `${v > 0 ? "+" : ""}${v.toFixed(2)}%`;
}

export default function NeoClient({ initial }: { initial: NeoDayPayload }) {
  const nav = useChartsNavigation();
  const [payload, setPayload] = useState<NeoDayPayload>(initial);
  const [day, setDay] = useState<string>(initial.day);
  const [loading, setLoading] = useState<boolean>(false);
  const [sideFilter, setSideFilter] = useState<SideFilter>("ALL");
  const [sectorFilter, setSectorFilter] = useState<string>("ALL");
  const [search, setSearch] = useState<string>("");
  const [addedSym, setAddedSym] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const inFlightRef = useRef<boolean>(false);

  const fetchDay = useCallback(async (targetDay: string, silent = false) => {
    if (silent && inFlightRef.current) return;
    if (!silent && abortRef.current) abortRef.current.abort();
    const ac = new AbortController();
    abortRef.current = ac;
    inFlightRef.current = true;
    if (!silent) setLoading(true);
    try {
      const r = await fetch(`/api/neo?day=${encodeURIComponent(targetDay)}`, {
        cache: silent ? "default" : "no-store",
        signal: ac.signal,
      });
      if (r.ok) {
        const next = (await r.json()) as NeoDayPayload;
        setPayload(next);
      }
    } catch {
      // Keep last good payload
    } finally {
      inFlightRef.current = false;
      if (!silent) setLoading(false);
    }
  }, []);

  useEffect(() => {
    let timerId: number | null = null;
    const clearTimer = () => {
      if (timerId !== null) {
        window.clearTimeout(timerId);
        timerId = null;
      }
    };
    const schedule = () => {
      clearTimer();
      if (typeof document !== "undefined" && document.hidden) return;
      const delay = sessionPollingDelay(day, 60_000);
      if (delay === null) return;
      timerId = window.setTimeout(async () => {
        if (typeof document === "undefined" || !document.hidden) {
          await fetchDay(day, true);
        }
        schedule();
      }, delay);
    };
    const onVis = () => {
      if (typeof document !== "undefined" && document.hidden) {
        clearTimer();
      } else {
        if (sessionPollingDelay(day, 60_000) !== null) void fetchDay(day, true);
        schedule();
      }
    };
    schedule();
    document.addEventListener("visibilitychange", onVis);
    return () => {
      clearTimer();
      document.removeEventListener("visibilitychange", onVis);
      abortRef.current?.abort();
    };
  }, [day, fetchDay]);

  const selectDay = (d: string) => {
    setDay(d);
    void fetchDay(d, false);
  };

  const rows = useMemo(() => {
    const q = search.trim().toUpperCase();
    return payload.signals
      .map((s) => ({ ...s, sector: stockSector(s.sym, sectorFilter) || "OTHER" }))
      .filter((r) => (sideFilter === "ALL" ? true : r.side === sideFilter))
      .filter((r) => (sectorFilter === "ALL" ? true : r.sector === sectorFilter))
      .filter((r) => (!q ? true : r.sym.includes(q) || r.sector.toUpperCase().includes(q)));
  }, [payload.signals, sideFilter, sectorFilter, search]);

  const bulls = rows.filter((r) => r.side === "BULL").length;
  const bears = rows.filter((r) => r.side === "BEAR").length;
  const avgMfe = rows.length ? rows.reduce((a, r) => a + r.mfe, 0) / rows.length : 0;
  const avgMae = rows.length ? rows.reduce((a, r) => a + r.mae, 0) / rows.length : 0;

  function handleExportCsv() {
    const hdr = ["Date", "Time", "Symbol", "Side", "Sector", "Entry", "Last", "Ret_Pct", "RVOL", "SlotRF", "EMA_ATR", "Breadth_Pct", "ATS_Pct", "VOI_Pct", "MFE", "MAE"];
    const lines = [hdr.join(",")].concat(
      rows.map((r) =>
        [r.date, r.hm, r.sym, r.side, r.sector, r.entry, r.last_px, r.ret_pct, r.rvol, r.slot_rf, r.ema_atr ?? "", r.breadth_pct ?? "", r.atk_sum_pct ?? "", r.opt_vol_oi_pct ?? "", r.mfe, r.mae].join(","),
      ),
    );
    const blob = new Blob([lines.join("\n")], { type: "text/csv;charset=utf-8;" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `neo_${day}.csv`;
    a.click();
    URL.revokeObjectURL(a.href);
  }

  function handleWatchlist(sym: string) {
    addChartWatchlistSymbol(sym);
    setAddedSym(sym);
    setTimeout(() => setAddedSym((cur) => (cur === sym ? null : cur)), 1400);
  }

  const recentDays = payload.days.slice(-14);

  return (
    <div style={{ maxWidth: 1520, margin: "0 auto", padding: "18px 20px 56px", color: "#e2e8f0" }}>
      {/* Header */}
      <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", justifyContent: "space-between", gap: 12, marginBottom: 14 }}>
        <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
          <button
            type="button"
            onClick={nav.toggle}
            title={nav.hidden ? "Show sidebar" : "Fold sidebar"}
            style={{
              background: "#131d36",
              color: "#94a3b8",
              border: "1px solid #1e2d4d",
              borderRadius: 8,
              padding: "6px 8px",
              cursor: "pointer",
              display: "inline-flex",
              alignItems: "center",
            }}
          >
            <PanelLeft size={16} />
          </button>
          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <Radar size={18} color="#a78bfa" />
            <h1 style={{ margin: 0, fontSize: 20, fontWeight: 700, letterSpacing: "-0.02em" }}>Neo</h1>
            <span
              style={{
                fontSize: 10.5,
                fontWeight: 700,
                padding: "3px 9px",
                borderRadius: 999,
                background: payload.is_live_session ? "rgba(52,211,153,0.16)" : "rgba(34,211,238,0.14)",
                color: payload.is_live_session ? "#34d399" : "#22d3ee",
                border: `1px solid ${payload.is_live_session ? "rgba(52,211,153,0.45)" : "rgba(34,211,238,0.35)"}`,
              }}
            >
              {payload.is_live_session ? `LIVE · ${payload.cut} IST` : `REPLAY · ${day.slice(5)}`}
            </span>
          </div>
        </div>

        <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 6 }}>
          {recentDays.map((d) => (
            <button
              key={d}
              type="button"
              onClick={() => selectDay(d)}
              style={{
                background: d === day ? "#34d399" : "#131d36",
                color: d === day ? "#04101a" : "#cbd5e1",
                border: `1px solid ${d === day ? "#34d399" : "#1e2d4d"}`,
                borderRadius: 8,
                padding: "5px 9px",
                fontSize: 11.5,
                fontWeight: 600,
                cursor: "pointer",
              }}
            >
              {d.slice(5)}
            </button>
          ))}
          <input
            type="date"
            value={day}
            onChange={(e) => e.target.value && selectDay(e.target.value)}
            style={{
              background: "#131d36",
              color: "#e2e8f0",
              border: "1px solid #1e2d4d",
              borderRadius: 8,
              padding: "5px 9px",
              fontSize: 12,
              fontWeight: 600,
            }}
          />
          <button
            type="button"
            onClick={() => void fetchDay(day, false)}
            disabled={loading}
            style={{
              background: "#131d36",
              color: "#e2e8f0",
              border: "1px solid #1e2d4d",
              borderRadius: 8,
              padding: "6px 10px",
              fontSize: 12,
              fontWeight: 600,
              cursor: "pointer",
              display: "inline-flex",
              alignItems: "center",
              gap: 6,
            }}
          >
            <RefreshCw size={13} /> {loading ? "..." : "Refresh"}
          </button>
          <button
            type="button"
            onClick={handleExportCsv}
            style={{
              background: "#131d36",
              color: "#e2e8f0",
              border: "1px solid #1e2d4d",
              borderRadius: 8,
              padding: "6px 10px",
              fontSize: 12,
              fontWeight: 600,
              cursor: "pointer",
              display: "inline-flex",
              alignItems: "center",
              gap: 6,
            }}
          >
            <Download size={13} /> CSV
          </button>
        </div>
      </div>

      {/* KPI Strip */}
      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit,minmax(185px,1fr))", gap: 10, marginBottom: 14 }}>
        <div style={{ background: "#0e1526", border: "1px solid #1e2d4d", borderRadius: 12, padding: "11px 14px" }}>
          <div style={{ fontSize: 11, color: "#8ea0c0", fontWeight: 600 }}>Session</div>
          <div style={{ fontSize: 20, fontWeight: 700, color: "#22d3ee", marginTop: 2 }}>{day.slice(5)}</div>
          <div style={{ fontSize: 11, color: "#64748b", marginTop: 2 }}>Cut {payload.cut || "—"} IST</div>
        </div>
        <div style={{ background: "#0e1526", border: "1px solid #1e2d4d", borderRadius: 12, padding: "11px 14px" }}>
          <div style={{ fontSize: 11, color: "#8ea0c0", fontWeight: 600 }}>Signals</div>
          <div style={{ fontSize: 20, fontWeight: 700, color: "#e2e8f0", marginTop: 2 }}>{rows.length}</div>
          <div style={{ fontSize: 11, color: "#64748b", marginTop: 2 }}>Shown of {payload.signals.length}</div>
        </div>
        <div style={{ background: "#0e1526", border: "1px solid #1e2d4d", borderRadius: 12, padding: "11px 14px" }}>
          <div style={{ fontSize: 11, color: "#8ea0c0", fontWeight: 600 }}>Bull / Bear</div>
          <div style={{ fontSize: 20, fontWeight: 700, marginTop: 2 }}>
            <span style={{ color: "#34d399" }}>{bulls}</span>
            <span style={{ color: "#475569", margin: "0 6px" }}>/</span>
            <span style={{ color: "#fb7185" }}>{bears}</span>
          </div>
          <div style={{ fontSize: 11, color: "#64748b", marginTop: 2 }}>Directional split</div>
        </div>
        <div style={{ background: "#0e1526", border: "1px solid #1e2d4d", borderRadius: 12, padding: "11px 14px" }}>
          <div style={{ fontSize: 11, color: "#8ea0c0", fontWeight: 600 }}>Avg MFE / MAE</div>
          <div style={{ fontSize: 20, fontWeight: 700, marginTop: 2 }}>
            <span style={{ color: "#34d399" }}>+{avgMfe.toFixed(2)}%</span>
            <span style={{ color: "#475569", margin: "0 5px" }}>/</span>
            <span style={{ color: "#fb7185" }}>-{avgMae.toFixed(2)}%</span>
          </div>
          <div style={{ fontSize: 11, color: "#64748b", marginTop: 2 }}>Post-entry excursion</div>
        </div>
      </div>

      {/* Controls */}
      <div
        style={{
          background: "#0e1526",
          border: "1px solid #1e2d4d",
          borderRadius: 12,
          padding: "12px 14px",
          marginBottom: 14,
          display: "flex",
          flexWrap: "wrap",
          alignItems: "center",
          justifyContent: "space-between",
          gap: 10,
        }}
      >
        <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 6 }}>
          {(["ALL", "BULL", "BEAR"] as SideFilter[]).map((s) => (
            <button
              key={s}
              type="button"
              onClick={() => setSideFilter(s)}
              style={{
                background: sideFilter === s ? "#22d3ee" : "#131d36",
                color: sideFilter === s ? "#04101a" : "#e2e8f0",
                border: `1px solid ${sideFilter === s ? "#22d3ee" : "#1e2d4d"}`,
                borderRadius: 8,
                padding: "6px 11px",
                fontSize: 12,
                fontWeight: 600,
                cursor: "pointer",
              }}
            >
              {s}
            </button>
          ))}
          <select
            value={sectorFilter}
            onChange={(e) => setSectorFilter(e.target.value)}
            style={{
              background: "#131d36",
              color: "#e2e8f0",
              border: "1px solid #1e2d4d",
              borderRadius: 8,
              padding: "6px 10px",
              fontSize: 12,
              fontWeight: 600,
            }}
          >
            {SECTORS.map((sec) => (
              <option key={sec} value={sec}>
                {sec === "ALL" ? "All Sectors" : sec}
              </option>
            ))}
          </select>
        </div>

        <input
          type="text"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          placeholder="Search symbol or sector..."
          style={{
            background: "#131d36",
            color: "#e2e8f0",
            border: "1px solid #1e2d4d",
            borderRadius: 8,
            padding: "6px 11px",
            fontSize: 12,
            minWidth: 190,
          }}
        />
      </div>

      {/* Table */}
      <div style={{ background: "#0e1526", border: "1px solid #1e2d4d", borderRadius: 12, overflow: "hidden" }}>
        <div style={{ overflowX: "auto", maxHeight: "66vh", overflowY: "auto" }}>
          <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12, fontVariantNumeric: "tabular-nums" }}>
            <thead>
              <tr style={{ background: "#0b1222", color: "#8ea0c0", textAlign: "left" }}>
                {["#", "Time", "Symbol", "Side", "Sector", "Entry", "Last", "Ret %", "RVOL", "Slot-RF", "EMA ATR", "Breadth", "ATS%", "VOI%", "MFE", "MAE", "Actions"].map(
                  (h) => (
                    <th
                      key={h}
                      style={{
                        position: "sticky",
                        top: 0,
                        background: "#0b1222",
                        padding: "10px 10px",
                        borderBottom: "1px solid #1e2d4d",
                        whiteSpace: "nowrap",
                      }}
                    >
                      {h}
                    </th>
                  ),
                )}
              </tr>
            </thead>
            <tbody>
              {rows.length === 0 ? (
                <tr>
                  <td colSpan={17} style={{ padding: "48px 20px", textAlign: "center", color: "#64748b" }}>
                    No signals for {day}.
                  </td>
                </tr>
              ) : (
                rows.map((r, idx) => (
                  <tr key={r.id} style={{ borderBottom: "1px solid rgba(30,45,77,0.55)" }}>
                    <td style={{ padding: "8px 10px", color: "#64748b" }}>{idx + 1}</td>
                    <td style={{ padding: "8px 10px", fontFamily: "ui-monospace,monospace" }}>{r.hm}</td>
                    <td style={{ padding: "8px 10px", fontWeight: 700 }}>
                      <a
                        href={buildTradingChartsUrl(r.sym, r.sym)}
                        target="_blank"
                        rel="noopener noreferrer"
                        data-mini-chart={r.sym}
                        title={`Open ${r.sym} on TradingCharts`}
                        style={{ color: "#22d3ee", textDecoration: "none" }}
                      >
                        {r.sym}
                      </a>
                    </td>
                    <td style={{ padding: "8px 10px", fontWeight: 700, color: r.side === "BULL" ? "#34d399" : "#fb7185" }}>
                      {r.side}
                    </td>
                    <td style={{ padding: "8px 10px", color: "#94a3b8" }}>{r.sector}</td>
                    <td style={{ padding: "8px 10px", fontFamily: "ui-monospace,monospace" }}>₹{r.entry.toFixed(2)}</td>
                    <td style={{ padding: "8px 10px", fontFamily: "ui-monospace,monospace", color: "#cbd5e1" }}>
                      ₹{r.last_px.toFixed(2)}
                    </td>
                    <td
                      style={{
                        padding: "8px 10px",
                        fontFamily: "ui-monospace,monospace",
                        fontWeight: 700,
                        color: r.ret_pct >= 0 ? "#34d399" : "#fb7185",
                      }}
                    >
                      {fmtPct(r.ret_pct)}
                    </td>
                    <td style={{ padding: "8px 10px", fontFamily: "ui-monospace,monospace", color: r.rvol >= 3 ? "#34d399" : "#e2e8f0" }}>
                      {r.rvol.toFixed(1)}×
                    </td>
                    <td style={{ padding: "8px 10px", fontFamily: "ui-monospace,monospace", color: "#22d3ee" }}>
                      {r.slot_rf.toFixed(2)}× <span style={{ color: "#64748b", fontSize: 10 }}>#{r.slot_rf_rank}</span>
                    </td>
                    <td style={{ padding: "8px 10px", fontFamily: "ui-monospace,monospace", color: r.ema_atr != null && r.ema_atr <= 1.25 ? "#34d399" : "#94a3b8" }}>
                      {r.ema_atr != null ? r.ema_atr.toFixed(2) : "—"}
                    </td>
                    <td style={{ padding: "8px 10px", fontFamily: "ui-monospace,monospace", color: "#cbd5e1" }}>
                      {r.breadth_pct != null ? `${r.breadth_pct.toFixed(1)}%` : "—"}
                    </td>
                    <td
                      style={{
                        padding: "8px 10px",
                        fontFamily: "ui-monospace,monospace",
                        color: r.atk_sum_pct != null && r.atk_sum_pct >= 10 ? "#34d399" : r.atk_sum_pct != null && r.atk_sum_pct < 0 ? "#fb7185" : "#cbd5e1",
                      }}
                    >
                      {r.atk_sum_pct != null ? `${r.atk_sum_pct > 0 ? "+" : ""}${r.atk_sum_pct.toFixed(1)}%` : "—"}
                    </td>
                    <td
                      style={{
                        padding: "8px 10px",
                        fontFamily: "ui-monospace,monospace",
                        color: r.opt_vol_oi_pct != null && r.opt_vol_oi_pct >= 6 ? "#22d3ee" : "#cbd5e1",
                      }}
                    >
                      {r.opt_vol_oi_pct != null ? `${r.opt_vol_oi_pct.toFixed(1)}%` : "—"}
                    </td>
                    <td style={{ padding: "8px 10px", fontFamily: "ui-monospace,monospace", fontWeight: 700, color: r.mfe >= 1 ? "#34d399" : "#cbd5e1" }}>
                      +{r.mfe.toFixed(2)}%
                    </td>
                    <td style={{ padding: "8px 10px", fontFamily: "ui-monospace,monospace", color: r.mae >= 0.6 ? "#fb7185" : "#94a3b8" }}>
                      -{r.mae.toFixed(2)}%
                    </td>
                    <td style={{ padding: "8px 10px", display: "flex", alignItems: "center", gap: 6 }}>
                      <button
                        type="button"
                        onClick={() => handleWatchlist(r.sym)}
                        title="Add to Chart Watchlist"
                        style={{
                          background: addedSym === r.sym ? "#34d399" : "#131d36",
                          color: addedSym === r.sym ? "#04101a" : "#e2e8f0",
                          border: "1px solid #1e2d4d",
                          borderRadius: 6,
                          padding: "3px 6px",
                          cursor: "pointer",
                          display: "inline-flex",
                          alignItems: "center",
                        }}
                      >
                        <Plus size={12} />
                      </button>
                      <a
                        href={buildTradingChartsUrl(r.sym, r.sym)}
                        target="_blank"
                        rel="noopener noreferrer"
                        title={`Open ${r.sym} on TradingCharts`}
                        style={{
                          background: "#131d36",
                          color: "#22d3ee",
                          border: "1px solid #1e2d4d",
                          borderRadius: 6,
                          padding: "3px 9px",
                          textDecoration: "none",
                          fontSize: 16,
                          fontWeight: 700,
                          lineHeight: 1.1,
                          display: "inline-flex",
                          alignItems: "center",
                          justifyContent: "center",
                        }}
                      >
                        ↗
                      </a>
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
