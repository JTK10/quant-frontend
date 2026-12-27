"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { Activity, AlertTriangle, CheckCircle2, ExternalLink, Layers, ShieldAlert, Wallet } from "lucide-react";
import { buildTradingChartsUrl } from "@/utils/backend";
import { sessionPollingDelay } from "@/utils/sessionPolling";
import type { KairosNeoPayload, KairosNeoPosition, KairosNeoTracker } from "@/utils/kairosNeoFeed";
import styles from "./kairos.module.css";

function fmtInr(v: number | null | undefined): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return "—";
  const sign = v > 0 ? "+" : v < 0 ? "−" : "";
  return `${sign}₹${Math.abs(v).toLocaleString("en-IN", { maximumFractionDigits: 0 })}`;
}

function fmtPct(v: number | null | undefined): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return "—";
  return `${v > 0 ? "+" : ""}${v.toFixed(2)}%`;
}

function trackerLivePnl(pos: KairosNeoPosition, tr: KairosNeoTracker): { inr: number; pct: number } {
  if (tr.status === "CLOSED") {
    return { inr: Number(tr.net_inr ?? 0), pct: Number(tr.net_pct ?? 0) };
  }
  const entry = Number(pos.entry_fill || 0);
  const bid = Number(tr.last_opt_bid || entry);
  const inr = (bid - entry) * Number(pos.lot_size || 0);
  const pct = entry > 0 ? (bid / entry - 1) * 100 : 0;
  return { inr, pct };
}

function shade(v: number): string {
  if (v > 0) return "#34d399";
  if (v < 0) return "#fb7185";
  return "#94a3b8";
}

