import { resolveDate, type DateSearchParams } from "@/utils/date";
import { getTodayIstDate } from "@/utils/backend";
import { getInternalApiUrl, fetchInternalApi } from "@/utils/internalApi";
import R29SignalsClient, { type R29Payload } from "./R29SignalsClient";

export const dynamic = "force-dynamic";
export const metadata = { title: "R29 Signals | Quant Radar" };

async function getInitialR29(dateStr: string): Promise<R29Payload> {
  try {
    const url = await getInternalApiUrl(`/api/rvol-surge?date=${encodeURIComponent(dateStr)}`);
    const res = await fetchInternalApi(url, { cache: "no-store" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const j = await res.json();
    return {
      date: String(j?.date || dateStr),
      ts: Number(j?.ts || 0),
      regime: j?.regime || null,
      confirmed: Array.isArray(j?.confirmed) ? j.confirmed : [],
      forming: Array.isArray(j?.forming) ? j.forming : [],
      forming_meta: j?.forming_meta || null,
      on_deck: Array.isArray(j?.on_deck) ? j.on_deck : [],
      sectors: Array.isArray(j?.sectors) ? j.sectors : [],
    };
  } catch {
    return {
      unavailable: true,
      date: dateStr,
      ts: 0,
      regime: null,
      confirmed: [],
      forming: [],
      forming_meta: null,
      on_deck: [],
      sectors: [],
    };
  }
}

export default async function R29SignalsPage({ searchParams }: { searchParams: DateSearchParams }) {
  const dateStr = await resolveDate(searchParams);
  const todayIst = getTodayIstDate();
  const initial = await getInitialR29(dateStr);
  return <R29SignalsClient initial={initial} dateStr={dateStr} isToday={dateStr === todayIst} />;
}
