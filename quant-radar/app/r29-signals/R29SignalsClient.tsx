"use client";

import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { Activity, Bot, Crosshair, ExternalLink, Flame, Layers, ShieldCheck, Zap } from "lucide-react";
import { DatePicker } from "@/components/Controls";
import { buildTradingChartsUrl } from "@/utils/tradingCharts";
import styles from "./r29-signals.module.css";

export type R29SignalRow = {
  date?: string;
  sym: string;
  side: "BULL" | "BEAR";
  bar_hm: string;
  cut?: string;
  entry: number;
  ltp?: number;
  rvol: number;
  raw_rvol?: number;
  p97?: number;
  pct?: number;
  z?: number;
  surge?: number;
  rfac?: number;
  rfac_rank?: number;
  body?: number;
  bar_ret?: number;
  dist_ext?: number;
  ob_cnt?: number | null;
  a_plus?: boolean;
  super_ap?: boolean;
  turn_cr?: number;
  raw_turn_cr?: number;
  pd_broken?: boolean | null;
  pd_dist_pct?: number | null;
  run3?: number;
  anti_top?: boolean;
  gc_touch_atr?: number | null;
  gc_in?: boolean | null;
  is_chase?: boolean;
  sec_name?: string;
  sec_score?: number;
  prime_10cr?: boolean;
  aplus_10cr?: boolean;
  pm_bonus?: boolean;
  tier?: string;
  atm_strike?: number | null;
  opt_type?: string;
  atm_ltp?: number | null;
  atm_spread_pct?: number | null;
  oi_flow?: number | null;
  iv_chg_pct?: number | null;
  opt_ok?: boolean | null;
  sl_px?: number;
  t1_px?: number;
  t2_px?: number;
  ret_pct?: number;
  mfe_pct?: number;
  mae_pct?: number;
  mfe_hm?: string;
  elapsed_sec?: number;
  secs_left?: number;
  detected_at?: string;
  status?: string;
};

export type R29OnDeckRow = {
  sym: string;
  side: "BULL" | "BEAR";
  ltp: number;
  rvol: number;
  pct: number;
  rfac: number;
  rfac_rank: number;
  turn_cr: number;
  run3: number;
  gc_touch_atr?: number | null;
  gc_in?: boolean;
  pd_broken?: boolean | null;
  pd_dist_pct?: number | null;
  sec_name?: string;
  sec_score?: number;
  atm_strike?: number | null;
  opt_type?: string;
  atm_spread_pct?: number | null;
  oi_flow?: number | null;
  opt_ok?: boolean | null;
  bar_hm?: string;
};

export type R29SectorItem = {
  name: string;
  score: number;
  n: number;
  dir: "BULL" | "BEAR";
};

export type R29Payload = {
  unavailable?: boolean;
  date: string;
  ts: number;
  regime: { bar_hm?: string; cut?: string; n_rvol?: number; mkt_med?: number; live_p97?: number } | null;
  confirmed: R29SignalRow[];
  forming: R29SignalRow[];
  forming_meta: { bar_hm?: string; at?: string; elapsed?: number; secs_left?: number; n_bars?: number; live_p97?: number; mkt_med?: number; vm1_ok?: boolean } | null;
  on_deck: R29OnDeckRow[];
  sectors: R29SectorItem[];
};

type TierFilter = "ALL" | "PRIME_10CR" | "APLUS_10CR" | "A_PLUS" | "CHASE";

const fmt = (v: unknown, d = 2) => {
  const n = typeof v === "number" ? v : Number(v);
  return Number.isFinite(n) ? n.toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d }) : "—";
};

function currentIstHm(): { hm: string; weekday: string } {
  const fmtParts = new Intl.DateTimeFormat("en-GB", {
    timeZone: "Asia/Kolkata",
    weekday: "short",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  }).formatToParts(new Date());
  const p = Object.fromEntries(fmtParts.map((x) => [x.type, x.value]));
  return { hm: `${p.hour}:${p.minute}`, weekday: p.weekday };
}

