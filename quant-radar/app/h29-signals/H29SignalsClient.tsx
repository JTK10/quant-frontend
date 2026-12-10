"use client";

import Link from "next/link";
import { useMemo, useState } from "react";
import styles from "./h29-signals.module.css";

export type H29SignalRow = {
  ord: number;
  picked: number;
  cut: string;
  sym: string;
  side: string;
  sector: string;
  pb_num: number;
  rfac: number;
  rfac_rank: number;
  bars_past_pd: number;
  bars_past_3d: number;
  pb_vs_pd_pct: number;
  er: number;
  body: number;
  n50_rac: number;
  sec_score: number;
  oi_wall_pct?: number | null;
  oi_flow?: number | null;
  dte?: number | null;
  strike?: number | null;
  opt_ltp?: number | null;
  lots?: number;
  mfe_pct: number;
  mae_pct: number;
  runner_ret: number;
  runner_rs: string;
  runner_ex: string;
  opt_pnl?: number | null;
};

type Props = {
  dateStr: string;
  isReplay: boolean;
  hasArchiveDay: boolean;
  rows: H29SignalRow[];
  lastCut: string;
  vixChg: number | null;
  asOf: number;
  feedError: string | null;
};

const fmtRs = (v: number | null | undefined) =>
  v === null || v === undefined ? "—" : `${v >= 0 ? "+" : "−"}₹${Math.abs(Math.round(v)).toLocaleString("en-IN")}`;

