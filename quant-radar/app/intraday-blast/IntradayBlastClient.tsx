"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useMemo, useState } from "react";
import { Flame, RefreshCw, Zap, Target, Shield, Radar, ArrowUpRight, ArrowDownRight } from "lucide-react";

export interface BlastSignal {
  sym: string;
  side: "BULL" | "BEAR";
  tier: "MORNING_BLAST" | "PURE_ORB_BOX" | "ORB_COIL";
  is_pure_orb: boolean;
  is_forming?: boolean;
  hm: string;
  line: string;
  oi_level: number;
  wall_oi?: number;
  opp_max_oi?: number;
  opp_ratio: number;
  room_pct: number;
  entry: number;
  ltp: number;
  t1_px: number;
  sl_px: number;
  orb_h: number;
  orb_l: number;
  coil_adr_pct: number;
  coil_pct: number;
  sleep_rvol: number;
  rvol: number;
  surge3: number;
  body: number;
  bar_ret_pct: number;
  turn_cr: number;
  run3_pct: number;
  mtm_pct: number;
  mfe_pct: number;
  mae_pct: number;
  status: string;
  elapsed_s?: number;
  raw_rvol?: number;
}

export interface OnDeckItem {
  sym: string;
  side: "BULL" | "BEAR";
  line: string;
  oi_level: number;
  ltp: number;
  dist_to_wall_pct: number;
  room_pct: number;
  opp_ratio: number;
  coil_adr_pct: number;
  coil_pct: number;
  sleep_rvol: number;
  orb_h: number;
  orb_l: number;
}

export interface IntradayBlastPayload {
  unavailable?: boolean;
  date: string;
  oi_date: string | null;
  cut: string | null;
  ts: number;
  summary: {
    confirmed_total: number;
    pure_orb_count: number;
    orb_coil_count: number;
    forming_count: number;
    on_deck_count: number;
    oi_syms: number;
  };
  confirmed: BlastSignal[];
  forming: BlastSignal[];
  on_deck: OnDeckItem[];
}

