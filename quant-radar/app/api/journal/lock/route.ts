import { NextRequest, NextResponse } from "next/server";
import { requireApiSession } from "@/utils/auth";
import {
  INVEST_VAULT_COOKIE,
  INVEST_VAULT_SECONDS,
  createInvestVaultToken,
  investVaultConfigured,
  isInvestVaultUnlocked,
  verifyInvestPassword,
} from "@/utils/investVault";

export const dynamic = "force-dynamic";
const noStore = { "Cache-Control": "private, no-store" };

export async function GET(req: NextRequest) {
  const denied = await requireApiSession(req);
  if (denied) return denied;
  const configured = investVaultConfigured();
  const unlocked = configured ? await isInvestVaultUnlocked() : false;
  return NextResponse.json({ configured, unlocked }, { status: 200, headers: noStore });
}

export async function POST(req: NextRequest) {
  const denied = await requireApiSession(req);
  if (denied) return denied;
  if (!investVaultConfigured()) {
    return NextResponse.json(
      { error: "Vault password is not configured. Set INVEST_VAULT_PASSWORD_HASH in Vercel." },
      { status: 503, headers: noStore },
    );
  }
  try {
    const body = await req.json();
    const passcode = String(body?.passcode ?? body?.password ?? "");
    if (!(await verifyInvestPassword(passcode))) {
      await new Promise((r) => setTimeout(r, 400));
      return NextResponse.json({ error: "Incorrect personal vault password" }, { status: 403, headers: noStore });
    }
    const token = createInvestVaultToken();
    const res = NextResponse.json({ ok: true, unlocked: true }, { status: 200, headers: noStore });
    res.cookies.set(INVEST_VAULT_COOKIE, token, {
      httpOnly: true,
      secure: process.env.NODE_ENV === "production",
      sameSite: "lax",
      path: "/",
      maxAge: INVEST_VAULT_SECONDS,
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
  res.cookies.set(INVEST_VAULT_COOKIE, "", {
    httpOnly: true,
    secure: process.env.NODE_ENV === "production",
    sameSite: "lax",
    path: "/",
    maxAge: 0,
  });
  return res;
}
