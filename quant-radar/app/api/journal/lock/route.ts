import { NextRequest, NextResponse } from "next/server";
import { requireApiSession } from "@/utils/auth";
import {
  JOURNAL_LOCK_COOKIE,
  JOURNAL_LOCK_SECONDS,
  createJournalUnlockToken,
  isJournalUnlocked,
  journalLockConfigured,
  verifyJournalPasscode,
} from "@/utils/journalLock";

export const dynamic = "force-dynamic";
const noStore = { "Cache-Control": "private, no-store" };

export async function GET(req: NextRequest) {
  const denied = await requireApiSession(req);
  if (denied) return denied;
  const configured = journalLockConfigured();
  const unlocked = configured ? await isJournalUnlocked() : false;
  return NextResponse.json({ configured, unlocked }, { status: 200, headers: noStore });
}

export async function POST(req: NextRequest) {
  const denied = await requireApiSession(req);
  if (denied) return denied;
  if (!journalLockConfigured()) {
    return NextResponse.json(
      { error: "Personal journal lock not configured yet. Add JOURNAL_LOCK_PASSCODE in Vercel environment variables." },
      { status: 503, headers: noStore },
    );
  }
  try {
    const body = await req.json();
    const passcode = String(body?.passcode ?? "");
    if (!verifyJournalPasscode(passcode)) {
      await new Promise((r) => setTimeout(r, 400));
      return NextResponse.json({ error: "Incorrect personal passcode" }, { status: 403, headers: noStore });
    }
    const token = createJournalUnlockToken();
    const res = NextResponse.json({ ok: true, unlocked: true }, { status: 200, headers: noStore });
    res.cookies.set(JOURNAL_LOCK_COOKIE, token, {
      httpOnly: true,
      secure: process.env.NODE_ENV === "production",
      sameSite: "strict",
      path: "/",
      maxAge: JOURNAL_LOCK_SECONDS,
    });
    return res;
  } catch {
    return NextResponse.json({ error: "Invalid request" }, { status: 400, headers: noStore });
  }
}

export async function DELETE(req: NextRequest) {
  const denied = await requireApiSession(req);
  if (denied) return denied;
  const res = NextResponse.json({ ok: true, unlocked: false }, { status: 200, headers: noStore });
  res.cookies.set(JOURNAL_LOCK_COOKIE, "", {
    httpOnly: true,
    secure: process.env.NODE_ENV === "production",
    sameSite: "strict",
    path: "/",
    maxAge: 0,
  });
  return res;
}
