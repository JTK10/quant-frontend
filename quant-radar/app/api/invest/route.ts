import { NextRequest, NextResponse } from "next/server";
import { requireInvestVaultSession } from "@/utils/investVault";
import { getInvestSnapshotCached } from "@/utils/investFeed";

export const dynamic = "force-dynamic";

export async function GET(req: NextRequest) {
  const denied = await requireInvestVaultSession(req);
  if (denied) return denied;

  const forceFresh = req.nextUrl.searchParams.get("fresh") === "1";

  try {
    const data = await getInvestSnapshotCached(forceFresh);
    if (!data) {
      return NextResponse.json(
        { error: "No Invest AI snapshot published yet" },
        { status: 404, headers: { "Cache-Control": "no-store" } },
      );
    }
    return NextResponse.json(data, {
      headers: {
        "Cache-Control": forceFresh
          ? "private, no-store"
          : "private, max-age=60, stale-while-revalidate=240",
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