function fmtPx(n: number | undefined | null) {
  if (typeof n !== "number" || !Number.isFinite(n)) return "—";
  return `₹${n.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

function fmtPct(n: number | undefined | null) {
  if (typeof n !== "number" || !Number.isFinite(n)) return "—";
  return `${n >= 0 ? "+" : ""}${n.toFixed(2)}%`;
}

export default function IntradayBlastClient({
  initial,
  dateStr,
  isToday,
}: {
  initial: IntradayBlastPayload;
  dateStr: string;
  isToday: boolean;
}) {
  const router = useRouter();
  const [data, setData] = useState<IntradayBlastPayload>(initial);
  const [tierFilter, setTierFilter] = useState<"ALL" | "PURE" | "COIL">("ALL");
  const [sideFilter, setSideFilter] = useState<"ALL" | "BULL" | "BEAR">("ALL");
  const [refreshing, setRefreshing] = useState(false);

  useEffect(() => {
    setData(initial);
  }, [initial]);

  const refresh = useCallback(async () => {
    setRefreshing(true);
    try {
      const r = await fetch(`/api/intraday-blast?date=${encodeURIComponent(dateStr)}`, { cache: "no-store" });
      if (r.ok) {
        const j = await r.json();
        setData(j);
      }
    } finally {
      setRefreshing(false);
    }
  }, [dateStr]);

  useEffect(() => {
    if (!isToday) return;
    const id = setInterval(() => {
      if (document.visibilityState === "visible") refresh();
    }, 15_000);
    return () => clearInterval(id);
  }, [isToday, refresh]);

  const filteredConfirmed = useMemo(() => {
    return [...(data.confirmed || [])]
      .filter((s) => {
        if (tierFilter === "PURE" && !s.is_pure_orb) return false;
        if (tierFilter === "COIL" && s.is_pure_orb) return false;
        if (sideFilter !== "ALL" && s.side !== sideFilter) return false;
        return true;
      })
      .sort((a, b) => b.hm.localeCompare(a.hm) || (b.is_pure_orb ? 1 : 0) - (a.is_pure_orb ? 1 : 0));
  }, [data.confirmed, tierFilter, sideFilter]);

  return (
    <div style={{ padding: "20px 24px 48px", maxWidth: 1440, margin: "0 auto", color: "#e2e8f0" }}>
      {/* Header */}
      <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", justifyContent: "space-between", gap: 16, marginBottom: 18 }}>
        <div>
          <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
            <Flame size={22} color="#fb7185" />
            <h1 style={{ fontSize: 22, fontWeight: 700, margin: 0, letterSpacing: "-0.02em" }}>Intraday Blast</h1>
            <span style={{ fontSize: 11, fontWeight: 700, padding: "2px 8px", borderRadius: 999, background: "rgba(251,113,133,0.16)", color: "#fda4af", border: "1px solid rgba(251,113,133,0.35)" }}>
              09:25–14:30 IST · DYN-ADR COIL × ORB-BOX × OI TRAP
            </span>
          </div>
          <p style={{ margin: "6px 0 0", fontSize: 12, color: "#94a3b8" }}>
            30m Coil ≤ 30% ADR20 · Sleep RVOL ≤ 1.0× · OI Wall Trap ≥ 0.80× · Surge ≥ 3× · Body 0.30%–1.00% · Turn ≥ ₹4Cr
            {data.oi_date ? ` · OI Ref: ${data.oi_date}` : ""}
            {data.cut ? ` · Last Cut: ${data.cut} IST` : ""}
          </p>
        </div>

        <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
          <input
            type="date"
            value={dateStr}
            onChange={(e) => e.target.value && router.push(`/intraday-blast?date=${e.target.value}`)}
            style={{ background: "#0f172a", border: "1px solid #334155", color: "#e2e8f0", borderRadius: 8, padding: "6px 10px", fontSize: 12 }}
          />
          <button
            onClick={refresh}
            disabled={refreshing}
            style={{ display: "inline-flex", alignItems: "center", gap: 6, background: "#1e293b", border: "1px solid #334155", color: "#e2e8f0", borderRadius: 8, padding: "6px 12px", fontSize: 12, cursor: "pointer" }}
          >
            <RefreshCw size={13} className={refreshing ? "animate-spin" : ""} />
            Refresh
          </button>
        </div>
      </div>

      {/* KPI Strip */}
      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(180px, 1fr))", gap: 12, marginBottom: 20 }}>
        {[
          { label: "★ Morning / Pure ORB-Box (TG)", value: data.summary?.pure_orb_count ?? 0, accent: "#fbbf24", sub: "Tier 3 · PF 2.14–2.65" },
          { label: "ORB Coil Radar", value: data.summary?.orb_coil_count ?? 0, accent: "#38bdf8", sub: "Tier 2 · PF 1.42–1.61" },
          { label: "⚡ Forming Now", value: data.summary?.forming_count ?? 0, accent: "#fb7185", sub: "Live Intrabar Break" },
          { label: "Coiling On-Deck", value: data.summary?.on_deck_count ?? 0, accent: "#34d399", sub: "Inside ORB ≤ 1% to Wall" },
        ].map((k) => (
          <div key={k.label} style={{ background: "rgba(15,23,42,0.85)", border: "1px solid #1e293b", borderRadius: 12, padding: "12px 14px" }}>
            <div style={{ fontSize: 11, color: "#94a3b8", fontWeight: 600 }}>{k.label}</div>
            <div style={{ fontSize: 24, fontWeight: 700, color: k.accent, marginTop: 2 }}>{k.value}</div>
            <div style={{ fontSize: 11, color: "#64748b", marginTop: 2 }}>{k.sub}</div>
          </div>
        ))}
      </div>

      {/* Live Forming Banner */}
      {(data.forming || []).length > 0 && (
        <div style={{ marginBottom: 20, background: "rgba(251,113,133,0.08)", border: "1px solid rgba(251,113,133,0.35)", borderRadius: 12, padding: 14 }}>
          <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 10, fontSize: 13, fontWeight: 700, color: "#fda4af" }}>
            <Zap size={15} /> FORMING RIGHT NOW (INTRABAR BREAKOUT)
          </div>
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(260px, 1fr))", gap: 10 }}>
            {data.forming.map((f) => (
              <Link
                key={`f-${f.sym}-${f.line}-${f.side}`}
                href={`/charts?symbol=${encodeURIComponent(f.sym)}`}
                style={{ textDecoration: "none", color: "inherit", background: "#0f172a", border: "1px solid #334155", borderRadius: 10, padding: 12, display: "block" }}
              >
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                  <span style={{ fontWeight: 700, fontSize: 14 }}>{f.sym}</span>
                  <span style={{ fontSize: 10, fontWeight: 700, padding: "2px 6px", borderRadius: 6, background: f.is_pure_orb ? "rgba(251,191,36,0.18)" : "rgba(56,189,248,0.16)", color: f.is_pure_orb ? "#fbbf24" : "#38bdf8" }}>
                    {f.tier === "MORNING_BLAST" ? "★ MORNING BLAST" : f.is_pure_orb ? "★ PURE ORB-BOX" : "ORB COIL"}
                  </span>
                </div>
                <div style={{ fontSize: 12, marginTop: 6, color: f.side === "BULL" ? "#34d399" : "#fb7185", fontWeight: 600 }}>
                  {f.side} · Broke {f.line} {fmtPx(f.oi_level)} · LTP {fmtPx(f.ltp)}
                </div>
                <div style={{ fontSize: 11, color: "#94a3b8", marginTop: 4 }}>
                  OI Trap {f.opp_ratio.toFixed(2)}× · Coil {f.coil_adr_pct.toFixed(0)}% ADR · Proj RVOL {f.rvol.toFixed(1)}× · ₹{f.turn_cr.toFixed(1)}Cr
                </div>
              </Link>
            ))}
          </div>
        </div>
      )}

      {/* Filter Bar */}
      <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", justifyContent: "space-between", gap: 10, marginBottom: 12 }}>
        <div style={{ display: "flex", gap: 6 }}>
          {(["ALL", "PURE", "COIL"] as const).map((t) => (
            <button
              key={t}
              onClick={() => setTierFilter(t)}
              style={{
                padding: "5px 11px", borderRadius: 8, fontSize: 12, fontWeight: 600, cursor: "pointer",
                background: tierFilter === t ? "#fb7185" : "#0f172a",
                color: tierFilter === t ? "#0f172a" : "#cbd5e1",
                border: "1px solid #334155",
              }}
            >
              {t === "ALL" ? "All Tiers" : t === "PURE" ? "★ Morning / Pure ORB-Box" : "ORB Coil"}
            </button>
          ))}
        </div>
        <div style={{ display: "flex", gap: 6 }}>
          {(["ALL", "BULL", "BEAR"] as const).map((s) => (
            <button
              key={s}
              onClick={() => setSideFilter(s)}
              style={{
                padding: "5px 11px", borderRadius: 8, fontSize: 12, fontWeight: 600, cursor: "pointer",
                background: sideFilter === s ? "#334155" : "#0f172a",
                color: "#e2e8f0",
                border: "1px solid #334155",
              }}
            >
              {s}
            </button>
          ))}
        </div>
      </div>

      {/* Confirmed Signals Table */}
      <div style={{ background: "rgba(15,23,42,0.85)", border: "1px solid #1e293b", borderRadius: 12, overflowX: "auto", marginBottom: 24 }}>
        <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12 }}>
          <thead>
            <tr style={{ borderBottom: "1px solid #1e293b", color: "#94a3b8", textAlign: "left" }}>
              {["Time", "Symbol", "Tier", "Side", "OI Wall", "Trap", "Entry", "T1 (+1%)", "SL (-0.75%)", "Coil/ADR", "RVOL / Srg", "Turn", "MTM", "MFE / MAE", "Status"].map((h) => (
                <th key={h} style={{ padding: "10px 10px", fontWeight: 600, whiteSpace: "nowrap" }}>{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {filteredConfirmed.length === 0 ? (
              <tr>
                <td colSpan={15} style={{ padding: "28px 16px", textAlign: "center", color: "#64748b" }}>
                  No Intraday Blast signals yet for {dateStr}. Scanner runs live 09:25–14:30 IST.
                </td>
              </tr>
            ) : (
              filteredConfirmed.map((s) => (
                <tr key={`${s.hm}-${s.sym}-${s.line}-${s.side}`} style={{ borderBottom: "1px solid rgba(30,41,59,0.7)" }}>
                  <td style={{ padding: "9px 10px", fontFamily: "monospace", color: "#cbd5e1" }}>{s.hm}</td>
                  <td style={{ padding: "9px 10px", fontWeight: 700 }}>
                    <Link href={`/charts?symbol=${encodeURIComponent(s.sym)}`} style={{ color: "#f8fafc", textDecoration: "none" }}>
                      {s.sym}
                    </Link>
                  </td>
                  <td style={{ padding: "9px 10px" }}>
                    <span style={{
                      fontSize: 10, fontWeight: 700, padding: "2px 7px", borderRadius: 6, whiteSpace: "nowrap",
                      background: s.is_pure_orb ? "rgba(251,191,36,0.18)" : "rgba(56,189,248,0.14)",
                      color: s.is_pure_orb ? "#fbbf24" : "#38bdf8",
                      border: s.is_pure_orb ? "1px solid rgba(251,191,36,0.4)" : "1px solid rgba(56,189,248,0.3)",
                    }}>
                      {s.tier === "MORNING_BLAST" ? "★ MORNING BLAST" : s.is_pure_orb ? "★ PURE ORB-BOX" : "ORB COIL"}
                    </span>
                  </td>
                  <td style={{ padding: "9px 10px", fontWeight: 700, color: s.side === "BULL" ? "#34d399" : "#fb7185" }}>
                    <span style={{ display: "inline-flex", alignItems: "center", gap: 3 }}>
                      {s.side === "BULL" ? <ArrowUpRight size={13} /> : <ArrowDownRight size={13} />}
                      {s.side}
                    </span>
                  </td>
                  <td style={{ padding: "9px 10px", fontFamily: "monospace" }}>{s.line} {fmtPx(s.oi_level)}</td>
                  <td style={{ padding: "9px 10px", color: "#fbbf24", fontWeight: 600 }}>{s.opp_ratio.toFixed(2)}×</td>
                  <td style={{ padding: "9px 10px", fontFamily: "monospace" }}>{fmtPx(s.entry)}</td>
                  <td style={{ padding: "9px 10px", fontFamily: "monospace", color: "#34d399" }}>{fmtPx(s.t1_px)}</td>
                  <td style={{ padding: "9px 10px", fontFamily: "monospace", color: "#fb7185" }}>{fmtPx(s.sl_px)}</td>
                  <td style={{ padding: "9px 10px", color: "#a5f3fc" }}>{s.coil_adr_pct.toFixed(0)}%</td>
                  <td style={{ padding: "9px 10px", fontFamily: "monospace" }}>{s.rvol.toFixed(1)}× / {s.surge3.toFixed(1)}×</td>
                  <td style={{ padding: "9px 10px" }}>₹{s.turn_cr.toFixed(1)}Cr</td>
                  <td style={{ padding: "9px 10px", fontWeight: 700, color: s.mtm_pct >= 0 ? "#34d399" : "#fb7185" }}>{fmtPct(s.mtm_pct)}</td>
                  <td style={{ padding: "9px 10px", fontSize: 11, color: "#94a3b8" }}>
                    <span style={{ color: "#34d399" }}>{fmtPct(s.mfe_pct)}</span> / <span style={{ color: "#fb7185" }}>{fmtPct(s.mae_pct)}</span>
                  </td>
                  <td style={{ padding: "9px 10px" }}>
                    <span style={{
                      fontSize: 10, fontWeight: 700, padding: "2px 6px", borderRadius: 6,
                      background: s.status === "TARGET" ? "rgba(52,211,153,0.18)" : s.status === "STOPPED" ? "rgba(251,113,133,0.18)" : "rgba(148,163,184,0.16)",
                      color: s.status === "TARGET" ? "#34d399" : s.status === "STOPPED" ? "#fb7185" : "#cbd5e1",
                    }}>
                      {s.status}
                    </span>
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>

      {/* Coiling On-Deck Watchboard */}
      <div style={{ background: "rgba(15,23,42,0.85)", border: "1px solid #1e293b", borderRadius: 12, padding: 14 }}>
        <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 10, fontSize: 13, fontWeight: 700, color: "#34d399" }}>
          <Radar size={15} /> COILING ON-DECK (INSIDE ORB BOX · ≤ 1.0% FROM OI WALL)
        </div>
        {(data.on_deck || []).length === 0 ? (
          <div style={{ fontSize: 12, color: "#64748b", padding: "8px 0" }}>
            No stocks currently coiled inside their ORB box within 1.0% of a qualifying OI wall.
          </div>
        ) : (
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(230px, 1fr))", gap: 10 }}>
            {data.on_deck.map((d) => (
              <Link
                key={`deck-${d.sym}-${d.line}`}
                href={`/charts?symbol=${encodeURIComponent(d.sym)}`}
                style={{ textDecoration: "none", color: "inherit", background: "#020617", border: "1px solid #1e293b", borderRadius: 10, padding: 10, display: "block" }}
              >
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                  <span style={{ fontWeight: 700, fontSize: 13 }}>{d.sym}</span>
                  <span style={{ fontSize: 11, fontWeight: 700, color: d.side === "BULL" ? "#34d399" : "#fb7185" }}>
                    {d.side} → {d.line}
                  </span>
                </div>
                <div style={{ fontSize: 11, color: "#cbd5e1", marginTop: 4 }}>
                  LTP {fmtPx(d.ltp)} · Wall {fmtPx(d.oi_level)} ({d.dist_to_wall_pct.toFixed(2)}% away)
                </div>
                <div style={{ fontSize: 11, color: "#94a3b8", marginTop: 3 }}>
                  Coil {d.coil_adr_pct.toFixed(0)}% ADR · Sleep {d.sleep_rvol.toFixed(2)}× · Trap {d.opp_ratio.toFixed(2)}×
                </div>
              </Link>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
