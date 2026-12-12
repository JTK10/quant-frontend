import Link from "next/link";
import { Radar, ShieldCheck } from "lucide-react";
import { DatePicker } from "@/components/Controls";
import { resolveDate, type DateSearchParams } from "@/utils/date";
import { getLiveH29SignalsDirect } from "@/utils/h29SignalsFeed";
import h29Archive from "@/data/kairos-h29-replay.json";
import H29SignalsClient, { type H29SignalRow } from "./H29SignalsClient";
import styles from "./h29-signals.module.css";

export const dynamic = "force-dynamic";
const H29_LAUNCH_DATE = "2026-11-30";

const archiveDates = (h29Archive as unknown as { dates?: Record<string, H29SignalRow[]> }).dates ?? {};

export default async function H29SignalsPage({ searchParams }: { searchParams: DateSearchParams }) {
  const dateStr = await resolveDate(searchParams);
  const isReplay = dateStr < H29_LAUNCH_DATE;
  const archiveRows = isReplay ? archiveDates[dateStr] : undefined;
  const live = isReplay
    ? { rows: archiveRows ?? [], lastCut: "15:15", vixChg: null, asOf: 0, error: null }
    : await getLiveH29SignalsDirect(dateStr);

  return (
    <div className={styles.page}>
      <header className={styles.header}>
        <div className={styles.brand}>
          <div className={styles.iconBox}><Radar size={22} strokeWidth={1.7} /></div>
          <div>
            <div className={styles.eyebrow}>KAIROS H29 V2 · ALL QUALIFYING STOCKS WATCHLIST</div>
            <h1>H29 <span>Signals</span></h1>
          </div>
          <span className={styles.badge}><ShieldCheck size={12} />{isReplay ? "ARCHIVE" : "LIVE 5M"}</span>
        </div>
        <div className={styles.controls}>
          <Link href={`/kairos?engine=kairos_h29&date=${dateStr}`} className={styles.kairosLink}>Open Kairos H29 Ledger →</Link>
          <DatePicker />
        </div>
      </header>
      <H29SignalsClient
        dateStr={dateStr}
        isReplay={isReplay}
        hasArchiveDay={!isReplay || Array.isArray(archiveRows)}
        rows={live.rows}
        lastCut={live.lastCut}
        vixChg={live.vixChg}
        asOf={live.asOf}
        feedError={live.error}
      />
    </div>
  );
}

export const metadata = { title: "H29 Signals | Quant Radar" };
