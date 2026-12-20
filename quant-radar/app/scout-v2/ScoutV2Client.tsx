"use client";

import { useRouter } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { BarChart2, Check, ExternalLink, Plus, RefreshCw } from "lucide-react";
import { buildTradingChartsUrl } from "@/utils/backend";
import {
  addChartWatchlistSymbol,
  CHART_WATCHLIST_STORAGE_KEY,
  CHART_WATCHLIST_UPDATED_EVENT,
  readChartWatchlist,
} from "@/utils/chartWatchlist";
import { sessionPollingDelay } from "@/utils/sessionPolling";
import type { ScoutV2Payload, ScoutV2Signal } from "@/utils/scoutV2Feed";

const MO: Record<string, string> = {
  "01": "Jan", "02": "Feb", "03": "Mar", "04": "Apr", "05": "May", "06": "Jun",
  "07": "Jul", "08": "Aug", "09": "Sep", "10": "Oct", "11": "Nov", "12": "Dec",
};

function fmtDate(d: string) {
  return `${d.slice(-2)} ${MO[d.slice(5, 7)] || d.slice(5, 7)}`;
}

function fmtPx(v: number | null | undefined) {
  if (typeof v !== "number" || !Number.isFinite(v)) return "—";
  return `₹${v.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

function fmtPct(v: number | null | undefined) {
  if (typeof v !== "number" || !Number.isFinite(v)) return "—";
  return `${v >= 0 ? "+" : ""}${v.toFixed(2)}%`;
}

function buildRibbonPolygons(
  bars: ScoutV2Signal["bars"],
  x: (i: number) => number,
  y: (v: number) => number,
) {
  const polys: { points: string; bull: boolean }[] = [];
  if (bars.length === 0) return polys;
  let start = 0;
  let curBull = bars[0][4] >= bars[0][5];
  const flush = (s: number, e: number, bull: boolean) => {
    const lo = Math.max(0, s);
    const hi = Math.min(bars.length - 1, e);
    if (hi < lo) return;
    const top: string[] = [];
    const bot: string[] = [];
    for (let i = lo; i <= hi; i++) {
      top.push(`${x(i).toFixed(1)},${y(bars[i][6]).toFixed(1)}`);
      bot.push(`${x(i).toFixed(1)},${y(bars[i][7]).toFixed(1)}`);
    }
    if (lo === hi) {
      const px = x(lo);
      top.splice(0, 1, `${(px - 2).toFixed(1)},${y(bars[lo][6]).toFixed(1)}`, `${(px + 2).toFixed(1)},${y(bars[lo][6]).toFixed(1)}`);
      bot.splice(0, 1, `${(px - 2).toFixed(1)},${y(bars[lo][7]).toFixed(1)}`, `${(px + 2).toFixed(1)},${y(bars[lo][7]).toFixed(1)}`);
    }
    polys.push({ points: [...top, ...bot.reverse()].join(" "), bull });
  };
  for (let i = 1; i < bars.length; i++) {
    const b = bars[i][4] >= bars[i][5];
    if (b !== curBull) {
      flush(start, i, curBull);
      start = i;
      curBull = b;
    }
  }
  flush(start, bars.length - 1, curBull);
  return polys;
}

function ScoutChart({ r, showAfter }: { r: ScoutV2Signal; showAfter: boolean }) {
  const allBars = Array.isArray(r.bars) ? r.bars : [];
  if (!allBars.length) {
    return (
      <div style={{ height: 180, display: "flex", alignItems: "center", justifyContent: "center", background: "#0a121d", borderRadius: 7, color: "#64748b", fontSize: 12 }}>
        Awaiting 5m candle series…
      </div>
    );
  }
  const idxOf = (hm: string) => {
    const found = allBars.findIndex((b) => b[0] === hm);
    return found >= 0 ? found : -1;
  };
  const entryIdxRaw = idxOf(r.entry_bar);
  const confIdxRaw = idxOf(r.conf_bar);
  const endIdx = showAfter ? allBars.length : Math.max(1, (entryIdxRaw >= 0 ? entryIdxRaw : confIdxRaw >= 0 ? confIdxRaw : allBars.length - 1) + 1);
  const a = allBars.slice(0, endIdx);
  const bear = r.side === "BEAR";
  const k = Math.max(0, entryIdxRaw >= 0 ? Math.min(entryIdxRaw, a.length - 1) : confIdxRaw >= 0 ? Math.min(confIdxRaw, a.length - 1) : a.length - 1);
  const j = Math.max(0, idxOf(r.pb_bar));
  const ct = Math.max(0, confIdxRaw >= 0 ? Math.min(confIdxRaw, a.length - 1) : k);
  const bodyI = idxOf(r.body_bar);

  const yvals: number[] = [r.level, r.trigger, r.sl_px];
  for (const b of a) {
    yvals.push(b[2], b[3], b[6], b[7], b[8]);
  }
  const lo = Math.min(...yvals);
  const hi = Math.max(...yvals);
  const span = Math.max(1e-6, hi - lo);
  const y = (v: number) => 196 - (166 * (v - lo)) / span;
  const w = 475 / Math.max(1, a.length);
  const x = (i: number) => 12 + w * (i + 0.5);

  const ribbons = buildRibbonPolygons(a, x, y);
  const vwapPath = a.map((b, i) => `${i === 0 ? "M" : "L"}${x(i).toFixed(1)} ${y(b[8]).toFixed(1)}`).join(" ");
  const emaSegs: { d: string; bull: boolean }[] = [];
  for (let i = 1; i < a.length; i++) {
    emaSegs.push({
      d: `M${x(i - 1).toFixed(1)} ${y(a[i - 1][5]).toFixed(1)}L${x(i).toFixed(1)} ${y(a[i][5]).toFixed(1)}`,
      bull: a[i][4] >= a[i][5],
    });
  }
  const arrowY = y(r.entry) + (bear ? -7 : 7);
  const firstHm = a[0]?.[0] || "09:15";
  const lastHm = a[a.length - 1]?.[0] || r.entry_bar;

  return (
    <svg viewBox="0 0 578 225" style={{ width: "100%", background: "#0a121d", borderRadius: 7, margin: "10px 0" }}>
      <rect x={x(j) - w / 2} y={12} height={193} width={Math.max(w, (ct - j) * w)} fill="#234881" opacity={0.35} />
      {bodyI >= 0 && bodyI < a.length && (
        <rect x={x(bodyI) - w / 2} y={13} height={190} width={w} fill="#a078ff" opacity={0.27} />
      )}
      {r.waited_wick && (
        <rect x={x(ct) - w / 2} y={13} height={190} width={w} fill="#ff9f43" opacity={0.3} />
      )}
      {[32, 72, 112, 152, 192].map((p) => (
        <path key={p} d={`M8 ${p}H490`} stroke="#1b293d" />
      ))}
      {ribbons.map((poly, idx) => (
        <polygon key={idx} points={poly.points} fill={poly.bull ? "rgba(16,185,129,0.20)" : "rgba(239,68,68,0.20)"} />
      ))}
      {emaSegs.map((seg, idx) => (
        <path key={idx} d={seg.d} fill="none" stroke={seg.bull ? "#10b981" : "#ef4444"} strokeWidth={1.6} />
      ))}
      <path d={vwapPath} fill="none" stroke="#00e5ff" strokeWidth={1.6} opacity={0.95} />
      {a.map(([hm, o, h, l, c], i) => {
        const clr = c >= o ? "#3fd1a6" : "#fa647e";
        const bw = Math.min(w * 0.72, 22);
        return (
          <g key={hm}>
            <title>{`${hm}  O:${o} H:${h} L:${l} C:${c}`}</title>
            <path stroke={clr} d={`M${x(i)} ${y(h)}V${y(l)}`} />
            <rect x={x(i) - bw / 2} y={y(Math.max(o, c))} width={bw} height={Math.max(1, Math.abs(y(o) - y(c)))} fill={clr} />
          </g>
        );
      })}
      <path d={`M${x(k)} ${y(r.sl_px)}H491`} stroke="#ff6b81" strokeWidth={1.2} strokeDasharray="3 3">
        <title>{`SL 0.75%: ₹${r.sl_px.toFixed(2)}`}</title>
      </path>
      <path fill="#f1f7ff" transform={`translate(${x(k)} ${arrowY}) scale(1 ${bear ? 1 : -1})`} d="M0 0l-6 -9h12Z" />
      <path d={`M8 ${y(r.level)}H491`} stroke="#f5bc66" strokeDasharray="4 3" />
      <text x={496} y={y(r.level) + (bear ? -4 : 12)} fill="#f5bc66" fontFamily="Consolas, monospace" fontSize={11}>
        {r.level}
      </text>
      <path d={`M${x(j)} ${y(r.trigger)}H491`} stroke="#89c5ff" strokeDasharray="4 3" />
      <text x={496} y={y(r.trigger) + (bear ? 12 : -4)} fill="#89c5ff" fontFamily="Consolas, monospace" fontSize={11}>
        {r.trigger}
      </text>
      <text x={10} y={219} fill="#94aeca" fontSize={11}>{firstHm}</text>
      <text x={Math.max(70, x(k) - 20)} y={219} fill="#e9f2ff" fontSize={11}>{r.entry_bar}</text>
      <text x={456} y={219} fill="#94aeca" fontSize={11}>{lastHm}</text>
    </svg>
  );
}

const iconBtnStyle = {
  display: "inline-flex",
  alignItems: "center",
  justifyContent: "center",
  gap: 4,
  height: 26,
  padding: "0 8px",
  borderRadius: 6,
  background: "#172438",
  border: "1px solid #304259",
  color: "#cbd5e1",
  fontSize: 11,
  fontWeight: 600,
  textDecoration: "none",
  cursor: "pointer",
} as const;

export default function ScoutV2Client({
  initial,
  dateStr,
  isToday,
}: {
  initial: ScoutV2Payload;
  dateStr: string;
  isToday: boolean;
}) {
  const router = useRouter();
  // Reset state cleanly on date change; retain last successful same-date live snapshot on transient error.
  const [data, setData] = useState<ScoutV2Payload>(initial);
  const [side, setSide] = useState<"" | "BULL" | "BEAR">("");
  const [search, setSearch] = useState("");
  const [showAfter, setShowAfter] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [staleError, setStaleError] = useState<string | null>(initial.unavailable ? "Feed temporarily unavailable" : null);
  const [watchlist, setWatchlist] = useState<string[]>([]);
  const [notice, setNotice] = useState<string | null>(null);
  const inFlightRef = useRef<AbortController | null>(null);
  const lastFetchRef = useRef<number>(0);

  useEffect(() => {
    const sync = () => setWatchlist(readChartWatchlist());
    sync();
    const onStorage = (e: StorageEvent) => {
      if (e.key === CHART_WATCHLIST_STORAGE_KEY) sync();
    };
    window.addEventListener(CHART_WATCHLIST_UPDATED_EVENT, sync);
    window.addEventListener("storage", onStorage);
    return () => {
      window.removeEventListener(CHART_WATCHLIST_UPDATED_EVENT, sync);
      window.removeEventListener("storage", onStorage);
    };
  }, []);

  useEffect(() => {
    if (!notice) return;
    const id = setTimeout(() => setNotice(null), 2400);
    return () => clearTimeout(id);
  }, [notice]);

  useEffect(() => {
    setData(initial);
    setStaleError(initial.unavailable ? "Feed temporarily unavailable" : null);
    lastFetchRef.current = Date.now();
  }, [initial, dateStr]);

  const fetchSnapshot = useCallback(async (force = false) => {
    if (inFlightRef.current) return;
    if (!force && document.hidden) return;
    const ctrl = new AbortController();
    inFlightRef.current = ctrl;
    lastFetchRef.current = Date.now();
    setRefreshing(true);
    try {
      const r = await fetch(`/api/scout-v2?date=${encodeURIComponent(dateStr)}`, {
        cache: "default",
        signal: ctrl.signal,
      });
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      const next: ScoutV2Payload = await r.json();
      if (next && next.date === dateStr) {
        setData(next);
        setStaleError(null);
      }
    } catch (err) {
      if ((err as Error)?.name !== "AbortError") {
        setStaleError("Refresh failed — showing last same-date snapshot");
      }
    } finally {
      if (inFlightRef.current === ctrl) inFlightRef.current = null;
      setRefreshing(false);
    }
  }, [dateStr]);

  useEffect(() => {
    if (!isToday) return;
    let dead = false;
    let timer: ReturnType<typeof setTimeout> | null = null;

    const clearTimer = () => {
      if (timer !== null) {
        clearTimeout(timer);
        timer = null;
      }
    };

    const schedule = () => {
      clearTimer();
      if (dead || document.hidden) return;
      const delay = sessionPollingDelay(dateStr, 60_000);
      if (delay === null) return;
      timer = setTimeout(async () => {
        if (dead || document.hidden) return;
        await fetchSnapshot(false);
        schedule();
      }, delay);
    };

    const onVisibility = () => {
      if (document.hidden) {
        clearTimer();
        return;
      }
      const delay = sessionPollingDelay(dateStr, 60_000);
      if (delay !== null && Date.now() - lastFetchRef.current > 15_000) {
        void fetchSnapshot(false);
      }
      schedule();
    };

    document.addEventListener("visibilitychange", onVisibility);
    schedule();

    return () => {
      dead = true;
      clearTimer();
      document.removeEventListener("visibilitychange", onVisibility);
      if (inFlightRef.current) {
        inFlightRef.current.abort();
        inFlightRef.current = null;
      }
    };
  }, [isToday, dateStr, fetchSnapshot]);

  const list = useMemo(() => {
    const sigs = Array.isArray(data.signals) ? data.signals : [];
    const q = search.trim().toUpperCase();
    return [...sigs]
      .filter((r) => (!side || r.side === side) && (!q || r.sym.includes(q)))
      .sort((a, b) => b.entry_bar.localeCompare(a.entry_bar) || a.u_rank - b.u_rank);
  }, [data.signals, side, search]);

  const kpi = useMemo(() => {
    const n = list.length;
    const cost = 0.1;
    const nb = list.filter((r) => r.side === "BULL").length;
    const ns = list.filter((r) => r.side === "BEAR").length;
    const avgMfe = n ? list.reduce((a, r) => a + Number(r.mfe_pct || 0), 0) / n : 0;
    const avgMae = n ? list.reduce((a, r) => a + Number(r.mae_pct || 0), 0) / n : 0;
    const c1 = n ? (100 * list.filter((r) => r.clean1).length) / n : 0;
    const c2 = n ? (100 * list.filter((r) => r.clean2).length) / n : 0;
    const sumNet = list.reduce((a, r) => a + (Number(r.r_075 || 0) - cost), 0);
    return { n, nb, ns, avgMfe, avgMae, c1, c2, sumNet };
  }, [list]);

  return (
    <main style={{ padding: 22, maxWidth: 1680, margin: "0 auto", color: "#e8f0ff", fontVariantNumeric: "tabular-nums" }}>
      <header style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 12, flexWrap: "wrap" }}>
        <h1 style={{ fontSize: 22, margin: 0, fontWeight: 700 }}>
          <span style={{ color: "#82baff" }}>◈ SCOUT</span>
        </h1>
        <small style={{ color: "#a4b6ce", fontSize: 13 }}>
          10:00–11:30 IST &nbsp; / &nbsp; {data.cut ? `Last cut ${data.cut} IST` : "Standby"} &nbsp; / &nbsp; OI syms: {data.summary?.oi_syms ?? 0}
        </small>
      </header>

      <nav style={{ display: "flex", alignItems: "center", gap: 12, flexWrap: "wrap", padding: "14px 0", borderBottom: "1px solid #283850" }}>
        <input
          type="date"
          value={dateStr}
          onChange={(e) => e.target.value && router.push(`/scout-v2?date=${e.target.value}`)}
          style={{ background: "#172438", border: "1px solid #304259", padding: "7px 10px", borderRadius: 7, color: "#fff", cursor: "pointer" }}
        />
        <select
          value={side}
          onChange={(e) => setSide(e.target.value as "" | "BULL" | "BEAR")}
          style={{ background: "#172438", border: "1px solid #304259", padding: "8px 10px", borderRadius: 7, color: "#fff", cursor: "pointer" }}
        >
          <option value="">Both</option>
          <option value="BULL">BULL</option>
          <option value="BEAR">BEAR</option>
        </select>
        <input
          type="text"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          placeholder="Symbol"
          size={12}
          style={{ background: "#172438", border: "1px solid #304259", padding: "7px 10px", borderRadius: 7, color: "#fff" }}
        />
        <label style={{ color: "#a4b6ce", fontSize: 13, display: "inline-flex", alignItems: "center", gap: 6, cursor: "pointer" }}>
          <input type="checkbox" checked={showAfter} onChange={(e) => setShowAfter(e.target.checked)} />
          Through close
        </label>
        <button
          onClick={() => void fetchSnapshot(true)}
          disabled={refreshing}
          style={{ display: "inline-flex", alignItems: "center", gap: 6, background: "#172438", border: "1px solid #304259", padding: "7px 12px", borderRadius: 7, color: "#fff", cursor: "pointer", fontSize: 13 }}
        >
          <RefreshCw size={13} className={refreshing ? "animate-spin" : ""} />
          Refresh
        </button>
        {notice && (
          <span style={{ color: "#4be1b0", fontSize: 12, fontWeight: 600 }}>{notice}</span>
        )}
      </nav>

      {staleError && (
        <div style={{ marginTop: 10, padding: "8px 12px", borderRadius: 8, background: "rgba(245,158,11,0.14)", border: "1px solid rgba(245,158,11,0.4)", color: "#fcd34d", fontSize: 12 }}>
          {staleError}
        </div>
      )}

      <div style={{ display: "flex", gap: 16, flexWrap: "wrap", background: "#0d1624", border: "1px solid #233349", borderRadius: 10, padding: "10px 14px", margin: "10px 0", font: "13px Consolas, monospace" }}>
        <span><b>{kpi.n}</b> ({kpi.nb}B/{kpi.ns}S)</span>
        <span>MFE: <b style={{ color: "#4be1b0" }}>{kpi.avgMfe.toFixed(2)}%</b></span>
        <span>MAE: <b style={{ color: "#ff8597" }}>{kpi.avgMae.toFixed(2)}%</b></span>
        <span>Clean+1%: <b>{kpi.c1.toFixed(1)}%</b></span>
        <span>Clean+2%: <b>{kpi.c2.toFixed(1)}%</b></span>
        <span>Live Net: <b style={{ color: kpi.sumNet >= 0 ? "#4be1b0" : "#ff8597" }}>{fmtPct(kpi.sumNet)}</b></span>
      </div>

      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(min(100%, 465px), 1fr))", gap: 12, marginTop: 15 }}>
        {list.length === 0 ? (
          <div style={{ background: "#101a29", border: "1px solid #27384d", borderRadius: 12, padding: 24, color: "#94aeca", fontSize: 14 }}>
            {data.cut ? `No Scout setups triggered on ${fmtDate(dateStr)} as of ${data.cut} IST.` : `No Scout snapshot recorded for ${fmtDate(dateStr)} yet. Signals scan 10:00–11:30 IST.`}
          </div>
        ) : (
          list.map((r) => {
            const bull = r.side === "BULL";
            const watched = watchlist.includes(r.sym);
            const oiTxt = bull
              ? `CE Runway +${(r.next_wall_dist ?? 0).toFixed(2)}% (${(r.nw_mult ?? 0).toFixed(2)}×)${r.wall_st ? ` · #1 CE ₹${r.wall_st}` : ""}`
              : `CE/PE +${(r.dir_pcr_shift ?? 0).toFixed(0)}%${r.wall_st ? ` · #1 PE ₹${r.wall_st}` : ""}`;
            const statusColor = r.status === "SL_HIT" ? "#ff8597" : r.status === "T2_HIT" || r.status === "T1_HIT" ? "#4be1b0" : "#82baff";
            return (
              <article key={r.id} style={{ background: "#101a29", border: "1px solid #27384d", borderRadius: 12, padding: 16, minWidth: 0 }}>
                <header style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
                  <strong style={{ fontSize: 17 }}>
                    <a
                      href={`/charts?${new URLSearchParams({ symbol: r.sym, date: r.date })}`}
                      target="_blank"
                      rel="noopener noreferrer"
                      style={{ color: "#e8f0ff", textDecoration: "none" }}
                      title={`Open ${r.sym} in Charts`}
                    >
                      {r.sym}
                    </a>{" "}
                    <span style={{ color: bull ? "#4be1b0" : "#ff8597" }}>{r.side}</span>
                  </strong>
                  <div style={{ display: "inline-flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                    <mark style={{ background: "#213550", color: "#b5d6ff", borderRadius: 5, padding: "4px 7px", fontSize: 12 }}>
                      #{r.u_rank} · R.FAC {Number(r.u_rfac).toFixed(2)}
                    </mark>
                    <button
                      type="button"
                      disabled={watched}
                      onClick={() => {
                        setWatchlist(addChartWatchlistSymbol(r.sym));
                        setNotice(`${r.sym} added to Charts watchlist`);
                      }}
                      title={watched ? "Already in Charts watchlist" : "Add to Charts watchlist"}
                      aria-label={`Add ${r.sym} to Charts watchlist`}
                      style={{ ...iconBtnStyle, color: watched ? "#4be1b0" : "#cbd5e1", cursor: watched ? "default" : "pointer" }}
                    >
                      {watched ? <Check size={12} /> : <Plus size={12} />}
                    </button>
                    <a
                      href={`/charts?${new URLSearchParams({ symbol: r.sym, date: r.date })}`}
                      target="_blank"
                      rel="noopener noreferrer"
                      title="Open in Charts"
                      aria-label={`Open ${r.sym} in Charts`}
                      style={iconBtnStyle}
                    >
                      <BarChart2 size={12} />
                    </a>
                    <a
                      href={buildTradingChartsUrl(r.sym, r.sym)}
                      target="_blank"
                      rel="noopener noreferrer"
                      title="Open in TradingCharts"
                      aria-label={`Open ${r.sym} in TradingCharts`}
                      style={{ ...iconBtnStyle, color: "#38bdf8" }}
                    >
                      TC
                      <ExternalLink size={11} />
                    </a>
                  </div>
                  <b style={{ color: "#82baff", fontSize: 13 }}>{fmtDate(r.date)} · {r.entry_bar}</b>
                </header>
                <p style={{ color: "#a4b6ce", fontSize: 12, margin: "8px 0 0" }}>
                  {bull ? "PDH" : "PDL"} {fmtPx(r.level)} · Break {r.body_bar} · PB {r.pb_bar} · Confirm {r.conf_bar}{r.waited_wick ? " (Wick)" : ""}
                  {" · "}
                  <span style={{ color: "#6fe7ff" }}>{oiTxt}</span>
                </p>
                <ScoutChart r={r} showAfter={showAfter} />
                <footer style={{ display: "flex", alignItems: "center", justifyContent: "space-between", font: "13px Consolas, monospace", color: "#cbd5e1" }}>
                  <b>Trigger {fmtPx(r.trigger)}</b>
                  <span>Entry {fmtPx(r.entry)}</span>
                  <span style={{ color: statusColor }}>{r.status}</span>
                </footer>
                <p style={{ margin: "8px 0 0", fontSize: 13, fontFamily: "Consolas, monospace" }}>
                  <span style={{ color: "#4be1b0" }}>MFE {r.mfe_pct.toFixed(2)}%</span>
                  {"  "}
                  <span style={{ color: "#ff8597" }}>MAE {r.mae_pct.toFixed(2)}%</span>
                  {"  "}
                  <span style={{ color: r.mtm_pct >= 0 ? "#4be1b0" : "#ff8597" }}>LTP {fmtPct(r.mtm_pct)}</span>
                  {" | "}
                  <span style={{ color: r.r_075 >= 0 ? "#4be1b0" : "#ff8597" }}>SL0.75%: {fmtPct(r.r_075)}</span>
                </p>
              </article>
            );
          })
        )}
      </div>
    </main>
  );
}
