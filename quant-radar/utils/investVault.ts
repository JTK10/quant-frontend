import { createHmac, randomBytes, timingSafeEqual } from "node:crypto";
import { cookies } from "next/headers";
import { NextResponse } from "next/server";
import { requireApiSession, verifyPassword } from "./auth";
import { passwordHashValid } from "./authStore";

export const INVEST_VAULT_COOKIE = "quant_invest_vault";
export const INVEST_VAULT_SECONDS = 12 * 60 * 60; // 12 hours (plus 1-click Lock button)

export function investVaultHash(): string | null {
  const raw = process.env.INVEST_VAULT_PASSWORD_HASH?.trim().replace(/^["']|["']$/g, "").trim().toLowerCase();
  return passwordHashValid(raw) ? raw : null;
}

export function investVaultConfigured(): boolean {
  return (process.env.AUTH_SESSION_SECRET?.length ?? 0) >= 32 && investVaultHash() !== null;
}

export async function verifyInvestPassword(password: string): Promise<boolean> {
  const h = investVaultHash();
  if (!h) return false;
  return verifyPassword(password, h);
}

function signVault(payload: string, hash: string): string {
  return createHmac("sha256", process.env.AUTH_SESSION_SECRET!)
    .update(`invest-vault|${hash}|${payload}`)
    .digest("base64url");
}

export function createInvestVaultToken(now = Date.now()): string {
  const hash = investVaultHash();
  if (!hash || (process.env.AUTH_SESSION_SECRET?.length ?? 0) < 32) {
    throw new Error("Invest AI vault password is not configured");
  }
  const payload = `${Math.floor(now / 1000) + INVEST_VAULT_SECONDS}.${randomBytes(16).toString("hex")}`;
  return `${payload}.${signVault(payload, hash)}`;
}

export function validInvestVault(token: string | undefined, now = Date.now()): boolean {
  const hash = investVaultHash();
  if (!token || token.length > 200 || !hash || (process.env.AUTH_SESSION_SECRET?.length ?? 0) < 32) {
    return false;
  }
  const parts = token.split(".");
  if (parts.length !== 3 || !/^\d+$/.test(parts[0]) || !/^[a-f0-9]{32}$/.test(parts[1])) {
    return false;
  }
  const expiry = Number(parts[0]);
  const current = Math.floor(now / 1000);
  if (!Number.isSafeInteger(expiry) || expiry <= current || expiry > current + INVEST_VAULT_SECONDS) {
    return false;
  }
  const expected = Buffer.from(signVault(`${parts[0]}.${parts[1]}`, hash));
  const actual = Buffer.from(parts[2]);
  return expected.length === actual.length && timingSafeEqual(expected, actual);
}

export async function isInvestVaultUnlocked(): Promise<boolean> {
  return validInvestVault((await cookies()).get(INVEST_VAULT_COOKIE)?.value);
}

export async function requireInvestVaultSession(request: Request): Promise<NextResponse | null> {
  const denied = await requireApiSession(request);
  if (denied) return denied;
  if (!(await isInvestVaultUnlocked())) {
    return NextResponse.json(
      { error: "Invest AI is locked. Enter the Invest AI password to unlock.", locked: true },
      { status: 403, headers: { "Cache-Control": "private, no-store" } },
    );
  }
  return null;
}
