import { NextRequest, NextResponse } from "next/server";
import { requireApiSession } from "@/utils/auth";
import { getNeoCarbonPayload, resolveDefaultNeoCarbonDay } from "@/utils/neoCarbonFeed";

export const dynamic = "force-dynamic";

export async function GET(request: NextRequest) {
  const denied = await requireApiSession(request);
  if (denied) return denied;

  const sp = request.nextUrl.searchParams;
  const rawDay = sp.get("day") || sp.get("date");
  if (rawDay && !/^\d{4}-\d{2}-\d{2}$/.test(rawDay)) {
    return NextResponse.json(
      { error: "Invalid day format (expected YYYY-MM-DD)" },
      { status: 400, headers: { "Cache-Control": "no-store" } },
    );
  }

  try {
    const day = rawDay || (await resolveDefaultNeoCarbonDay());
    const { payload, maxAgeSec, swrSec } = await getNeoCarbonPayload(day);
    return NextResponse.json(payload, {
      headers: { "Cache-Control": `private, max-age=${maxAgeSec}, stale-while-revalidate=${swrSec}` },
    });
  } catch (err) {
    return NextResponse.json(
      { error: err instanceof Error ? err.message : "Failed to load Neo Carbon feed" },
      { status: 500, headers: { "Cache-Control": "no-store" } },
    );
  }
}
