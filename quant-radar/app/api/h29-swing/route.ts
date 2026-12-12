import { NextRequest, NextResponse } from "next/server";
import { requireApiSession } from "@/utils/auth";
import { getH29SwingPayloadJson } from "@/utils/h29SwingFeed";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";
export const maxDuration = 20;

const noStore = { "Cache-Control": "private, no-store" };

export async function GET(req: NextRequest) {
  const denied = await requireApiSession(req);
  if (denied) return denied;

  const forceFresh = req.nextUrl.searchParams.get("fresh") === "1";
  try {
    const cached = await getH29SwingPayloadJson(forceFresh);
    if (!cached) {
      return NextResponse.json({ available: false, brand: "H29 SWING TRADE" }, { status: 200, headers: noStore });
    }
    return new NextResponse(cached, {
      status: 200,
      headers: {
        "Content-Type": "application/json",
        "Cache-Control": forceFresh ? "private, no-store" : "private, max-age=240, stale-while-revalidate=60",
      },
    });
  } catch (err) {
    console.error("H29 Swing GET error:", err);
    return NextResponse.json({ error: "H29 Swing Trade feed unavailable" }, { status: 503, headers: noStore });
  }
}
