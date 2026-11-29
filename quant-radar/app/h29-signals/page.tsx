import Link from "next/link";
import { Radar, ShieldCheck } from "lucide-react";
import { AutoRefresh, DatePicker } from "@/components/Controls";
import { resolveDate, type DateSearchParams } from "@/utils/date";
import { fetchInternalApi, getInternalApiUrl } from "@/utils/internalApi";
import h29Archive from "@/data/kairos-h29-replay.json";
import H29SignalsClient, { type H29SignalRow } from "./H29SignalsClient";
import styles from "./h29-signals.module.css";

export const dynamic = "force-dynamic";
const H29_LAUNCH_DATE = "2026-11-30";

const archiveDates = (h29Archive as unknown as { dates?: Record<string, H29SignalRow[]> }).dates ?? {};

async function getLiveH29Signals(dateStr: string) {
  try {
    const url = await getInternalApiUrl(`/api/panther-signals?date=${encodeURIComponent(dateStr)}&sources=h29_signals&lastN=1`);
    const res = await fetchInternalApi(url, { cache: "no-store" });
    if (!res.ok) throw new Error(`H29 signals route failed: ${res.status}`);
    const data = await res.json();
    if (!Array.isArray(data)) throw new Error("Invalid H29 signals response");
    const snaps = data
      .filter((d: Record<string, unknown>) => d && (d.source === "h29_signals" || d.cap === "H29_SIGNALS"))
      .sort((a: Record<string, unknown>, b: Record<string, unknown>) => Number(b.ts ?? 0) - Number(a.ts ?? 0));
    const latest = snaps[0] as Record<string, unknown> | undefined;
    const rows = Array.isArray(latest?.rows) ? (latest.rows as H29SignalRow[]) : [];
    return {
      rows,
      lastCut: typeof latest?.cut === "string" ? latest.cut : "",
      vixChg: typeof latest?.vix_chg_open === "number" ? latest.vix_chg_open : null,
      asOf: Date.now(),
      error: null as string | null,
    };
  } catch (err) {
    console.error("Error fetching H29 signals:", err);
    return {
      rows: [] as H29SignalRow[],
      lastCut: "",
      vixChg: null as number | null,
      asOf: Date.now(),
      error: "Unable to refresh live H29 signals. Previously loaded signals remain visible.",
    };
  }
}

export default async function H29SignalsPage({ searchParams }: { searchParams: DateSearchParams }) {
  const dateStr = await resolveDate(searchParams);
  const isReplay = dateStr < H29_LAUNCH_DATE;
  const archiveRows = isReplay ? archiveDates[dateStr] : undefined;
  const live = isReplay
    ? { rows: archiveRows ?? [], lastCut: "15:15", vixChg: null, asOf: 0, error: null }
    : await getLiveH29Signals(dateStr);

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
          {!isReplay && <AutoRefresh interval={60000} />}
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
