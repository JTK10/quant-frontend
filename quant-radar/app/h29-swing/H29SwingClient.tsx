"use client";

import { useCallback, useEffect, useState } from "react";
import { Pause, Play, RefreshCw, ShieldCheck, TrendingUp, XCircle } from "lucide-react";
import { readSwrCache, subscribeSwrBroadcast, writeSwrCache } from "@/utils/clientSwrCache";
import styles from "./h29-swing.module.css";

export type OpenPos = {
  symbol: string;
  name: string;
  sector: string;
  entry_date: string;
  entry_time: string;
  entry_px: number;
  qty: number;
  invested: number;
  ltp: number;
  ltp_time: string;
  current_value: number;
  running_pnl: number;
  running_pct: number;
  running_r: number;
  init_sl: number;
  cur_sl: number;
  sl_dist_pct: number;
  ema21: number | null;
  ema50: number | null;
  active_trail: string;
  sec_idx_above50: boolean;
  queued_exit: string;
  hold_days: number;
  rs_rating: number;
  vcp_score: number;
  pivot: number;
};

export type ClosedTrade = {
  trade_id: string;
  symbol: string;
  name: string;
  sector: string;
  entry_date: string;
  entry_time: string;
  exit_date: string;
  exit_time: string;
  entry_px: number;
  exit_px: number;
  qty: number;
  init_sl: number;
  pnl_rs: number;
  ret_pct: number;
  r_mult: number;
  hold_days: number;
  exit_reason: string;
  rs_rating: number;
  vcp_score: number;
};

export type ReadyItem = {
  symbol: string;
  name: string;
  sector: string;
  sec_rank: number;
  setup_score: number;
  close: number;
  pivot: number;
  dist_piv_pct: number;
  pct_52w: number;
  base_depth_pct: number;
  rs_rating: number;
  vcp_score: number;
  adtv20_cr: number;
  planned_sl: number;
  planned_risk_pct: number;
};

export type BreakoutItem = {
  symbol: string;
  name: string;
  sector: string;
  close: number;
  pivot: number;
  dist_piv_pct: number;
  vol_ratio: number;
  rs_rating: number;
  vcp_score: number;
  score: number;
  action_status: string;
};

export type SectorItem = {
  sector: string;
  index_sym: string;
  rank: number;
  is_top: boolean;
  stocks: number;
  pct_above_50: number;
  pct_near_52w: number;
  median_rs: number;
  median_3m_pct: number;
  score: number;
  idx_close: number | null;
  idx_chg_pct: number | null;
  idx_trend_ok: boolean;
  idx_above50: boolean;
  idx_ret63_pct: number;
  idx_beats_n500: boolean;
};

export type H29SwingPayload = {
  available?: boolean;
  brand?: string;
  strategy?: string;
  updated_at_ist?: string;
  phase?: string;
  mode?: string;
  status?: string;
  launch_date?: string;
  portfolio?: {
    initial_capital: number;
    equity: number;
    cash: number;
    invested: number;
    invested_pct: number;
    unrealized_pnl: number;
    unrealized_pct: number;
    realized_pnl: number;
    total_pnl: number;
    total_ret_pct: number;
    open_count: number;
    max_positions: number;
    closed_count: number;
    win_rate_pct: number;
    profit_factor: number;
    avg_r: number;
  };
  regime?: {
    as_of?: string;
    gate_ok?: boolean;
    label?: string;
    tone?: string;
    breadth_above_50?: number;
    liquid_count?: number;
    nifty50?: { close?: number; chg_pct?: number; above50?: boolean };
    nifty500?: { close?: number; chg_pct?: number; above50?: boolean };
    midcap150?: { close?: number; chg_pct?: number; above50?: boolean };
    vix?: { close?: number; chg_pct?: number };
    checks?: {
      n500_above_50?: boolean;
      mid150_above_50?: boolean;
      breadth_ge_45?: boolean;
      vix_lt_20?: boolean;
    };
  };
  open_positions?: OpenPos[];
  closed_trades?: ClosedTrade[];
  today_breakouts?: BreakoutItem[];
  ready_watchlist?: ReadyItem[];
  sectors?: SectorItem[];
  equity_curve?: { date: string; equity: number; ret_pct: number; open_positions: number }[];
  backtest_ref?: {
    strategy: string;
    window: string;
    universe: string;
    trades: number;
    win_rate_pct: number;
    profit_factor: number;
    expectancy_r: number;
    cagr_pct: number;
    max_dd_pct: number;
    calmar: number;
    total_ret_pct: number;
    n500_ret_pct: number;
    max_streak: number;
    yearly: { year: string; net_pnl_rs: number }[];
  };
};

