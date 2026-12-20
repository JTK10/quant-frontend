import { type DateSearchParams } from "@/utils/date";
import { istSessionDate } from "@/utils/sessionPolling";
import { emptyScoutV2Payload, getScoutV2Payload, type ScoutV2Payload } from "@/utils/scoutV2Feed";
import ScoutV2Client from "./ScoutV2Client";

export const dynamic = "force-dynamic";
export const metadata = { title: "Scout | Quant Radar" };

function defaultScoutDate(todayIst: string): string {
  const [y, m, d] = todayIst.split("-").map(Number);
  const dt = new Date(Date.UTC(y, m - 1, d));
  const dow = dt.getUTCDay(); // 0=Sun, 6=Sat
  if (dow === 0) dt.setUTCDate(dt.getUTCDate() - 2);
  else if (dow === 6) dt.setUTCDate(dt.getUTCDate() - 1);
  return dt.toISOString().slice(0, 10);
}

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
  const params = searchParams ? await searchParams : {};
  const rawDate = Array.isArray(params?.date) ? params.date[0] : params?.date;
  const todayIst = istSessionDate();
  const dateStr = rawDate && /^\d{4}-\d{2}-\d{2}$/.test(rawDate) ? rawDate : defaultScoutDate(todayIst);
  const initial = await getInitialScoutV2(dateStr);
  return <ScoutV2Client initial={initial} dateStr={dateStr} isToday={dateStr === todayIst} />;
}
