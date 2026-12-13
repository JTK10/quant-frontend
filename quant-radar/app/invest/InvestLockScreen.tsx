"use client";

import { useState, type FormEvent } from "react";
import { useRouter } from "next/navigation";
import { Eye, EyeOff, Lock, ShieldCheck } from "lucide-react";

export default function InvestLockScreen({ configured }: { configured: boolean }) {
  const router = useRouter();
  const [password, setPassword] = useState("");
  const [show, setShow] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const onSubmit = async (e: FormEvent) => {
    e.preventDefault();
    if (!password || busy) return;
    setBusy(true);
    setError(null);
    try {
      const r = await fetch("/api/invest-auth", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ password }),
      });
      const j = (await r.json().catch(() => ({}))) as { error?: string };
      if (!r.ok) {
        setError(j.error || `Unlock failed (HTTP ${r.status})`);
        return;
      }
      setPassword("");
      router.refresh();
    } catch {
      setError("Network error while unlocking Invest AI.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="mx-auto flex min-h-[75vh] max-w-md items-center justify-center p-4 text-slate-200">
      <div className="w-full rounded-2xl border border-slate-800 bg-[#0b1220] p-6 shadow-2xl">
        <div className="mb-4 flex items-center gap-3">
          <div className="flex h-11 w-11 items-center justify-center rounded-xl border border-cyan-800/70 bg-cyan-950/50 text-cyan-300">
            <Lock className="h-5 w-5" />
          </div>
          <div>
            <h1 className="text-base font-bold text-slate-50">Invest AI Vault Locked</h1>
            <p className="text-xs text-slate-400">
              Enter your Invest AI password to access portfolio, Kite CNC &amp; Direct MF controls.
            </p>
          </div>
        </div>

        {!configured && (
          <div className="mb-4 rounded-lg border border-amber-800/70 bg-amber-950/40 px-3 py-2 text-xs text-amber-200">
            Set <code>INVEST_VAULT_PASSWORD_HASH</code> in Vercel Environment Variables and redeploy to activate unlock.
          </div>
        )}

        {error && (
          <div className="mb-4 rounded-lg border border-rose-800 bg-rose-950/50 px-3 py-2 text-xs text-rose-200">
            {error}
          </div>
        )}

        <form onSubmit={onSubmit} className="space-y-3">
          <div className="relative">
            <input
              type={show ? "text" : "password"}
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder="Enter Invest AI password"
              autoComplete="current-password"
              autoFocus
              disabled={!configured || busy}
              className="w-full rounded-lg border border-slate-700 bg-slate-950 py-2.5 pl-3.5 pr-10 text-sm text-slate-100 placeholder:text-slate-500 focus:border-cyan-500 focus:outline-none disabled:opacity-50"
            />
            <button
              type="button"
              onClick={() => setShow((v) => !v)}
              tabIndex={-1}
              aria-label={show ? "Hide password" : "Show password"}
              className="absolute right-2.5 top-1/2 -translate-y-1/2 text-slate-400 hover:text-slate-200"
            >
              {show ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
            </button>
          </div>

          <button
            type="submit"
            disabled={!configured || busy || !password}
            className="inline-flex w-full items-center justify-center gap-2 rounded-lg bg-cyan-600 px-4 py-2.5 text-xs font-bold text-slate-950 hover:bg-cyan-500 disabled:opacity-40"
          >
            <ShieldCheck className="h-4 w-4" />
            {busy ? "Verifying..." : "Unlock Invest AI"}
          </button>
        </form>

        <p className="mt-4 text-center text-[11px] text-slate-500">
          Stays unlocked for 12 hours or until you click Lock.
        </p>
      </div>
    </div>
  );
}
