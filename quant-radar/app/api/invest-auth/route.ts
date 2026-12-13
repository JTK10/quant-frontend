import { NextRequest, NextResponse } from "next/server";
import { requireApiSession } from "@/utils/auth";
import { allowPasswordAttempt, resetPasswordAttempts } from "@/utils/authStore";
import {
  createInvestVaultToken,
  INVEST_VAULT_COOKIE,
  INVEST_VAULT_SECONDS,
  investVaultConfigured,
  verifyInvestPassword,
} from "@/utils/investVault";

export const dynamic = "force-dynamic";

const attempts = new Map<string, { count: number; reset: number }>();
const VAULT_ATTEMPTS_NS = "invest-vault-v1";

export async function POST(request: NextRequest) {
  const denied = await requireApiSession(request);
  if (denied) return denied;

  if (!investVaultConfigured()) {
    return NextResponse.json(
      { error: "Invest AI password is not configured yet (set INVEST_VAULT_PASSWORD_HASH in Vercel)." },
      { status: 503, headers: { "Cache-Control": "private, no-store" } },
    );
  }

  const now = Date.now();
  const ip = request.headers.get("x-forwarded-for")?.split(",")[0]?.trim() ?? "local";
  for (const [k, entry] of attempts) if (entry.reset <= now) attempts.delete(k);
  const prev = attempts.get(ip);
  if (prev && prev.count >= 5) {
    return NextResponse.json(
      { error: "Too many attempts. Try again in 15 minutes." },
      { status: 429, headers: { "Retry-After": "900", "Cache-Control": "private, no-store" } },
    );
  }
  if (attempts.size >= 10000 && !prev) {
    return NextResponse.json({ error: "Please try again later." }, { status: 429 });
  }
  attempts.set(ip, { count: (prev?.count ?? 0) + 1, reset: prev?.reset ?? now + 900_000 });

  try {
    if (!(await allowPasswordAttempt(ip, VAULT_ATTEMPTS_NS))) {
      return NextResponse.json(
        { error: "Too many attempts. Try again in 15 minutes." },
        { status: 429, headers: { "Retry-After": "900", "Cache-Control": "private, no-store" } },
      );
    }
  } catch {
    return NextResponse.json(
      { error: "Unlock service temporarily unavailable. Please try again." },
      { status: 503, headers: { "Cache-Control": "private, no-store" } },
    );
  }

  if (Number(request.headers.get("content-length") ?? 0) > 2048) {
    return NextResponse.json({ error: "Invalid request" }, { status: 413 });
  }

  let password = "";
  try {
    const raw = await request.text();
    if (raw.length > 2048) throw new Error();
    const body = JSON.parse(raw) as { password?: unknown };
    if (typeof body?.password !== "string") throw new Error();
    password = body.password;
  } catch {
    return NextResponse.json({ error: "Invalid request" }, { status: 400 });
  }

  if (!(await verifyInvestPassword(password))) {
    return NextResponse.json(
      { error: "Incorrect Invest AI password." },
      { status: 401, headers: { "Cache-Control": "private, no-store" } },
    );
  }

  try {
    await resetPasswordAttempts(ip, VAULT_ATTEMPTS_NS);
  } catch {
    // non-fatal after successful verification
  }
  attempts.delete(ip);

  const response = NextResponse.json(
    { ok: true, unlocked: true },
    { headers: { "Cache-Control": "private, no-store" } },
  );
  response.cookies.set(INVEST_VAULT_COOKIE, createInvestVaultToken(Date.now()), {
    httpOnly: true,
    secure: process.env.NODE_ENV === "production",
    sameSite: "lax",
    path: "/",
    maxAge: INVEST_VAULT_SECONDS,
  });
  return response;
}

export async function DELETE(request: NextRequest) {
  const denied = await requireApiSession(request);
  if (denied) return denied;

  const response = NextResponse.json(
    { ok: true, locked: true },
    { headers: { "Cache-Control": "private, no-store" } },
  );
  response.cookies.set(INVEST_VAULT_COOKIE, "", {
    httpOnly: true,
    secure: process.env.NODE_ENV === "production",
    sameSite: "lax",
    path: "/",
    maxAge: 0,
  });
  return response;
}
