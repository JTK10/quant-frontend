import { NextResponse } from "next/server";
import { getTodayIstDate } from "@/utils/backend";
import { getKairosNeoPayload } from "@/utils/kairosNeoFeed";

export const dynamic = "force-dynamic";

export async function GET(req: Request) {
  const { searchParams } = new URL(req.url);
  const rawDate = searchParams.get("date") || "";
  const dateStr = /^\d{4}-\d{2}-\d{2}$/.test(rawDate) ? rawDate : getTodayIstDate();
  const payload = await getKairosNeoPayload(dateStr);
  return NextResponse.json(payload, {
    headers: {
      "Cache-Control": payload.is_live_session ? "no-store" : "public, max-age=15, stale-while-revalidate=30",
    },
  });
}
