import crypto from "node:crypto";
import { NextRequest, NextResponse } from "next/server";
import { requireApiSession } from "@/utils/auth";
import { getTodayIstDate } from "@/utils/backend";
import { getSharedOrdsToken, invalidateSharedOrdsToken } from "@/utils/aurumFeed";

export const dynamic = "force-dynamic";

const ALLOWED_ACTIONS = new Set(["CLOSE_POSITION", "CLOSE_ALL", "PAUSE_BOT", "RESUME_BOT"]);

export async function POST(req: NextRequest) {
  const denied = await requireApiSession(req);
  if (denied) return denied;

  try {
    const body = await req.json();
    const action = String(body?.action ?? "").toUpperCase();
    if (!ALLOWED_ACTIONS.has(action)) {
      return NextResponse.json({ error: "Invalid H29 Swing action" }, { status: 400, headers: { "Cache-Control": "no-store" } });
    }
    const symbol = body?.symbol ? String(body.symbol).toUpperCase().replace(/[^A-Z0-9&-]/g, "") : "";
    if (action === "CLOSE_POSITION" && !symbol) {
      return NextResponse.json({ error: "CLOSE_POSITION requires symbol" }, { status: 400, headers: { "Cache-Control": "no-store" } });
    }

    const signalsUrl = process.env.PANTHER_SIGNALS_URL;
    if (!signalsUrl) {
      return NextResponse.json({ error: "ORDS endpoint not configured" }, { status: 503, headers: { "Cache-Control": "no-store" } });
    }

    const todayIst = getTodayIstDate().replace(/-/g, "");
    const hmSec = new Intl.DateTimeFormat("en-GB", {
      timeZone: "Asia/Kolkata",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
      hour12: false,
    }).format(new Date());

    const cmdId = `h29swcmd-${Date.now()}-${crypto.randomBytes(4).toString("hex")}`;
    const doc = {
      Doc_ID: crypto.createHash("sha1").update(cmdId).digest("hex").slice(0, 24),
      sig_date: todayIst,
      source: "h29_swing_cmd",
      cap: "H29_SWING_CMD",
      kind: "COMMAND",
      cmd_id: cmdId,
      action,
      symbol: symbol || undefined,
      ts: Math.round(Date.now() / 1000),
      time: hmSec,
    };

    let tok = await getSharedOrdsToken();
    let r = await fetch(signalsUrl, {
      method: "POST",
      headers: { Authorization: `Bearer ${tok}`, "Content-Type": "application/json" },
      body: JSON.stringify(doc),
      cache: "no-store",
      signal: AbortSignal.timeout(12000),
    });
    if (r.status === 401) {
      invalidateSharedOrdsToken();
      tok = await getSharedOrdsToken();
      r = await fetch(signalsUrl, {
        method: "POST",
        headers: { Authorization: `Bearer ${tok}`, "Content-Type": "application/json" },
        body: JSON.stringify(doc),
        cache: "no-store",
        signal: AbortSignal.timeout(12000),
      });
    }
    if (!r.ok) {
      return NextResponse.json({ error: `ORDS publish failed (${r.status})` }, { status: 502, headers: { "Cache-Control": "no-store" } });
    }

    return NextResponse.json(
      { ok: true, cmd_id: cmdId, action, symbol: symbol || null, time_ist: hmSec },
      { status: 200, headers: { "Cache-Control": "no-store" } },
    );
  } catch (err) {
    console.error("H29 Swing control error:", err);
    return NextResponse.json({ error: "Failed to dispatch H29 Swing command" }, { status: 500, headers: { "Cache-Control": "no-store" } });
  }
}
