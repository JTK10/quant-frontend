import { resolveDate, type DateSearchParams } from "@/utils/date";
import { istSessionDate } from "@/utils/sessionPolling";
import { emptyScoutV2Payload, getScoutV2Payload, type ScoutV2Payload } from "@/utils/scoutV2Feed";
import ScoutV2Client from "./ScoutV2Client";

export const dynamic = "force-dynamic";
export const metadata = { title: "Scout V2 | Quant Radar" };

async function getInitialScoutV2(dateStr: string): Promise<ScoutV2Payload> {
  try {
    const { body } = await getScoutV2Payload(dateStr);
    const j = JSON.parse(body);
    return {
      source: "scout_v2",
      date: String(j?.date || dateStr),
      cut: j?.cut || null,
      last_bar: j?.last_bar || null,
      ts: Number(j?.ts || 0),
      summary: j?.summary || emptyScoutV2Payload(dateStr).summary,
      signals: Array.isArray(j?.signals) ? j.signals : [],
    };
  } catch {
    return emptyScoutV2Payload(dateStr, true);
  }
}

export default async function ScoutV2Page({ searchParams }: { searchParams: DateSearchParams }) {
  const dateStr = await resolveDate(searchParams);
  const todayIst = istSessionDate();
  const initial = await getInitialScoutV2(dateStr);
  return <ScoutV2Client initial={initial} dateStr={dateStr} isToday={dateStr === todayIst} />;
}
