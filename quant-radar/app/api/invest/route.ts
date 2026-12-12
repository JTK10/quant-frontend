import { NextRequest, NextResponse } from "next/server";
import { requireApiSession } from "@/utils/auth";
import { getInvestSnapshotCached } from "@/utils/investFeed";

export const dynamic = "force-dynamic";

export async function GET(req: NextRequest) {
  const denied = await requireApiSession(req);
  if (denied) return denied;

  try {
    const data = await getInvestSnapshotCached();
    if (!data) {
      return NextResponse.json(
        { error: "No Invest AI snapshot published yet" },
        { status: 404, headers: { "Cache-Control": "no-store" } },
      );
    }
    return NextResponse.json(data, {
      headers: {
        "Cache-Control": "private, max-age=300, stale-while-revalidate=600",
        Vary: "Cookie",
      },
    });
  } catch (err) {
    return NextResponse.json(
      { error: err instanceof Error ? err.message : "Invest AI fetch failed" },
      { status: 502, headers: { "Cache-Control": "no-store" } },
    );
  }
}
