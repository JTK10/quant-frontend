import { createHash, createHmac, randomBytes, timingSafeEqual } from "node:crypto";
import { cookies } from "next/headers";

export const JOURNAL_LOCK_COOKIE = "rk_journal_unlock";
export const JOURNAL_LOCK_SECONDS = 12 * 60 * 60; // 12 hours

function secretKey(): string {
  return process.env.AUTH_SESSION_SECRET || "";
}

function configuredPasscode(): string {
  return (process.env.JOURNAL_LOCK_PASSCODE || "").trim();
}

export function journalLockConfigured(): boolean {
  return configuredPasscode().length >= 4 && secretKey().length >= 32;
}

function passFingerprint(pass: string): string {
  return createHash("sha256").update(`rk-journal-lock-v1|${pass}`).digest("hex");
}

function signToken(payload: string, fp: string): string {
  return createHmac("sha256", secretKey()).update(`${fp}|${payload}`).digest("base64url");
}

export function verifyJournalPasscode(input: string): boolean {
  const expected = configuredPasscode();
  if (expected.length < 4 || !input || input.length > 128) return false;
  const a = createHash("sha256").update(input.trim()).digest();
  const b = createHash("sha256").update(expected).digest();
  return timingSafeEqual(a, b);
}

export function createJournalUnlockToken(now = Date.now()): string {
  const pass = configuredPasscode();
  if (!journalLockConfigured()) throw new Error("Journal lock passcode is not configured");
  const payload = `${Math.floor(now / 1000) + JOURNAL_LOCK_SECONDS}.${randomBytes(16).toString("hex")}`;
  return `${payload}.${signToken(payload, passFingerprint(pass))}`;
}

export function validJournalUnlockToken(token: string | undefined, now = Date.now()): boolean {
  if (!token || token.length > 200 || !journalLockConfigured()) return false;
  const parts = token.split(".");
  if (parts.length !== 3 || !/^\d+$/.test(parts[0]) || !/^[a-f0-9]{32}$/.test(parts[1])) return false;
  const expiry = Number(parts[0]);
  const cur = Math.floor(now / 1000);
  if (!Number.isSafeInteger(expiry) || expiry <= cur || expiry > cur + JOURNAL_LOCK_SECONDS) return false;
  const expected = Buffer.from(signToken(`${parts[0]}.${parts[1]}`, passFingerprint(configuredPasscode())));
  const actual = Buffer.from(parts[2]);
  return expected.length === actual.length && timingSafeEqual(expected, actual);
}

export async function isJournalUnlocked(): Promise<boolean> {
  const token = (await cookies()).get(JOURNAL_LOCK_COOKIE)?.value;
  return validJournalUnlockToken(token);
}
