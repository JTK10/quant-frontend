import { getNeoPayload, resolveDefaultNeoDay } from "@/utils/neoFeed";
import NeoClient from "./NeoClient";

export const dynamic = "force-dynamic";
export const metadata = { title: "Neo | Quant Radar" };

type NeoSearchParams = Promise<{ day?: string | string[]; date?: string | string[] }>;

function firstParam(v: string | string[] | undefined): string | undefined {
  return Array.isArray(v) ? v[0] : v;
}

export default async function NeoPage({ searchParams }: { searchParams: NeoSearchParams }) {
  const sp = await searchParams;
  const reqDay = firstParam(sp?.day) || firstParam(sp?.date);
  const day = reqDay && /^\d{4}-\d{2}-\d{2}$/.test(reqDay) ? reqDay : await resolveDefaultNeoDay();
  const { payload } = await getNeoPayload(day);
  return <NeoClient initial={payload} />;
}