export default function KairosNeoView({ initial }: { initial: KairosNeoPayload }) {
  const [data, setData] = useState<KairosNeoPayload>(initial);
  const inFlightRef = useRef<boolean>(false);
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    setData(initial);
  }, [initial]);

  const pollOnce = useCallback(async (targetDate: string) => {
    if (inFlightRef.current) return;
    const ac = new AbortController();
    abortRef.current = ac;
    inFlightRef.current = true;
    try {
      const r = await fetch(`/api/kairos-neo?date=${encodeURIComponent(targetDate)}`, {
        cache: "default",
        signal: ac.signal,
      });
      if (r.ok) {
        const next = (await r.json()) as KairosNeoPayload;
        setData(next);
      }
    } catch {
      // Retain last good snapshot
    } finally {
      inFlightRef.current = false;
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
      const delay = sessionPollingDelay(data.date, 60_000);
      if (delay === null) return;
      timerId = window.setTimeout(async () => {
        if (typeof document === "undefined" || !document.hidden) {
          await pollOnce(data.date);
        }
        schedule();
      }, delay);
    };
    const onVis = () => {
      if (typeof document !== "undefined" && document.hidden) {
        clearTimer();
      } else {
        if (sessionPollingDelay(data.date, 60_000) !== null) void pollOnce(data.date);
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
  }, [data.date, pollOnce]);

  const unrealized = data.positions
    .filter((p) => p.primary.status === "OPEN")
    .reduce((acc, p) => acc + trackerLivePnl(p, p.primary).inr, 0);
  const totalPnl = data.summary.net_inr + unrealized;

  const shadowStats = (key: "primary" | "shadow_a" | "shadow_b" | "shadow_c", label: string, sub: string) => {
    const vals = data.positions.map((p) => ({ p, ...trackerLivePnl(p, p[key]) }));
    const closed = vals.filter((x) => x.p[key].status === "CLOSED");
    const wins = closed.filter((x) => x.inr > 0).length;
    const sumInr = vals.reduce((a, x) => a + x.inr, 0);
    const avgPct = vals.length ? vals.reduce((a, x) => a + x.pct, 0) / vals.length : 0;
    return { key, label, sub, n: vals.length, closed: closed.length, wins, sumInr, avgPct };
  };

  const shadows = [
    shadowStats("primary", "Primary · BULL EMA13 / BEAR EMA9 + SpikeLock", "+50% arm / −20% peak giveback · −20% 2-poll BID SL"),
    shadowStats("shadow_a", "Shadow A · EMA13 [5m]", "Wider trend trail on 5m option bar"),
    shadowStats("shadow_b", "Shadow B · ST(10, 2.0) [3m]", "3m SuperTrend flip on option chart"),
    shadowStats("shadow_c", "Shadow C · Pure EMA9 [5m]", "Standard 5m EMA9 trail without SpikeLock"),
  ];

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      {data.error && (
        <div className={styles.notice} style={{ borderColor: "rgba(251,113,133,0.4)", color: "#fda4af" }}>
          <AlertTriangle size={14} /> {data.error}
        </div>
      )}
      {data.summary.circuit_breaker && (
        <div className={styles.notice} style={{ borderColor: "rgba(251,191,36,0.45)", color: "#fde68a" }}>
          <ShieldAlert size={14} /> Daily Circuit Breaker Active ({data.summary.circuit_reason || "DAILY_CB"}) — new entries paused for {data.date}.
        </div>
      )}

      {/* Top KPI Cards */}
      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(150px, 1fr))", gap: 12 }}>
        {[
          { label: "PAPER P&L (NET)", val: fmtInr(totalPnl), col: shade(totalPnl), icon: <Wallet size={14} /> },
          { label: "TRADES (OPEN/CL)", val: `${data.summary.total} (${data.summary.open}/${data.summary.closed})`, col: "#e2e8f0", icon: <Activity size={14} /> },
          { label: "WINS (CLOSED)", val: `${data.summary.wins}/${data.summary.closed}`, col: "#38bdf8", icon: <CheckCircle2 size={14} /> },
          { label: "SKIPPED (LIQ/DTE)", val: String(data.summary.skipped), col: "#fbbf24", icon: <ShieldAlert size={14} /> },
          { label: "LAST CUT (IST)", val: data.cut || "—", col: data.source === "ords" ? "#4ade80" : "#94a3b8", icon: <Layers size={14} /> },
        ].map((k) => (
          <div
            key={k.label}
            style={{
              background: "rgba(15, 23, 42, 0.72)",
              border: "1px solid rgba(51, 65, 85, 0.55)",
              borderRadius: 10,
              padding: "12px 14px",
              display: "flex",
              flexDirection: "column",
              gap: 6,
            }}
          >
            <div style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 10.5, letterSpacing: "0.08em", color: "#94a3b8", fontWeight: 600 }}>
              {k.icon} {k.label}
            </div>
            <div style={{ fontSize: 20, fontWeight: 700, color: k.col, fontVariantNumeric: "tabular-nums" }}>{k.val}</div>
          </div>
        ))}
      </div>

      {/* Shadow A/B/C Live Race */}
      <div
        style={{
          background: "rgba(15, 23, 42, 0.72)",
          border: "1px solid rgba(51, 65, 85, 0.55)",
          borderRadius: 10,
          padding: 14,
        }}
      >
        <div style={{ fontSize: 11, fontWeight: 700, letterSpacing: "0.08em", color: "#94a3b8", marginBottom: 10 }}>
          PRIMARY VS SHADOW A/B/C (SAME LIVE 1-LOT OPTION STREAM)
        </div>
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(210px, 1fr))", gap: 10 }}>
          {shadows.map((s) => (
            <div
              key={s.key}
              style={{
                background: s.key === "primary" ? "rgba(56, 189, 248, 0.08)" : "rgba(30, 41, 59, 0.55)",
                border: s.key === "primary" ? "1px solid rgba(56, 189, 248, 0.45)" : "1px solid rgba(51, 65, 85, 0.5)",
                borderRadius: 8,
                padding: "10px 12px",
              }}
            >
              <div style={{ fontSize: 12, fontWeight: 700, color: s.key === "primary" ? "#38bdf8" : "#e2e8f0" }}>{s.label}</div>
              <div style={{ fontSize: 10.5, color: "#94a3b8", marginTop: 2 }}>{s.sub}</div>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "baseline", marginTop: 8, fontVariantNumeric: "tabular-nums" }}>
                <span style={{ fontSize: 16, fontWeight: 700, color: shade(s.sumInr) }}>{fmtInr(s.sumInr)}</span>
                <span style={{ fontSize: 11.5, color: "#cbd5e1" }}>
                  {fmtPct(s.avgPct)} avg · {s.wins}/{s.closed} W
                </span>
              </div>
            </div>
          ))}
        </div>
      </div>

      {/* Positions Ledger */}
      <div
        style={{
          background: "rgba(15, 23, 42, 0.72)",
          border: "1px solid rgba(51, 65, 85, 0.55)",
          borderRadius: 10,
          overflow: "hidden",
        }}
      >
        <div style={{ padding: "12px 14px", borderBottom: "1px solid rgba(51, 65, 85, 0.55)", display: "flex", justifyContent: "space-between", alignItems: "center" }}>
          <span style={{ fontSize: 11, fontWeight: 700, letterSpacing: "0.08em", color: "#94a3b8" }}>
            1-LOT PAPER POSITIONS ({data.positions.length}) · {data.date}
          </span>
          <span style={{ fontSize: 11, color: "#64748b" }}>
            FRONT DTE ≥ 2 (NO ROLL) · SPREAD ≤ 2.0% · MAX OPEN 3 · DAILY CB (−35% / 2 STOPS) · 15S BID SL −20%
          </span>
        </div>

        {data.positions.length === 0 ? (
          <div style={{ padding: "36px 20px", textAlign: "center", color: "#94a3b8", fontSize: 13 }}>
            {data.source === "ords"
              ? `No Kairos-Neo paper trades fired on ${data.date} yet (last cut ${data.cut} IST).`
              : `Standing by for ${data.date} Neo-Carbon V2 signals (paper engine runs 09:25–14:30 IST).`}
          </div>
        ) : (
          <div style={{ overflowX: "auto" }}>
            <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12, fontVariantNumeric: "tabular-nums" }}>
              <thead>
                <tr style={{ background: "rgba(2, 6, 23, 0.45)", color: "#94a3b8", textAlign: "left", fontSize: 10.5, letterSpacing: "0.06em" }}>
                  <th style={{ padding: "10px 12px" }}>TIME</th>
                  <th style={{ padding: "10px 12px" }}>SYMBOL / CONTRACT</th>
                  <th style={{ padding: "10px 12px" }}>SIDE</th>
                  <th style={{ padding: "10px 12px" }}>STATUS</th>
                  <th style={{ padding: "10px 12px" }}>ENTRY → EXIT</th>
                  <th style={{ padding: "10px 12px" }}>SPREAD (IN/OUT)</th>
                  <th style={{ padding: "10px 12px" }}>NET % (POST-CHG)</th>
                  <th style={{ padding: "10px 12px" }}>NET ₹</th>
                  <th style={{ padding: "10px 12px" }}>IN-TRADE / EOD MAE</th>
                  <th style={{ padding: "10px 12px" }}>SHADOWS A / B / C</th>
                </tr>
              </thead>
              <tbody>
                {data.positions.map((pos) => {
                  const pr = trackerLivePnl(pos, pos.primary);
                  const sa = trackerLivePnl(pos, pos.shadow_a);
                  const sb = trackerLivePnl(pos, pos.shadow_b);
                  const sc = trackerLivePnl(pos, pos.shadow_c);
                  const tcUrl = buildTradingChartsUrl(pos.sym, "5");
                  return (
                    <tr key={pos.id} style={{ borderTop: "1px solid rgba(51, 65, 85, 0.4)" }}>
                      <td style={{ padding: "10px 12px", color: "#cbd5e1", whiteSpace: "nowrap" }}>
                        {pos.entry_hm}
                        {pos.primary.exit_hm ? <span style={{ color: "#64748b" }}> → {pos.primary.exit_hm}</span> : null}
                      </td>
                      <td style={{ padding: "10px 12px" }}>
                        <div style={{ display: "flex", alignItems: "center", gap: 6, fontWeight: 700, color: "#f8fafc" }}>
                          <a href={tcUrl} target="_blank" rel="noopener noreferrer" style={{ color: "#38bdf8", textDecoration: "none", display: "inline-flex", alignItems: "center", gap: 4 }}>
                            {pos.sym} <ExternalLink size={12} />
                          </a>
                          {pos.warnings?.includes("WARN_CHEAP") && (
                            <span style={{ fontSize: 9.5, padding: "1px 5px", borderRadius: 4, background: "rgba(251,191,36,0.16)", color: "#fbbf24" }}>
                              CHEAP
                            </span>
                          )}
                        </div>
                        <div style={{ fontSize: 10.5, color: "#94a3b8" }}>
                          {pos.trading_symbol} · DTE {pos.dte} · Lot {pos.lot_size} · Cap ₹{Math.round(pos.cap_inr).toLocaleString("en-IN")}
                        </div>
                      </td>
                      <td style={{ padding: "10px 12px" }}>
                        <span
                          style={{
                            fontSize: 10.5,
                            fontWeight: 700,
                            padding: "2px 7px",
                            borderRadius: 4,
                            background: pos.side === "BULL" ? "rgba(16,185,129,0.16)" : "rgba(244,63,94,0.16)",
                            color: pos.side === "BULL" ? "#34d399" : "#fb7185",
                          }}
                        >
                          {pos.side} ({pos.leg})
                        </span>
                      </td>
                      <td style={{ padding: "10px 12px", color: "#cbd5e1", whiteSpace: "nowrap" }}>
                        <div style={{ fontWeight: 600, color: pos.primary.status === "OPEN" ? "#38bdf8" : "#cbd5e1" }}>
                          {pos.primary.status}
                        </div>
                        <div style={{ fontSize: 10, color: "#64748b" }}>{pos.primary.exit_reason || "TRAILING EMA9"}</div>
                      </td>
                      <td style={{ padding: "10px 12px", color: "#e2e8f0", whiteSpace: "nowrap" }}>
                        ₹{pos.entry_fill.toFixed(2)} → ₹{(pos.primary.status === "CLOSED" ? pos.primary.exit_bid : pos.primary.last_opt_bid)?.toFixed(2) ?? "—"}
                        {pos.primary.charges_inr ? (
                          <div style={{ fontSize: 10, color: "#64748b" }}>chg ₹{pos.primary.charges_inr.toFixed(0)}</div>
                        ) : null}
                      </td>
                      <td style={{ padding: "10px 12px", color: "#cbd5e1", whiteSpace: "nowrap" }}>
                        {pos.entry_spread_pct.toFixed(2)}% / {pos.primary.exit_spread_pct != null ? `${pos.primary.exit_spread_pct.toFixed(2)}%` : "—"}
                      </td>
                      <td style={{ padding: "10px 12px", fontWeight: 700, color: shade(pr.pct), whiteSpace: "nowrap" }}>
                        {fmtPct(pr.pct)}
                      </td>
                      <td style={{ padding: "10px 12px", fontWeight: 700, color: shade(pr.inr), whiteSpace: "nowrap" }}>
                        {fmtInr(pr.inr)}
                      </td>
                      <td style={{ padding: "10px 12px", color: "#cbd5e1", whiteSpace: "nowrap" }}>
                        <span style={{ color: "#fb7185" }}>{fmtPct(pos.in_trade_mae_pct)}</span>
                        <span style={{ color: "#64748b" }}> / {fmtPct(pos.eod_mae_pct)}</span>
                      </td>
                      <td style={{ padding: "10px 12px", fontSize: 10.5, whiteSpace: "nowrap" }}>
                        <div style={{ color: shade(sa.pct) }}>A: {fmtPct(sa.pct)} ({pos.shadow_a.exit_reason || "OPEN"})</div>
                        <div style={{ color: shade(sb.pct) }}>B: {fmtPct(sb.pct)} ({pos.shadow_b.exit_reason || "OPEN"})</div>
                        <div style={{ color: shade(sc.pct) }}>C: {fmtPct(sc.pct)} ({pos.shadow_c.exit_reason || "OPEN"})</div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {/* Skipped Liquidity Audit */}
      {data.skipped.length > 0 && (
        <div
          style={{
            background: "rgba(15, 23, 42, 0.72)",
            border: "1px solid rgba(251, 191, 36, 0.35)",
            borderRadius: 10,
            padding: 14,
          }}
        >
          <div style={{ fontSize: 11, fontWeight: 700, letterSpacing: "0.08em", color: "#fbbf24", marginBottom: 8 }}>
            SKIPPED BY LIQUIDITY / DTE GATES ({data.skipped.length})
          </div>
          <div style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>
            {data.skipped.map((sk, idx) => (
              <div
                key={`${sk.id}-${idx}`}
                style={{
                  fontSize: 11.5,
                  padding: "6px 10px",
                  borderRadius: 6,
                  background: "rgba(30, 41, 59, 0.7)",
                  border: "1px solid rgba(51, 65, 85, 0.6)",
                  color: "#e2e8f0",
                }}
              >
                <strong>{sk.hm} {sk.sym}</strong> {sk.contract ? `(${sk.contract})` : ""} · <span style={{ color: "#fbbf24" }}>{sk.reason}</span>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
