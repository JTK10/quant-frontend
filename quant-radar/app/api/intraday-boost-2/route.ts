import { NextRequest, NextResponse } from "next/server";
import { requireApiSession } from "@/utils/auth";
import { getIntradayBoost2Payload, resolveDefaultBoost2Day } from "@/utils/intradayBoost2Feed";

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

  const rawHm = sp.get("hm");
  if (rawHm && rawHm !== "all" && rawHm !== "live" && !/^\d{2}:\d{2}$/.test(rawHm)) {
    return NextResponse.json(
      { error: "Invalid hm format (expected HH:MM, live, or all)" },
      { status: 400, headers: { "Cache-Control": "no-store" } },
    );
  }

  try {
    const day = rawDay || (await resolveDefaultBoost2Day());
    const { payload, maxAgeSec, swrSec } = await getIntradayBoost2Payload(day);
    const cacheHeader = `private, max-age=${maxAgeSec}, stale-while-revalidate=${swrSec}`;

    // Single-cut query mode (?hm=10:00 or ?hm=live)
    if (rawHm && rawHm !== "all") {
      const isLiveReq = rawHm === "live" || (payload.live_cut !== null && rawHm === payload.live_cut && !payload.data[rawHm]);
      const hm = isLiveReq ? (payload.live_cut || payload.default_hm) : rawHm;
      const rows = isLiveReq
        ? (payload.forming_rows || payload.data[hm] || [])
        : (payload.data[hm] || (payload.live_cut === hm ? payload.forming_rows || [] : []));
      const forming = isLiveReq && Boolean(payload.forming_rows);
      const hindsight = !forming && Boolean(payload.hindsight_cuts[hm]);

      return NextResponse.json(
        {
          day: payload.day,
          hm,
          days: payload.days,
          hms: payload.hms,
          live_cut: payload.live_cut,
          forming,
          hindsight,
          count: rows.length,
          rows,
          ts: payload.ts,
          source: payload.source,
        },
        { headers: { "Cache-Control": cacheHeader } },
      );
    }

    // Full-day replay payload (default when ?hm is omitted or ?hm=all)
    return NextResponse.json(payload, { headers: { "Cache-Control": cacheHeader } });
  } catch {
    return NextResponse.json(
      { error: "Unable to load Intraday Boost 2 data" },
      { status: 502, headers: { "Cache-Control": "no-store" } },
    );
  }
}
