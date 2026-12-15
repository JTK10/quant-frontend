import { resolveDate, type DateSearchParams } from "@/utils/date";
import { getTodayIstDate } from "@/utils/backend";
import { getIntradayBlastPayload } from "@/utils/intradayBlastFeed";
import IntradayBlastClient, { type IntradayBlastPayload } from "./IntradayBlastClient";

export const dynamic = "force-dynamic";
export const metadata = { title: "Intraday Blast | Quant Radar" };

async function getInitialBlast(dateStr: string): Promise<IntradayBlastPayload> {
  try {
    const { body } = await getIntradayBlastPayload(dateStr);
    const j = JSON.parse(body);
    return {
      date: String(j?.date || dateStr),
      oi_date: j?.oi_date || null,
      cut: j?.cut || null,
      ts: Number(j?.ts || 0),
      summary: j?.summary || { confirmed_total: 0, pure_orb_count: 0, orb_coil_count: 0, forming_count: 0, on_deck_count: 0, oi_syms: 0 },
      confirmed: Array.isArray(j?.confirmed) ? j.confirmed : [],
      forming: Array.isArray(j?.forming) ? j.forming : [],
      on_deck: Array.isArray(j?.on_deck) ? j.on_deck : [],
    };
  } catch {
    return {
      unavailable: true,
      date: dateStr,
      oi_date: null,
      cut: null,
      ts: 0,
      summary: { confirmed_total: 0, pure_orb_count: 0, orb_coil_count: 0, forming_count: 0, on_deck_count: 0, oi_syms: 0 },
      confirmed: [],
      forming: [],
      on_deck: [],
    };
  }
}

export default async function IntradayBlastPage({ searchParams }: { searchParams: DateSearchParams }) {
  const dateStr = await resolveDate(searchParams);
  const todayIst = getTodayIstDate();
  const initial = await getInitialBlast(dateStr);
  return <IntradayBlastClient initial={initial} dateStr={dateStr} isToday={dateStr === todayIst} />;
}