export default function H29SignalsClient({ dateStr, isReplay, hasArchiveDay, rows, lastCut, vixChg, asOf, feedError }: Props) {
  // Retain last successful same-date live snapshot on transient refresh failure; reset on date change.
  const [cache, setCache] = useState<{ date: string; asOf: number; rows: H29SignalRow[]; error: string | null }>({
    date: dateStr,
    asOf,
    rows,
    error: feedError,
  });

  let active = cache;
  if (cache.date !== dateStr || cache.asOf !== asOf || cache.error !== feedError) {
    const nextRows = feedError ? (cache.date === dateStr ? cache.rows : []) : rows;
    active = { date: dateStr, asOf, rows: nextRows, error: feedError };
    setCache(active);
  }

  const [filter, setFilter] = useState<"ALL" | "PICK1" | "BULL" | "BEAR">("ALL");
  const [query, setQuery] = useState("");
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [notice, setNotice] = useState<{ kind: "ok" | "err"; text: string } | null>(null);

  async function triggerManualTrade(sym: string, side: string) {
    const key = `${sym}|${side}`;
    if (busyKey) return;
    if (!window.confirm(`Execute Kairos H29 manual paper trade on ${sym} (${side})? It will be managed live by Kairos H29.`)) {
      return;
    }
    setBusyKey(key);
    setNotice(null);
    try {
      const res = await fetch("/api/h29-control", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          action: "MANUAL_TRADE",
          symbol: sym,
          side,
          real_sim: true,
          lots_mode: "1_lot",
          max_spread_pct: 2.5,
          disaster_sl_pct: -28,
          opt_max_loss_pct: -25,
          profit_lock: true,
          strict_liquidity: true,
        }),
      });
      const j = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(j.error || `HTTP ${res.status}`);
      setNotice({ kind: "ok", text: `Manual trade queued for ${sym} ${side} (${j.time_ist || "IST"}). Kairos H29 executes within ~15s.` });
    } catch (err) {
      setNotice({ kind: "err", text: err instanceof Error ? err.message : "Failed to queue manual trade" });
    } finally {
      setBusyKey(null);
    }
  }

  const filtered = useMemo(() => {
    const q = query.trim().toUpperCase();
    return active.rows.filter((r) => {
      if (filter === "PICK1" && r.picked !== 1) return false;
      if (filter === "BULL" && r.side !== "BULL") return false;
      if (filter === "BEAR" && r.side !== "BEAR") return false;
      if (q && !r.sym.toUpperCase().includes(q) && !String(r.sector || "").toUpperCase().includes(q)) return false;
      return true;
    });
  }, [active.rows, filter, query]);

  const wins = filtered.filter((r) => r.runner_ret > 0).length;
  const bigRunners = filtered.filter((r) => r.mfe_pct >= 2.0).length;
  const spotSum = filtered.reduce((a, r) => a + (Number(r.runner_ret) || 0), 0);
  const pick1 = active.rows.find((r) => r.picked === 1);

  return (
    <div className={styles.content}>
      {active.error && <div className={styles.alert} role="alert">{active.error}</div>}
      {notice && (
        <div className={notice.kind === "ok" ? styles.noticeOk : styles.alert} role="status">
          <span>{notice.text}</span>
          {notice.kind === "ok" && (
            <Link href={`/kairos?engine=kairos_h29&date=${dateStr}`} className={styles.noticeLink}>View Live in Kairos H29 →</Link>
          )}
        </div>
      )}

      <div className={styles.ruleStrip}>
        <span>Compulsory PDH/PDL + Clear-3D</span>
        <span>Bars&gt;PD ≥ 1 · PB vs PD ≥ −0.20%</span>
        <span>R.Fac ≥ 1.15 (Top-20)</span>
        <span>OI Wall ≥ 1.0% · OI Flow &gt; 0</span>
        <span>Clean ST(10,1) · ER ≥ 0.28 · Body ≥ 0.40</span>
        <span>Window 09:40–11:00 IST</span>
        {lastCut && <span>Cut {lastCut} IST</span>}
        {vixChg !== null && <span>VIX {vixChg >= 0 ? "+" : ""}{vixChg.toFixed(2)}%</span>}
      </div>

      <section className={styles.kpis} aria-label="H29 Signals summary">
        <div className={styles.card}>
          <div className={styles.k}>PASSING STOCKS</div>
          <div className={styles.v}>{active.rows.length} <small>{active.rows.length ? "(#1 Pick + Watchlist)" : "(NO TRADE DAY)"}</small></div>
        </div>
        <div className={styles.card}>
          <div className={styles.k}>#1 KAIROS PICK</div>
          <div className={styles.v} style={{ color: "#34d399" }}>{pick1 ? `${pick1.sym} ${pick1.side}` : "NO TRADE"} <small>{pick1 ? `${pick1.cut} IST` : ""}</small></div>
        </div>
        <div className={styles.card}>
          <div className={styles.k}>5M SPOT WIN / RUNNERS</div>
          <div className={styles.v}>{filtered.length ? `${((wins / filtered.length) * 100).toFixed(0)}%` : "—"} <small>{bigRunners} with MFE ≥ 2%</small></div>
        </div>
        <div className={styles.card}>
          <div className={styles.k}>5M RUNNER SUM</div>
          <div className={`${styles.v} ${spotSum > 0 ? styles.pos : spotSum < 0 ? styles.neg : ""}`}>
            {filtered.length ? `${spotSum >= 0 ? "+" : ""}${spotSum.toFixed(2)}%` : "—"}
          </div>
        </div>
      </section>

      <div className={styles.toolbar}>
        <div className={styles.pills}>
          {(["ALL", "PICK1", "BULL", "BEAR"] as const).map((k) => (
            <button key={k} type="button" className={filter === k ? styles.pillActive : styles.pill} onClick={() => setFilter(k)}>
              {k === "ALL" ? `All Passing (${active.rows.length})` : k === "PICK1" ? "#1 Pick Only" : k}
            </button>
          ))}
        </div>
        <input
          type="search"
          className={styles.search}
          placeholder="Filter stock or sector..."
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
      </div>

      <div className={styles.tableWrap}>
        <table className={styles.table}>
          <thead>
            <tr>
              <th>ORDER</th>
              <th>CUT</th>
              <th>STOCK</th>
              <th>SIDE</th>
              <th>SECTOR</th>
              <th>PB#</th>
              <th>R.FAC</th>
              <th>RANK</th>
              <th>BARS&gt;PD</th>
              <th>BARS&gt;3D</th>
              <th>PB VS PD%</th>
              <th>ER</th>
              <th>BODY</th>
              <th>N50</th>
              <th>SEC</th>
              <th>OI WALL%</th>
              <th>OI FLOW</th>
              <th>DTE / OPT</th>
              <th>MFE%</th>
              <th>5M SPOT%</th>
              <th>STATE / EXIT</th>
              <th>OPT P&L</th>
              <th>ACTION</th>
            </tr>
          </thead>
          <tbody>
            {filtered.length === 0 ? (
              <tr>
                <td colSpan={23} className={styles.empty}>
                  {hasArchiveDay
                    ? `NO TRADE (${dateStr}) — 0 stocks passed all Kairos H29 v2 breakout-acceptance + R.Fac ≥ 1.15 gates.`
                    : `No H29 Signals archive recorded for ${dateStr} (historical archive covers 2026-09-01 to 2026-11-27; live feed begins 2026-11-30).`}
                </td>
              </tr>
            ) : (
              filtered.map((r) => (
                <tr key={`${r.sym}-${r.side}-${r.cut}`} className={r.picked === 1 ? styles.pickRow : undefined}>
                  <td>
                    <span className={r.picked === 1 ? styles.pickBadge : styles.altBadge}>
                      {r.picked === 1 ? "#1 PICK" : `#${r.ord}`}
                    </span>
                  </td>
                  <td>{r.cut}</td>
                  <td><strong>{r.sym}</strong></td>
                  <td><span className={r.side === "BULL" ? styles.bullBadge : styles.bearBadge}>{r.side}</span></td>
                  <td className={styles.muted}>{r.sector}</td>
                  <td>PB{r.pb_num}</td>
                  <td><strong>{Number(r.rfac).toFixed(2)}</strong></td>
                  <td>#{r.rfac_rank}</td>
                  <td>{r.bars_past_pd}</td>
                  <td>{r.bars_past_3d}</td>
                  <td className={r.pb_vs_pd_pct >= 0 ? styles.pos : styles.amber}>
                    {r.pb_vs_pd_pct >= 0 ? "+" : ""}{Number(r.pb_vs_pd_pct).toFixed(2)}%
                  </td>
                  <td>{Number(r.er).toFixed(2)}</td>
                  <td>{Number(r.body).toFixed(2)}</td>
                  <td>{r.n50_rac > 0 ? "+" : ""}{Number(r.n50_rac).toFixed(0)}</td>
                  <td>{r.sec_score > 0 ? "+" : ""}{Number(r.sec_score).toFixed(2)}</td>
                  <td className={r.oi_wall_pct == null ? styles.muted : r.oi_wall_pct >= 1.0 ? styles.pos : styles.amber}>
                    {r.oi_wall_pct == null ? "—" : r.oi_wall_pct >= 4.9 ? "CLEAR" : `+${Number(r.oi_wall_pct).toFixed(1)}%`}
                  </td>
                  <td className={r.oi_flow == null ? styles.muted : r.oi_flow > 0 ? styles.pos : styles.neg}>
                    {r.oi_flow == null ? "—" : `${r.oi_flow > 0 ? "+" : ""}${Number(r.oi_flow).toFixed(1)}%`}
                  </td>
                  <td className={styles.muted}>
                    {r.dte !== null && r.dte !== undefined ? `${r.dte}d` : "—"}
                    {r.opt_ltp !== null && r.opt_ltp !== undefined ? ` · ₹${Number(r.opt_ltp).toFixed(1)}` : ""}
                  </td>
                  <td className={r.mfe_pct >= 2 ? styles.pos : ""}><strong>+{Number(r.mfe_pct).toFixed(2)}%</strong></td>
                  <td className={r.runner_ret > 0 ? styles.pos : r.runner_ret < 0 ? styles.neg : ""}>
                    <strong>{r.runner_ret >= 0 ? "+" : ""}{Number(r.runner_ret).toFixed(2)}%</strong>
                  </td>
                  <td><span className={styles.statePill}>{r.runner_rs} {r.runner_ex}</span></td>
                  <td className={r.opt_pnl !== null && r.opt_pnl !== undefined ? (r.opt_pnl >= 0 ? styles.pos : styles.neg) : styles.muted}>
                    <strong>{fmtRs(r.opt_pnl)}</strong>
                  </td>
                  <td>
                    {isReplay ? (
                      <span className={styles.muted}>Archive</span>
                    ) : (
                      <button
                        type="button"
                        className={styles.tradeBtn}
                        disabled={busyKey !== null}
                        onClick={() => triggerManualTrade(r.sym, r.side)}
                      >
                        {busyKey === `${r.sym}|${r.side}` ? "Sending..." : "Manual Trade"}
                      </button>
                    )}
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>

      <footer className={styles.footer}>
        <span>{isReplay ? "Archived Kairos H29 v2 passing stocks (Sep 1 – Nov 27, 2026)" : "Live VM2 Ocelot 5-minute H29 v2 scanner (09:40–11:00 IST entry window)"}</span>
        <span>ALL TIMES IST</span>
      </footer>
    </div>
  );
}