function tierBadgeInfo(row: R29SignalRow): { label: string; cls: string } {
  if (row.prime_10cr || row.tier === "PRIME_10CR") return { label: "★ PRIME ₹10Cr+", cls: styles.badgePrime };
  if (row.aplus_10cr || row.tier === "APLUS_10CR") return { label: "A+ FRESH ₹10Cr+", cls: styles.badgeAplus10 };
  if (row.is_chase || row.tier === "CHASE") return { label: "⚠ CHASE", cls: styles.badgeChase };
  if (row.a_plus || row.ob_cnt === 0) return { label: "0-OB A+", cls: styles.badgeAplus };
  return { label: "WATCH", cls: styles.badgeWatch };
}

export default function R29SignalsClient({
  initial,
  dateStr,
  isToday,
}: {
  initial: R29Payload;
  dateStr: string;
  isToday: boolean;
}) {
  const [data, setData] = useState<R29Payload>(initial);
  const [filter, setFilter] = useState<TierFilter>("ALL");
  const [busySym, setBusySym] = useState<string | null>(null);
  const [msg, setMsg] = useState<{ kind: "ok" | "err"; text: string } | null>(null);

  useEffect(() => {
    setData(initial);
  }, [initial, dateStr]);

  // Bounded live-only polling: 15s during forming window (09:30–12:35), 60s afternoon, ZERO on historical dates or off-hours
  useEffect(() => {
    if (!isToday) return;
    let active = true;
    let timer: ReturnType<typeof setTimeout> | null = null;

    const schedule = () => {
      if (!active) return;
      const { hm, weekday } = currentIstHm();
      const isWeekday = weekday !== "Sat" && weekday !== "Sun";
      if (!isWeekday || hm < "09:20" || hm > "15:35") return;
      const delayMs = hm >= "09:30" && hm <= "14:35" ? 15_000 : 60_000;
      timer = setTimeout(async () => {
        if (!active) return;
        if (typeof document !== "undefined" && document.visibilityState === "hidden") {
          schedule();
          return;
        }
        try {
          const res = await fetch(`/api/rvol-surge?date=${encodeURIComponent(dateStr)}`, { cache: "no-store" });
          if (!res.ok) throw new Error("R29 refresh failed");
          if (active) {
            const j = await res.json();
            if (!active) return;
            setData({
              date: String(j?.date || dateStr),
              ts: Number(j?.ts || 0),
              regime: j?.regime || null,
              confirmed: Array.isArray(j?.confirmed) ? j.confirmed : [],
              forming: Array.isArray(j?.forming) ? j.forming : [],
              forming_meta: j?.forming_meta || null,
              on_deck: Array.isArray(j?.on_deck) ? j.on_deck : [],
              sectors: Array.isArray(j?.sectors) ? j.sectors : [],
            });
          }
        } catch {
          if (active) setData(previous => ({ ...previous, unavailable: true }));
        }
        schedule();
      }, delayMs);
    };

    schedule();
    return () => {
      active = false;
      if (timer) clearTimeout(timer);
    };
  }, [isToday, dateStr]);

  async function triggerManualR29(sym: string, side: "BULL" | "BEAR", tag: string) {
    if (busySym) return;
    const leg = side === "BULL" ? "CE" : "PE";
    if (!window.confirm(`Send REAL-SIM Manual Trade to Kairos R29?\n${sym} ${side} (${leg}) · ${tag}\n1 Lot · Spread ≤ 2.5% · Exch SL −28% · Opt Guard −25% · +25% Profit-Lock · +1.0% Spot Target`)) {
      return;
    }
    setBusySym(sym);
    setMsg(null);
    try {
      const res = await fetch("/api/r29-control", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          action: "MANUAL_TRADE",
          symbol: sym,
          side,
          real_sim: true,
          lots_mode: "1_lot",
          max_spread_pct: 2.5,
          disaster_sl_pct: -28.0,
          opt_max_loss_pct: -25.0,
          profit_lock: true,
          strict_liquidity: true,
        }),
      });
      const j = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(j.error || `HTTP ${res.status}`);
      setMsg({ kind: "ok", text: `Manual R29 Real-Sim queued: ${sym} ${side} (${j.time_ist || "IST"}). Check Kairos R29 tab (~15s).` });
    } catch (err) {
      setMsg({ kind: "err", text: err instanceof Error ? err.message : "Manual R29 trade failed" });
    } finally {
      setBusySym(null);
    }
  }

  const counts = useMemo(() => {
    const c = data.confirmed;
    return {
      all: c.length,
      prime: c.filter((r) => r.prime_10cr || r.tier === "PRIME_10CR").length,
      aplus10: c.filter((r) => r.aplus_10cr || r.tier === "APLUS_10CR" || r.prime_10cr || r.tier === "PRIME_10CR").length,
      aplus: c.filter((r) => r.a_plus || r.ob_cnt === 0).length,
      chase: c.filter((r) => r.is_chase || r.tier === "CHASE").length,
    };
  }, [data.confirmed]);

  const filtered = useMemo(() => {
    const sorted = [...data.confirmed].sort((a, b) => {
      const score = (r: R29SignalRow) => (r.prime_10cr ? 4 : r.aplus_10cr ? 3 : r.a_plus && !r.is_chase ? 2 : r.is_chase ? 0 : 1);
      const sd = score(b) - score(a);
      if (sd !== 0) return sd;
      return String(b.bar_hm || "").localeCompare(String(a.bar_hm || ""));
    });
    if (filter === "PRIME_10CR") return sorted.filter((r) => r.prime_10cr || r.tier === "PRIME_10CR");
    if (filter === "APLUS_10CR") return sorted.filter((r) => r.aplus_10cr || r.tier === "APLUS_10CR" || r.prime_10cr || r.tier === "PRIME_10CR");
    if (filter === "A_PLUS") return sorted.filter((r) => r.a_plus || r.ob_cnt === 0);
    if (filter === "CHASE") return sorted.filter((r) => r.is_chase || r.tier === "CHASE");
    return sorted;
  }, [data.confirmed, filter]);

  const liveP97 = data.forming_meta?.live_p97 ?? data.regime?.live_p97;
  const mktMed = data.forming_meta?.mkt_med ?? data.regime?.mkt_med;
  const lastBar = data.forming_meta?.bar_hm ?? data.regime?.bar_hm;

  return (
    <div className={styles.page}>
      <header className={styles.header}>
        <div className={styles.brand}>
          <div className={styles.iconBox}><Flame size={22} /></div>
          <div>
            <div className={styles.eyebrow}>RVOL × R.FAC ELITE RUNNERS · 09:30–14:30 IST (AUTO 09:30–12:30 · PM BONUS MANUAL)</div>
            <h1>R29 <span>Signals</span></h1>
          </div>
          <span className={styles.pill}>{isToday ? "LIVE 15S / 5M" : "ARCHIVE"}</span>
        </div>
        <div className={styles.actions}>
          <Link href={`/kairos?engine=kairos_r29&date=${dateStr}`} className={styles.botLink}>
            <Bot size={14} /> Kairos R29 Bot →
          </Link>
          <DatePicker />
        </div>
      </header>
      {data.unavailable && <p role="alert">{data.ts ? "Refresh failed. Showing the last received R29 snapshot." : "R29 snapshot unavailable for this date."}</p>}

      <section className={styles.kpis} aria-label="R29 live metrics">
        <div className={styles.kpi}>
          <span className={styles.kpiLabel}><Activity size={12} /> DYNAMIC LIVE P97</span>
          <strong className={styles.kpiVal}>{liveP97 != null ? `${fmt(liveP97, 1)}×` : "—"}</strong>
          <small>Market median {mktMed != null ? `${fmt(mktMed, 2)}×` : "—"} · Bar {lastBar || "—"}</small>
        </div>
        <div className={`${styles.kpi} ${styles.kpiPrime}`}>
          <span className={styles.kpiLabel}><Flame size={12} /> ★ PRIME ₹10Cr+</span>
          <strong className={styles.kpiVal}>{counts.prime}</strong>
          <small>Auto-traded by Kairos R29 (Max 1/day FCFS)</small>
        </div>
        <div className={styles.kpi}>
          <span className={styles.kpiLabel}><Zap size={12} /> A+ FRESH ₹10Cr+</span>
          <strong className={styles.kpiVal}>{counts.aplus10}</strong>
          <small>0-OB · PDH/PDL✓ · Run3 ≤ 0.8% · ₹10Cr+</small>
        </div>
        <div className={styles.kpi}>
          <span className={styles.kpiLabel}><Crosshair size={12} /> ⚡ FORMING NOW</span>
          <strong className={styles.kpiVal}>{data.forming.length}</strong>
          <small>{data.forming_meta?.secs_left != null ? `${data.forming_meta.secs_left}s left in ${data.forming_meta.bar_hm} bar (Raw ≥ 2.5×)` : "Active 09:30–14:30 IST (Raw ≥ 2.5×)"}</small>
        </div>
        <div className={styles.kpi}>
          <span className={styles.kpiLabel}><Layers size={12} /> COILING ON-DECK</span>
          <strong className={styles.kpiVal}>{data.on_deck.length}</strong>
          <small>R.Fac ≥ 1 · 0-OB · Inside Green Channel</small>
        </div>
      </section>

      {data.sectors.length > 0 && (
        <section className={styles.sectorBar} aria-label="Leading thematic sectors">
          <span className={styles.sectorTitle}>LEADING SECTORS</span>
          <div className={styles.sectorChips}>
            {data.sectors.slice(0, 8).map((sec) => (
              <span
                key={sec.name}
                className={`${styles.sectorChip} ${sec.score >= 0.4 ? styles.secBullStrong : sec.score <= -0.4 ? styles.secBearStrong : sec.score >= 0 ? styles.secBull : styles.secBear}`}
              >
                <b>{sec.name}</b> {sec.score >= 0 ? "+" : ""}{fmt(sec.score, 2)} <small>({sec.n})</small>
              </span>
            ))}
          </div>
        </section>
      )}

      {msg && (
        <div className={msg.kind === "ok" ? styles.msgOk : styles.msgErr} role="status">
          {msg.text}
        </div>
      )}

      {data.forming.length > 0 && (
        <section className={styles.formingPanel} aria-label="Per-tick forming surges">
          <div className={styles.sectionHead}>
            <h2><Zap size={15} /> Per-Tick ⚡ FORMING Surges <span>{data.forming.length}</span></h2>
            <span className={styles.metaNote}>
              Bar {data.forming_meta?.bar_hm} · {data.forming_meta?.elapsed ?? 0}s elapsed · {data.forming_meta?.secs_left ?? 0}s to 5m close · Raw RVOL ≥ 2.5×
            </span>
          </div>
          <div className={styles.formingGrid}>
            {data.forming.map((r) => {
              const tb = tierBadgeInfo(r);
              return (
                <div key={`${r.sym}-${r.bar_hm}`} className={`${styles.formingCard} ${r.prime_10cr ? styles.formingPrime : ""}`}>
                  <div className={styles.cardTop}>
                    <div>
                      <a href={buildTradingChartsUrl(r.sym)} target="_blank" rel="noreferrer" className={styles.symLink}>
                        {r.sym} <ExternalLink size={11} />
                      </a>
                      <span className={r.side === "BULL" ? styles.sideBull : styles.sideBear}>{r.side}</span>
                    </div>
                    <span className={tb.cls}>{tb.label}</span>
                  </div>
                  <div className={styles.cardMetrics}>
                    <span>LTP <b>₹{fmt(r.entry)}</b></span>
                    <span>Proj RVOL <b>{fmt(r.rvol, 1)}×</b> <small>(raw {fmt(r.raw_rvol, 1)}×)</small></span>
                    <span>R.Fac <b>{fmt(r.rfac, 2)}</b> <small>(#{r.rfac_rank ?? "—"})</small></span>
                    <span>5m Cash <b>₹{fmt(r.turn_cr, 1)}Cr</b></span>
                  </div>
                  <div className={styles.cardBadges}>
                    <span className={r.pd_broken ? styles.tagOk : styles.tagWarn}>{r.pd_broken ? "PDH/PDL✓" : "Inside PD"}</span>
                    <span className={r.gc_in ? styles.tagOk : styles.tagBad}>{r.gc_in ? "🟢 Green Ch" : "🔴 Detached"}</span>
                    <span className={r.anti_top ? styles.tagOk : styles.tagBad}>Run3 {fmt(r.run3, 2)}%</span>
                    {r.sec_name && <span className={Number(r.sec_score) >= 0.4 ? styles.tagOk : styles.tagMuted}>{r.sec_name} {fmt(r.sec_score, 2)}</span>}
                    {r.atm_spread_pct != null && (
                      <span className={r.opt_ok ? styles.tagOk : styles.tagMuted}>
                        ATM Sp {fmt(r.atm_spread_pct, 1)}% · OI {r.oi_flow != null ? `${r.oi_flow >= 0 ? "+" : ""}${fmt(r.oi_flow, 1)}` : "—"}
                      </span>
                    )}
                  </div>
                  <div className={styles.cardFoot}>
                    <span className={styles.metaNote}>SL ₹{fmt(r.sl_px)} · T1 ₹{fmt(r.t1_px)}</span>
                    <button
                      type="button"
                      className={styles.tradeBtn}
                      disabled={busySym !== null || !isToday}
                      onClick={() => triggerManualR29(r.sym, r.side, `FORMING ${tb.label}`)}
                    >
                      {busySym === r.sym ? "Sending..." : "Sim Buy"}
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        </section>
      )}

      <section className={styles.panel} aria-label="Confirmed 5m R29 signals">
        <div className={styles.sectionHead}>
          <h2>Confirmed 5m R29 Signals <span>{filtered.length}</span></h2>
          <div className={styles.filterTabs} role="tablist">
            {([
              ["ALL", `All (${counts.all})`],
              ["PRIME_10CR", `★ PRIME ₹10Cr+ (${counts.prime})`],
              ["APLUS_10CR", `A+ FRESH ₹10Cr+ (${counts.aplus10})`],
              ["A_PLUS", `0-OB A+ (${counts.aplus})`],
              ["CHASE", `⚠ CHASE (${counts.chase})`],
            ] as [TierFilter, string][]).map(([key, label]) => (
              <button
                key={key}
                type="button"
                role="tab"
                aria-selected={filter === key}
                className={filter === key ? styles.tabActive : styles.tabBtn}
                onClick={() => setFilter(key)}
              >
                {label}
              </button>
            ))}
          </div>
        </div>
        <div className={styles.tableWrap}>
          <table className={styles.table}>
            <thead>
              <tr>
                <th>BAR</th>
                <th>STOCK</th>
                <th>TIER</th>
                <th>ENTRY / LTP</th>
                <th>MFE / MAE</th>
                <th>RVOL / Z</th>
                <th>R.FAC</th>
                <th>5M ₹CR</th>
                <th>STRUCTURE (PD / GC / RUN3)</th>
                <th>SECTOR</th>
                <th>ATM OPTION (SP / OI / IV)</th>
                <th>ACTION</th>
              </tr>
            </thead>
            <tbody>
              {filtered.length === 0 ? (
                <tr>
                  <td colSpan={12} className={styles.empty}>
                    {counts.all === 0
                      ? "No confirmed 5m RVOL × R.Fac surge signals on this session yet (scans 09:30–12:30 IST)."
                      : "No confirmed signals match this filter tab."}
                  </td>
                </tr>
              ) : (
                filtered.map((r) => {
                  const tb = tierBadgeInfo(r);
                  const ret = Number(r.ret_pct ?? 0);
                  return (
                    <tr key={`${r.sym}-${r.bar_hm}`} className={r.prime_10cr ? styles.rowPrime : ""}>
                      <td><b>{r.bar_hm}</b><small>{r.pm_bonus || r.bar_hm > "12:30" ? "PM BONUS" : `Cut ${r.cut || "—"}`}</small></td>
                      <td>
                        <a href={buildTradingChartsUrl(r.sym)} target="_blank" rel="noreferrer" className={styles.symLink}>
                          {r.sym} <ExternalLink size={11} />
                        </a>
                        <small className={r.side === "BULL" ? styles.sideBull : styles.sideBear}>{r.side}</small>
                      </td>
                      <td><span className={tb.cls}>{tb.label}</span></td>
                      <td>
                        <b>₹{fmt(r.entry)}</b>
                        <small className={ret > 0 ? styles.pos : ret < 0 ? styles.neg : ""}>
                          LTP ₹{fmt(r.ltp ?? r.entry)} ({ret >= 0 ? "+" : ""}{fmt(ret, 2)}%)
                        </small>
                      </td>
                      <td>
                        <b className={styles.pos}>+{fmt(r.mfe_pct ?? 0, 2)}%</b>
                        <small className={styles.neg}>{fmt(r.mae_pct ?? 0, 2)}%</small>
                      </td>
                      <td>
                        <b>{fmt(r.rvol, 1)}×</b>
                        <small>Z {fmt(r.z, 2)} · {fmt(r.surge, 1)}×b</small>
                      </td>
                      <td>
                        <b>{fmt(r.rfac, 2)}</b>
                        <small>#{r.rfac_rank ?? "—"} · {r.ob_cnt ?? "?"}-OB</small>
                      </td>
                      <td>
                        <b className={Number(r.turn_cr) >= 10 ? styles.pos : ""}>₹{fmt(r.turn_cr, 1)}Cr</b>
                        <small>Body {fmt(r.body, 2)}</small>
                      </td>
                      <td>
                        <div className={styles.structCell}>
                          <span className={r.pd_broken ? styles.tagOk : styles.tagWarn}>
                            {r.pd_broken === true ? "PD✓" : r.pd_broken === false ? "In-PD" : "PD—"}
                          </span>
                          <span className={r.gc_in === false ? styles.tagBad : styles.tagOk}>
                            {r.gc_in === false ? "🔴Out" : "🟢GC"}
                          </span>
                          <span className={r.anti_top === false ? styles.tagBad : styles.tagMuted}>
                            R3 {fmt(r.run3, 1)}%
                          </span>
                        </div>
                      </td>
                      <td>
                        <b>{r.sec_name || "—"}</b>
                        <small className={Number(r.sec_score) >= 0.4 ? styles.pos : ""}>
                          {r.sec_score != null ? `${r.sec_score >= 0 ? "+" : ""}${fmt(r.sec_score, 2)}` : "—"}
                        </small>
                      </td>
                      <td>
                        {r.atm_strike != null ? (
                          <>
                            <b>{fmt(r.atm_strike, 0)} {r.opt_type}</b>
                            <small className={r.opt_ok ? styles.pos : ""}>
                              Sp {r.atm_spread_pct != null ? `${fmt(r.atm_spread_pct, 1)}%` : "—"} · OI {r.oi_flow != null ? `${r.oi_flow >= 0 ? "+" : ""}${fmt(r.oi_flow, 1)}` : "—"}{r.iv_chg_pct != null ? ` · IV ${r.iv_chg_pct >= 0 ? "+" : ""}${fmt(r.iv_chg_pct, 1)}%` : ""}
                            </small>
                          </>
                        ) : (
                          <small>—</small>
                        )}
                      </td>
                      <td>
                        <button
                          type="button"
                          className={styles.tradeBtn}
                          disabled={busySym !== null || !isToday}
                          onClick={() => triggerManualR29(r.sym, r.side, tb.label)}
                        >
                          {busySym === r.sym ? "Sending..." : "Manual Trade"}
                        </button>
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </section>

      <section className={styles.panel} aria-label="Coiling on-deck watchboard">
        <div className={styles.sectionHead}>
          <h2><Layers size={15} /> Coiling On-Deck Watchboard <span>{data.on_deck.length}</span></h2>
          <span className={styles.metaNote}>R.Fac ≥ 1.0 · 0-OB Clear Sky · Fresh (Run3 ≤ 0.80%) · Inside Green Channel · Waiting for P97 RVOL Surge</span>
        </div>
        <div className={styles.tableWrap}>
          <table className={styles.table}>
            <thead>
              <tr>
                <th>STOCK</th>
                <th>LTP</th>
                <th>RVOL (PCT)</th>
                <th>R.FAC (#RK)</th>
                <th>5M ₹CR</th>
                <th>PD / GC / RUN3</th>
                <th>SECTOR</th>
                <th>ATM OPTION</th>
              </tr>
            </thead>
            <tbody>
              {data.on_deck.length === 0 ? (
                <tr><td colSpan={8} className={styles.empty}>No coiling 0-OB institutional stocks detected on the latest cut.</td></tr>
              ) : (
                data.on_deck.map((r) => (
                  <tr key={r.sym}>
                    <td>
                      <a href={buildTradingChartsUrl(r.sym)} target="_blank" rel="noreferrer" className={styles.symLink}>
                        {r.sym} <ExternalLink size={11} />
                      </a>
                      <small className={r.side === "BULL" ? styles.sideBull : styles.sideBear}>{r.side}</small>
                    </td>
                    <td>₹{fmt(r.ltp)}</td>
                    <td><b>{fmt(r.rvol, 1)}×</b> <small>(P{fmt(r.pct, 0)})</small></td>
                    <td><b>{fmt(r.rfac, 2)}</b> <small>#{r.rfac_rank}</small></td>
                    <td className={r.turn_cr >= 10 ? styles.pos : ""}>₹{fmt(r.turn_cr, 1)}Cr</td>
                    <td>
                      <div className={styles.structCell}>
                        <span className={r.pd_broken ? styles.tagOk : styles.tagWarn}>{r.pd_broken ? "PD✓" : "Near PD"}</span>
                        <span className={styles.tagOk}>🟢GC</span>
                        <span className={styles.tagMuted}>R3 {fmt(r.run3, 1)}%</span>
                      </div>
                    </td>
                    <td>{r.sec_name || "—"} <small>{r.sec_score != null ? `${r.sec_score >= 0 ? "+" : ""}${fmt(r.sec_score, 2)}` : ""}</small></td>
                    <td>
                      {r.atm_strike != null ? (
                        <small>{fmt(r.atm_strike, 0)} {r.opt_type} · Sp {r.atm_spread_pct != null ? `${fmt(r.atm_spread_pct, 1)}%` : "—"}</small>
                      ) : "—"}
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </section>

      <footer className={styles.footer}>
        <span><ShieldCheck size={13} /> ★ PRIME ₹10Cr+ 6m Walk-Forward: 75.7% WR (+1%/-0.75%) · PF 3.29 · Blind OOS PF 3.87 · MDD −1.7%</span>
        <span>ALL TIMES IST</span>
      </footer>
    </div>
  );
}
