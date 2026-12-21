"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Download, Pause, Play, RefreshCw, Zap } from "lucide-react";
import { buildTradingChartsUrl } from "@/utils/backend";
import {
  addChartWatchlistSymbol,
  CHART_WATCHLIST_STORAGE_KEY,
  CHART_WATCHLIST_UPDATED_EVENT,
  readChartWatchlist,
} from "@/utils/chartWatchlist";
import { sessionPollingDelay } from "@/utils/sessionPolling";
import type { Boost2DayPayload, Boost2RowTuple } from "@/utils/intradayBoost2Feed";
import { stockSector, TAPE_SECTOR_MEMBERS } from "@/app/intraday-boost/tape-components";
import { NavigationToggle } from "@/app/intraday-boost/tape-shell";
import "./intraday-boost-2.css";

type RankMode = "pdc" | "o20" | "slot" | "rvol" | "old";
type SideFilter = "ALL" | "BULL" | "BEAR";
type ChannelFilter = "ALL" | "IH" | "IN" | "HALF";
type PdFilter = "ALL" | "BRK" | "IN";
type ObFilter = "ALL" | "0";

const RANK_IDX: Record<RankMode, number> = {
  pdc: 2,
  o20: 4,
  slot: 5,
  rvol: 16,
  old: 6,
};

const RANK_LABELS: Record<RankMode, string> = {
  pdc: "PDC Move %",
  o20: "09:20 Move %",
  slot: "Slot-RF",
  rvol: "RVOL",
  old: "Old Curr RF",
};

function fmtPct(v: number | null | undefined, showSign = true): string {
  if (typeof v !== "number" || !Number.isFinite(v)) return "—";
  const s = showSign && v > 0 ? "+" : "";
  return `${s}${v.toFixed(2)}%`;
}

function avg(arr: number[]): number {
  return arr.length ? arr.reduce((a, b) => a + b, 0) / arr.length : 0;
}

function escapeCsvCell(v: unknown): string {
  const s = v === null || v === undefined ? "" : String(v);
  if (s.includes(",") || s.includes('"') || s.includes("\n")) {
    return `"${s.replace(/"/g, '""')}"`;
  }
  return s;
}

