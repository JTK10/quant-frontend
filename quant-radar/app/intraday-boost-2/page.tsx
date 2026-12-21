import { getIntradayBoost2Payload, resolveDefaultBoost2Day } from "@/utils/intradayBoost2Feed";
import IntradayBoost2Client from "./IntradayBoost2Client";

export const dynamic = "force-dynamic";
export const metadata = { title: "Intraday Boost 2 | Quant Radar" };

type Boost2SearchParams = Promise<{
  day?: string | string[];
  date?: string | string[];
  hm?: string | string[];
}>;

function firstParam(v: string | string[] | undefined): string | undefined {
  return Array.isArray(v) ? v[0] : v;
}

export default async function IntradayBoost2Page({ searchParams }: { searchParams: Boost2SearchParams }) {
  const sp = await searchParams;
  const reqDay = firstParam(sp?.day) || firstParam(sp?.date);
  const reqHm = firstParam(sp?.hm);

  const day = reqDay && /^\d{4}-\d{2}-\d{2}$/.test(reqDay)
    ? reqDay
    : await resolveDefaultBoost2Day();

  const { payload } = await getIntradayBoost2Payload(day);
  const initialHm = reqHm && (/^\d{2}:\d{2}$/.test(reqHm) || reqHm === "live") ? reqHm : undefined;

  return <IntradayBoost2Client initial={payload} initialHm={initialHm} />;
}
