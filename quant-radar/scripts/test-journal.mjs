import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

const root = path.resolve(import.meta.dirname, "..");

const lockUtil = fs.readFileSync(path.join(root, "utils", "journalLock.ts"), "utf8");
assert.ok(lockUtil.includes("JOURNAL_LOCK_PASSCODE"), "journalLock.ts must read JOURNAL_LOCK_PASSCODE");
assert.ok(lockUtil.includes("timingSafeEqual"), "journalLock.ts must use timingSafeEqual");
assert.ok(lockUtil.includes("createHmac"), "journalLock.ts must sign unlock cookie with HMAC");

const lockRoute = fs.readFileSync(path.join(root, "app", "api", "journal", "lock", "route.ts"), "utf8");
assert.ok(lockRoute.includes("requireApiSession"), "/api/journal/lock must enforce session auth");
assert.ok(lockRoute.includes("httpOnly: true") && lockRoute.includes('sameSite: "strict"'), "unlock cookie must be HttpOnly + SameSite=Strict");

const journalRoute = fs.readFileSync(path.join(root, "app", "api", "journal", "route.ts"), "utf8");
assert.ok(journalRoute.includes("requireApiSession") && journalRoute.includes("isJournalUnlocked"), "/api/journal must enforce both session auth and personal lock");
assert.ok(journalRoute.includes("status: 423"), "/api/journal must return 423 when locked");
assert.ok(journalRoute.includes("private, no-store"), "/api/journal must use private, no-store");

const navSrc = fs.readFileSync(path.join(root, "components", "NavSidebar.tsx"), "utf8");
assert.ok(navSrc.includes('href: "/journal"'), "NavSidebar must include /journal link");

console.log("PASS: test-journal.mjs (double-locked personal journal, fail-closed 423, HttpOnly Strict cookie, NavSidebar)");
