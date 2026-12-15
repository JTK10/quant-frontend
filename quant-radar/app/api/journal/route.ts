import crypto from "node:crypto";
import { gunzipSync } from "node:zlib";
import { NextRequest, NextResponse } from "next/server";
import { requireApiSession } from "@/utils/auth";
import { getTodayIstDate } from "@/utils/backend";
import { getSharedOrdsToken, invalidateSharedOrdsToken } from "@/utils/aurumFeed";
import { investVaultConfigured, isInvestVaultUnlocked } from "@/utils/investVault";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";
export const maxDuration = 20;

const MAX_BYTES = 1024 * 1024;
const noStore = { "Cache-Control": "private, no-store" };
const ALLOWED_ACTIONS = new Set(["ADD_TRADE", "DELETE_TRADE", "ADD_NOTE", "DELETE_NOTE", "REFRESH_BRIEF"]);

function istDateShift(daysBack: number): string {
  const d = new Date(Date.now() - daysBack * 86400_000);
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Kolkata",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).formatToParts(d);
  const y = parts.find((p) => p.type === "year")?.value ?? "2026";
  const m = parts.find((p) => p.type === "month")?.value ?? "01";
  const day = parts.find((p) => p.type === "day")?.value ?? "01";
  return `${y}${m}${day}`;
}

async function fetchLatestJournalSnapshot(): Promise<Record<string, unknown> | null> {
  const endpoint = process.env.PANTHER_SIGNALS_URL;
  if (!endpoint) throw new Error("ORDS endpoint unavailable");

  let token = await getSharedOrdsToken();
  let retriedAuth = false;

  // Walk back up to 14 days so journal always loads even after holidays/weekends
  for (let back = 0; back < 14; back++) {
    const sigDate = istDateShift(back);
    const url = new URL(endpoint);
    url.searchParams.set("src", "rk_journal");
    url.searchParams.set("sig_date", sigDate);

    const res = await fetch(url, {
      headers: { Authorization: `Bearer ${token}` },
      cache: "no-store",
      signal: AbortSignal.timeout(8000),
      redirect: "error",
    });
    if (res.status === 401 && !retriedAuth) {
      invalidateSharedOrdsToken();
      token = await getSharedOrdsToken();
      retriedAuth = true;
      back -= 1;
      continue;
    }
    if (res.status === 401) invalidateSharedOrdsToken();
    if (!res.ok || !res.body) continue;

    const reader = res.body.getReader();
    const chunks: Uint8Array[] = [];
    let bytes = 0;
    try {
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        bytes += value.byteLength;
        if (bytes > MAX_BYTES) throw new Error("Journal snapshot too large");
        chunks.push(value);
      }
    } finally {
      await reader.cancel().catch(() => {});
      reader.releaseLock();
    }

    const body = JSON.parse(Buffer.concat(chunks).toString("utf8"));
    const items = Array.isArray(body?.items) ? body.items : [];
    if (!items.length) continue;

    const docs = items
      .map((item: { doc?: unknown }) => (typeof item?.doc === "string" ? JSON.parse(item.doc) : item?.doc ?? item))
      .filter((d: Record<string, unknown>) => d && d.source === "rk_journal" && d.kind === "SNAPSHOT")
      .sort((a: Record<string, unknown>, b: Record<string, unknown>) => Number(b.ts ?? 0) - Number(a.ts ?? 0));

    if (!docs.length) continue;
    const latest = docs[0];
    if (latest.encoding === "gzip+base64" && typeof latest.payload === "string") {
      const raw = gunzipSync(Buffer.from(latest.payload, "base64"), { maxOutputLength: 2 * 1024 * 1024 }).toString("utf8");
      return JSON.parse(raw);
    }
    return latest;
  }
  return null;
}

export async function GET(req: NextRequest) {
  const denied = await requireApiSession(req);
  if (denied) return denied;

  const configured = investVaultConfigured();
  if (!configured || !(await isInvestVaultUnlocked())) {
    return NextResponse.json({ locked: true, configured }, { status: 423, headers: noStore });
  }

  try {
    const snap = await fetchLatestJournalSnapshot();
    if (!snap) {
      return NextResponse.json({ locked: false, available: false }, { status: 200, headers: noStore });
    }
    return NextResponse.json({ locked: false, available: true, ...snap }, { status: 200, headers: noStore });
  } catch (err) {
    console.error("Journal GET error:", err);
    return NextResponse.json({ error: "Failed to load journal snapshot" }, { status: 502, headers: noStore });
  }
}