type TabKey = "OPEN" | "CLOSED" | "WATCHLIST" | "SECTORS" | "BACKTEST";

const fmtInr = (v: number | null | undefined, sign = false) => {
  if (v === null || v === undefined || !Number.isFinite(v)) return "—";
  const prefix = sign && v > 0 ? "+₹" : v < 0 ? "-₹" : "₹";
  return `${prefix}${Math.round(Math.abs(v)).toLocaleString("en-IN")}`;
};

const fmtPx = (v: number | null | undefined) =>
  v === null || v === undefined || !Number.isFinite(v) ? "—" : `₹${v.toFixed(2)}`;

const fmtPct = (v: number | null | undefined, sign = true) => {
  if (v === null || v === undefined || !Number.isFinite(v)) return "—";
  return `${sign && v > 0 ? "+" : ""}${v.toFixed(2)}%`;
};

function isIstMarketHours(): boolean {
  const parts = new Intl.DateTimeFormat("en-GB", {
    timeZone: "Asia/Kolkata",
    weekday: "short",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).formatToParts(new Date());
  const wd = parts.find((p) => p.type === "weekday")?.value ?? "";
  if (wd === "Sat" || wd === "Sun") return false;
  const h = Number(parts.find((p) => p.type === "hour")?.value ?? 0);
  const m = Number(parts.find((p) => p.type === "minute")?.value ?? 0);
  const mins = h * 60 + m;
  return mins >= 9 * 60 + 15 && mins <= 15 * 60 + 35;
}

export default function H29SwingClient({ initialData }: { initialData: H29SwingPayload | null }) {
  const swrKey = "h29_swing:latest";
  const [data, setData] = useState<H29SwingPayload | null>(() =>
    initialData && initialData.available !== false
      ? initialData
      : readSwrCache<H29SwingPayload>(swrKey, 30 * 60 * 1000) ?? initialData,
  );
  const [tab, setTab] = useState<TabKey>("OPEN");
  const [busy, setBusy] = useState(false);
  const [toast, setToast] = useState<string | null>(null);

  useEffect(() => {
    if (initialData && initialData.available !== false) writeSwrCache(swrKey, initialData);
  }, [initialData]);

  useEffect(() => subscribeSwrBroadcast<H29SwingPayload>(swrKey, (next) => {
    if (next && next.available !== false) setData(next);
  }), []);

  const refresh = useCallback(async (fresh = false) => {
    setBusy(true);
    try {
      const r = await fetch(`/api/h29-swing${fresh ? "?fresh=1" : ""}`, { cache: fresh ? "no-store" : "default" });
      if (!r.ok) {
        setToast(`Unable to refresh H29 Swing feed (${r.status}). Showing last loaded snapshot.`);
        return;
      }
      const j = (await r.json()) as H29SwingPayload;
      if (j && j.available !== false) {
        writeSwrCache(swrKey, j);
        setData(j);
        setToast(null);
      } else {
        setData((prev) => (prev && prev.available !== false ? prev : j));
        setToast("H29 Swing feed temporarily empty. Retaining last loaded snapshot.");
      }
    } catch {
      setToast("Network error refreshing H29 Swing feed. Showing last loaded snapshot.");
    } finally {
      setBusy(false);
    }
  }, []);

  // Poll every 5m ONLY during IST market hours when tab is visible
  useEffect(() => {
    const id = setInterval(() => {
      if (document.visibilityState === "visible" && isIstMarketHours()) {
        refresh(false);
      }
    }, 5 * 60 * 1000);
    return () => clearInterval(id);
  }, [refresh]);

  const sendControl = async (action: string, symbol?: string) => {
    const label = symbol ? `${action} ${symbol}` : action;
    if (!window.confirm(`Dispatch "${label}" to H29 SWING TRADE bot?`)) return;
    setBusy(true);
    setToast(null);
    try {
      const r = await fetch("/api/h29-swing-control", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action, symbol }),
      });
      const j = await r.json();
      if (!r.ok) {
        setToast(`Failed: ${j.error || r.status}`);
      } else {
        setToast(`Queued "${label}" (${j.time_ist} IST) — bot executes on next MTM/open cycle.`);
      }
    } catch {
      setToast("Network error dispatching command.");
    } finally {
      setBusy(false);
    }
  };

  const p = data?.portfolio;
  const rg = data?.regime;
  const openPos = data?.open_positions ?? [];
  const closedTrades = data?.closed_trades ?? [];
  const ready = data?.ready_watchlist ?? [];
  const todayBo = data?.today_breakouts ?? [];
  const sectors = data?.sectors ?? [];
  const bt = data?.backtest_ref;
  const eqCurve = data?.equity_curve ?? [];
  const isPaused = data?.status === "PAUSED";
  const isLive = data?.mode === "LIVE";

  return (
    <div className={styles.page}>
      <header className={styles.header}>
        <div className={styles.brandRow}>
          <div className={styles.iconBox}>
            <TrendingUp size={24} strokeWidth={2} />
          </div>
          <div>
            <div className={styles.eyebrow}>
              S9 BALANCED · DOUBLE RS + OFFICIAL SECTOR INDEX + DYNEXIT (50E/21E) · 15:18 IST AUTO-BOT
            </div>
            <h1 className={styles.title}>
              H29 <span>SWING TRADE</span>
            </h1>
          </div>
        </div>

        <div className={styles.badges}>
          <span className={`${styles.pill} ${isLive ? styles.pillBear : styles.pillInfo}`}>
            <ShieldCheck size={12} /> {isLive ? "LIVE" : "PAPER"}
          </span>
          <span className={`${styles.pill} ${isPaused ? styles.pillWarn : styles.pillBull}`}>
            {isPaused ? "PAUSED" : "ACTIVE"}
          </span>
          {data?.updated_at_ist && (
            <span className={`${styles.pill} ${styles.pillMuted}`}>
              Updated {data.updated_at_ist} ({data.phase})
            </span>
          )}
        </div>

        <div className={styles.actions}>
          <button className={styles.btn} onClick={() => refresh(true)} disabled={busy}>
            <RefreshCw size={13} /> Refresh
          </button>
          <button
            className={`${styles.btn} ${isPaused ? styles.btnSuccess : ""}`}
            onClick={() => sendControl(isPaused ? "RESUME_BOT" : "PAUSE_BOT")}
            disabled={busy}
          >
            {isPaused ? <Play size={13} /> : <Pause size={13} />}
            {isPaused ? "Resume Bot" : "Pause Entries"}
          </button>
          {openPos.length > 0 && (
            <button className={`${styles.btn} ${styles.btnDanger}`} onClick={() => sendControl("CLOSE_ALL")} disabled={busy}>
              <XCircle size={13} /> Close All
            </button>
          )}
        </div>
      </header>

      {toast && <div className={styles.toast}>{toast}</div>}

      {/* Market Regime Gate Strip */}
      {rg && (
        <div className={styles.regimeStrip}>
          <div className={styles.checks}>
            <span
              className={`${styles.pill} ${
                rg.tone === "bull" ? styles.pillBull : rg.tone === "warn" ? styles.pillWarn : styles.pillBear
              }`}
            >
              {rg.label || "REGIME"}
            </span>
            <span className={`${styles.tag} ${rg.checks?.n500_above_50 ? styles.tagBull : styles.tagBear}`}>
              Nifty 500: {rg.nifty500?.close?.toFixed(0) ?? "—"} ({rg.checks?.n500_above_50 ? "> 50E ✓" : "< 50E ✗"})
            </span>
            <span className={`${styles.tag} ${rg.checks?.mid150_above_50 ? styles.tagBull : styles.tagBear}`}>
              Midcap 150: {rg.midcap150?.close?.toFixed(0) ?? "—"} ({rg.checks?.mid150_above_50 ? "> 50E ✓" : "< 50E ✗"})
            </span>
            <span className={`${styles.tag} ${rg.checks?.breadth_ge_45 ? styles.tagBull : styles.tagBear}`}>
              Breadth &gt;50E: {rg.breadth_above_50?.toFixed(1) ?? "—"}% ({rg.checks?.breadth_ge_45 ? "≥45% ✓" : "<45% ✗"})
            </span>
            <span className={`${styles.tag} ${rg.checks?.vix_lt_20 ? styles.tagBull : styles.tagBear}`}>
              India VIX: {rg.vix?.close?.toFixed(2) ?? "—"} ({rg.checks?.vix_lt_20 ? "<20 ✓" : "≥20 ✗"})
            </span>
          </div>
          <span className={styles.muted}>
            EOD Data: {rg.as_of ?? "—"} · {rg.liquid_count?.toLocaleString("en-IN") ?? "—"} liquid NSE stocks
          </span>
        </div>
      )}

      {/* Portfolio KPI Summary Strip */}
      {p ? (
        <section className={styles.kpiGrid}>
          <div className={styles.kpi}>
            <div className={styles.kpiLbl}>Total Portfolio Equity</div>
            <div className={styles.kpiVal}>{fmtInr(p.equity)}</div>
            <div className={styles.kpiSub}>
              Start {fmtInr(p.initial_capital)} · Total{" "}
              <b className={p.total_pnl >= 0 ? styles.pos : styles.neg}>
                {fmtInr(p.total_pnl, true)} ({fmtPct(p.total_ret_pct)})
              </b>
            </div>
          </div>

          <div className={styles.kpi}>
            <div className={styles.kpiLbl}>Running P&amp;L (Open Orders)</div>
            <div className={`${styles.kpiVal} ${p.unrealized_pnl >= 0 ? styles.pos : styles.neg}`}>
              {fmtInr(p.unrealized_pnl, true)}
            </div>
            <div className={styles.kpiSub}>
              {p.open_count} / {p.max_positions} active positions ·{" "}
              <b className={p.unrealized_pct >= 0 ? styles.pos : styles.neg}>{fmtPct(p.unrealized_pct)}</b> on invested
            </div>
          </div>

          <div className={styles.kpi}>
            <div className={styles.kpiLbl}>Closed P&amp;L (Realized)</div>
            <div className={`${styles.kpiVal} ${p.realized_pnl >= 0 ? styles.pos : styles.neg}`}>
              {fmtInr(p.realized_pnl, true)}
            </div>
            <div className={styles.kpiSub}>
              {p.closed_count} closed trades · WR <b>{p.win_rate_pct.toFixed(1)}%</b> · PF <b>{p.profit_factor.toFixed(2)}</b> · Avg{" "}
              <b>{p.avg_r >= 0 ? `+${p.avg_r.toFixed(2)}R` : `${p.avg_r.toFixed(2)}R`}</b>
            </div>
          </div>

          <div className={styles.kpi}>
            <div className={styles.kpiLbl}>Invested vs Free Cash</div>
            <div className={styles.kpiVal}>
              {fmtInr(p.invested)} <span className={styles.muted} style={{ fontSize: 13 }}>({p.invested_pct.toFixed(0)}%)</span>
            </div>
            <div className={styles.kpiSub}>Free Cash: {fmtInr(p.cash)} · Sizing: 1.5% risk / 16% max cap</div>
          </div>

          {bt && (
            <div className={styles.kpi}>
              <div className={styles.kpiLbl}>3Y Verified S9 Backtest</div>
              <div className={`${styles.kpiVal} ${styles.pos}`}>+{bt.total_ret_pct.toFixed(1)}%</div>
              <div className={styles.kpiSub}>
                CAGR <b>+{bt.cagr_pct}%</b> · PF <b>{bt.profit_factor}</b> · Max DD <b>{bt.max_dd_pct}%</b> · Calmar <b>{bt.calmar}</b>
              </div>
            </div>
          )}
        </section>
      ) : (
        <div className={styles.panel}>
          <div className={styles.empty}>
            Waiting for first H29 SWING TRADE snapshot from VM1 ORDS feed. Click <b>Refresh</b> once the bot publishes.
          </div>
        </div>
      )}

      {/* Navigation Tabs */}
      <div className={styles.tabs}>
        <button className={`${styles.tab} ${tab === "OPEN" ? styles.tabActive : ""}`} onClick={() => setTab("OPEN")}>
          Current Open Orders <span className={styles.cnt}>{openPos.length}</span>
        </button>
        <button className={`${styles.tab} ${tab === "CLOSED" ? styles.tabActive : ""}`} onClick={() => setTab("CLOSED")}>
          Closed Trades (P&amp;L) <span className={styles.cnt}>{closedTrades.length}</span>
        </button>
        <button className={`${styles.tab} ${tab === "WATCHLIST" ? styles.tabActive : ""}`} onClick={() => setTab("WATCHLIST")}>
          15:18 Ready Watchlist <span className={styles.cnt}>{ready.length}</span>
        </button>
        <button className={`${styles.tab} ${tab === "SECTORS" ? styles.tabActive : ""}`} onClick={() => setTab("SECTORS")}>
          Sector Momentum <span className={styles.cnt}>{sectors.length}</span>
        </button>
        <button className={`${styles.tab} ${tab === "BACKTEST" ? styles.tabActive : ""}`} onClick={() => setTab("BACKTEST")}>
          3-Year Backtest &amp; Equity
        </button>
      </div>

      {/* TAB 1: OPEN POSITIONS (RUNNING PROFIT/LOSS) */}
      {tab === "OPEN" && (
        <div className={styles.panel}>
          {openPos.length === 0 ? (
            <div className={styles.empty}>
              No open swing positions yet. The bot scans the <b>{ready.length}</b> Ready Watchlist stocks at <b>15:18 IST</b> daily
              and automatically enters confirmed <b>S9 Balanced</b> breakouts when all 4 market regime gates are green.
            </div>
          ) : (
            <table className={styles.table}>
              <thead>
                <tr>
                  <th className="left">Stock</th>
                  <th className="left">Sector</th>
                  <th>Entry Date</th>
                  <th>Qty</th>
                  <th>Entry</th>
                  <th>LTP</th>
                  <th>Invested</th>
                  <th>Running P&amp;L</th>
                  <th>Return %</th>
                  <th>R</th>
                  <th>Hard SL</th>
                  <th>Trail EMA</th>
                  <th>Days</th>
                  <th>Action</th>
                </tr>
              </thead>
              <tbody>
                {openPos.map((pos) => (
                  <tr key={pos.symbol}>
                    <td className="left">
                      <a
                        className={styles.symLink}
                        href={`https://www.tradingview.com/chart/?symbol=NSE:${encodeURIComponent(pos.symbol)}`}
                        target="_blank"
                        rel="noopener noreferrer"
                      >
                        {pos.symbol}
                      </a>
                      <span className={styles.subText}>{pos.name}</span>
                    </td>
                    <td className="left">
                      <span className={`${styles.tag} ${pos.sec_idx_above50 ? styles.tagBull : styles.tagWarn}`}>
                        {pos.sector}
                      </span>
                    </td>
                    <td>{pos.entry_date}</td>
                    <td>{pos.qty}</td>
                    <td>{fmtPx(pos.entry_px)}</td>
                    <td>
                      <b>{fmtPx(pos.ltp)}</b>
                      <span className={styles.subText}>{pos.ltp_time}</span>
                    </td>
                    <td>{fmtInr(pos.invested)}</td>
                    <td className={pos.running_pnl >= 0 ? styles.pos : styles.neg}>
                      <b>{fmtInr(pos.running_pnl, true)}</b>
                    </td>
                    <td className={pos.running_pct >= 0 ? styles.pos : styles.neg}>
                      <b>{fmtPct(pos.running_pct)}</b>
                    </td>
                    <td className={pos.running_r >= 0 ? styles.pos : styles.neg}>
                      {pos.running_r >= 0 ? `+${pos.running_r.toFixed(2)}R` : `${pos.running_r.toFixed(2)}R`}
                    </td>
                    <td className={styles.neg}>
                      {fmtPx(pos.cur_sl)}
                      <span className={styles.subText}>-{pos.sl_dist_pct.toFixed(1)}%</span>
                    </td>
                    <td>
                      <span className={`${styles.tag} ${pos.active_trail === "EMA21" ? styles.tagWarn : styles.tagInfo}`}>
                        {pos.active_trail === "EMA21" ? `21E ${fmtPx(pos.ema21)}` : `50E ${fmtPx(pos.ema50)}`}
                      </span>
                      {pos.queued_exit && <span className={`${styles.tag} ${styles.tagBear}`} style={{ marginLeft: 4 }}>EXIT 09:16</span>}
                    </td>
                    <td>{pos.hold_days}d</td>
                    <td>
                      <button
                        className={`${styles.btn} ${styles.btnDanger} ${styles.btnSm}`}
                        onClick={() => sendControl("CLOSE_POSITION", pos.symbol)}
                        disabled={busy}
                      >
                        Close
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      )}

      {/* TAB 2: CLOSED TRADES HISTORY */}
      {tab === "CLOSED" && (
        <div className={styles.panel}>
          {closedTrades.length === 0 ? (
            <div className={styles.empty}>No closed swing trades recorded yet. Completed trades will appear here with full P&amp;L, R-multiple, and exit reason.</div>
          ) : (
            <table className={styles.table}>
              <thead>
                <tr>
                  <th className="left">Stock</th>
                  <th className="left">Sector</th>
                  <th>Entry Date</th>
                  <th>Exit Date</th>
                  <th>Days</th>
                  <th>Qty</th>
                  <th>Entry</th>
                  <th>Exit</th>
                  <th>Closed P&amp;L</th>
                  <th>Return %</th>
                  <th>R</th>
                  <th className="left">Exit Reason</th>
                </tr>
              </thead>
              <tbody>
                {closedTrades.map((tr) => (
                  <tr key={tr.trade_id}>
                    <td className="left">
                      <a
                        className={styles.symLink}
                        href={`https://www.tradingview.com/chart/?symbol=NSE:${encodeURIComponent(tr.symbol)}`}
                        target="_blank"
                        rel="noopener noreferrer"
                      >
                        {tr.symbol}
                      </a>
                      <span className={styles.subText}>{tr.name}</span>
                    </td>
                    <td className="left"><span className={`${styles.tag} ${styles.tagMuted}`}>{tr.sector}</span></td>
                    <td>{tr.entry_date}</td>
                    <td>{tr.exit_date}</td>
                    <td>{tr.hold_days}d</td>
                    <td>{tr.qty}</td>
                    <td>{fmtPx(tr.entry_px)}</td>
                    <td>{fmtPx(tr.exit_px)}</td>
                    <td className={tr.pnl_rs >= 0 ? styles.pos : styles.neg}><b>{fmtInr(tr.pnl_rs, true)}</b></td>
                    <td className={tr.ret_pct >= 0 ? styles.pos : styles.neg}><b>{fmtPct(tr.ret_pct)}</b></td>
                    <td className={tr.r_mult >= 0 ? styles.pos : styles.neg}>
                      {tr.r_mult >= 0 ? `+${tr.r_mult.toFixed(2)}R` : `${tr.r_mult.toFixed(2)}R`}
                    </td>
                    <td className="left">
                      <span className={`${styles.tag} ${tr.pnl_rs >= 0 ? styles.tagBull : styles.tagBear}`}>
                        {tr.exit_reason}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      )}

      {/* TAB 3: READY WATCHLIST & TODAY'S 15:18 BREAKOUTS */}
      {tab === "WATCHLIST" && (
        <div style={{ display: "grid", gap: 14 }}>
          {todayBo.length > 0 && (
            <div className={styles.panel}>
              <table className={styles.table}>
                <thead>
                  <tr>
                    <th className="left">Today&apos;s 15:18 Breakouts</th>
                    <th className="left">Sector</th>
                    <th>Score</th>
                    <th>Close</th>
                    <th>vs Pivot</th>
                    <th>Vol x50</th>
                    <th>RS</th>
                    <th className="left">Bot Action</th>
                  </tr>
                </thead>
                <tbody>
                  {todayBo.map((b) => (
                    <tr key={b.symbol}>
                      <td className="left"><b>{b.symbol}</b></td>
                      <td className="left">{b.sector}</td>
                      <td>{b.score.toFixed(1)}</td>
                      <td>{fmtPx(b.close)}</td>
                      <td className={styles.pos}>{fmtPct(b.dist_piv_pct)}</td>
                      <td className={styles.pos}>{b.vol_ratio.toFixed(2)}x</td>
                      <td>{b.rs_rating.toFixed(0)}</td>
                      <td className="left">
                        <span className={`${styles.tag} ${b.action_status.startsWith("ENTERED") ? styles.tagBull : styles.tagWarn}`}>
                          {b.action_status}
                        </span>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          <div className={styles.panel}>
            {ready.length === 0 ? (
              <div className={styles.empty}>No stocks currently meet all S9 Balanced pre-breakout criteria (RS ≥ 85, Top 40% sector, Double RS, within 4.5% of Pivot).</div>
            ) : (
              <table className={styles.table}>
                <thead>
                  <tr>
                    <th className="left">Stock (Ready for 15:18)</th>
                    <th className="left">Sector</th>
                    <th>Score</th>
                    <th>Close</th>
                    <th>Pivot</th>
                    <th>To Pivot</th>
                    <th>From 52W</th>
                    <th>Base%</th>
                    <th>RS</th>
                    <th>VCP</th>
                    <th>ADTV Cr</th>
                    <th>Planned SL</th>
                    <th>Risk%</th>
                  </tr>
                </thead>
                <tbody>
                  {ready.map((r) => (
                    <tr key={r.symbol}>
                      <td className="left">
                        <a
                          className={styles.symLink}
                          href={`https://www.tradingview.com/chart/?symbol=NSE:${encodeURIComponent(r.symbol)}`}
                          target="_blank"
                          rel="noopener noreferrer"
                        >
                          {r.symbol}
                        </a>
                        <span className={styles.subText}>{r.name}</span>
                      </td>
                      <td className="left">
                        <span className={`${styles.tag} ${styles.tagBull}`}>#{r.sec_rank} {r.sector}</span>
                      </td>
                      <td><b>{r.setup_score.toFixed(1)}</b></td>
                      <td>{fmtPx(r.close)}</td>
                      <td><b>{fmtPx(r.pivot)}</b></td>
                      <td className={r.dist_piv_pct >= 0 ? styles.pos : styles.muted}>{fmtPct(r.dist_piv_pct)}</td>
                      <td>{r.pct_52w.toFixed(1)}%</td>
                      <td>{r.base_depth_pct.toFixed(1)}%</td>
                      <td className={styles.pos}><b>{r.rs_rating.toFixed(0)}</b></td>
                      <td>{r.vcp_score.toFixed(0)}</td>
                      <td>₹{r.adtv20_cr.toFixed(0)}</td>
                      <td className={styles.neg}>{fmtPx(r.planned_sl)}</td>
                      <td>{r.planned_risk_pct.toFixed(1)}%</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        </div>
      )}

      {/* TAB 4: SECTOR MOMENTUM (OFFICIAL NIFTY SECTORAL INDICES) */}
      {tab === "SECTORS" && (
        <div className={styles.secGrid}>
          {sectors.map((s) => (
            <div key={s.sector} className={styles.secCard}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 6 }}>
                <b>#{s.rank} {s.sector}</b>
                <span className={`${styles.tag} ${s.is_top && s.idx_trend_ok && s.idx_beats_n500 ? styles.tagBull : styles.tagMuted}`}>
                  Score {s.score.toFixed(1)}
                </span>
              </div>
              <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginTop: 8 }}>
                <span className={`${styles.tag} ${s.idx_trend_ok ? styles.tagBull : styles.tagBear}`}>
                  Idx {s.idx_trend_ok ? "> 21E & 50E ✓" : "Weak ✗"}
                </span>
                <span className={`${styles.tag} ${s.idx_beats_n500 ? styles.tagInfo : styles.tagMuted}`}>
                  3M {s.idx_ret63_pct >= 0 ? `+${s.idx_ret63_pct}%` : `${s.idx_ret63_pct}%`} {s.idx_beats_n500 ? "> N500" : "< N500"}
                </span>
              </div>
              <div style={{ display: "flex", justifyContent: "space-between", marginTop: 8, fontSize: 12, color: "#94a3b8" }}>
                <span>Stocks: <b style={{ color: "#e6edf7" }}>{s.stocks}</b></span>
                <span>Med RS: <b style={{ color: "#e6edf7" }}>{s.median_rs.toFixed(0)}</b></span>
                <span>&gt;50E: <b style={{ color: "#e6edf7" }}>{s.pct_above_50.toFixed(0)}%</b></span>
              </div>
              <div className={styles.barBg}>
                <div className={styles.barFill} style={{ width: `${Math.min(100, Math.max(0, s.pct_above_50))}%` }} />
              </div>
            </div>
          ))}
        </div>
      )}

      {/* TAB 5: 3-YEAR BACKTEST & LIVE EQUITY CURVE */}
      {tab === "BACKTEST" && (
        <div className={styles.btWrap}>
          {bt && (
            <div className={styles.card}>
              <h3>Verified 3-Year All-NSE Backtest ({bt.window})</h3>
              <p className={styles.muted} style={{ marginTop: 0, fontSize: 12 }}>
                {bt.strategy} · {bt.universe} · 0.30% RT slippage+brokerage
              </p>
              <table className={styles.table}>
                <tbody>
                  <tr><td className="left">Total Return (₹10L Start)</td><td className={styles.pos}><b>+{bt.total_ret_pct}%</b> (vs Nifty 500 +{bt.n500_ret_pct}%)</td></tr>
                  <tr><td className="left">CAGR / Calmar Ratio</td><td><b>+{bt.cagr_pct}%</b> / <b>{bt.calmar}</b></td></tr>
                  <tr><td className="left">Profit Factor / Expectancy</td><td className={styles.pos}><b>{bt.profit_factor}</b> / <b>+{bt.expectancy_r}R</b></td></tr>
                  <tr><td className="left">Closed Trades / Win Rate</td><td>{bt.trades} trades / <b>{bt.win_rate_pct}%</b></td></tr>
                  <tr><td className="left">Max Drawdown / Max Loss Streak</td><td className={styles.neg}><b>{bt.max_dd_pct}%</b> / {bt.max_streak} trades</td></tr>
                </tbody>
              </table>
            </div>
          )}

          {bt && (
            <div className={styles.card}>
              <h3>Yearly Net P&amp;L Breakdown (All 3 Years Profitable)</h3>
              <table className={styles.table}>
                <thead><tr><th className="left">Year</th><th>Net P&amp;L (₹10L Portfolio)</th></tr></thead>
                <tbody>
                  {bt.yearly.map((y) => (
                    <tr key={y.year}>
                      <td className="left"><b>{y.year}</b></td>
                      <td className={y.net_pnl_rs >= 0 ? styles.pos : styles.neg}><b>{fmtInr(y.net_pnl_rs, true)}</b></td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {eqCurve.length > 0 && (
                <div style={{ marginTop: 14 }}>
                  <div className={styles.kpiLbl}>Live Paper Equity History ({eqCurve.length} sessions)</div>
                  <div className={styles.kpiSub}>
                    Latest: <b>{eqCurve[eqCurve.length - 1].date}</b> · Equity <b>{fmtInr(eqCurve[eqCurve.length - 1].equity)}</b> (
                    {fmtPct(eqCurve[eqCurve.length - 1].ret_pct)})
                  </div>
                </div>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
