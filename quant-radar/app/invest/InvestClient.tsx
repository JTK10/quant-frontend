"use client";

import { useCallback, useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { Lock, Pause, Play, RefreshCw, ShieldAlert, ShieldCheck, XCircle } from "lucide-react";
import { buildTradingChartsUrl } from "@/utils/tradingCharts";

export type InvestPosition = {
  symbol: string;
  qty: number;
  entry_px: number;
  last_close: number;
  peak_close: number;
  entry_date: string;
  sleeve: string;
  sector: string;
  grade: string;
  running_pct: number;
  running_pnl_rs: number;
  days_held: number;
  ltcg_guard?: boolean;
  trail_stop_px: number;
};

export type InvestOrder = {
  id: string;
  date: string;
  side: "BUY" | "SELL";
  symbol: string;
  sleeve: string;
  sector: string;
  grade?: string;
  fund_score?: number;
  signal_close: number;
  target_rs: number;
  est_qty?: number;
  reason: string;
  status: string;
};

export type InvestCandidate = {
  symbol: string;
  sleeve: string;
  sector: string;
  close: number;
  pct_from_52w: number;
  ret126_pct: number;
  ret252_pct: number;
  avg_deliv_pct20: number;
  vol60_pct_ann: number;
  roce: number | null;
  roe: number | null;
  sales_ttm: number | null;
  profit_ttm: number | null;
  pe: number | null;
  peg: number | null;
  de_ratio: number | null;
  is_financial?: boolean;
  fund_score: number;
  grade: string;
  notes: string;
  screener_url?: string;
  verdict?: string;
  confidence?: number;
  bull?: string;
  bear?: string;
  key_catalyst?: string;
  invalidation?: string;
  ai_active?: boolean;
  bulk_block?: string[];
};

export type InvestSnapshot = {
  as_of_date: string;
  updated_ist: string;
  mode: "AUTO" | "PAPER" | "PAUSED";
  regime: {
    bull: boolean;
    breadth_200_pct: number;
    nifty_above_200: boolean;
    universe_count: number;
  };
  portfolio: {
    capital_rs: number;
    cash_rs: number;
    reserved_cash_rs?: number;
    intraday_reserve_rs?: number;
    kite_live_balance_rs?: number | null;
    invested_rs: number;
    liquid_etf_rs?: number;
    gold_etf_rs?: number;
    equity_total_value_rs?: number;
    mf_invested_rs?: number;
    mf_current_value_rs?: number;
    mf_pnl_rs?: number;
    mf_budget_rs?: number;
    mf_target_rs?: number;
    mf_auto_enabled?: boolean;
    total_value_rs: number;
    combined_wealth_rs?: number;
    running_pnl_rs: number;
    realized_pnl_rs: number;
    open_count: number;
    submitted_count?: number;
    max_positions: number;
    treasury_enabled?: boolean;
    last_sync_ist?: string | null;
    ai_enabled: boolean;
    kite_token_ready: boolean;
    kite_login_url?: string | null;
  };
  treasury?: {
    liquid_etf?: { symbol: string; qty: number; avg_px: number; last_px: number };
    gold_etf?: { symbol: string; qty: number; avg_px: number; last_px: number };
    mf?: {
      budget_rs?: number;
      auto_enabled?: boolean;
      invested_rs: number;
      last_mf_date?: string | null;
      last_monitor_ist?: string | null;
      intraday_benchmarks?: Record<string, number>;
      orders?: Array<{
        date: string;
        isin: string;
        name: string;
        amount_rs: number;
        est_units?: number;
        score?: number;
        trigger?: string;
        status?: string;
        order_id: string;
      }>;
      funds?: Array<{
        isin: string;
        amfi_code?: number;
        name: string;
        category?: string;
        weight: number;
        min_rs?: number;
        invested_rs: number;
        units?: number;
        avg_nav?: number;
        last_buy_date?: string | null;
        last_nav?: number;
        last_nav_date?: string | null;
        dd_52w_pct?: number;
        vs_sma50_pct?: number;
        vs_sma200_pct?: number;
        rsi14?: number;
        vs_cost_pct?: number | null;
        opportunity_score?: number;
        recommended_tranche_rs?: number;
        action_label?: string;
        rationale?: string;
      }>;
    };
    last_sweep_ist?: string | null;
  };
  open_positions: InvestPosition[];
  submitted_orders?: Array<{
    order_id: string;
    kind: string;
    symbol: string;
    req_qty: number;
    limit_px: number;
    reserved_rs?: number;
    accounted_qty?: number;
    date?: string;
  }>;
  pending_orders: InvestOrder[];
  shortlist: InvestCandidate[];
  closed_trades: Array<{
    symbol: string;
    entry_date: string;
    exit_date: string;
    qty: number;
    entry_px: number;
    exit_px: number;
    pnl_rs: number;
    pnl_pct: number;
    reason: string;
    order_id?: string;
  }>;
};

function fmtInr(v: number | null | undefined, signed = false) {
  if (v === null || v === undefined || !Number.isFinite(v)) return "—";
  const prefix = signed && v > 0 ? "+" : v < 0 ? "-" : "";
  return `${prefix}₹${Math.abs(v).toLocaleString("en-IN", { maximumFractionDigits: 0 })}`;
}

function fmtPct(v: number | null | undefined, signed = true) {
  if (v === null || v === undefined || !Number.isFinite(v)) return "—";
  return `${signed && v > 0 ? "+" : ""}${v.toFixed(1)}%`;
}

export default function InvestClient({
  initialData,
  initialError,
}: {
  initialData: InvestSnapshot | null;
  initialError: string | null;
}) {
  const router = useRouter();
  const [data, setData] = useState<InvestSnapshot | null>(initialData);
  const [err, setErr] = useState<string | null>(initialError);
  const [busy, setBusy] = useState(false);
  const [ctrlMsg, setCtrlMsg] = useState<string | null>(null);
  const [filter, setFilter] = useState<"ELITE" | "CORE" | "GROWTH" | "ALL">("ELITE");
  const [showKiteBox, setShowKiteBox] = useState(false);
  const [kiteTokenInput, setKiteTokenInput] = useState("");
  const [budgetInput, setBudgetInput] = useState(String(initialData?.portfolio?.capital_rs ?? 200000));
  const [mfBudgetInput, setMfBudgetInput] = useState(
    String(initialData?.portfolio?.mf_budget_rs ?? initialData?.treasury?.mf?.budget_rs ?? 500000),
  );
  const [reserveInput, setReserveInput] = useState(String(initialData?.portfolio?.intraday_reserve_rs ?? 0));

  useEffect(() => {
    if (!data) return;
    setBudgetInput(String(data.portfolio.capital_rs ?? 200000));
    setMfBudgetInput(String(data.portfolio.mf_budget_rs ?? data.treasury?.mf?.budget_rs ?? 500000));
    setReserveInput(String(data.portfolio.intraday_reserve_rs ?? 0));
  }, [data]);

  const refresh = useCallback(async () => {
    setBusy(true);
    setErr(null);
    try {
      const r = await fetch("/api/invest?fresh=1", { cache: "no-store" });
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      setData((await r.json()) as InvestSnapshot);
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Refresh failed");
    } finally {
      setBusy(false);
    }
  }, []);

  const sendCtrl = async (action: string, symbol?: string, requestToken?: string, amountRs?: number) => {
    setBusy(true);
    setCtrlMsg(null);
    try {
      const r = await fetch("/api/invest-control", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action, symbol, request_token: requestToken, amount_rs: amountRs }),
      });
      const j = await r.json();
      if (!r.ok) throw new Error(j?.error || `HTTP ${r.status}`);
      setCtrlMsg(
        action === "SET_KITE_REQUEST_TOKEN"
          ? "Kite token sent to VM2 — exchange & Telegram confirmation will arrive within ~2 min."
          : `Command queued: ${action}${symbol ? ` ${symbol}` : ""} (VM2 syncs every ≤2 min — click Refresh shortly).`,
      );
      if (action === "SET_KITE_REQUEST_TOKEN") {
        setKiteTokenInput("");
        setShowKiteBox(false);
      }
    } catch (e) {
      setCtrlMsg(e instanceof Error ? e.message : "Command failed");
    } finally {
      setBusy(false);
    }
  };

  const lockVault = async () => {
    setBusy(true);
    try {
      await fetch("/api/invest-auth", { method: "DELETE" });
      router.refresh();
    } finally {
      setBusy(false);
    }
  };

  const shortlist = (data?.shortlist ?? []).filter((c) => {
    if (filter === "ELITE") return c.grade === "A+" || c.grade === "A";
    if (filter === "CORE") return c.sleeve.includes("S3");
    if (filter === "GROWTH") return c.sleeve.includes("KEY59") || c.sleeve.includes("S4") || c.sleeve.includes("S2");
    return true;
  });

  const queued = (data?.pending_orders ?? []).filter((o) => o.status === "QUEUED");

  return (
    <div className="mx-auto max-w-[1440px] space-y-5 p-4 text-slate-200 lg:p-6">
      <header className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-800 bg-[#0b1220] p-4">
        <div>
          <div className="flex flex-wrap items-center gap-2.5">
            <h1 className="text-lg font-bold tracking-tight text-slate-50">Invest AI · NSE Committee &amp; Kite CNC</h1>
            {data && (
              <>
                <span className={`rounded-md px-2 py-0.5 text-xs font-bold ${data.regime.bull ? "bg-emerald-950 text-emerald-300" : "bg-rose-950 text-rose-300"}`}>
                  {data.regime.bull ? "BULL REGIME" : "DEFENSIVE"} · Breadth {data.regime.breadth_200_pct}%
                </span>
                <span className={`rounded-md px-2 py-0.5 text-xs font-bold ${data.mode === "AUTO" ? "bg-cyan-950 text-cyan-300" : data.mode === "PAPER" ? "bg-amber-950 text-amber-300" : "bg-rose-950 text-rose-300"}`}>
                  MODE: {data.mode}
                </span>
                <span className={`rounded-md px-2 py-0.5 text-xs font-semibold ${data.portfolio.kite_token_ready ? "bg-emerald-950/70 text-emerald-300" : "bg-amber-950/70 text-amber-300"}`}>
                  Kite Token: {data.portfolio.kite_token_ready ? "Ready" : "Needs Login"}
                </span>
                <span className="rounded-md bg-slate-800 px-2 py-0.5 text-xs text-slate-300">
                  AI Debate: {data.portfolio.ai_enabled ? "Gemini Active" : "Quant + Fundamental"}
                </span>
              </>
            )}
          </div>
          <p className="mt-1 text-xs text-slate-400">
            EOD NSE Delivery + Stage-2 RS + Institutional Block + Screener Fundamental Audit · Automated 09:25 IST Kite CNC (No-Chase &gt;+3.5% gap guard)
            {data ? ` · As of ${data.as_of_date} (${data.updated_ist})` : ""}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={refresh}
            disabled={busy}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs font-medium text-slate-200 hover:border-cyan-600 disabled:opacity-50"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${busy ? "animate-spin" : ""}`} /> Refresh
          </button>
          {data?.mode === "PAUSED" ? (
            <button
              type="button"
              onClick={() => sendCtrl("RESUME_BOT")}
              disabled={busy}
              className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-700 bg-emerald-950/60 px-3 py-1.5 text-xs font-semibold text-emerald-300 hover:bg-emerald-900/60"
            >
              <Play className="h-3.5 w-3.5" /> Resume Auto
            </button>
          ) : (
            <button
              type="button"
              onClick={() => sendCtrl("PAUSE_BOT")}
              disabled={busy}
              className="inline-flex items-center gap-1.5 rounded-lg border border-amber-700 bg-amber-950/60 px-3 py-1.5 text-xs font-semibold text-amber-300 hover:bg-amber-900/60"
            >
              <Pause className="h-3.5 w-3.5" /> Pause
            </button>
          )}
          <button
            type="button"
            onClick={() => setShowKiteBox((v) => !v)}
            className="inline-flex items-center gap-1.5 rounded-lg border border-cyan-700 bg-cyan-950/60 px-3 py-1.5 text-xs font-semibold text-cyan-200 hover:bg-cyan-900/60"
          >
            Connect Kite Today
          </button>
          <button
            type="button"
            onClick={() => sendCtrl("KILL_ALL")}
            disabled={busy}
            className="inline-flex items-center gap-1.5 rounded-lg border border-rose-800 bg-rose-950/60 px-3 py-1.5 text-xs font-semibold text-rose-300 hover:bg-rose-900/60"
          >
            <ShieldAlert className="h-3.5 w-3.5" /> Kill Buys
          </button>
          <button
            type="button"
            onClick={lockVault}
            disabled={busy}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs font-semibold text-slate-300 hover:border-amber-600 hover:text-amber-300 disabled:opacity-50"
          >
            <Lock className="h-3.5 w-3.5" /> Lock
          </button>
        </div>
      </header>

      {(err || ctrlMsg) && (
        <div className={`rounded-lg border px-3.5 py-2 text-xs ${err ? "border-rose-800 bg-rose-950/50 text-rose-200" : "border-cyan-800 bg-cyan-950/50 text-cyan-200"}`}>
          {err || ctrlMsg}
        </div>
      )}

      {showKiteBox && (
        <section className="rounded-xl border border-cyan-800/70 bg-[#0b1220] p-4 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h2 className="text-sm font-bold text-cyan-300">Connect Zerodha Kite (Today&apos;s CNC Session)</h2>
              <p className="text-xs text-slate-400">
                1. Click Login to sign in on Zerodha Kite · 2. Copy the redirected URL (or <code>request_token</code>) · 3. Paste below before 09:24 IST. VM2 exchanges it via whitelisted IP <code>10.0.0.13</code>.
              </p>
            </div>
            {data?.portfolio.kite_login_url && (
              <a
                href={data.portfolio.kite_login_url}
                target="_blank"
                rel="noopener noreferrer"
                className="rounded-lg bg-cyan-600 px-3 py-1.5 text-xs font-bold text-slate-950 hover:bg-cyan-500"
              >
                Open Zerodha Kite Login ↗
              </a>
            )}
          </div>
          <div className="flex flex-wrap gap-2">
            <input
              type="text"
              value={kiteTokenInput}
              onChange={(e) => setKiteTokenInput(e.target.value)}
              placeholder="Paste redirected URL (?request_token=...) or raw request_token"
              className="min-w-[280px] flex-1 rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-slate-100 placeholder:text-slate-500"
            />
            <button
              type="button"
              disabled={busy || !kiteTokenInput.trim()}
              onClick={() => sendCtrl("SET_KITE_REQUEST_TOKEN", undefined, kiteTokenInput.trim())}
              className="rounded-lg border border-emerald-700 bg-emerald-950/70 px-4 py-1.5 text-xs font-semibold text-emerald-300 hover:bg-emerald-900/70 disabled:opacity-40"
            >
              Save Today&apos;s Token
            </button>
          </div>
        </section>
      )}

      {!data ? (
        <div className="rounded-xl border border-slate-800 bg-[#0b1220] p-8 text-center text-sm text-slate-400">
          Waiting for the first VM2 EOD Invest AI snapshot to publish.
        </div>
      ) : (
        <>
          <section className="grid grid-cols-2 gap-3 lg:grid-cols-5">
            <div className="rounded-xl border border-slate-800 bg-[#0b1220] p-3.5">
              <div className="text-[11px] uppercase text-slate-400">Equity Pool Value</div>
              <div className="mt-1 text-lg font-bold tabular-nums text-slate-50">
                {fmtInr(data.portfolio.equity_total_value_rs ?? data.portfolio.total_value_rs)}
              </div>
              <div className="text-[11px] text-slate-400">
                Start {fmtInr(data.portfolio.capital_rs)} · Cash {fmtInr(data.portfolio.cash_rs)}
              </div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0b1220] p-3.5">
              <div className="text-[11px] uppercase text-slate-400">Direct MF Value</div>
              <div className="mt-1 text-lg font-bold tabular-nums text-emerald-300">
                {fmtInr(data.portfolio.mf_current_value_rs ?? data.portfolio.mf_invested_rs ?? 0)}
              </div>
              <div className="text-[11px] text-slate-400">
                Cost {fmtInr(data.portfolio.mf_invested_rs ?? 0)} · P&amp;L {fmtInr(data.portfolio.mf_pnl_rs ?? 0, true)}
              </div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0b1220] p-3.5">
              <div className="text-[11px] uppercase text-slate-400">Equity P&amp;L</div>
              <div className={`mt-1 text-lg font-bold tabular-nums ${data.portfolio.running_pnl_rs >= 0 ? "text-emerald-400" : "text-rose-400"}`}>
                {fmtInr(data.portfolio.running_pnl_rs, true)}
              </div>
              <div className="text-[11px] text-slate-400">Realized {fmtInr(data.portfolio.realized_pnl_rs, true)}</div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0b1220] p-3.5">
              <div className="text-[11px] uppercase text-slate-400">Open CNC Holdings</div>
              <div className="mt-1 text-lg font-bold tabular-nums text-slate-50">
                {data.portfolio.open_count} / {data.portfolio.max_positions}
              </div>
              <div className="text-[11px] text-slate-400">
                5 Core · 5 Growth{(data.portfolio.submitted_count ?? 0) > 0 ? ` · ${data.portfolio.submitted_count} In-Flight` : ""}
              </div>
            </div>
            <div className="rounded-xl border border-slate-800 bg-[#0b1220] p-3.5">
              <div className="text-[11px] uppercase text-slate-400">Queued 09:25 · F&amp;O Floor</div>
              <div className="mt-1 text-lg font-bold tabular-nums text-cyan-300">{queued.length} Queued</div>
              <div className="text-[11px] text-slate-400">
                Floor {fmtInr(data.portfolio.intraday_reserve_rs ?? 0)}
                {data.portfolio.kite_live_balance_rs !== null && data.portfolio.kite_live_balance_rs !== undefined
                  ? ` · Kite ${fmtInr(data.portfolio.kite_live_balance_rs)}`
                  : ""}
              </div>
            </div>
          </section>

          <section className="rounded-xl border border-emerald-900/60 bg-[#0b1220] p-4 space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h2 className="text-sm font-bold text-emerald-300">Agent 7 · Fund Manager &amp; Wealth Treasury (Ring-Fenced from Intraday)</h2>
                <p className="text-[11px] text-slate-400">
                  Active Equity ({fmtInr(data.portfolio.capital_rs)}): AI Stocks + {data.treasury?.liquid_etf?.symbol || "LIQUIDCASE"} / {data.treasury?.gold_etf?.symbol || "GOLDBEES"} · Separate Direct MF Pool ({fmtInr(data.portfolio.mf_budget_rs ?? data.treasury?.mf?.budget_rs ?? 500000)}) · Untouchable F&amp;O Margin Floor ({fmtInr(data.portfolio.intraday_reserve_rs ?? 0)})
                  {data.portfolio.last_sync_ist ? ` · Broker Sync ${data.portfolio.last_sync_ist}` : ""}
                </p>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <input
                  type="number"
                  min={0}
                  step={25000}
                  value={reserveInput}
                  onChange={(e) => setReserveInput(e.target.value)}
                  className="w-28 rounded-lg border border-amber-800/70 bg-slate-950 px-2.5 py-1 text-xs tabular-nums text-amber-200"
                  aria-label="Untouchable Intraday F&O Margin Reserve Floor in INR"
                  title="Invest AI will never spend Kite live balance below this floor"
                />
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => sendCtrl("SET_INTRADAY_RESERVE", undefined, undefined, Number(reserveInput))}
                  className="rounded-lg border border-amber-700 bg-amber-950/60 px-2.5 py-1 text-xs font-semibold text-amber-300 hover:bg-amber-900/60"
                >
                  Set F&amp;O Floor (₹)
                </button>
                <input
                  type="number"
                  min={20000}
                  step={10000}
                  value={budgetInput}
                  onChange={(e) => setBudgetInput(e.target.value)}
                  className="w-28 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1 text-xs tabular-nums text-slate-100"
                  aria-label="Active Equity Capital Budget in INR"
                />
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => sendCtrl("SET_CAPITAL_BUDGET", undefined, undefined, Number(budgetInput))}
                  className="rounded-lg border border-emerald-700 bg-emerald-950/60 px-2.5 py-1 text-xs font-semibold text-emerald-300 hover:bg-emerald-900/60"
                >
                  Set Equity (₹)
                </button>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => sendCtrl("TOGGLE_TREASURY")}
                  className={`rounded-lg border px-2.5 py-1 text-xs font-semibold ${data.portfolio.treasury_enabled !== false ? "border-cyan-700 bg-cyan-950/60 text-cyan-200" : "border-slate-700 bg-slate-900 text-slate-400"}`}
                >
                  ETF Sweep: {data.portfolio.treasury_enabled !== false ? "ON" : "OFF"}
                </button>
              </div>
            </div>

            <div className="grid grid-cols-2 gap-2.5 lg:grid-cols-5 text-xs">
              <div className="rounded-lg border border-slate-800 bg-[#09101c] p-2.5">
                <div className="text-[10px] uppercase text-slate-400">Active Stocks</div>
                <div className="mt-0.5 font-bold tabular-nums text-slate-100">{fmtInr(data.portfolio.invested_rs)}</div>
              </div>
              <div className="rounded-lg border border-slate-800 bg-[#09101c] p-2.5">
                <div className="text-[10px] uppercase text-slate-400">Liquid ETF ({data.treasury?.liquid_etf?.symbol || "LIQUIDCASE"})</div>
                <div className="mt-0.5 font-bold tabular-nums text-cyan-300">{fmtInr(data.portfolio.liquid_etf_rs ?? 0)}</div>
              </div>
              <div className="rounded-lg border border-slate-800 bg-[#09101c] p-2.5">
                <div className="text-[10px] uppercase text-slate-400">Gold Hedge ({data.treasury?.gold_etf?.symbol || "GOLDBEES"})</div>
                <div className="mt-0.5 font-bold tabular-nums text-amber-300">{fmtInr(data.portfolio.gold_etf_rs ?? 0)}</div>
              </div>
              <div className="rounded-lg border border-slate-800 bg-[#09101c] p-2.5">
                <div className="text-[10px] uppercase text-slate-400">Direct MF Deployed</div>
                <div className="mt-0.5 font-bold tabular-nums text-emerald-300">
                  {fmtInr(data.portfolio.mf_invested_rs ?? 0)}{" "}
                  <span className="text-[10px] font-normal text-slate-400">
                    / {fmtInr(data.portfolio.mf_budget_rs ?? data.treasury?.mf?.budget_rs ?? 500000)}
                  </span>
                </div>
              </div>
              <div className="rounded-lg border border-slate-800 bg-[#09101c] p-2.5">
                <div className="text-[10px] uppercase text-slate-400">Free Equity Cash</div>
                <div className="mt-0.5 font-bold tabular-nums text-slate-100">{fmtInr(data.portfolio.cash_rs)}</div>
              </div>
            </div>

            <div className="rounded-lg border border-slate-800/90 bg-[#080f1b] p-3 space-y-2.5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <div className="text-xs font-bold text-cyan-300">
                    Dynamic Direct Mutual Fund Manager · Daily 14:15 IST Monitor (Same-Day Coin NAV)
                  </div>
                  <div className="text-[11px] text-slate-400">
                    4 nimble AMC-diversified Direct Growth funds · Staggered dip-buying &amp; cost-averaging ·{" "}
                    {data.treasury?.mf?.last_monitor_ist ? `Last scan ${data.treasury.mf.last_monitor_ist}` : "Awaiting first 14:15 scan"}
                  </div>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <input
                    type="number"
                    min={25000}
                    step={25000}
                    value={mfBudgetInput}
                    onChange={(e) => setMfBudgetInput(e.target.value)}
                    className="w-28 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1 text-xs tabular-nums text-slate-100"
                    aria-label="Dedicated Direct Mutual Fund Budget in INR"
                  />
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => sendCtrl("SET_MF_BUDGET", undefined, undefined, Number(mfBudgetInput))}
                    className="rounded-lg border border-emerald-700 bg-emerald-950/60 px-2.5 py-1 text-xs font-semibold text-emerald-300 hover:bg-emerald-900/60"
                  >
                    Set MF Budget (₹)
                  </button>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => sendCtrl("TOGGLE_MF_AUTO")}
                    className={`rounded-lg border px-2.5 py-1 text-xs font-semibold ${(data.portfolio.mf_auto_enabled ?? data.treasury?.mf?.auto_enabled) !== false ? "border-emerald-700 bg-emerald-950/60 text-emerald-200" : "border-slate-700 bg-slate-900 text-slate-400"}`}
                  >
                    MF 14:15 Auto: {(data.portfolio.mf_auto_enabled ?? data.treasury?.mf?.auto_enabled) !== false ? "ON" : "OFF"}
                  </button>
                </div>
              </div>

              {(data.treasury?.mf?.funds?.length ?? 0) > 0 && (
                <div className="overflow-x-auto">
                  <table className="w-full text-left text-xs">
                    <thead className="border-b border-slate-800 text-[10px] uppercase text-slate-400">
                      <tr>
                        <th className="py-1.5 pr-3">Direct Growth Fund</th>
                        <th className="py-1.5 pr-3 text-right">Weight / Target</th>
                        <th className="py-1.5 pr-3 text-right">Deployed</th>
                        <th className="py-1.5 pr-3 text-right">NAV / Avg Cost</th>
                        <th className="py-1.5 pr-3 text-right">52W DD · 50-DMA · RSI</th>
                        <th className="py-1.5 pr-3 text-right">Opp Score</th>
                        <th className="py-1.5">14:15 Dynamic Action</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-800/60">
                      {(data.treasury?.mf?.funds ?? []).map((f) => {
                        const mfBud = data.portfolio.mf_budget_rs ?? data.treasury?.mf?.budget_rs ?? 500000;
                        const tgt = mfBud * f.weight;
                        const sc = f.opportunity_score ?? 0;
                        const act = f.action_label || "WAIT_FOR_DIP";
                        const buySignal = act === "CRASH_BUY" || act === "DIP_BUY" || act === "MILD_PULLBACK" || act === "PACE_DEPLOY" || act === "EXECUTED_TODAY";
                        return (
                          <tr key={f.isin} className="hover:bg-slate-900/40">
                            <td className="py-2 pr-3">
                              <div className="font-semibold text-slate-100">{f.name}</div>
                              <div className="text-[10px] text-slate-400">
                                {f.category || "Equity Direct"} · {f.isin}
                              </div>
                            </td>
                            <td className="py-2 pr-3 text-right tabular-nums whitespace-nowrap">
                              <div className="font-semibold text-slate-200">{Math.round(f.weight * 100)}%</div>
                              <div className="text-[10px] text-slate-400">{fmtInr(tgt)}</div>
                            </td>
                            <td className="py-2 pr-3 text-right tabular-nums whitespace-nowrap font-semibold text-emerald-300">
                              {fmtInr(f.invested_rs)}
                            </td>
                            <td className="py-2 pr-3 text-right tabular-nums whitespace-nowrap">
                              <div>{f.last_nav ? `₹${f.last_nav.toFixed(2)}` : "—"}</div>
                              <div className="text-[10px] text-slate-400">
                                {f.avg_nav && f.avg_nav > 0 ? `Avg ₹${f.avg_nav.toFixed(2)}` : "No fills yet"}
                              </div>
                            </td>
                            <td className="py-2 pr-3 text-right tabular-nums whitespace-nowrap text-[11px]">
                              <span className={(f.dd_52w_pct ?? 0) <= -4 ? "text-emerald-300 font-semibold" : "text-slate-300"}>
                                {fmtPct(f.dd_52w_pct)}
                              </span>
                              {" · "}
                              <span className={(f.vs_sma50_pct ?? 0) < 0 ? "text-emerald-300" : "text-slate-400"}>
                                {fmtPct(f.vs_sma50_pct)}
                              </span>
                              {" · "}
                              <span className="text-slate-400">RSI {f.rsi14 !== undefined ? f.rsi14.toFixed(0) : "—"}</span>
                            </td>
                            <td className="py-2 pr-3 text-right tabular-nums whitespace-nowrap">
                              <span className={`rounded px-1.5 py-0.5 text-[11px] font-bold ${sc >= 60 ? "bg-emerald-950 text-emerald-300" : sc >= 40 ? "bg-cyan-950 text-cyan-300" : "bg-slate-800 text-slate-300"}`}>
                                {sc}/100
                              </span>
                            </td>
                            <td className="py-2 text-[11px]">
                              <div className="flex flex-wrap items-center gap-1.5">
                                <span className={`rounded px-1.5 py-0.5 text-[10px] font-bold ${buySignal ? "bg-emerald-950 text-emerald-300" : act === "HOLD_OVERBOUGHT" ? "bg-amber-950 text-amber-300" : "bg-slate-800 text-slate-300"}`}>
                                  {act.replace(/_/g, " ")}
                                  {f.recommended_tranche_rs && f.recommended_tranche_rs > 0 ? ` · ${fmtInr(f.recommended_tranche_rs)}` : ""}
                                </span>
                              </div>
                              {f.rationale && <div className="mt-0.5 text-[10px] text-slate-400">{f.rationale}</div>}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          </section>

          {queued.length > 0 && (
            <section className="rounded-xl border border-cyan-900/60 bg-[#0b1220] p-4">
              <h2 className="mb-3 flex items-center gap-2 text-sm font-bold text-cyan-300">
                <ShieldCheck className="h-4 w-4" /> Pending 09:25 IST Kite CNC Orders ({queued.length})
              </h2>
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead className="border-b border-slate-800 text-[11px] uppercase text-slate-400">
                    <tr>
                      <th className="py-2 pr-3">Side</th>
                      <th className="py-2 pr-3">Stock</th>
                      <th className="py-2 pr-3">Sleeve</th>
                      <th className="py-2 pr-3 text-right">Signal Close</th>
                      <th className="py-2 pr-3 text-right">Est Qty / Value</th>
                      <th className="py-2 pr-3">Reason</th>
                      <th className="py-2 text-right">Action</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-800/70">
                    {queued.map((o) => (
                      <tr key={o.id}>
                        <td className="py-2 pr-3">
                          <span className={`rounded px-1.5 py-0.5 text-[10px] font-bold ${o.side === "BUY" ? "bg-emerald-950 text-emerald-300" : "bg-rose-950 text-rose-300"}`}>
                            {o.side}
                          </span>
                        </td>
                        <td className="py-2 pr-3 font-bold">
                          <a href={buildTradingChartsUrl(o.symbol, o.symbol)} target="_blank" rel="noopener noreferrer" className="text-slate-100 hover:text-cyan-300">
                            {o.symbol}
                          </a>
                        </td>
                        <td className="py-2 pr-3 text-slate-300">{o.sleeve}</td>
                        <td className="py-2 pr-3 text-right tabular-nums">₹{o.signal_close.toFixed(1)}</td>
                        <td className="py-2 pr-3 text-right tabular-nums">
                          {o.side === "BUY" ? `${o.est_qty ?? "—"} · ${fmtInr(o.target_rs)}` : "Full Qty"}
                        </td>
                        <td className="py-2 pr-3 text-slate-300">{o.reason}</td>
                        <td className="py-2 text-right">
                          <button
                            type="button"
                            onClick={() => sendCtrl("SKIP_SYMBOL", o.symbol)}
                            className="inline-flex items-center gap-1 rounded border border-slate-700 px-2 py-0.5 text-[11px] text-slate-300 hover:border-rose-600 hover:text-rose-300"
                          >
                            <XCircle className="h-3 w-3" /> Skip
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          )}

          {data.open_positions.length > 0 && (
            <section className="rounded-xl border border-slate-800 bg-[#0b1220] p-4">
              <h2 className="mb-3 text-sm font-bold text-slate-100">Open CNC Holdings ({data.open_positions.length})</h2>
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead className="border-b border-slate-800 text-[11px] uppercase text-slate-400">
                    <tr>
                      <th className="py-2 pr-3">Stock</th>
                      <th className="py-2 pr-3">Sleeve</th>
                      <th className="py-2 pr-3 text-right">Qty</th>
                      <th className="py-2 pr-3 text-right">Entry / LTP</th>
                      <th className="py-2 pr-3 text-right">P&amp;L</th>
                      <th className="py-2 pr-3 text-right">20% Trail Stop</th>
                      <th className="py-2 pr-3 text-right">Days / LTCG</th>
                      <th className="py-2 text-right">Action</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-800/70">
                    {data.open_positions.map((p) => (
                      <tr key={p.symbol}>
                        <td className="py-2 pr-3 font-bold">
                          <a href={buildTradingChartsUrl(p.symbol, p.symbol)} target="_blank" rel="noopener noreferrer" className="text-slate-100 hover:text-cyan-300">
                            {p.symbol}
                          </a>
                          <div className="text-[10px] font-normal text-slate-400">{p.sector}</div>
                        </td>
                        <td className="py-2 pr-3 text-slate-300">{p.sleeve}</td>
                        <td className="py-2 pr-3 text-right tabular-nums">{p.qty}</td>
                        <td className="py-2 pr-3 text-right tabular-nums">
                          ₹{p.entry_px.toFixed(1)} → ₹{p.last_close.toFixed(1)}
                        </td>
                        <td className={`py-2 pr-3 text-right font-bold tabular-nums ${p.running_pnl_rs >= 0 ? "text-emerald-400" : "text-rose-400"}`}>
                          {fmtInr(p.running_pnl_rs, true)} ({fmtPct(p.running_pct)})
                        </td>
                        <td className="py-2 pr-3 text-right tabular-nums text-amber-300">₹{p.trail_stop_px.toFixed(1)}</td>
                        <td className="py-2 pr-3 text-right tabular-nums">
                          {p.days_held}d {p.ltcg_guard ? <span className="ml-1 rounded bg-emerald-950 px-1 text-[10px] text-emerald-300">LTCG Near</span> : ""}
                        </td>
                        <td className="py-2 text-right">
                          <button
                            type="button"
                            onClick={() => sendCtrl("CLOSE_POSITION", p.symbol)}
                            className="rounded border border-rose-800 bg-rose-950/50 px-2 py-0.5 text-[11px] text-rose-300 hover:bg-rose-900/60"
                          >
                            Queue Sell
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          )}

          <section className="rounded-xl border border-slate-800 bg-[#0b1220] p-4">
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
              <h2 className="text-sm font-bold text-slate-100">Investment Committee Shortlist ({shortlist.length})</h2>
              <div className="flex gap-1.5">
                {(["ELITE", "CORE", "GROWTH", "ALL"] as const).map((k) => (
                  <button
                    key={k}
                    type="button"
                    onClick={() => setFilter(k)}
                    className={`rounded-md border px-2.5 py-1 text-[11px] font-medium ${filter === k ? "border-cyan-500 bg-cyan-950/50 text-cyan-200" : "border-slate-800 bg-slate-900 text-slate-400 hover:text-slate-200"}`}
                  >
                    {k === "ELITE" ? "A+ & A Picks" : k === "CORE" ? "S3 Core" : k === "GROWTH" ? "KEY59 / S4 / S2 Growth" : "All"}
                  </button>
                ))}
              </div>
            </div>

            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-slate-800 text-[11px] uppercase text-slate-400">
                  <tr>
                    <th className="py-2 pr-3">Grade</th>
                    <th className="py-2 pr-3">Stock / Sector</th>
                    <th className="py-2 pr-3">Sleeve</th>
                    <th className="py-2 pr-3 text-right">Close / 52W</th>
                    <th className="py-2 pr-3 text-right">6M / 12M</th>
                    <th className="py-2 pr-3 text-right">ROCE / ROE</th>
                    <th className="py-2 pr-3 text-right">TTM S / P</th>
                    <th className="py-2 pr-3 text-right">P/E · PEG</th>
                    <th className="py-2 pr-3">Committee Notes / AI Memo</th>
                    <th className="py-2 text-right">Links</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/70">
                  {shortlist.map((c) => (
                    <tr key={c.symbol} className="hover:bg-slate-900/50">
                      <td className="py-2.5 pr-3 whitespace-nowrap">
                        <span className={`rounded px-1.5 py-0.5 text-[10px] font-bold ${c.grade === "A+" ? "bg-emerald-950 text-emerald-300" : c.grade === "A" ? "bg-cyan-950 text-cyan-300" : c.grade === "REJECT" ? "bg-rose-950 text-rose-300" : "bg-slate-800 text-slate-300"}`}>
                          {c.grade}
                        </span>{" "}
                        <span className="font-bold tabular-nums">{c.fund_score?.toFixed(0) ?? "—"}</span>
                      </td>
                      <td className="py-2.5 pr-3">
                        <a href={buildTradingChartsUrl(c.symbol, c.symbol)} target="_blank" rel="noopener noreferrer" className="font-bold text-slate-100 hover:text-cyan-300">
                          {c.symbol}
                        </a>
                        <div className="text-[10px] text-slate-400">{c.sector}</div>
                      </td>
                      <td className="py-2.5 pr-3 whitespace-nowrap">
                        <span className="rounded bg-blue-950/70 px-1.5 py-0.5 text-[10px] text-blue-300">{c.sleeve}</span>
                      </td>
                      <td className="py-2.5 pr-3 text-right tabular-nums whitespace-nowrap">
                        ₹{c.close.toFixed(1)}
                        <div className="text-[10px] text-slate-400">52W {fmtPct(c.pct_from_52w)}</div>
                      </td>
                      <td className="py-2.5 pr-3 text-right tabular-nums whitespace-nowrap">
                        {fmtPct(c.ret126_pct)} / {fmtPct(c.ret252_pct)}
                      </td>
                      <td className="py-2.5 pr-3 text-right tabular-nums whitespace-nowrap">
                        {c.roce !== null ? `${c.roce.toFixed(1)}%` : "—"} / {c.roe !== null ? `${c.roe.toFixed(1)}%` : "—"}
                      </td>
                      <td className="py-2.5 pr-3 text-right tabular-nums whitespace-nowrap">
                        {fmtPct(c.sales_ttm)} / {fmtPct(c.profit_ttm)}
                      </td>
                      <td className="py-2.5 pr-3 text-right tabular-nums whitespace-nowrap">
                        {c.pe !== null ? c.pe.toFixed(1) : "—"}
                        <div className="text-[10px] text-slate-400">PEG {c.peg !== null ? c.peg.toFixed(1) : "—"}</div>
                      </td>
                      <td className="max-w-[340px] py-2.5 pr-3 text-[11px] text-slate-300">
                        <div className="flex flex-wrap items-center gap-1.5">
                          {c.verdict && c.verdict !== "PASS" && (
                            <span
                              className={`rounded px-1.5 py-0.5 text-[10px] font-bold ${
                                c.verdict === "STRONG_BUY"
                                  ? "bg-emerald-950 text-emerald-300"
                                  : c.verdict === "WATCH"
                                    ? "bg-amber-950 text-amber-300"
                                    : "bg-cyan-950 text-cyan-300"
                              }`}
                            >
                              {c.verdict.replace(/_/g, " ")}
                              {c.confidence ? ` · ${c.confidence}%` : ""}
                            </span>
                          )}
                          {(c.bulk_block ?? []).map((bb, idx) => (
                            <span key={idx} className="rounded bg-purple-950/80 px-1.5 py-0.5 text-[10px] font-semibold text-purple-300">
                              {bb}
                            </span>
                          ))}
                        </div>
                        <div className="mt-0.5">{c.notes}</div>
                        {c.key_catalyst && <div className="mt-0.5 text-[10px] text-cyan-300">Catalyst: {c.key_catalyst}</div>}
                        {c.ai_active && c.bull && <div className="mt-1 text-[10px] text-emerald-300/90">Bull: {c.bull}</div>}
                        {c.ai_active && c.bear && <div className="text-[10px] text-rose-300/90">Bear: {c.bear}</div>}
                        {c.invalidation && <div className="text-[10px] text-slate-400">Stop/Exit: {c.invalidation}</div>}
                      </td>
                      <td className="py-2.5 text-right whitespace-nowrap">
                        <a href={buildTradingChartsUrl(c.symbol, c.symbol)} target="_blank" rel="noopener noreferrer" className="mr-2 text-cyan-400 hover:underline">
                          Chart ↗
                        </a>
                        <a href={c.screener_url || `https://www.screener.in/company/${c.symbol}/`} target="_blank" rel="noopener noreferrer" className="text-slate-400 hover:text-slate-200 hover:underline">
                          Screener ↗
                        </a>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>

          {((data.submitted_orders?.length ?? 0) > 0 ||
            (data.treasury?.mf?.orders?.length ?? 0) > 0 ||
            data.closed_trades.length > 0) && (
            <section className="grid grid-cols-1 gap-4 lg:grid-cols-2">
              <div className="rounded-xl border border-slate-800 bg-[#0b1220] p-4">
                <h2 className="mb-2.5 text-sm font-bold text-slate-100">
                  Direct Mutual Fund Order Log ({data.treasury?.mf?.orders?.length ?? 0})
                </h2>
                {(data.treasury?.mf?.orders?.length ?? 0) === 0 ? (
                  <div className="text-xs text-slate-400">No Zerodha Coin MF orders placed yet.</div>
                ) : (
                  <div className="overflow-x-auto">
                    <table className="w-full text-left text-xs">
                      <thead className="border-b border-slate-800 text-[10px] uppercase text-slate-400">
                        <tr>
                          <th className="py-1.5 pr-2">Date</th>
                          <th className="py-1.5 pr-2">Fund</th>
                          <th className="py-1.5 pr-2 text-right">Amount</th>
                          <th className="py-1.5 pr-2 text-right">Score</th>
                          <th className="py-1.5">Status / Order ID</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-slate-800/60">
                        {[...(data.treasury?.mf?.orders ?? [])].reverse().slice(0, 15).map((m, i) => (
                          <tr key={`${m.order_id}-${i}`}>
                            <td className="py-1.5 pr-2 whitespace-nowrap text-slate-400">{m.date}</td>
                            <td className="py-1.5 pr-2 font-medium text-slate-200">{m.name}</td>
                            <td className="py-1.5 pr-2 text-right tabular-nums text-emerald-300">{fmtInr(m.amount_rs)}</td>
                            <td className="py-1.5 pr-2 text-right tabular-nums">{m.score ?? "—"}</td>
                            <td className="py-1.5 text-[11px] text-slate-300">
                              <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] font-semibold">
                                {m.status || "PLACED"}
                              </span>{" "}
                              <span className="text-[10px] text-slate-500">{m.order_id}</span>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>

              <div className="rounded-xl border border-slate-800 bg-[#0b1220] p-4">
                <h2 className="mb-2.5 text-sm font-bold text-slate-100">
                  Closed CNC Trades &amp; In-Flight Fills ({data.closed_trades.length + (data.submitted_orders?.length ?? 0)})
                </h2>
                {(data.submitted_orders?.length ?? 0) > 0 && (
                  <div className="mb-3 rounded-lg border border-cyan-900/60 bg-cyan-950/20 p-2.5 text-xs">
                    <div className="font-semibold text-cyan-300">
                      In-Flight Kite Orders Awaiting Fill / 15:40 Sync ({data.submitted_orders?.length})
                    </div>
                    <div className="mt-1 space-y-1">
                      {(data.submitted_orders ?? []).map((so) => (
                        <div key={so.order_id} className="text-[11px] text-slate-300">
                          {so.kind} <b>{so.symbol}</b> · {so.accounted_qty ?? 0}/{so.req_qty} filled @ limit ₹{so.limit_px.toFixed(2)} [{so.order_id}]
                        </div>
                      ))}
                    </div>
                  </div>
                )}
                {data.closed_trades.length === 0 ? (
                  <div className="text-xs text-slate-400">No closed CNC stock trades yet.</div>
                ) : (
                  <div className="overflow-x-auto">
                    <table className="w-full text-left text-xs">
                      <thead className="border-b border-slate-800 text-[10px] uppercase text-slate-400">
                        <tr>
                          <th className="py-1.5 pr-2">Stock</th>
                          <th className="py-1.5 pr-2">Entry → Exit</th>
                          <th className="py-1.5 pr-2 text-right">P&amp;L</th>
                          <th className="py-1.5">Reason</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-slate-800/60">
                        {[...data.closed_trades].reverse().slice(0, 15).map((t, i) => (
                          <tr key={`${t.symbol}-${t.exit_date}-${i}`}>
                            <td className="py-1.5 pr-2 font-semibold text-slate-100">{t.symbol}</td>
                            <td className="py-1.5 pr-2 tabular-nums text-slate-300">
                              ₹{t.entry_px.toFixed(1)} → ₹{t.exit_px.toFixed(1)} ({t.qty})
                            </td>
                            <td className={`py-1.5 pr-2 text-right font-bold tabular-nums ${t.pnl_rs >= 0 ? "text-emerald-400" : "text-rose-400"}`}>
                              {fmtInr(t.pnl_rs, true)} ({fmtPct(t.pnl_pct)})
                            </td>
                            <td className="py-1.5 text-[11px] text-slate-400">{t.reason}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            </section>
          )}
        </>
      )}
    </div>
  );
}
