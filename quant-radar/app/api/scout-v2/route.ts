import { NextRequest, NextResponse } from "next/server";
import { requireApiSession } from "@/utils/auth";
import { istSessionDate } from "@/utils/sessionPolling";
import { getScoutV2Payload } from "@/utils/scoutV2Feed";

export const dynamic = "force-dynamic";

export async function GET(request: NextRequest) {
  const denied = await requireApiSession(request);
  if (denied) return denied;

  const date = request.nextUrl.searchParams.get("date") || istSessionDate();
  if (!/^\d{4}-\d{2}-\d{2}$/.test(date)) {
    return NextResponse.json({ error: "Invalid date" }, { status: 400, headers: { "Cache-Control": "no-store" } });
  }

  try {
    const { body, maxAgeSec, swrSec } = await getScoutV2Payload(date);
    return new NextResponse(body, {
      headers: {
        "Content-Type": "application/json",
        "Cache-Control": `private, max-age=${maxAgeSec}, stale-while-revalidate=${swrSec}`,
      },
    });
  } catch {
    return NextResponse.json(
      { date, error: "Unable to load Scout V2 snapshots" },
      { status: 502, headers: { "Cache-Control": "no-store" } },
    );
  }
}
