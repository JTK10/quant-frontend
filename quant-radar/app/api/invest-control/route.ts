import crypto from "node:crypto";
import { NextRequest, NextResponse } from "next/server";
import { requireInvestVaultSession } from "@/utils/investVault";
import { getTodayIstDate } from "@/utils/backend";
import { getSharedOrdsToken, invalidateSharedOrdsToken } from "@/utils/aurumFeed";

export const dynamic = "force-dynamic";

const ALLOWED_ACTIONS = new Set([
  "PAUSE_BOT",
  "RESUME_BOT",
  "SET_PAPER",
  "SKIP_SYMBOL",
  "CLOSE_POSITION",
  "KILL_ALL",
  "SET_KITE_REQUEST_TOKEN",
  "SET_CAPITAL_BUDGET",
  "SET_MF_BUDGET",
  "SET_INTRADAY_RESERVE",
  "TOGGLE_MF_AUTO",
  "TOGGLE_TREASURY",
]);

export async function POST(req: NextRequest) {
  const denied = await requireInvestVaultSession(req);
  if (denied) return denied;

  try {
    const body = await req.json();
    const action = String(body?.action ?? "").toUpperCase();
    if (!ALLOWED_ACTIONS.has(action)) {
      return NextResponse.json({ error: "Invalid Invest AI action" }, { status: 400, headers: { "Cache-Control": "no-store" } });
    }
    const symbol = body?.symbol ? String(body.symbol).toUpperCase().replace(/[^A-Z0-9&-]/g, "") : "";
    const requestToken = body?.request_token ? String(body.request_token).trim().slice(0, 512) : "";
    const amountRs = body?.amount_rs !== undefined ? Number(body.amount_rs) : undefined;
    if ((action === "CLOSE_POSITION" || action === "SKIP_SYMBOL") && !symbol) {
      return NextResponse.json({ error: `${action} requires symbol` }, { status: 400, headers: { "Cache-Control": "no-store" } });
    }
    if (action === "SET_KITE_REQUEST_TOKEN" && !requestToken) {
      return NextResponse.json({ error: "Paste Kite redirect URL or request_token" }, { status: 400, headers: { "Cache-Control": "no-store" } });
    }
    if (action === "SET_CAPITAL_BUDGET" && (!Number.isFinite(amountRs) || (amountRs ?? 0) < 20000 || (amountRs ?? 0) > 50000000)) {
      return NextResponse.json({ error: "Budget must be between ₹20,000 and ₹5,00,00,000" }, { status: 400, headers: { "Cache-Control": "no-store" } });
    }
    if (action === "SET_MF_BUDGET" && (!Number.isFinite(amountRs) || (amountRs ?? 0) < 25000 || (amountRs ?? 0) > 50000000)) {
      return NextResponse.json({ error: "MF budget must be between ₹25,000 and ₹5,00,00,000" }, { status: 400, headers: { "Cache-Control": "no-store" } });
    }
    if (action === "SET_INTRADAY_RESERVE" && (!Number.isFinite(amountRs) || (amountRs ?? -1) < 0 || (amountRs ?? 0) > 50000000)) {
      return NextResponse.json({ error: "Intraday reserve floor must be between ₹0 and ₹5,00,00,000" }, { status: 400, headers: { "Cache-Control": "no-store" } });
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

    const cmdId = `invcmd-${Date.now()}-${crypto.randomBytes(4).toString("hex")}`;
    const doc = {
      Doc_ID: crypto.createHash("sha1").update(cmdId).digest("hex").slice(0, 24),
      sig_date: todayIst,
      source: "invest_committee_cmd",
      cap: "INVEST_COMMITTEE_CMD",
      kind: "COMMAND",
      cmd_id: cmdId,
      action,
      symbol: symbol || undefined,
      request_token: requestToken || undefined,
      amount_rs: Number.isFinite(amountRs) ? amountRs : undefined,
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
      return NextResponse.json({ error: `ORDS command failed (${r.status})` }, { status: 502, headers: { "Cache-Control": "no-store" } });
    }
    return NextResponse.json({ ok: true, cmd_id: cmdId, action, symbol: symbol || null }, { headers: { "Cache-Control": "no-store" } });
  } catch (err) {
    return NextResponse.json(
      { error: err instanceof Error ? err.message : "Control command failed" },
      { status: 500, headers: { "Cache-Control": "no-store" } },
    );
  }
}
