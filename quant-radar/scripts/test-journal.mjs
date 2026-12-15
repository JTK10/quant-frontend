import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

const root = path.resolve(import.meta.dirname, "..");

const lockRoute = fs.readFileSync(path.join(root, "app", "api", "journal", "lock", "route.ts"), "utf8");
assert.ok(lockRoute.includes("requireApiSession"), "/api/journal/lock must enforce session auth");
assert.ok(lockRoute.includes("verifyInvestPassword") && lockRoute.includes("INVEST_VAULT_COOKIE"), "/api/journal/lock must reuse Invest AI vault password & cookie");
assert.ok(lockRoute.includes("httpOnly: true"), "unlock cookie must be HttpOnly");

const journalRoute = fs.readFileSync(path.join(root, "app", "api", "journal", "route.ts"), "utf8");
assert.ok(journalRoute.includes("requireApiSession") && journalRoute.includes("isInvestVaultUnlocked"), "/api/journal must enforce both session auth and Invest AI vault lock");
assert.ok(journalRoute.includes("status: 423"), "/api/journal must return 423 when locked");
assert.ok(journalRoute.includes("private, no-store"), "/api/journal must use private, no-store");

const navSrc = fs.readFileSync(path.join(root, "components", "NavSidebar.tsx"), "utf8");
assert.ok(navSrc.includes('href: "/journal"'), "NavSidebar must include /journal link");

console.log("PASS: test-journal.mjs (shared Invest AI vault password, fail-closed 423, HttpOnly cookie, NavSidebar)");
