import { NextRequest, NextResponse } from "next/server";
import { requireApiSession } from "@/utils/auth";
import { getTodayIstDate } from "@/utils/backend";
import { getKairosNeoPayload } from "@/utils/kairosNeoFeed";

export const dynamic = "force-dynamic";

export async function GET(request: NextRequest) {
  const denied = await requireApiSession(request);
  if (denied) return denied;

  const rawDate = request.nextUrl.searchParams.get("date") || "";
  if (rawDate && !/^\d{4}-\d{2}-\d{2}$/.test(rawDate)) {
    return NextResponse.json(
      { error: "Invalid date format (expected YYYY-MM-DD)" },
      { status: 400, headers: { "Cache-Control": "no-store" } },
    );
  }
  const dateStr = rawDate || getTodayIstDate();
  const payload = await getKairosNeoPayload(dateStr);
  const isHist = dateStr < getTodayIstDate();
  const cacheHdr = payload.error
    ? "no-store"
    : payload.is_live_session
      ? "private, max-age=15, stale-while-revalidate=30"
      : isHist
        ? "private, max-age=3600, stale-while-revalidate=86400"
        : "private, max-age=30, stale-while-revalidate=120";
  return NextResponse.json(payload, {
    headers: { "Cache-Control": cacheHdr },
  });
}
