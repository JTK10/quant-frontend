import { BrainCircuit, ChevronRight, Crosshair, ShieldCheck } from "lucide-react";
import { AutoRefresh, DatePicker } from "@/components/Controls";
import KairosClient from "./KairosClient";
import { KairosH29Replay } from "./Kairos29Replay";
import { resolveDate, type DateSearchParams } from "@/utils/date";
import { getInternalApiUrl, fetchInternalApi } from "@/utils/internalApi";
import Link from "next/link";
import { compactKairosEvents, kairosSource, resolveKairosEngine, type KairosEngine, type KairosEvent } from "@/utils/kairos";
import styles from "./kairos.module.css";

export const dynamic = "force-dynamic";
const KAIROS_H29_LAUNCH_DATE = "2026-11-30";

async function getKairosEvents(dateStr: string, engine: KairosEngine) {
  try {
    const sourcesQuery = engine === "manual" ? "kairos_h29,kairos_r29" : engine;
    const url = await getInternalApiUrl(`/api/panther-signals?date=${encodeURIComponent(dateStr)}&sources=${sourcesQuery}`);
    const response = await fetchInternalApi(url, { cache: "no-store" });
    if (!response.ok) throw new Error(`Kairos route failed: ${response.status}`);
    const data: KairosEvent[] = await response.json();
    if (!Array.isArray(data)) throw new Error("Invalid Kairos response");
    return { events: compactKairosEvents(data, engine), asOf: Date.now(), error: null };
  } catch (err) {
    console.error("Error fetching KAIROS events:", err);
    return { events: [] as KairosEvent[], asOf: Date.now(), error: "Unable to refresh this session. Previously received trades remain visible." };
  }
}

export default async function KairosPage({ searchParams }: { searchParams: DateSearchParams }) {
  const dateStr = await resolveDate(searchParams);
  const params = searchParams ? await searchParams : {};
  const engine = resolveKairosEngine(params.engine);
  const h29 = engine === "kairos_h29";
  const r29 = engine === "kairos_r29";
  const manual = engine === "manual";
  const h29Replay = h29 && dateStr < KAIROS_H29_LAUNCH_DATE;
  const { events, asOf, error } = h29Replay
    ? { events: [] as KairosEvent[], asOf: 0, error: null }
    : await getKairosEvents(dateStr, engine);
  const live = events.some((e) => kairosSource(e) !== null && e.mode === "live");

  return (
    <div className={styles.dashboard}>
      <header className={styles.header}>
        <div className={styles.brand}>
          <div className={styles.core}>{manual ? <Crosshair size={25} strokeWidth={1.5} /> : <BrainCircuit size={25} strokeWidth={1.5} />}</div>
          <div>
            <div className={styles.eyebrow}>
              {manual
                ? "REAL-MONEY FORWARD-TEST DESK · LIVE UPSTOX ASK/BID · 15S GUARDS"
                : r29
                ? "KAIROS R29 · 1 TRADE/DAY · PRIME ₹10Cr+ RVOL × R.FAC RUNNER"
                : "KAIROS H29 V2 · 1 TRADE/DAY · ACCEPTED BREAKOUT PULLBACK"}
            </div>
            <h1>
              {manual ? <>Manual <span>Trade</span></> : <>Kairos <span>{r29 ? "R29" : "H29"}</span></>}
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
            ["manual", "Manual Trade"],
          ] as const).map(([value, label]) => (
            <Link
              key={value}
              href={`/kairos?engine=${value}&date=${dateStr}`}
              aria-current={engine === value ? "page" : undefined}
              className={engine === value ? styles.selectedTab : styles.tab}
            >
              {value === "manual" ? <Crosshair size={13} /> : <BrainCircuit size={13} />}
              {label}
            </Link>
          ))}
        </nav>
        <div className={styles.pipeline}>
          {manual ? (
            <><span>Any F&O Stock (CE/PE)</span><ChevronRight size={11} /><span>Live Ask/Bid · 1 Lot · Spread ≤ 2.5%</span><ChevronRight size={11} /><span>Exch SL −28% · Opt Guard −25% · +25% Lock</span></>
          ) : r29 ? (
            <><span>★ PRIME ₹10Cr+ (P97)</span><ChevronRight size={11} /><span>0-OB · PDH/PDL · Run3 ≤ 0.8%</span><ChevronRight size={11} /><span>+1.0% Tgt · −0.75% SL · 15s Guards</span></>
          ) : (
            <><span>Accepted PDH/3D PB</span><ChevronRight size={11} /><span>R.Fac ≥ 1.15 (Top-20)</span><ChevronRight size={11} /><span>5m Spot Runner · Prime DTE ≥ 5</span></>
          )}
        </div>
      </div>
      {h29Replay ? <KairosH29Replay date={dateStr} /> : <KairosClient events={events} engine={engine} dateStr={dateStr} asOf={asOf} feedError={error} />}
    </div>
  );
}

export const metadata = { title: "Kairos | Quant Radar" };
