"use client";

import { useEffect, useMemo, useState, type ReactNode } from "react";
import Link from "next/link";
import { Activity, BrainCircuit, Check, CircleDot, Clock3, Crosshair, ShieldCheck, Wallet } from "lucide-react";
import { kairosNumber, kairosSummary, updateKairosFeed, type KairosEngine, type KairosEvent } from "@/utils/kairos";
import styles from "./kairos.module.css";

const fmt = (v: unknown, d = 2) => { const n = kairosNumber(v); return n === null ? "—" : n.toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d }); };
const text = (v: unknown) => v === undefined || v === null || v === "" ? "—" : String(v);
const money = (v: unknown) => { const n = kairosNumber(v); return n === null ? "—" : `${n > 0 ? "+" : n < 0 ? "−" : ""}₹${fmt(Math.abs(n), 0)}`; };
const time = (v: unknown) => String(v ?? "").slice(0, 8) || "—";
const tone = (v: unknown) => { const n = kairosNumber(v); return n === null || n === 0 ? styles.neutral : n > 0 ? styles.positive : styles.negative; };
function Detail({ label, children }: { label: string; children: ReactNode }) { return <div className={styles.detail}><dt>{label}</dt><dd>{children}</dd></div>; }

export default function KairosClient({ events, engine, dateStr, asOf, feedError = null }: { events: KairosEvent[]; engine: KairosEngine; dateStr: string; asOf: number; feedError?: string | null }) {
  const feedKey = `${engine}|${dateStr}`;
  const incoming = { key: feedKey, asOf, events, error: feedError };
  const [feed, setFeed] = useState(() => updateKairosFeed(null, incoming, engine));
  let activeFeed = feed;
  if (feed.key !== feedKey || feed.asOf !== asOf || feed.error !== feedError) {
    activeFeed = updateKairosFeed(feed, incoming, engine);
    setFeed(activeFeed);
  }
  const [now, setNow] = useState(asOf);
  const [ctrlBusy, setCtrlBusy] = useState<string | null>(null);
  const [ctrlMsg, setCtrlMsg] = useState<{ kind: "ok" | "err"; text: string } | null>(null);
  const [simTarget, setSimTarget] = useState<"kairos_h29" | "kairos_r29">(engine === "kairos_r29" ? "kairos_r29" : "kairos_h29");
  const [simSym, setSimSym] = useState("");
  const [simSide, setSimSide] = useState<"BULL" | "BEAR">("BULL");
  const [simLotsMode, setSimLotsMode] = useState<"1_lot" | "budget">("1_lot");
  const [simMaxSpread, setSimMaxSpread] = useState("2.5");
  const [simDisasterSl, setSimDisasterSl] = useState("-28");
  const [simOptGuard, setSimOptGuard] = useState("-25");
  const [simProfitLock, setSimProfitLock] = useState(true);
  const [simStrictLiq, setSimStrictLiq] = useState(true);
  useEffect(() => { const timer = window.setInterval(() => setNow(Date.now()), 15000); return () => window.clearInterval(timer); }, []);
  useEffect(() => {
    if (engine === "kairos_h29" || engine === "kairos_r29") setSimTarget(engine);
  }, [engine]);

  const { open, closed, realized, unrealized, health, skips } = useMemo(() => kairosSummary(activeFeed.events, engine), [activeFeed.events, engine]);
  const h29 = engine === "kairos_h29";
  const r29 = engine === "kairos_r29";
  const manual = engine === "manual";
  const activeTarget: "kairos_h29" | "kairos_r29" = manual ? simTarget : (r29 ? "kairos_r29" : "kairos_h29");
  const endpointFor = (target: "kairos_h29" | "kairos_r29") => (target === "kairos_r29" ? "/api/r29-control" : "/api/h29-control");
  const labelFor = (target: "kairos_h29" | "kairos_r29") => (target === "kairos_r29" ? "Kairos R29" : "Kairos H29");
  const botLabel = manual ? "Manual Trade Desk" : labelFor(activeTarget);
  const botKilled = !manual && Boolean(health?.killed);

  async function submitManualRealSim() {
    if (ctrlBusy) return;
    const sym = simSym.trim().toUpperCase().replace(/[^A-Z0-9&-]/g, "");
    if (!sym) {
      setCtrlMsg({ kind: "err", text: "Enter an F&O stock symbol (e.g. UPL, BPCL, DMART)." });
      return;
    }
    const maxSpread = Number(simMaxSpread) || 2.5;
    const disasterSl = Number(simDisasterSl) || -28;
    const optGuard = Number(simOptGuard) || -25;
    if (!window.confirm(`Simulate REAL-MONEY ${simSide} (${simSide === "BULL" ? "CE" : "PE"}) on ${sym} via ${labelFor(activeTarget)}?\nSize: ${simLotsMode === "1_lot" ? "1 Lot" : "₹30k Budget"} · Spread ≤ ${maxSpread}% · Exch SL ${disasterSl}% · Opt Guard ${optGuard}% · Profit-Lock ${simProfitLock ? "ON" : "OFF"}`)) {
      return;
    }
    setCtrlBusy("MANUAL_TRADE");
    setCtrlMsg(null);
    try {
      const res = await fetch(endpointFor(activeTarget), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          action: "MANUAL_TRADE",
          symbol: sym,
          side: simSide,
          real_sim: true,
          lots_mode: simLotsMode,
          max_spread_pct: maxSpread,
          disaster_sl_pct: disasterSl,
          opt_max_loss_pct: optGuard,
          profit_lock: simProfitLock,
          strict_liquidity: simStrictLiq,
        }),
      });
      const j = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(j.error || `HTTP ${res.status}`);
      setSimSym("");
      setCtrlMsg({ kind: "ok", text: `Real-Sim ${sym} ${simSide} queued for ${labelFor(activeTarget)} (${j.time_ist || "IST"}). VM2 fetches live Upstox Ask & arms 15s guards.` });
    } catch (err) {
      setCtrlMsg({ kind: "err", text: err instanceof Error ? err.message : "Manual forward-test order failed" });
    } finally {
      setCtrlBusy(null);
    }
  }

  async function sendControl(
    action: "TAKE_PROFIT" | "CLOSE_ALL" | "KILL_BOT" | "RESUME_BOT",
    signalId?: string,
    targetOverride?: "kairos_h29" | "kairos_r29",
  ) {
    if (ctrlBusy) return;
    const tgt = targetOverride ?? activeTarget;
    const tgtName = labelFor(tgt);
    const prompts: Record<string, string> = {
      TAKE_PROFIT: signalId
        ? `Take Profit and exit this open ${tgtName} position at live Bid now?`
        : `Take Profit and exit all open ${tgtName} positions at live Bid now?`,
      CLOSE_ALL: `Close ALL open ${tgtName} positions immediately at live Bid?`,
      KILL_BOT: `KILL ${tgtName} bot for today and immediately exit ALL open positions?`,
      RESUME_BOT: `Resume ${tgtName} bot so new auto/manual trades are allowed again?`,
    };
    if (!window.confirm(prompts[action])) return;
    setCtrlBusy(action);
    setCtrlMsg(null);
    try {
      const res = await fetch(endpointFor(tgt), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action, signal_id: signalId }),
      });
      const j = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(j.error || `HTTP ${res.status}`);
      setCtrlMsg({ kind: "ok", text: `${action.replaceAll("_", " ")} sent to ${tgtName} (${j.time_ist || "IST"}). VM2 executes within ~15s.` });
    } catch (err) {
      setCtrlMsg({ kind: "err", text: err instanceof Error ? err.message : "Control command failed" });
    } finally {
      setCtrlBusy(null);
    }
  }

  const healthTime = kairosNumber(health?.ts);
  const today = new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata", year: "numeric", month: "2-digit", day: "2-digit" }).format(new Date(now));
  const late = dateStr === today && healthTime !== null && now / 1000 - healthTime > (kairosNumber(health?.heartbeat_seconds) ?? 900) + 120;
  const healthClock = healthTime === null ? "" : new Intl.DateTimeFormat("en-IN", { timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit", hour12: false }).format(new Date(healthTime * 1000));
  const warning = Boolean(activeFeed.error) || late || Boolean(health?.data_error || health?.publish_error || health?.last_error);
  const lastDecision = health?.last_decision && typeof health.last_decision === "object" ? health.last_decision as KairosEvent : undefined;
  const lastSkip = [...skips].sort((a, b) => (kairosNumber(b.ts) ?? 0) - (kairosNumber(a.ts) ?? 0))[0];
  const status = late ? "Service heartbeat overdue" : manual ? `Manual Forward-Test Desk (${open.length} open · ${closed.length} closed)` : text(health?.status ?? (dateStr === today ? "Waiting for service heartbeat" : "Historical session"));
  const featured = open[0] ?? closed[0], entry = featured?.entry, exit = featured?.exit, mark = featured?.mtm;
  const tradePnl = exit?.pnl ?? mark?.pnl;
  const usedCapital = open.reduce((sum, p) => sum + (kairosNumber(p.entry?.capital_used) ?? 0), 0);
  const slotsUsed = open.length + closed.length;

  const selectionValue = (e?: KairosEvent, rowEngine?: "kairos_h29" | "kairos_r29") => {
    const isR29Row = rowEngine ? rowEngine === "kairos_r29" : r29;
    if (manual) return isR29Row ? "R29 (+1% Tgt)" : "H29 (Trail)";
    if (isR29Row) return e?.rvol != null ? `RV ${fmt(e.rvol, 1)}x · ₹${fmt(e?.turn_cr, 0)}Cr` : text(e?.tier_note ?? "MANUAL");
    return `RF ${fmt(e?.rfac, 2)} · #${text(e?.rfac_rank)}`;
  };

  const openColumns = h29
    ? ["ENTRY", "OPTION", "R.FAC / RANK", "BUY / ASK", "MARK / BID", "QTY / LOTS", "SPOT / PEAK", "SPOT STOP", "CURRENT P&L", "PROFIT-LOCK (A/B)"]
    : manual
    ? ["ENTRY", "OPTION", "ENGINE", "BUY / ASK", "MARK / BID", "QTY / LOTS", "SPOT / PEAK", "GUARDS / STOP", "NET P&L"]
    : ["ENTRY", "OPTION", "RVOL / ₹CR", "BUY / ASK", "MARK / BID", "QTY / LOTS", "SPOT / PEAK", "GUARDS / TGT", "NET P&L"];

  const closedColumns = h29
    ? ["ENTRY → EXIT", "OPTION CONTRACT", "R.FAC / RANK", "BUY / ASK", "SELL / BID", "CHARGES", "EXIT REASON", "CURRENT P&L", "PROFIT-LOCK (A/B)"]
    : manual
    ? ["ENTRY → EXIT", "OPTION CONTRACT", "ENGINE", "BUY / ASK", "SELL / BID", "CHARGES", "EXIT REASON", "NET P&L"]
    : ["ENTRY → EXIT", "OPTION CONTRACT", "RVOL / ₹CR", "BUY / ASK", "SELL / BID", "CHARGES", "EXIT REASON", "NET P&L"];

  return <div className={styles.content}>
    {activeFeed.error && <div className={`${styles.health} ${styles.healthWarning}`} role="alert">{activeFeed.error}</div>}
    <div className={`${styles.health} ${warning ? styles.healthWarning : ""}`} role="status">
      <span><Activity size={14} /><i />{status}</span>
      <span className={styles.timestamp}>{healthClock ? `Heartbeat ${healthClock} IST` : "Heartbeat unavailable"}<span className={styles.healthDate}>{dateStr}</span></span>
    </div>

    <section className={styles.metrics} aria-label="Session performance">
      <div className={`${styles.metric} ${styles.totalMetric}`}><div className={styles.metricLabel}><Activity size={13} /> SESSION P&L <span>NET</span></div><div className={`${styles.metricValue} ${tone(realized + unrealized)}`}>{money(realized + unrealized)}</div><div className={styles.metricNote}>Realized + open (after NSE charges)</div></div>
      <div className={styles.metric}><div className={styles.metricLabel}><Check size={13} /> REALIZED</div><div className={`${styles.metricValue} ${tone(realized)}`}>{money(realized)}</div><div className={styles.metricNote}>{closed.length} closed {closed.length === 1 ? "trade" : "trades"}</div></div>
      <div className={styles.metric}><div className={styles.metricLabel}><CircleDot size={13} /> OPEN P&L</div><div className={`${styles.metricValue} ${tone(unrealized)}`}>{money(unrealized)}</div><div className={styles.metricNote}>{open.length} active {open.length === 1 ? "position" : "positions"}</div></div>
      <div className={styles.metric}><div className={styles.metricLabel}><Wallet size={13} /> {manual ? "MANUAL TRADES" : "DAILY SLOT"}</div><div className={styles.metricValue}>{manual ? `${slotsUsed}` : `${slotsUsed} / 1`}</div><div className={styles.metricNote}>₹{fmt(usedCapital, 0)} in open positions{r29 ? " · 1-Lot PRIME ₹10Cr+" : h29 ? " · 1-Lot Real-Sim" : " · H29 + R29 combined"}</div></div>
    </section>

    <div className={styles.focusGrid}>
      <section className={styles.panel} aria-label="Trade overview">
        <div className={styles.panelHeading}>
          <span><Crosshair size={15} />{open.length ? "Active position" : featured ? "Latest execution" : "Trade monitor"}</span>
          <span className={styles.stateChip}>{open.length ? text(mark?.cr_state ?? entry?.cr_state ?? "OPEN") : featured ? "CLOSED" : "STANDBY"}</span>
        </div>
        {featured ? <>
          <div className={styles.positionTitle}>
            <div>
              <div className={styles.eyebrow}>
                {text(entry?.side ?? exit?.side)} · OPTION CONTRACT
                {Boolean(entry?.real_sim ?? exit?.real_sim) && <span className={styles.simTag}>REAL-SIM · 15S GUARDS</span>}
              </div>
              <h2>{text(entry?.name ?? exit?.name)}</h2>
              <p>{entry?.expiry ? `Expiry ${text(entry.expiry)} · ` : ""}{exit ? text(exit.reason).replaceAll("_", " ").toLowerCase() : Boolean(entry?.real_sim) ? "15s live Upstox Bid/Spot monitor · Exch SL + Opt Guard active" : "Monitoring 5m spot stop & live bid"}</p>
            </div>
            <div className={`${styles.positionPnl} ${tone(tradePnl)}`}>{money(tradePnl)}<span>{exit ? "REALIZED NET" : "OPEN NET"}</span></div>
          </div>
          <dl className={styles.tradeDetails}>
            <Detail label="ENTRY / ASK">₹{fmt(entry?.entry ?? exit?.entry_fill)}{entry?.entry_spread_pct != null ? ` (${fmt(entry.entry_spread_pct, 1)}% sp)` : ""}</Detail>
            <Detail label={exit ? "EXIT / BID" : "MARK / BID"}>₹{fmt(exit?.entry ?? mark?.entry)}{(exit?.opt_ret_pct ?? mark?.opt_ret_pct) != null ? ` (${fmt(exit?.opt_ret_pct ?? mark?.opt_ret_pct, 1)}%)` : ""}</Detail>
            <Detail label={Boolean(entry?.real_sim ?? exit?.real_sim) ? "EXCH SL / GUARD" : "5M SPOT STOP"}>{Boolean(entry?.real_sim ?? exit?.real_sim) && entry?.exch_sl_px != null ? `₹${fmt(entry.exch_sl_px)} (${fmt(entry.disaster_sl_pct, 0)}%) / ₹${fmt(entry.opt_guard_px)} (${fmt(entry.opt_max_loss_pct, 0)}%)` : text(mark?.stop_premium ?? exit?.stop_premium ?? entry?.stop_premium)}</Detail>
            <Detail label="QUANTITY / LOTS">{`${fmt(entry?.quantity ?? exit?.quantity, 0)} / ${fmt(entry?.lots ?? exit?.lots, 0)}`}</Detail>
            {h29 && ((exit?.alt_pnl ?? mark?.alt_pnl) !== undefined) && <Detail label="PROFIT-LOCK A/B"><span className={tone(exit?.alt_pnl ?? mark?.alt_pnl)}>{money(exit?.alt_pnl ?? mark?.alt_pnl)}</span>{" · "}{(exit?.alt_closed ?? mark?.alt_closed) ? `${text(exit?.alt_reason ?? mark?.alt_reason).replaceAll("_", " ")} @ ₹${fmt(exit?.alt_fill ?? mark?.alt_fill)} (${text(exit?.alt_cut ?? mark?.alt_cut)})` : `Open (Opt peak +${fmt(exit?.alt_opt_peak_pct ?? mark?.alt_opt_peak_pct, 1)}%)`}</Detail>}
          </dl>
          <div className={styles.executionTimeline}>
            <span><span className={styles.timelineDot} />Entered <b title={text(entry?.entry_at)}>{time(entry?.time)} IST</b></span>
            <span className={styles.timelineLine} />
            <span><span className={`${styles.timelineDot} ${exit ? styles.closedDot : ""}`} />{exit ? <>Exited <b title={text(exit.exit_at)}>{time(exit.time)} IST</b></> : <b>Position open</b>}</span>
          </div>
          {mark?.quote_at != null && !exit && <p className={styles.quoteNote}>Latest quote: {text(mark.quote_at)}</p>}
        </> : (
          <div className={styles.standby}>
            <div className={styles.standbyIcon}><Crosshair size={29} strokeWidth={1.2} /></div>
            <h2>No position this session</h2>
            <p>
              {manual
                ? "Enter any F&O stock symbol in the Manual Forward-Test Ticket on the right (or click Manual Trade on H29 Signals / R29 Signals) to simulate a real-money ATM option entry with all 4 live 15s safeguards."
                : r29
                ? "Waiting for a ★ PRIME ₹10Cr+ RVOL × R.Fac surge (09:30–12:30 IST, P ≥ 97, 0-OB, PDH/PDL Broken, Run3 ≤ 0.80%, Sector ≥ 0.40, 5m Cash ≥ ₹10Cr). Max 1 auto trade/day."
                : "Waiting for a Kairos H29 v2 accepted breakout pullback (09:40–11:00 IST, Bars>PD ≥ 1, PB vs PD ≥ −0.20%, R.Fac ≥ 1.15 Top-20, Prime DTE ≥ 5)."}
            </p>
            <span>{manual ? "Live Upstox Ask/Bid · 15s intrabar guards." : "No qualifying signal means no trade."}</span>
          </div>
        )}
      </section>

      <section className={`${styles.panel} ${styles.aiPanel}`} aria-label={`${botLabel} execution policy`}>
        <div className={styles.panelHeading}>
          <span>{manual ? <Crosshair size={16} /> : <BrainCircuit size={16} />}{manual ? "Manual Forward-Test Execution" : r29 ? "Kairos R29 · PRIME ₹10Cr+ Sim" : "Kairos H29 v2 · Real-Money Sim"}</span>
          <span className={styles.aiBadge}>{botKilled ? "KILLED" : "1-LOT · 15S GUARDS"}</span>
        </div>
        <dl className={styles.tradeDetails}>
          <Detail label="OPEN / TOTAL">{open.length} open / {slotsUsed} total</Detail>
          <Detail label="EXPIRY / DTE">{health?.expiry ? `${text(health.expiry)} (${text(health.dte)}d)` : "—"}</Detail>
          {manual ? (
            <Detail label="SIGNALS RADARS">
              <Link href={`/h29-signals?date=${dateStr}`} style={{ color: "#34d399", textDecoration: "underline", marginRight: 10 }}>H29 Signals →</Link>
              <Link href={`/r29-signals?date=${dateStr}`} style={{ color: "#fbbf24", textDecoration: "underline" }}>R29 Signals →</Link>
            </Detail>
          ) : (
            <Detail label={r29 ? "PRIME ₹10CR+ TODAY" : "PASSING STOCKS"}>
              <Link href={r29 ? `/r29-signals?date=${dateStr}` : `/h29-signals?date=${dateStr}`} style={{ color: "#34d399", textDecoration: "underline" }}>
                {text(health?.passing_count ?? 0)} · {r29 ? "Open R29 Radar →" : "Watch / Manual Trade →"}
              </Link>
            </Detail>
          )}
          <Detail label="LAST 5M CUT">{text(health?.last_cut || "Pre-market")}</Detail>
        </dl>

        <div className={styles.simBox} aria-label="Manual real-money forward-test ticket">
          <div className={styles.simHeader}>
            <span>Manual Forward-Test Ticket (Live Ask/Bid)</span>
            <span>All 4 Real-Money Guards Active</span>
          </div>
          {manual && (
            <div className={styles.simRow}>
              <label className={styles.simField}>
                Exit Engine
                <select className={styles.simSelect} value={simTarget} onChange={(e) => setSimTarget(e.target.value as "kairos_h29" | "kairos_r29")}>
                  <option value="kairos_h29">Kairos H29 (Spot Runner Trail)</option>
                  <option value="kairos_r29">Kairos R29 (+1.0% Spot Target Lock)</option>
                </select>
              </label>
            </div>
          )}
          <div className={styles.simRow}>
            <input
              type="text"
              className={styles.simInput}
              placeholder="F&O Symbol (e.g. UPL)"
              value={simSym}
              onChange={(e) => setSimSym(e.target.value.toUpperCase())}
              disabled={botKilled || ctrlBusy !== null}
            />
            <button type="button" className={`${styles.simSideBtn} ${simSide === "BULL" ? styles.simBullActive : ""}`} onClick={() => setSimSide("BULL")}>BULL CE</button>
            <button type="button" className={`${styles.simSideBtn} ${simSide === "BEAR" ? styles.simBearActive : ""}`} onClick={() => setSimSide("BEAR")}>BEAR PE</button>
            <button type="button" className={styles.simSubmit} disabled={botKilled || ctrlBusy !== null || !simSym.trim()} onClick={submitManualRealSim}>
              {ctrlBusy === "MANUAL_TRADE" ? "Simulating..." : "Sim Buy (Ask)"}
            </button>
          </div>
          <div className={styles.simRow}>
            <label className={styles.simField}>
              Size
              <select className={styles.simSelect} value={simLotsMode} onChange={(e) => setSimLotsMode(e.target.value as "1_lot" | "budget")}>
                <option value="1_lot">1 Lot</option>
                <option value="budget">₹30k Budget</option>
              </select>
            </label>
            <label className={styles.simField}>
              Spread≤
              <input type="number" step="0.5" min="0.5" max="10" className={styles.simNum} value={simMaxSpread} onChange={(e) => setSimMaxSpread(e.target.value)} />%
            </label>
            <label className={styles.simField}>
              ExchSL
              <input type="number" step="1" min="-60" max="-5" className={styles.simNum} value={simDisasterSl} onChange={(e) => setSimDisasterSl(e.target.value)} />%
            </label>
            <label className={styles.simField}>
              OptGuard
              <input type="number" step="1" min="-50" max="-5" className={styles.simNum} value={simOptGuard} onChange={(e) => setSimOptGuard(e.target.value)} />%
            </label>
            <label className={styles.simField}>
              <input type="checkbox" checked={simProfitLock} onChange={(e) => setSimProfitLock(e.target.checked)} />
              +25% Lock
            </label>
            <label className={styles.simField}>
              <input type="checkbox" checked={simStrictLiq} onChange={(e) => setSimStrictLiq(e.target.checked)} />
              Strict Liq
            </label>
          </div>
        </div>

        <div className={styles.h29Controls} role="group" aria-label={`${botLabel} live controls`}>
          <button
            type="button"
            className={`${styles.ctrlBtn} ${styles.ctrlTp}`}
            disabled={ctrlBusy !== null || open.length === 0}
            onClick={() => sendControl("TAKE_PROFIT")}
          >
            {ctrlBusy === "TAKE_PROFIT" ? "Sending..." : "Take Profit"}
          </button>
          <button
            type="button"
            className={`${styles.ctrlBtn} ${styles.ctrlClose}`}
            disabled={ctrlBusy !== null || open.length === 0}
            onClick={() => sendControl("CLOSE_ALL")}
          >
            {ctrlBusy === "CLOSE_ALL" ? "Sending..." : "Close All Positions"}
          </button>
          {!manual && (botKilled ? (
            <button
              type="button"
              className={`${styles.ctrlBtn} ${styles.ctrlTp}`}
              disabled={ctrlBusy !== null}
              onClick={() => sendControl("RESUME_BOT")}
            >
              {ctrlBusy === "RESUME_BOT" ? "Sending..." : "Resume Bot"}
            </button>
          ) : (
            <button
              type="button"
              className={`${styles.ctrlBtn} ${styles.ctrlKill}`}
              disabled={ctrlBusy !== null}
              onClick={() => sendControl("KILL_BOT")}
            >
              {ctrlBusy === "KILL_BOT" ? "Killing..." : "Kill Bot"}
            </button>
          ))}
        </div>
        {ctrlMsg && <p className={ctrlMsg.kind === "ok" ? styles.ctrlOk : styles.ctrlErr} role="status">{ctrlMsg.text}</p>}

        <div className={styles.rules}>
          {manual ? <>
            <span><Crosshair size={13} />Manual Real-Sim fills at live Upstox ATM Ask (ATM→ITM1→OTM1) & tracks live Bid every 15s</span>
            <span><Activity size={13} />All 4 Real-Money 15s Guards: Exch SL −28% · Opt Guard −25% · Live Spot Hard SL −1.00% · +25% Opt Lock</span>
            <span><ShieldCheck size={13} />Choose H29 (stepped spot runner trail) or R29 (+1.00% spot target lock / −0.75% 5m close SL)</span>
            <span><Clock3 size={13} />Real-Money Liquidity: 1 Lot default · Spread ≤ 2.5% · Prime DTE ≥ 5 · Live NSE charges</span>
          </> : r29 ? <>
            <span><ShieldCheck size={13} />Auto: ★ PRIME ₹10Cr+ only (P ≥ 97 RVOL, Surge ≥ 2×, 0-OB, PDH/PDL✓, Run3 ≤ 0.80%, Sector ≥ 0.40, ₹10Cr/5m)</span>
            <span><Crosshair size={13} />Max 1 Auto Trade/Day (FCFS, 09:30–12:30 IST) · High-WR Lock: +1.00% Spot Target / −0.75% 5m Spot Close SL</span>
            <span><Activity size={13} />15s Intrabar Real-Money Guards: Exch SL −28% · Opt Guard −25% · Live Spot Hard SL −1.00% · +25% Opt Lock</span>
            <span><Clock3 size={13} />Real-Money Liquidity: 1 Lot · Spread ≤ 2.5% · Prime DTE ≥ 5 · ATM→ITM1→OTM1 · Live Ask/Bid + NSE charges</span>
          </> : <>
            <span><ShieldCheck size={13} />Compulsory PDH/PDL + Clear-3D · Bars&gt;PD ≥ 1 · PB vs PD ≥ −0.20% · R.Fac ≥ 1.15 (Top-20)</span>
            <span><Crosshair size={13} />OI Wall ≥ 1.0% · OI Flow &gt; 0 · Clean ST(10,1) · 09:40–11:00 Auto + Anytime Manual Forward-Test</span>
            <span><Activity size={13} />15s Intrabar Real-Money Guards: Exch SL −28% · Opt Guard −25% · Live Spot Hard SL −1.00% · +25% Opt Lock</span>
            <span><Clock3 size={13} />Real-Money Liquidity: 1 Lot · Spread ≤ 2.5% · Prime DTE ≥ 5 · ATM→ITM1→OTM1 · Live Ask/Bid + NSE charges</span>
          </>}
        </div>
        {lastDecision && <p className={styles.aiNote}>Latest decision {text(lastDecision.symbol)} · {text(lastDecision.cut)}: {text(lastDecision.reason)}</p>}
        {lastSkip && <p className={styles.aiNote}>Latest skip {text(lastSkip.name)} · {time(lastSkip.time)} IST: {text(lastSkip.reason)}</p>}
      </section>
    </div>

    {open.length > 0 && (
      <section className={styles.ledger}>
        <div className={styles.sectionHeading}><h2>Open positions <span>{open.length}</span></h2><span>QUOTED BID / ASK</span></div>
        <div className={styles.tableWrap}>
          <table className={styles.table}>
            <thead><tr>{openColumns.map((h) => <th key={h}>{h}</th>)}<th>ACTION</th></tr></thead>
            <tbody>
              {open.map((p) => {
                const e = p.entry!, m = p.mtm ?? e;
                return (
                  <tr key={p.sid}>
                    <td title={text(e.entry_at)}>{time(e.time)}</td>
                    <td className={styles.contract}>{text(e.name)}<small>{text(e.side)} · {text(e.expiry)}{e.origin === "manual" ? " · MANUAL" : ""}</small></td>
                    <td className={styles.scoreCell}>{selectionValue(e, p.engine)}</td>
                    <td>{fmt(e.entry)}</td>
                    <td title={text(p.mtm?.quote_at)}>{fmt(p.mtm?.entry)}</td>
                    <td>{fmt(e.quantity, 0)} / {fmt(e.lots, 0)}</td>
                    <td>{text(m.cr_state ?? "OPEN")}<small>Peak +{fmt(m.peak_gain_pct, 1)}%</small></td>
                    <td>{text(m.stop_premium)}<small>{fmt(m.stop_pct, 2)}%</small></td>
                    <td className={tone(p.mtm?.pnl)}>{p.mtm ? money(p.mtm.pnl) : "—"}</td>
                    {h29 && <td className={tone(p.mtm?.alt_pnl)}>{p.mtm?.alt_pnl !== undefined ? money(p.mtm.alt_pnl) : "—"}<small>{p.mtm?.alt_closed ? `LOCKED ${text(p.mtm.alt_cut)} @₹${fmt(p.mtm.alt_fill)}` : `Peak +${fmt(p.mtm?.alt_opt_peak_pct, 0)}% opt`}</small></td>}
                    <td><button type="button" className={`${styles.ctrlBtn} ${styles.ctrlTp}`} disabled={ctrlBusy !== null} onClick={() => sendControl("TAKE_PROFIT", String(e.signal_id ?? ""), p.engine)}>Take Profit</button></td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </section>
    )}

    <section className={styles.ledger}>
      <div className={styles.sectionHeading}><h2>Execution history <span>{closed.length}</span></h2><span>{dateStr} · IST</span></div>
      <div className={styles.tableWrap}>
        <table className={styles.table}>
          <thead><tr>{closedColumns.map((h) => <th key={h}>{h}</th>)}</tr></thead>
          <tbody>
            {!closed.length && <tr><td colSpan={closedColumns.length} className={styles.emptyLedger}>No completed trades this session.</td></tr>}
            {closed.map((p) => {
              const e = p.exit!;
              return (
                <tr key={p.sid}>
                  <td title={text(e.exit_at)}>{`${time(p.entry?.time)} → `}{time(e.time)}</td>
                  <td className={styles.contract}>{text(e.name)}</td>
                  <td className={styles.scoreCell}><span>{selectionValue({ ...e, rfac: e.rfac ?? p.entry?.rfac, rfac_rank: e.rfac_rank ?? p.entry?.rfac_rank, rvol: e.rvol ?? p.entry?.rvol, turn_cr: e.turn_cr ?? p.entry?.turn_cr, tier_note: e.tier_note ?? p.entry?.tier_note }, p.engine)}</span></td>
                  <td>{fmt(e.entry_fill)}</td>
                  <td>{fmt(e.entry)}</td>
                  <td>₹{fmt(e.charges, 0)}</td>
                  <td><span className={styles.reason}>{text(e.reason).replaceAll("_", " ")}</span></td>
                  <td className={tone(e.pnl)}>{money(e.pnl)}</td>
                  {h29 && <td className={tone(e.alt_pnl)}>{e.alt_pnl !== undefined ? money(e.alt_pnl) : "—"}{e.alt_reason ? <small>{text(e.alt_reason).replaceAll("_", " ")} · {text(e.alt_cut)} @₹{fmt(e.alt_fill)}</small> : null}</td>}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </section>

    {skips.length > 0 && <details className={styles.skips}><summary>Skipped entries <span>{skips.length}</span></summary><ul>{skips.map((s, i) => <li key={String(s.Doc_ID ?? i)}><b>{time(s.time)}</b> · {text(s.name)} · {text(s.reason)}</li>)}</ul></details>}
    <footer className={styles.footer}><ShieldCheck size={12} /><span>Live Ask/Bid fills · net P&L after NSE charges · paper simulation</span><span>ALL TIMES IST</span></footer>
  </div>;
}
