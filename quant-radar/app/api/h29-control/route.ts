import crypto from "node:crypto";
import { NextRequest, NextResponse } from "next/server";
import { requireApiSession } from "@/utils/auth";
import { getTodayIstDate } from "@/utils/backend";

export const dynamic = "force-dynamic";

const ALLOWED_ACTIONS = new Set(["MANUAL_TRADE", "TAKE_PROFIT", "CLOSE_ALL", "KILL_BOT", "RESUME_BOT"]);

let tokCache = { token: null as string | null, exp: 0 };

async function getOrdsToken(): Promise<string> {
  if (tokCache.token && Date.now() < tokCache.exp) return tokCache.token;
  const clientId = process.env.PANTHER_CLIENT_ID;
  const clientSecret = process.env.PANTHER_CLIENT_SECRET;
  const tokenUrl = process.env.PANTHER_TOKEN_URL;
  if (!clientId || !clientSecret || !tokenUrl) {
    throw new Error("Missing ORDS OAuth credentials");
  }
  const basic = Buffer.from(`${clientId}:${clientSecret}`).toString("base64");
  const r = await fetch(tokenUrl, {
    method: "POST",
    headers: { Authorization: `Basic ${basic}`, "Content-Type": "application/x-www-form-urlencoded" },
    body: "grant_type=client_credentials",
    cache: "no-store",
    signal: AbortSignal.timeout(10000),
  });
  if (!r.ok) throw new Error(`ORDS OAuth failed: ${r.status}`);
  const j = await r.json();
  const token = String(j.access_token);
  tokCache = { token, exp: Date.now() + (Number(j.expires_in || 3600) - 60) * 1000 };
  return token;
}

export async function POST(req: NextRequest) {
  const denied = await requireApiSession(req);
  if (denied) return denied;

  try {
    const body = await req.json();
    const action = String(body?.action ?? "").toUpperCase();
    if (!ALLOWED_ACTIONS.has(action)) {
      return NextResponse.json({ error: "Invalid control action" }, { status: 400, headers: { "Cache-Control": "no-store" } });
    }

    const symbol = body?.symbol ? String(body.symbol).toUpperCase().replace(/[^A-Z0-9&-]/g, "") : "";
    const side = body?.side ? String(body.side).toUpperCase() : "";
    const signalId = body?.signal_id ? String(body.signal_id).slice(0, 80) : "";

    if (action === "MANUAL_TRADE" && (!symbol || (side !== "BULL" && side !== "BEAR"))) {
      return NextResponse.json({ error: "MANUAL_TRADE requires symbol and side (BULL or BEAR)" }, { status: 400, headers: { "Cache-Control": "no-store" } });
    }

    const clampNum = (v: unknown, lo: number, hi: number, fallback: number) => {
      const n = Number(v);
      return Number.isFinite(n) ? Math.max(lo, Math.min(hi, n)) : fallback;
    };
    const isManual = action === "MANUAL_TRADE";
    const realSim = isManual ? (body?.real_sim !== undefined ? Boolean(body.real_sim) : true) : undefined;
    const lotsMode = isManual ? (String(body?.lots_mode || "1_lot").toLowerCase() === "budget" ? "budget" : "1_lot") : undefined;
    const maxSpreadPct = isManual ? clampNum(body?.max_spread_pct, 0.5, 10.0, 2.5) : undefined;
    const disasterSlPct = isManual ? clampNum(body?.disaster_sl_pct, -60.0, -5.0, -28.0) : undefined;
    const optMaxLossPct = isManual ? clampNum(body?.opt_max_loss_pct, -50.0, -5.0, -25.0) : undefined;
    const profitLock = isManual ? (body?.profit_lock !== undefined ? Boolean(body.profit_lock) : true) : undefined;
    const strictLiquidity = isManual ? (body?.strict_liquidity !== undefined ? Boolean(body.strict_liquidity) : true) : undefined;

    const signalsUrl = process.env.PANTHER_SIGNALS_URL;
    if (!signalsUrl) {
      return NextResponse.json({ error: "ORDS endpoint not configured" }, { status: 503, headers: { "Cache-Control": "no-store" } });
    }

    const todayIst = getTodayIstDate().replace(/-/g, ""); // YYYYMMDD
    const now = new Date();
    const hmSec = new Intl.DateTimeFormat("en-GB", {
      timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false,
    }).format(now);

    const cmdId = `h29cmd-${Date.now()}-${crypto.randomBytes(4).toString("hex")}`;
    const doc = {
      Doc_ID: crypto.createHash("sha1").update(cmdId).digest("hex").slice(0, 24),
      sig_date: todayIst,
      source: "h29_control",
      cap: "H29_CONTROL",
      kind: "COMMAND",
      cmd_id: cmdId,
      action,
      symbol: symbol || undefined,
      side: side || undefined,
      signal_id: signalId || undefined,
      real_sim: realSim,
      lots_mode: lotsMode,
      max_spread_pct: maxSpreadPct,
      disaster_sl_pct: disasterSlPct,
      opt_max_loss_pct: optMaxLossPct,
      profit_lock: profitLock,
      strict_liquidity: strictLiquidity,
      ts: Math.round(Date.now() / 1000),
      time: hmSec,
    };

    const tok = await getOrdsToken();
    const r = await fetch(signalsUrl, {
      method: "POST",
      headers: { Authorization: `Bearer ${tok}`, "Content-Type": "application/json" },
      body: JSON.stringify(doc),
      cache: "no-store",
      signal: AbortSignal.timeout(12000),
    });
    if (r.status === 401) tokCache = { token: null, exp: 0 };
    if (!r.ok) {
      return NextResponse.json({ error: `ORDS publish failed (${r.status})` }, { status: 502, headers: { "Cache-Control": "no-store" } });
    }

    return NextResponse.json(
      { ok: true, cmd_id: cmdId, action, symbol: symbol || null, side: side || null, time_ist: hmSec },
      { status: 200, headers: { "Cache-Control": "no-store" } },
    );
  } catch (err) {
    console.error("H29 control error:", err);
    return NextResponse.json({ error: "Failed to dispatch H29 control command" }, { status: 500, headers: { "Cache-Control": "no-store" } });
  }
}