export async function POST(req: NextRequest) {
  const denied = await requireApiSession(req);
  if (denied) return denied;

  if (!investVaultConfigured() || !(await isInvestVaultUnlocked())) {
    return NextResponse.json({ error: "Journal is locked" }, { status: 423, headers: noStore });
  }

  try {
    const body = await req.json();
    const action = String(body?.action ?? "").toUpperCase();
    if (!ALLOWED_ACTIONS.has(action)) {
      return NextResponse.json({ error: "Invalid journal action" }, { status: 400, headers: noStore });
    }

    const signalsUrl = process.env.PANTHER_SIGNALS_URL;
    if (!signalsUrl) {
      return NextResponse.json({ error: "ORDS endpoint not configured" }, { status: 503, headers: noStore });
    }

    const todayIst = getTodayIstDate().replace(/-/g, "");
    const hmSec = new Intl.DateTimeFormat("en-GB", {
      timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false,
    }).format(new Date());

    const cmdId = `rkjcmd-${Date.now()}-${crypto.randomBytes(4).toString("hex")}`;
    const doc: Record<string, unknown> = {
      Doc_ID: crypto.createHash("sha1").update(cmdId).digest("hex").slice(0, 24),
      sig_date: todayIst,
      source: "rk_journal_cmd",
      cap: "RK_JOURNAL_CMD",
      kind: "COMMAND",
      cmd_id: cmdId,
      action,
      ts: Math.round(Date.now() / 1000),
      time: hmSec,
    };

    if (action === "ADD_TRADE") {
      const t = body?.trade || {};
      const symbol = String(t.symbol || "").toUpperCase().replace(/[^A-Z0-9&-]/g, "").slice(0, 24);
      if (!symbol) return NextResponse.json({ error: "Symbol is required" }, { status: 400, headers: noStore });
      doc.trade = {
        trade_date: String(t.trade_date || getTodayIstDate()).slice(0, 10),
        symbol,
        segment: String(t.segment || "FNO").toUpperCase().slice(0, 12),
        side: String(t.side || "BULL").toUpperCase() === "BEAR" ? "BEAR" : "BULL",
        instrument: String(t.instrument || symbol).slice(0, 64),
        qty: Number(t.qty) || 0,
        entry_px: Number(t.entry_px) || 0,
        exit_px: Number(t.exit_px) || 0,
        charges: Number(t.charges) || 0,
        net_pnl: Number(t.net_pnl) || 0,
        setup_tag: String(t.setup_tag || "MANUAL").toUpperCase().slice(0, 24),
        emotion_tag: String(t.emotion_tag || "").slice(0, 32),
        mistake_tag: String(t.mistake_tag || "").slice(0, 48),
        notes: String(t.notes || "").slice(0, 800),
      };
    } else if (action === "DELETE_TRADE") {
      const tid = Number(body?.trade_id);
      if (!Number.isInteger(tid) || tid <= 0) return NextResponse.json({ error: "Valid trade_id required" }, { status: 400, headers: noStore });
      doc.trade_id = tid;
    } else if (action === "ADD_NOTE") {
      const content = String(body?.content || "").trim();
      if (!content) return NextResponse.json({ error: "Note content is required" }, { status: 400, headers: noStore });
      doc.note_date = String(body?.note_date || getTodayIstDate()).slice(0, 10);
      doc.title = String(body?.title || "").slice(0, 120);
      doc.mood = String(body?.mood || "").slice(0, 32);
      doc.lessons = String(body?.lessons || "").slice(0, 500);
      doc.content = content.slice(0, 2000);
    } else if (action === "DELETE_NOTE") {
      const nid = Number(body?.note_id);
      if (!Number.isInteger(nid) || nid <= 0) return NextResponse.json({ error: "Valid note_id required" }, { status: 400, headers: noStore });
      doc.note_id = nid;
    }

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
      return NextResponse.json({ error: `ORDS publish failed (${r.status})` }, { status: 502, headers: noStore });
    }
    return NextResponse.json({ ok: true, cmd_id: cmdId, action, time_ist: hmSec }, { status: 200, headers: noStore });
  } catch (err) {
    console.error("Journal POST error:", err);
    return NextResponse.json({ error: "Failed to save journal entry" }, { status: 500, headers: noStore });
  }
}