export default function IntradayBoost2Client({
  initial,
  initialHm,
}: {
  initial: Boost2DayPayload;
  initialHm?: string;
}) {
  const [payload, setPayload] = useState<Boost2DayPayload>(initial);
  const [loadingDay, setLoadingDay] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  // Timeline selection: either a specific confirmed cut ("10:00") or "__LIVE__" when viewing live forming bar
  const hasForming = Boolean(payload.live_cut && payload.forming_rows && payload.forming_rows.length > 0);
  const timelineSlots = useMemo(() => {
    const base = [...payload.hms];
    if (hasForming && payload.live_cut) {
      if (!base.includes("__LIVE__")) base.push("__LIVE__");
    }
    return base;
  }, [payload.hms, hasForming, payload.live_cut]);

  const pickInitialSlot = useCallback(
    (p: Boost2DayPayload, preferred?: string): string => {
      const formingReady = Boolean(p.live_cut && p.forming_rows && p.forming_rows.length > 0);
      if (preferred === "live" && formingReady) return "__LIVE__";
      if (preferred && p.hms.includes(preferred)) return preferred;
      if (p.is_live_session && formingReady) return "__LIVE__";
      if (p.hms.includes(p.default_hm)) return p.default_hm;
      if (p.hms.includes("10:00")) return "10:00";
      return p.hms.at(-1) || (formingReady ? "__LIVE__" : "");
    },
    [],
  );

  const [selectedSlot, setSelectedSlot] = useState<string>(() => pickInitialSlot(initial, initialHm));
  const [playing, setPlaying] = useState(false);

  // Filter & sort state (matching RK's finalized HTML + Sector filter)
  const [rankMode, setRankMode] = useState<RankMode>("pdc");
  const [sideFilter, setSideFilter] = useState<SideFilter>("ALL");
  const [chFilter, setChFilter] = useState<ChannelFilter>("ALL");
  const [pdFilter, setPdFilter] = useState<PdFilter>("ALL");
  const [obFilter, setObFilter] = useState<ObFilter>("ALL");
  const [sectorFilter, setSectorFilter] = useState<string>("");
  const [limit, setLimit] = useState<number>(25);
  const [search, setSearch] = useState<string>("");

  // Watchlist sync
  const [watchlist, setWatchlist] = useState<string[]>([]);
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

  const handleWatchAdd = useCallback((sym: string) => {
    setWatchlist(addChartWatchlistSymbol(sym));
  }, []);

  // Keep selectedSlot valid when payload changes
  const activeIdx = useMemo(() => {
    if (!timelineSlots.length) return -1;
    const idx = timelineSlots.indexOf(selectedSlot);
    return idx >= 0 ? idx : timelineSlots.length - 1;
  }, [timelineSlots, selectedSlot]);

  const activeSlot = activeIdx >= 0 ? timelineSlots[activeIdx] : "";
  const isViewingLive = activeSlot === "__LIVE__" && hasForming;
  const activeHmLabel = isViewingLive ? (payload.live_cut || "LIVE") : activeSlot;
  const isAtLatest = activeIdx >= 0 && activeIdx === timelineSlots.length - 1;

  // Fetch another day or refresh current day
  const fetchDay = useCallback(
    async (targetDay: string, opts?: { keepSlot?: boolean; silent?: boolean }) => {
      if (!opts?.silent) {
        if (targetDay !== payload.day) setLoadingDay(true);
        else setRefreshing(true);
      }
      setErrorMsg(null);
      try {
        const res = await fetch(`/api/intraday-boost-2?day=${encodeURIComponent(targetDay)}`, {
          cache: opts?.silent ? "no-store" : "default",
        });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const next: Boost2DayPayload = await res.json();
        setPayload(next);
        if (!opts?.keepSlot) {
          setPlaying(false);
          setSelectedSlot(pickInitialSlot(next));
          // Update browser URL cleanly without full navigation
          try {
            const u = new URL(window.location.href);
            u.searchParams.set("day", next.day);
            u.searchParams.delete("hm");
            window.history.replaceState(null, "", u.pathname + u.search);
          } catch {
            // ignore
          }
        } else if (isAtLatest) {
          const formingReady = Boolean(next.live_cut && next.forming_rows && next.forming_rows.length > 0);
          if (next.is_live_session && formingReady) setSelectedSlot("__LIVE__");
          else if (next.hms.length) setSelectedSlot(next.hms[next.hms.length - 1]);
        }
      } catch {
        setErrorMsg(`Unable to load session ${targetDay}`);
      } finally {
        setLoadingDay(false);
        setRefreshing(false);
      }
    },
    [payload.day, pickInitialSlot, isAtLatest],
  );

  // Auto-poll every 15s during live market hours when viewing today at Latest
  const fetchDayRef = useRef(fetchDay);
  fetchDayRef.current = fetchDay;

  useEffect(() => {
    if (!payload.is_live_session || !isAtLatest || playing) return;
    let timer: ReturnType<typeof setTimeout> | null = null;
    let dead = false;

    const schedule = () => {
      if (timer) clearTimeout(timer);
      timer = null;
      if (dead || document.hidden) return;
      const delay = sessionPollingDelay(payload.day, 15_000);
      if (delay !== 15_000) return;
      timer = setTimeout(() => {
        void fetchDayRef.current(payload.day, { keepSlot: true, silent: true }).finally(schedule);
      }, 15_000);
    };

    const onVis = () => {
      if (!document.hidden) void fetchDayRef.current(payload.day, { keepSlot: true, silent: true });
      schedule();
    };

    schedule();
    document.addEventListener("visibilitychange", onVis);
    return () => {
      dead = true;
      if (timer) clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVis);
    };
  }, [payload.day, payload.is_live_session, isAtLatest, playing]);

  // Play/Pause timeline loop (1s per cut)
  useEffect(() => {
    if (!playing || timelineSlots.length <= 1) return;
    const id = setInterval(() => {
      setSelectedSlot((prev) => {
        const cur = timelineSlots.indexOf(prev);
        const nextIdx = cur >= 0 ? (cur + 1) % timelineSlots.length : 0;
        return timelineSlots[nextIdx];
      });
    }, 1000);
    return () => clearInterval(id);
  }, [playing, timelineSlots]);

  // Raw rows for active cut
  const rawRows: Boost2RowTuple[] = useMemo(() => {
    if (isViewingLive) return payload.forming_rows || [];
    return payload.data[activeSlot] || [];
  }, [isViewingLive, payload.forming_rows, payload.data, activeSlot]);

  const hasHindsight = useMemo(() => {
    if (isViewingLive) return false;
    if (payload.hindsight_cuts?.[activeSlot]) return true;
    return rawRows.some((r) => r[9] !== null && r[10] !== null);
  }, [isViewingLive, payload.hindsight_cuts, activeSlot, rawRows]);

  // Available sectors from current cut + canonical TAPE_SECTOR_MEMBERS
  const availableSectors = useMemo(() => {
    const present = new Set<string>();
    for (const r of rawRows) {
      const sec = stockSector(r[0], sectorFilter);
      if (sec) present.add(sec);
    }
    for (const name of Object.keys(TAPE_SECTOR_MEMBERS)) {
      if (present.size === 0) present.add(name);
    }
    return Array.from(present).sort((a, b) => a.localeCompare(b));
  }, [rawRows, sectorFilter]);

  // Filtered + ranked rows
  const filteredRows = useMemo(() => {
    let rows = rawRows.slice();
    if (sideFilter === "BULL") rows = rows.filter((r) => r[2] >= 0);
    if (sideFilter === "BEAR") rows = rows.filter((r) => r[2] < 0);
    if (chFilter === "IH") rows = rows.filter((r) => r[12] === "IN" || r[12] === "HALF");
    if (chFilter === "IN") rows = rows.filter((r) => r[12] === "IN");
    if (chFilter === "HALF") rows = rows.filter((r) => r[12] === "HALF");
    if (pdFilter === "BRK") rows = rows.filter((r) => r[13] === "PDH" || r[13] === "PDL");
    if (pdFilter === "IN") rows = rows.filter((r) => r[13] === "IN");
    if (obFilter === "0") rows = rows.filter((r) => r[15] === 0);
    if (sectorFilter) {
      rows = rows.filter((r) => stockSector(r[0], sectorFilter) === sectorFilter);
    }
    const q = search.trim().toUpperCase();
    if (q) {
      rows = rows.filter((r) => {
        const sec = (stockSector(r[0], sectorFilter) || "").toUpperCase();
        return r[0].includes(q) || sec.includes(q);
      });
    }
    const rIdx = RANK_IDX[rankMode];
    rows.sort((a, b) => {
      const av = typeof a[rIdx] === "number" && Number.isFinite(a[rIdx] as number) ? Math.abs(a[rIdx] as number) : -1;
      const bv = typeof b[rIdx] === "number" && Number.isFinite(b[rIdx] as number) ? Math.abs(b[rIdx] as number) : -1;
      return bv - av;
    });
    return rows;
  }, [rawRows, sideFilter, chFilter, pdFilter, obFilter, sectorFilter, search, rankMode]);

  const shownRows = useMemo(() => {
    if (search.trim()) return filteredRows;
    return filteredRows.slice(0, limit);
  }, [filteredRows, search, limit]);

  // Summary KPIs
  const kpiStats = useMemo(() => {
    const t10 = filteredRows.slice(0, 10);
    const mfeVals = t10.map((r) => r[9]).filter((v): v is number => typeof v === "number" && Number.isFinite(v));
    const eodVals = t10.map((r) => r[10]).filter((v): v is number => typeof v === "number" && Number.isFinite(v));
    const t10Mfe = avg(mfeVals);
    const t10Eod = avg(eodVals);
    const t10H1 = mfeVals.length ? (mfeVals.filter((v) => v >= 1.0).length / mfeVals.length) * 100 : 0;
    const t10H2 = mfeVals.length ? (mfeVals.filter((v) => v >= 2.0).length / mfeVals.length) * 100 : 0;

    const t10AbsPdc = avg(t10.map((r) => Math.abs(r[2])));
    const bullCnt = filteredRows.filter((r) => r[2] >= 0).length;
    const bearCnt = filteredRows.length - bullCnt;
    const pdBrkCnt = filteredRows.filter((r) => r[13] === "PDH" || r[13] === "PDL").length;
    const pdBrkPct = filteredRows.length ? (pdBrkCnt / filteredRows.length) * 100 : 0;
    const top1 = t10[0] || null;

    return { t10Count: t10.length, t10Mfe, t10Eod, t10H1, t10H2, t10AbsPdc, bullCnt, bearCnt, pdBrkCnt, pdBrkPct, top1 };
  }, [filteredRows]);

  // CSV Export of currently filtered & ranked table
  const handleExportCsv = useCallback(() => {
    const headers = [
      "Rank",
      "Day",
      "Cut",
      "Symbol",
      "Sector",
      "Side",
      "Close",
      "Channel_Band",
      "Channel_Pos",
      "PD_State",
      "PDH_PDL",
      "OB_Count",
      "PDC_Move_Pct",
      "Move_0920_Pct",
      "Slot_RF",
      "RVOL",
      "Old_Curr_RF",
      "Old_Peak_RF",
      "Fade",
      ...(hasHindsight ? ["MFE_After_Hindsight_Pct", "EOD_After_Hindsight_Pct"] : []),
    ];
    const lines = [headers.join(",")];
    shownRows.forEach((r, idx) => {
      const sec = stockSector(r[0], sectorFilter) || "";
      const side = r[2] >= 0 ? "BULL" : "BEAR";
      const cols: unknown[] = [
        idx + 1,
        payload.day,
        activeHmLabel,
        r[0],
        sec,
        side,
        r[1].toFixed(2),
        r[11],
        r[12],
        r[13],
        r[14],
        r[15] ?? "",
        r[2].toFixed(2),
        r[4].toFixed(2),
        r[5].toFixed(2),
        typeof r[16] === "number" && Number.isFinite(r[16]) ? r[16].toFixed(2) : "",
        r[6].toFixed(2),
        r[7].toFixed(2),
        r[8].toFixed(2),
        ...(hasHindsight ? [r[9] !== null ? r[9].toFixed(2) : "", r[10] !== null ? r[10].toFixed(2) : ""] : []),
      ];
      lines.push(cols.map(escapeCsvCell).join(","));
    });
    const blob = new Blob([lines.join("\n")], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `intraday-boost-2_${payload.day}_${activeHmLabel.replace(":", "")}.csv`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  }, [shownRows, payload.day, activeHmLabel, sectorFilter, hasHindsight]);

  const hiCls = (k: RankMode) => (k === rankMode ? "ib2-col-hi" : "");
  const sortedCls = (k: RankMode) => `sortable${k === rankMode ? " sorted" : ""}`;

  return (
    <div className="ib2-wrap">
      {/* Header */}
      <header className="ib2-hdr">
        <div>
          <div className="ib2-title-row">
            <NavigationToggle />
            <Zap size={20} color="#34d399" />
            <h1>Intraday Boost 2</h1>
            <span className={`ib2-pill${isViewingLive || payload.is_live_session ? " live" : ""}`}>
              {(isViewingLive || payload.is_live_session) && <span className="ib2-live-dot" />}
              {isViewingLive ? "LIVE FORMING" : payload.is_live_session ? "LIVE SESSION" : `REPLAY · ${payload.days.length} SESSIONS`}
            </span>
          </div>
          <div className="ib2-sub">
            Flip between <b>PDC Move %</b>, <b>09:20 Open %</b>, <b>Slot-RF</b>, <b>RVOL</b>, and{" "}
            <b>Old Curr RF</b> at any 5m cut · EMA9 ± 1.25×ATR14 Channel · PDH/PDL · Causal L=15 OB.
          </div>
        </div>

        <div className="ib2-hdr-actions">
          <input
            type="date"
            className="ib2-input"
            aria-label="Select session date"
            value={payload.day}
            onChange={(e) => {
              if (e.target.value) void fetchDay(e.target.value);
            }}
          />
          <button
            type="button"
            className="ib2-btn"
            disabled={refreshing || loadingDay}
            onClick={() => void fetchDay(payload.day, { keepSlot: true })}
            title="Refresh current session"
          >
            <RefreshCw size={13} style={{ display: "inline", verticalAlign: "-2px", marginRight: 5 }} />
            {refreshing || loadingDay ? "Loading…" : "Refresh"}
          </button>
          <button
            type="button"
            className="ib2-btn"
            disabled={shownRows.length === 0}
            onClick={handleExportCsv}
            title="Export currently filtered table to CSV"
          >
            <Download size={13} style={{ display: "inline", verticalAlign: "-2px", marginRight: 5 }} />
            CSV ({shownRows.length})
          </button>
        </div>
      </header>

      {/* Session Day Pills */}
      <div className="ib2-days" role="group" aria-label="Available trading sessions">
        {payload.days.map((d) => (
          <button
            key={d}
            type="button"
            className={`ib2-btn dayBtn${d === payload.day ? " active" : ""}`}
            disabled={loadingDay}
            onClick={() => {
              if (d !== payload.day) void fetchDay(d);
            }}
          >
            {d.slice(5)}
          </button>
        ))}
      </div>

      {errorMsg && (
        <div
          style={{
            marginBottom: 12,
            padding: "8px 12px",
            borderRadius: 8,
            background: "rgba(251,113,133,0.12)",
            border: "1px solid rgba(251,113,133,0.35)",
            color: "#fda4af",
            fontSize: 12,
          }}
        >
          {errorMsg}
        </div>
      )}

      {/* Summary KPI Strip */}
      <section className="ib2-kpis" aria-label="Session summary metrics">
        <div className="ib2-kpi">
          <div className="ib2-kpi-lbl">
            <span>Session · Cut</span>
            {isViewingLive && <span className="ib2-pill live" style={{ padding: "1px 6px", fontSize: 9 }}>LIVE</span>}
          </div>
          <div className="ib2-kpi-val" style={{ color: isViewingLive ? "var(--ib2-green)" : "var(--ib2-cyan)" }}>
            {payload.day.slice(5)} · {activeHmLabel || "—"}
          </div>
          <div className="ib2-kpi-note">
            Ranked by <b>{RANK_LABELS[rankMode]}</b> · {shownRows.length} shown of {filteredRows.length}
          </div>
        </div>

        {hasHindsight ? (
          <>
            <div className="ib2-kpi">
              <div className="ib2-kpi-lbl">
                <span>Top 10 Avg MFE After</span>
                <span className="ib2-tag-hindsight">HINDSIGHT</span>
              </div>
              <div
                className="ib2-kpi-val"
                style={{ color: kpiStats.t10Mfe >= 1 ? "var(--ib2-green)" : "var(--ib2-amber)" }}
              >
                {fmtPct(kpiStats.t10Mfe)}
              </div>
              <div className="ib2-kpi-note">Post-{activeHmLabel} peak until 15:20</div>
            </div>

            <div className="ib2-kpi">
              <div className="ib2-kpi-lbl">
                <span>Top 10 Avg EOD After</span>
                <span className="ib2-tag-hindsight">HINDSIGHT</span>
              </div>
              <div
                className="ib2-kpi-val"
                style={{ color: kpiStats.t10Eod >= 0 ? "var(--ib2-green)" : "var(--ib2-red)" }}
              >
                {fmtPct(kpiStats.t10Eod)}
              </div>
              <div className="ib2-kpi-note">Hold to 15:20 IST</div>
            </div>

            <div className="ib2-kpi">
              <div className="ib2-kpi-lbl">
                <span>Top 10 Hit +1% / +2%</span>
                <span className="ib2-tag-hindsight">HINDSIGHT</span>
              </div>
              <div className="ib2-kpi-val" style={{ color: "var(--ib2-green)" }}>
                {kpiStats.t10H1.toFixed(0)}% / {kpiStats.t10H2.toFixed(0)}%
              </div>
              <div className="ib2-kpi-note">
                {kpiStats.t10Count} top rows (of {filteredRows.length})
              </div>
            </div>
          </>
        ) : (
          <>
            <div className="ib2-kpi">
              <div className="ib2-kpi-lbl">
                <span>Top 10 Avg |PDC Move|</span>
                <span className="ib2-pill" style={{ padding: "1px 6px", fontSize: 9 }}>CAUSAL</span>
              </div>
              <div className="ib2-kpi-val" style={{ color: "var(--ib2-cyan)" }}>
                {fmtPct(kpiStats.t10AbsPdc, false)}
              </div>
              <div className="ib2-kpi-note">Live causal dispersion (no hindsight)</div>
            </div>

            <div className="ib2-kpi">
              <div className="ib2-kpi-lbl">
                <span>Bull / Bear Split</span>
              </div>
              <div className="ib2-kpi-val">
                <span style={{ color: "var(--ib2-green)" }}>{kpiStats.bullCnt}</span>
                <span style={{ color: "#475569", margin: "0 6px" }}>/</span>
                <span style={{ color: "var(--ib2-red)" }}>{kpiStats.bearCnt}</span>
              </div>
              <div className="ib2-kpi-note">Filtered breadth at {activeHmLabel || "—"}</div>
            </div>

            <div className="ib2-kpi">
              <div className="ib2-kpi-lbl">
                <span>PDH / PDL Break Rate</span>
              </div>
              <div className="ib2-kpi-val" style={{ color: "var(--ib2-violet)" }}>
                {kpiStats.pdBrkPct.toFixed(0)}%
              </div>
              <div className="ib2-kpi-note">
                {kpiStats.pdBrkCnt} of {filteredRows.length} outside prior range
              </div>
            </div>
          </>
        )}

        <div className="ib2-kpi">
          <div className="ib2-kpi-lbl">
            <span>#1 Ranked Now</span>
          </div>
          <div
            className="ib2-kpi-val"
            style={{
              color: kpiStats.top1
                ? kpiStats.top1[2] >= 0
                  ? "var(--ib2-green)"
                  : "var(--ib2-red)"
                : "var(--ib2-muted)",
            }}
          >
            {kpiStats.top1 ? kpiStats.top1[0] : "—"}
          </div>
          <div className="ib2-kpi-note">
            {kpiStats.top1
              ? hasHindsight
                ? `PDC ${fmtPct(kpiStats.top1[2])} · MFE ${fmtPct(kpiStats.top1[9])}`
                : `PDC ${fmtPct(kpiStats.top1[2])} · Slot-RF ${kpiStats.top1[5].toFixed(2)}×`
              : "No rows in cut"}
          </div>
        </div>
      </section>

      {/* Controls Card */}
      <section className="ib2-controls" aria-label="Replay timeline and filters">
        {/* Row 1: Timeline Scrubber */}
        <div className="ib2-row">
          <div className="ib2-grp" style={{ flex: 1 }}>
            <button
              type="button"
              className="ib2-btn"
              disabled={activeIdx <= 0}
              onClick={() => {
                setPlaying(false);
                if (activeIdx > 0) setSelectedSlot(timelineSlots[activeIdx - 1]);
              }}
            >
              ◀ Prev
            </button>
            <button
              type="button"
              className={`ib2-btn${playing ? " active" : ""}`}
              disabled={timelineSlots.length <= 1}
              onClick={() => setPlaying((v) => !v)}
            >
              {playing ? (
                <>
                  <Pause size={12} style={{ display: "inline", verticalAlign: "-1px", marginRight: 4 }} />
                  Pause
                </>
              ) : (
                <>
                  <Play size={12} style={{ display: "inline", verticalAlign: "-1px", marginRight: 4 }} />
                  Play
                </>
              )}
            </button>
            <button
              type="button"
              className="ib2-btn"
              disabled={activeIdx < 0 || activeIdx >= timelineSlots.length - 1}
              onClick={() => {
                setPlaying(false);
                if (activeIdx >= 0 && activeIdx < timelineSlots.length - 1) {
                  setSelectedSlot(timelineSlots[activeIdx + 1]);
                }
              }}
            >
              Next ▶
            </button>

            <span className={`ib2-time-badge${isViewingLive ? " live" : ""}`}>
              {isViewingLive && <span className="ib2-live-dot" />}
              {activeHmLabel ? `${activeHmLabel} IST` : "—"}
            </span>

            <input
              type="range"
              className="ib2-scrubber"
              aria-label="5-minute cut timeline"
              min={0}
              max={Math.max(0, timelineSlots.length - 1)}
              value={Math.max(0, activeIdx)}
              disabled={timelineSlots.length <= 1}
              onChange={(e) => {
                setPlaying(false);
                const idx = Number(e.target.value);
                if (timelineSlots[idx]) setSelectedSlot(timelineSlots[idx]);
              }}
            />

            <select
              className="ib2-select"
              aria-label="Jump to 5-minute cut"
              value={activeSlot}
              disabled={timelineSlots.length === 0}
              onChange={(e) => {
                setPlaying(false);
                setSelectedSlot(e.target.value);
              }}
            >
              {timelineSlots.length === 0 && <option value="">No cuts</option>}
              {timelineSlots.map((slot) => (
                <option key={slot} value={slot}>
                  {slot === "__LIVE__" ? `LIVE · ${payload.live_cut}` : slot}
                </option>
              ))}
            </select>

            <button
              type="button"
              className={`ib2-btn${isAtLatest && timelineSlots.length > 0 ? " active" : ""}`}
              disabled={timelineSlots.length === 0}
              onClick={() => {
                setPlaying(false);
                if (timelineSlots.length) setSelectedSlot(timelineSlots[timelineSlots.length - 1]);
              }}
            >
              Latest
            </button>
          </div>
        </div>

        {/* Row 2: Rank Mode + Side / Channel / PDH-PDL / OB / Sector / Limit / Search */}
        <div className="ib2-row">
          <div className="ib2-grp">
            <span style={{ fontSize: 11, color: "var(--ib2-muted)", fontWeight: 700 }}>RANK BY:</span>
            {(
              [
                ["pdc", "PDC Move %"],
                ["o20", "09:20 Move %"],
                ["slot", "Slot-RF"],
                ["rvol", "RVOL"],
                ["old", "Old Curr RF"],
              ] as [RankMode, string][]
            ).map(([k, lbl]) => (
              <button
                key={k}
                type="button"
                className={`ib2-btn rankBtn${rankMode === k ? " active" : ""}`}
                onClick={() => setRankMode(k)}
              >
                {lbl}
              </button>
            ))}
          </div>

          <div className="ib2-grp">
            {(
              [
                ["ALL", "ALL"],
                ["BULL", "GAINERS"],
                ["BEAR", "LOSERS"],
              ] as [SideFilter, string][]
            ).map(([k, lbl]) => (
              <button
                key={k}
                type="button"
                className={`ib2-btn${sideFilter === k ? " active" : ""}`}
                onClick={() => setSideFilter(k)}
              >
                {lbl}
              </button>
            ))}

            <span className="ib2-sep" />

            {(
              [
                ["ALL", "All Ch"],
                ["IH", "In / Half"],
                ["IN", "Inside"],
                ["HALF", "Half-Edge"],
              ] as [ChannelFilter, string][]
            ).map(([k, lbl]) => (
              <button
                key={k}
                type="button"
                className={`ib2-btn chBtn${chFilter === k ? " active" : ""}`}
                onClick={() => setChFilter(k)}
              >
                {lbl}
              </button>
            ))}

            <span className="ib2-sep" />

            {(
              [
                ["ALL", "All PD"],
                ["BRK", "PDH/PDL Brk"],
                ["IN", "Inside PD"],
              ] as [PdFilter, string][]
            ).map(([k, lbl]) => (
              <button
                key={k}
                type="button"
                className={`ib2-btn pdBtn${pdFilter === k ? " active" : ""}`}
                onClick={() => setPdFilter(k)}
              >
                {lbl}
              </button>
            ))}

            <span className="ib2-sep" />

            {(
              [
                ["ALL", "All OB"],
                ["0", "0-OB"],
              ] as [ObFilter, string][]
            ).map(([k, lbl]) => (
              <button
                key={k}
                type="button"
                className={`ib2-btn obBtn${obFilter === k ? " active" : ""}`}
                onClick={() => setObFilter(k)}
              >
                {lbl}
              </button>
            ))}

            <select
              className="ib2-select"
              aria-label="Filter by sector"
              value={sectorFilter}
              onChange={(e) => setSectorFilter(e.target.value)}
            >
              <option value="">All Sectors</option>
              {availableSectors.map((sec) => (
                <option key={sec} value={sec}>
                  {sec}
                </option>
              ))}
            </select>

            <select
              className="ib2-select"
              aria-label="Row limit"
              value={limit}
              onChange={(e) => setLimit(Number(e.target.value))}
            >
              <option value={15}>Top 15</option>
              <option value={25}>Top 25</option>
              <option value={50}>Top 50</option>
              <option value={999}>All</option>
            </select>

            <input
              type="text"
              className="ib2-input"
              aria-label="Search symbol or sector"
              placeholder="Search symbol (e.g. PGEL)..."
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
          </div>
        </div>
      </section>

      {/* Main Table */}
      <section className="ib2-table-card" aria-label="Intraday Boost 2 ranked table">
        <div className="ib2-tbl-scroll">
          <table className="ib2-table">
            <thead>
              <tr>
                <th>#</th>
                <th>Symbol</th>
                <th>Sector</th>
                <th>Side</th>
                <th>Close</th>
                <th>Channel</th>
                <th>PDH/PDL</th>
                <th>OB</th>
                <th className={sortedCls("pdc")} onClick={() => setRankMode("pdc")}>
                  PDC Move %
                </th>
                <th className={sortedCls("o20")} onClick={() => setRankMode("o20")}>
                  09:20 %
                </th>
                <th className={sortedCls("slot")} onClick={() => setRankMode("slot")}>
                  Slot-RF
                </th>
                <th
                  className={sortedCls("rvol")}
                  onClick={() => setRankMode("rvol")}
                  title="Causal same-slot 5m relative volume vs 20-day prior session average"
                >
                  RVOL
                </th>
                <th className={sortedCls("old")} onClick={() => setRankMode("old")}>
                  Old Curr RF
                </th>
                <th>Old Peak RF</th>
                <th>Fade</th>
                {hasHindsight && (
                  <>
                    <th title="Hindsight: post-cut max favorable excursion until 15:20 IST (historical cuts only)">
                      MFE After <span className="ib2-tag-hindsight">HS</span>
                    </th>
                    <th title="Hindsight: post-cut directional return held to 15:20 IST (historical cuts only)">
                      EOD After <span className="ib2-tag-hindsight">HS</span>
                    </th>
                  </>
                )}
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              {shownRows.map((r, i) => {
                const [sym, c, pdc, , o20, slot, oldC, oldP, fade, mfe, eod, band, chPos, pdSt, pdTip, obCnt, rvol] = r;
                const isBull = pdc >= 0;
                const sec = stockSector(sym, sectorFilter);
                const added = watchlist.includes(sym);
                const isRunner = hasHindsight && typeof mfe === "number" && mfe >= 1.5;
                const isFade = fade < 0.7;

                const chLabel = band && chPos !== "NA" ? `${band === "G" ? "GREEN" : "RED"} · ${chPos}` : null;
                const chCls =
                  chPos === "OUT"
                    ? "b-ch-out"
                    : chPos === "HALF"
                      ? "b-ch-half"
                      : band === "G"
                        ? "b-ch-in"
                        : "b-ch-rin";

                return (
                  <tr key={sym}>
                    <td className="ib2-rk">{i + 1}</td>
                    <td>
                      <Link
                        href={`/charts?symbol=${encodeURIComponent(sym)}&date=${encodeURIComponent(payload.day)}`}
                        className="ib2-sym-link"
                        data-mini-chart={sym}
                        title={`Open ${sym} in Quant Radar Charts`}
                      >
                        {sym}
                      </Link>
                      {isRunner && <span className="ib2-badge b-win ml">RUNNER</span>}
                      {isFade && <span className="ib2-badge b-fade ml">FADE</span>}
                    </td>
                    <td>
                      {sec ? (
                        <span className="ib2-sector-pill" title={sec}>
                          {sec}
                        </span>
                      ) : (
                        <span style={{ color: "#475569" }}>—</span>
                      )}
                    </td>
                    <td className={isBull ? "ib2-bull" : "ib2-bear"}>{isBull ? "BULL" : "BEAR"}</td>
                    <td className="ib2-mono">₹{c.toFixed(2)}</td>
                    <td>
                      {chLabel ? (
                        <span className={`ib2-badge ${chCls}`}>{chLabel}</span>
                      ) : (
                        <span style={{ color: "#475569" }}>—</span>
                      )}
                    </td>
                    <td>
                      {pdSt === "PDH" ? (
                        <span className="ib2-badge b-pd-h" title={pdTip}>
                          PDH BRK
                        </span>
                      ) : pdSt === "PDL" ? (
                        <span className="ib2-badge b-pd-l" title={pdTip}>
                          PDL BRK
                        </span>
                      ) : pdSt === "IN" ? (
                        <span className="ib2-badge b-pd-in" title={pdTip}>
                          IN RNG
                        </span>
                      ) : (
                        <span style={{ color: "#475569" }}>—</span>
                      )}
                    </td>
                    <td>
                      {obCnt === null || obCnt === undefined ? (
                        <span style={{ color: "#475569" }}>—</span>
                      ) : obCnt === 0 ? (
                        <span className="ib2-badge b-ob-0">0-OB</span>
                      ) : (
                        <span className="ib2-badge b-ob-n">{obCnt} OB</span>
                      )}
                    </td>
                    <td
                      className={`ib2-mono ${hiCls("pdc")}`}
                      style={{ fontWeight: 700, color: pdc >= 0 ? "var(--ib2-green)" : "var(--ib2-red)" }}
                    >
                      {fmtPct(pdc)}
                    </td>
                    <td
                      className={`ib2-mono ${hiCls("o20")}`}
                      style={{ color: o20 >= 0 ? "var(--ib2-green)" : "var(--ib2-red)" }}
                    >
                      {fmtPct(o20)}
                    </td>
                    <td className={`ib2-mono ${hiCls("slot")}`} style={{ color: "var(--ib2-cyan)" }}>
                      {slot.toFixed(2)}×
                    </td>
                    <td
                      className={`ib2-mono ${hiCls("rvol")}`}
                      style={{
                        fontWeight: typeof rvol === "number" && rvol >= 2 ? 700 : 500,
                        color:
                          typeof rvol === "number"
                            ? rvol >= 3
                              ? "var(--ib2-green)"
                              : rvol >= 2
                                ? "var(--ib2-amber)"
                                : "var(--ib2-text)"
                            : "#475569",
                      }}
                    >
                      {typeof rvol === "number" && Number.isFinite(rvol) ? `${rvol.toFixed(2)}×` : "—"}
                    </td>
                    <td className={`ib2-mono ${hiCls("old")}`} style={{ color: "var(--ib2-amber)" }}>
                      {oldC.toFixed(2)}
                    </td>
                    <td className="ib2-mono" style={{ color: "#94a3b8" }}>
                      {oldP.toFixed(2)}
                    </td>
                    <td
                      className="ib2-mono"
                      style={{
                        color: fade >= 0.85 ? "var(--ib2-green)" : fade < 0.7 ? "var(--ib2-red)" : "var(--ib2-muted)",
                      }}
                    >
                      {fade.toFixed(2)}
                    </td>
                    {hasHindsight && (
                      <>
                        <td
                          className="ib2-mono"
                          style={{
                            fontWeight: 700,
                            color:
                              typeof mfe === "number"
                                ? mfe >= 1
                                  ? "var(--ib2-green)"
                                  : mfe < 0
                                    ? "var(--ib2-red)"
                                    : "var(--ib2-text)"
                                : "#475569",
                          }}
                        >
                          {fmtPct(mfe)}
                        </td>
                        <td
                          className="ib2-mono"
                          style={{
                            color:
                              typeof eod === "number"
                                ? eod > 0
                                  ? "var(--ib2-green)"
                                  : eod < 0
                                    ? "var(--ib2-red)"
                                    : "var(--ib2-muted)"
                                : "#475569",
                          }}
                        >
                          {fmtPct(eod)}
                        </td>
                      </>
                    )}
                    <td>
                      <div className="ib2-actions">
                        <button
                          type="button"
                          className={`ib2-watch-btn${added ? " added" : ""}`}
                          disabled={added}
                          aria-label={`Add ${sym} to Charts watchlist`}
                          title={added ? "Already in Charts watchlist" : "Add to Charts watchlist"}
                          onClick={() => handleWatchAdd(sym)}
                        >
                          {added ? "✓" : "+"}
                        </button>
                        <a
                          href={buildTradingChartsUrl(sym, sym)}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="ib2-tv-link"
                          title={`Open ${sym} on TradingCharts`}
                        >
                          ↗
                        </a>
                      </div>
                    </td>
                  </tr>
                );
              })}

              {shownRows.length === 0 && (
                <tr>
                  <td colSpan={hasHindsight ? 18 : 16} className="ib2-empty">
                    {loadingDay
                      ? "Loading session data…"
                      : rawRows.length === 0
                        ? `No Intraday Boost 2 snapshots found for ${payload.day}. Select a trading session above.`
                        : "No stocks match the current filters."}
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
