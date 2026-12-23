import { BrainCircuit, ChevronRight, Crosshair, ShieldCheck, Zap } from "lucide-react";
import { AutoRefresh, DatePicker } from "@/components/Controls";
import KairosClient from "./KairosClient";
import KairosNeoView from "./KairosNeoView";
import { KairosH29Replay } from "./Kairos29Replay";
import { resolveDate, type DateSearchParams } from "@/utils/date";
import { getKairosEventsDirect } from "@/utils/kairosFeed";
import { getKairosNeoPayload } from "@/utils/kairosNeoFeed";
import Link from "next/link";
import { kairosSource, resolveKairosEngine, type KairosEvent } from "@/utils/kairos";
import styles from "./kairos.module.css";

export const dynamic = "force-dynamic";
const KAIROS_H29_LAUNCH_DATE = "2026-11-30";

export default async function KairosPage({ searchParams }: { searchParams: DateSearchParams }) {
  const dateStr = await resolveDate(searchParams);
  const params = searchParams ? await searchParams : {};
  const neo = params.engine === "kairos_neo";
  const engine = resolveKairosEngine(params.engine);
  const h29 = !neo && engine === "kairos_h29";
  const r29 = !neo && engine === "kairos_r29";
  const manual = !neo && engine === "manual";
  const h29Replay = h29 && dateStr < KAIROS_H29_LAUNCH_DATE;
  const neoPayload = neo ? await getKairosNeoPayload(dateStr) : null;
  const { events, asOf, error } = neo || h29Replay
    ? { events: [] as KairosEvent[], asOf: 0, error: null }
    : await getKairosEventsDirect(dateStr, engine);
  const live = !neo && events.some((e) => kairosSource(e) !== null && e.mode === "live");

  return (
    <div className={styles.dashboard}>
      <header className={styles.header}>
        <div className={styles.brand}>
          <div className={styles.core}>
            {neo ? <Zap size={25} strokeWidth={1.5} /> : manual ? <Crosshair size={25} strokeWidth={1.5} /> : <BrainCircuit size={25} strokeWidth={1.5} />}
          </div>
          <div>
            <div className={styles.eyebrow}>
              {neo
                ? "KAIROS NEO V1 · 1-LOT PAPER OPTIONS · 5M EMA9 + SHADOW A/B/C"
                : manual
                ? "REAL-MONEY FORWARD-TEST DESK · LIVE UPSTOX ASK/BID · 15S GUARDS"
                : r29
                ? "KAIROS R29 · 1 TRADE/DAY · PRIME ₹10Cr+ RVOL × R.FAC RUNNER"
                : "KAIROS H29 V2 · 1 TRADE/DAY · ACCEPTED BREAKOUT PULLBACK"}
            </div>
            <h1>
              {neo ? <>Kairos <span>Neo</span></> : manual ? <>Manual <span>Trade</span></> : <>Kairos <span>{r29 ? "R29" : "H29"}</span></>}
            </h1>
          </div>
          <span className={styles.mode}><ShieldCheck size={12} />{h29Replay ? "REPLAY" : live ? "LIVE" : "PAPER"}</span>
        </div>
        <div className={styles.controls}><DatePicker />{!h29Replay && <AutoRefresh interval={60000} />}</div>
      </header>
      <div className={styles.toolbar}>
        <nav className={styles.engineTabs} aria-label="Kairos engine">
          {([
            ["kairos_h29", "Kairos H29"],
            ["kairos_r29", "Kairos R29"],
            ["kairos_neo", "Kairos Neo"],
            ["manual", "Manual Trade"],
          ] as const).map(([value, label]) => {
            const active = neo ? value === "kairos_neo" : engine === value;
            return (
              <Link
                key={value}
                href={`/kairos?engine=${value}&date=${dateStr}`}
                aria-current={active ? "page" : undefined}
                className={active ? styles.selectedTab : styles.tab}
              >
                {value === "kairos_neo" ? <Zap size={13} /> : value === "manual" ? <Crosshair size={13} /> : <BrainCircuit size={13} />}
                {label}
              </Link>
            );
          })}
        </nav>
        <div className={styles.pipeline}>
          {neo ? (
            <><span>Nearest ATM (DTE ≥ 5)</span><ChevronRight size={11} /><span>Spread ≤ 2.5% · Vol ≥ 5 Lots</span><ChevronRight size={11} /><span>5m EMA9 · 15s BID SL −20% / −25%</span></>
          ) : manual ? (
            <><span>Any F&O Stock (CE/PE)</span><ChevronRight size={11} /><span>Live Ask/Bid · 1 Lot · Spread ≤ 2.5%</span><ChevronRight size={11} /><span>Exch SL −28% · Opt Guard −25% · +25% Lock</span></>
          ) : r29 ? (
            <><span>★ PRIME ₹10Cr+ (P97)</span><ChevronRight size={11} /><span>0-OB · PDH/PDL · Run3 ≤ 0.8%</span><ChevronRight size={11} /><span>+1.0% Tgt · −0.75% SL · 15s Guards</span></>
          ) : (
            <><span>Accepted PDH/3D PB</span><ChevronRight size={11} /><span>R.Fac ≥ 1.15 (Top-20)</span><ChevronRight size={11} /><span>5m Spot Runner · Prime DTE ≥ 5</span></>
          )}
        </div>
      </div>
      {neo && neoPayload ? (
        <KairosNeoView initial={neoPayload} />
      ) : h29Replay ? (
        <KairosH29Replay date={dateStr} />
      ) : (
        <KairosClient events={events} engine={engine} dateStr={dateStr} asOf={asOf} feedError={error} />
      )}
    </div>
  );
}

export const metadata = { title: "Kairos | Quant Radar" };
