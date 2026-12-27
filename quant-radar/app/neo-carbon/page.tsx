import { getNeoCarbonPayload, resolveDefaultNeoCarbonDay } from "@/utils/neoCarbonFeed";
import NeoCarbonClient from "./NeoCarbonClient";

export const dynamic = "force-dynamic";
export const metadata = { title: "Neo Carbon | Quant Radar" };

type SearchParams = Promise<{ day?: string | string[]; date?: string | string[] }>;

function firstParam(v: string | string[] | undefined): string | undefined {
  return Array.isArray(v) ? v[0] : v;
}

export default async function NeoCarbonPage({ searchParams }: { searchParams: SearchParams }) {
  const sp = await searchParams;
  const reqDay = firstParam(sp?.day) || firstParam(sp?.date);
  const day = reqDay && /^\d{4}-\d{2}-\d{2}$/.test(reqDay) ? reqDay : await resolveDefaultNeoCarbonDay();
  const { payload } = await getNeoCarbonPayload(day);
  return <NeoCarbonClient initial={payload} />;
}
