"use client";

import Link from "next/link";
import { useEffect, useMemo, useState } from "react";
import { fetchJsonShared, readSwrCache, subscribeSwrBroadcast, writeSwrCache } from "@/utils/clientSwrCache";
import { sessionPollingDelay } from "@/utils/sessionPolling";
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
  const swrKey = `h29_signals:${dateStr}`;
  // Retain last successful same-date live snapshot on transient refresh failure; reset on date change.
  const [cache, setCache] = useState<{ date: string; asOf: number; rows: H29SignalRow[]; lastCut: string; vixChg: number | null; error: string | null }>(() => ({
    date: dateStr,
    asOf,
    rows,
    lastCut,
    vixChg,
    error: feedError,
  }));

  let active = cache;
  if (cache.date !== dateStr || (asOf > cache.asOf && asOf > 0)) {
    const nextRows = feedError ? (cache.date === dateStr ? cache.rows : []) : rows;
    active = { date: dateStr, asOf, rows: nextRows, lastCut, vixChg, error: feedError };
    setCache(active);
  }

  useEffect(() => {
    if (!isReplay && !feedError && rows.length) {
      writeSwrCache(swrKey, { rows, lastCut, vixChg, asOf });
    } else if (!isReplay && feedError && !active.rows.length) {
      const cached = readSwrCache<{ rows: H29SignalRow[]; lastCut: string; vixChg: number | null; asOf: number }>(swrKey);
      if (cached?.rows?.length) {
        setCache({ date: dateStr, asOf: cached.asOf, rows: cached.rows, lastCut: cached.lastCut, vixChg: cached.vixChg, error: feedError });
      }
    }
  }, [dateStr, isReplay, feedError, rows, lastCut, vixChg, asOf, swrKey]);

  // Refresh ONLY the signal table every 60s during IST market hours while visible (zero full-page router.refresh).
  useEffect(() => {
    if (isReplay) return;
    let dead = false;
    let timer: ReturnType<typeof setTimeout> | null = null;
    let lastAt = Date.now();

    const applyRaw = (data: unknown) => {
      if (dead || !Array.isArray(data)) return;
      const snaps = (data as Record<string, unknown>[])
        .filter((d) => d && (d.source === "h29_signals" || d.cap === "H29_SIGNALS"))
        .sort((a, b) => Number(b.ts ?? 0) - Number(a.ts ?? 0));
      const latest = snaps[0];
      const nextRows = Array.isArray(latest?.rows) ? (latest.rows as H29SignalRow[]) : [];
      const nextCut = typeof latest?.cut === "string" ? latest.cut : "";
      const nextVix = typeof latest?.vix_chg_open === "number" ? latest.vix_chg_open : null;
      const now = Date.now();
      writeSwrCache(swrKey, { rows: nextRows, lastCut: nextCut, vixChg: nextVix, asOf: now });
      setCache({ date: dateStr, asOf: now, rows: nextRows, lastCut: nextCut, vixChg: nextVix, error: null });
    };

    const unsub = subscribeSwrBroadcast<unknown>(swrKey, applyRaw);

    const pull = async () => {
      if (dead || document.hidden || sessionPollingDelay(dateStr, 60_000) === null) return;
      lastAt = Date.now();
      try {
        const data = await fetchJsonShared<unknown>(
          swrKey,
          `/api/panther-signals?date=${encodeURIComponent(dateStr)}&sources=h29_signals&lastN=1`,
          { cache: "default" },
        );
        applyRaw(data);
      } catch {
        if (!dead) {
          setCache((prev) => ({
            ...prev,
            error: "Unable to refresh live H29 signals. Previously loaded signals remain visible.",
          }));
        }
      }
    };

    const schedule = () => {
      if (timer) clearTimeout(timer);
      timer = null;
      if (dead || document.hidden) return;
      const delay = sessionPollingDelay(dateStr, 60_000);
      if (delay === null) return;
      timer = setTimeout(() => {
        void pull().finally(schedule);
      }, delay);
    };

    const onVis = () => {
      if (!document.hidden && sessionPollingDelay(dateStr, 60_000) !== null && Date.now() - lastAt >= 45_000) {
        void pull();
      }
      schedule();
    };

    schedule();
    document.addEventListener("visibilitychange", onVis);
    return () => {
      dead = true;
      if (timer) clearTimeout(timer);
      unsub();
      document.removeEventListener("visibilitychange", onVis);
    };
  }, [dateStr, isReplay, swrKey]);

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
                  <td><strong data-mini-chart={r.sym}>{r.sym}</strong></td>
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
