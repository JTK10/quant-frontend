"use client";

import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { buildTradingChartsUrl } from "@/utils/backend";
import {
  addChartWatchlistSymbol,
  CHART_WATCHLIST_STORAGE_KEY,
  CHART_WATCHLIST_UPDATED_EVENT,
  readChartWatchlist,
} from "@/utils/chartWatchlist";
import { buildRfacSectorScope, type RfacStockRow } from "@/utils/rfacSector";
import { mergeRfacLiveIntoSnap, type RfacLiveDoc } from "@/utils/rfacLiveMerge";

import { sessionPollingDelay } from "@/utils/sessionPolling";
import type { MarketRegimePayload } from "@/utils/marketRegimeFeed";
import type { Snap } from "@/app/rusty/RustyClient";
import "./intraday-boost.css";
import "./tape.css";
import { stockSector, TapeCommand, TapeRibbon, TapeTable, TAPE_SECTOR_MEMBERS, type TapeDirection, type TapeDrawer, type TapeRow } from "./tape-components";
import { LayoutSwitch, NavigationToggle } from "./tape-shell";

type Side = "bull" | "bear";
type SortKey = "rfac" | "strength" | "move" | "oiBias" | "rvol" | "peakCut" | "pbCut" | "pbCount";
type RfacBand = "ALL" | "GE1" | "GE15" | "GE2" | "EARLY";
type ClearSkyMode = 0 | 3 | 5;
type PullbackMode = 0 | 1 | 2; // 0=All, 1=Has Pullback (PB1+), 2=Fresh PB (<=15m)
type SideFilters = {
  band: RfacBand;
  clearSky: ClearSkyMode;
  pullback: PullbackMode;
  hideStale: boolean;
  pdBroken: boolean;
  noOb: boolean;
  surgeOnly: boolean;
  squeezeOnly: boolean;
  sort: SortKey;
  descending: boolean;
};

type SqueezeItem = {
  sym: string;
  status: "ARMED" | "CONFIRMED";
  arm_hm: string;
  trig_hm?: string;
  entry?: number;
  ret_pct?: number;
};

type RvolSurgeItem = {
  date?: string;
  sym: string;
  side: "BULL" | "BEAR";
  bar_hm: string;
  cut?: string;
  entry: number;
  ltp?: number;
  rvol: number;
  raw_rvol?: number;
  p97: number;
  pct?: number;
  z: number;
  surge?: number;
  rfac?: number;
  rfac_rank?: number;
  body?: number;
  ob_cnt?: number | null;
  a_plus?: boolean;
  sl_px?: number;
  t1_px?: number;
  t2_px?: number;
  ret_pct?: number;
  mfe_pct?: number;
  mae_pct?: number;
  secs_left?: number;
  detected_at?: string;
  status?: "FORMING" | "CONFIRMED";
};

type KairosSqzPosition = {
  sym: string;
  play: string;
  entry_hm: string;
  exit_hm?: string;
  strike: number;
  entry_opt_px: number;
  last_opt_px?: number;
  exit_opt_px?: number;
  qty: number;
  alloc_rs: number;
  mtm_pct?: number;
  mtm_rs?: number;
  pnl_rs?: number;
  pnl_pct?: number;
  exit_reason?: string;
  status: "OPEN" | "CLOSED";
};

type KairosSqzPayload = {
  cut?: string | null;
  regime?: { chop_skip?: boolean; note?: string } | null;
  watchlist?: { coiled_3d_count?: number; bear_trap_count?: number; armed_sqz?: string[] } | null;
  open_positions: KairosSqzPosition[];
  closed_today: KairosSqzPosition[];
  skips_today: { hm: string; sym: string; play: string; reason: string }[];
  fund_manager?: {
    mode?: string;
    ai_enabled?: boolean;
    ai_model?: string;
    ai_stance?: string;
    ai_memo?: string;
    initial_capital_rs: number;
    equity_rs: number;
    realized_pnl_rs: number;
    total_trades: number;
    wins: number;
    losses: number;
    win_rate_pct: number;
    profit_factor: number;
    drawdown_pct: number;
    tier: string;
    current_alloc_rs: number;
    last_decision?: string;
  } | null;
};

type RvolSurgePayload = {
  date?: string;
  ts?: number;
  regime?: { bar_hm?: string; cut?: string; n_rvol?: number; mkt_med?: number; live_p97?: number } | null;
  confirmed: RvolSurgeItem[];
  forming: RvolSurgeItem[];
  forming_meta?: { bar_hm?: string; at?: string; elapsed?: number; secs_left?: number; live_p97?: number } | null;
  squeeze?: { armed: SqueezeItem[]; confirmed: SqueezeItem[] } | null;
  kairos_sqz?: KairosSqzPayload | null;
};

const defaultFilters: SideFilters = {
  band: "ALL",
  clearSky: 0,
  pullback: 0,
  hideStale: false,
  pdBroken: false,
  noOb: false,
  surgeOnly: false,
  squeezeOnly: false,
  sort: "rfac",
  descending: true,
};

const finite = (v: unknown): v is number => typeof v === "number" && Number.isFinite(v);
const fmt = (v?: number | null, sign = false) =>
  finite(v) ? `${sign && v > 0 ? "+" : ""}${v.toFixed(2)}` : "—";
const pct = (v?: number | null) =>
  finite(v) ? `${v > 0 ? "+" : ""}${v.toFixed(2)}%` : "—";

export default function IntradayBoostClient({
  snaps,
  dateStr,
  controls,
  emptyMessage,
  status,
  onCutChange,
}: {
  snaps: Snap[];
  dateStr: string;
  controls?: ReactNode;
  emptyMessage?: ReactNode;
  status?: string;
  onCutChange?: (cut: string | null) => void;
}) {
  const cuts = useMemo(
    () =>
      [...new Map(snaps.map((s) => [s.cut || s.time || "", s])).entries()]
        .filter(([c]) => c)
        .sort((a, b) => a[0].localeCompare(b[0])),
    [snaps],
  );
  const [selectedCut, setSelectedCut] = useState<string | null>(null);
  const chooseCut = (cut: string | null) => {
    setSelectedCut(cut);
    onCutChange?.(cut);
  };
  const active =
    selectedCut === null
      ? cuts.length - 1
      : Math.max(
        0,
        cuts.findIndex(([c]) => c === selectedCut),
      );
  const isLatest = selectedCut === null || active === cuts.length - 1;
  const baseSnap = cuts[active]?.[1];
  const baseCut = cuts[active]?.[0] || "";
  const [liveDoc, setLiveDoc] = useState<RfacLiveDoc | null>(null);
  const [surgeData, setSurgeData] = useState<RvolSurgePayload | null>(null);
  const [regimeData, setRegimeData] = useState<MarketRegimePayload | null>(null);
  const [showSurgeStrip, setShowSurgeStrip] = useState(true);
  const [surgeStripAPlusOnly, setSurgeStripAPlusOnly] = useState(false);

  // Guarded 5-minute Market Regime (India VIX + Nifty 09:15-10:00 efficiency) fetch
  useEffect(() => {
    setRegimeData(null);
    let timer: ReturnType<typeof setTimeout> | null = null;
    let ctrl: AbortController | null = null;
    let dead = false;

    const pull = async () => {
      if (dead || document.hidden) return;
      ctrl?.abort();
      ctrl = new AbortController();
      try {
        const res = await fetch(`/api/market-regime?date=${encodeURIComponent(dateStr)}`, {
          cache: "default",
          signal: ctrl.signal,
        });
        if (!res.ok) return;
        const j: MarketRegimePayload = await res.json();
        if (!dead && j && j.date === dateStr) {
          setRegimeData(j);
        }
      } catch {
        // fail-open
      }
    };

    const schedule = () => {
      if (timer) clearTimeout(timer);
      timer = null;
      if (dead || document.hidden) return;
      const delay = sessionPollingDelay(dateStr, 300_000);
      if (delay !== 300_000) return;
      timer = setTimeout(() => {
        void pull().finally(schedule);
      }, 300_000);
    };

    const onVis = () => {
      if (!document.hidden) void pull();
      schedule();
    };

    void pull();
    schedule();
    document.addEventListener("visibilitychange", onVis);
    return () => {
      dead = true;
      if (timer) clearTimeout(timer);
      ctrl?.abort();
      document.removeEventListener("visibilitychange", onVis);
    };
  }, [dateStr]);

  // Guarded live RVOL Surge (5m confirmed + per-tick forming) polling
  useEffect(() => {
    setSurgeData(null);
    let timer: ReturnType<typeof setTimeout> | null = null;
    let ctrl: AbortController | null = null;
    let dead = false;

    const pull = async () => {
      if (dead || document.hidden) return;
      ctrl?.abort();
      ctrl = new AbortController();
      try {
        const res = await fetch(`/api/rvol-surge?date=${encodeURIComponent(dateStr)}`, {
          cache: "default",
          signal: ctrl.signal,
        });
        if (!res.ok) return;
        const j = await res.json();
        if (!dead && j && j.date === dateStr) {
          setSurgeData({
            date: j.date,
            ts: j.ts,
            regime: j.regime || null,
            confirmed: Array.isArray(j.confirmed) ? j.confirmed : [],
            forming: Array.isArray(j.forming) ? j.forming : [],
            forming_meta: j.forming_meta || null,
            squeeze: j.squeeze || null,
            kairos_sqz: j.kairos_sqz || null,
          });
        }
      } catch {
        // fail-open
      }
    };

    const schedule = () => {
      if (timer) clearTimeout(timer);
      timer = null;
      if (dead || document.hidden || !isLatest) return;
      const delay = sessionPollingDelay(dateStr, 15_000);
      if (delay !== 15_000) return;
      timer = setTimeout(() => {
        void pull().finally(schedule);
      }, 15_000);
    };

    const onVis = () => {
      if (!document.hidden) void pull();
      schedule();
    };

    void pull();
    schedule();
    document.addEventListener("visibilitychange", onVis);
    return () => {
      dead = true;
      if (timer) clearTimeout(timer);
      ctrl?.abort();
      document.removeEventListener("visibilitychange", onVis);
    };
  }, [dateStr, isLatest]);

  // Guarded 1-minute live R.Fac overlay: ONLY when viewing today's latest cut during IST market hours while visible.
  useEffect(() => {
    setLiveDoc(null);
    if (!isLatest) return;
    let timer: ReturnType<typeof setTimeout> | null = null;
    let ctrl: AbortController | null = null;
    let lastAt = 0;
    let dead = false;

    const pull = async () => {
      if (dead || document.hidden || sessionPollingDelay(dateStr, 60_000) !== 60_000) return;
      ctrl?.abort();
      ctrl = new AbortController();
      lastAt = Date.now();
      try {
        const res = await fetch(`/api/rfac-live?date=${encodeURIComponent(dateStr)}`, {
          cache: "default",
          signal: ctrl.signal,
        });
        if (!res.ok) return;
        const j = await res.json();
        if (!dead && j && j.date === dateStr) setLiveDoc(j.live || null);
      } catch {
        // fail-open: retain last 5m or 1m snapshot
      }
    };

    const schedule = () => {
      if (timer) clearTimeout(timer);
      timer = null;
      if (dead || document.hidden) return;
      const delay = sessionPollingDelay(dateStr, 60_000);
      if (delay !== 60_000) return;
      timer = setTimeout(() => {
        void pull().finally(schedule);
      }, 60_000);
    };

    const onVis = () => {
      if (!document.hidden && sessionPollingDelay(dateStr, 60_000) === 60_000 && Date.now() - lastAt >= 45_000) {
        void pull();
      }
      schedule();
    };

    if (!document.hidden && sessionPollingDelay(dateStr, 60_000) === 60_000) {
      void pull();
    }
    schedule();
    document.addEventListener("visibilitychange", onVis);
    return () => {
      dead = true;
      if (timer) clearTimeout(timer);
      ctrl?.abort();
      document.removeEventListener("visibilitychange", onVis);
    };
  }, [dateStr, isLatest]);

  const snap = useMemo(
    () => (isLatest ? mergeRfacLiveIntoSnap(baseSnap, liveDoc) : baseSnap) ?? baseSnap,
    [isLatest, baseSnap, liveDoc],
  );
  const currentCut = String(snap?.cut || baseCut || "");
  const isLive1m = Boolean(isLatest && liveDoc?.cut && currentCut === String(liveDoc.cut).slice(0, 5) && currentCut > baseCut);
  const snapshotMissing = !!snap && !Array.isArray(snap.bull) && !Array.isArray(snap.bear);

  const [layout, setLayout] = useState<"unified" | "split">("unified");
  const [tapeDrawer, setTapeDrawer] = useState<TapeDrawer>(null);
  const [direction, setDirection] = useState<TapeDirection>("all");
  const [tapeFilters, setTapeFilters] = useState<SideFilters>({...defaultFilters});
  const compact = layout === "unified";
  const [search, setSearch] = useState("");

  const [showSectors, setShowSectors] = useState(true);
  const [selectedSector, setSelectedSector] = useState<string>("");
  const [filters, setFilters] = useState<Record<Side, SideFilters>>({
    bull: { ...defaultFilters },
    bear: { ...defaultFilters },
  });
  const [watchlist, setWatchlist] = useState<string[]>([]);
  const [showSectorDetails, setShowSectorDetails] = useState(false);
  const dialog = useRef<HTMLDialogElement>(null);

  useEffect(() => {
    const sync = () => setWatchlist(readChartWatchlist());
    const onStorage = (e: StorageEvent) => {
      if (e.key === CHART_WATCHLIST_STORAGE_KEY || e.key === null) sync();
    };
    const frame = requestAnimationFrame(sync);
    window.addEventListener(CHART_WATCHLIST_UPDATED_EVENT, sync);
    window.addEventListener("storage", onStorage);
    return () => {
      cancelAnimationFrame(frame);
      window.removeEventListener(CHART_WATCHLIST_UPDATED_EVENT, sync);
      window.removeEventListener("storage", onStorage);
    };
  }, []);

  useEffect(() => {
    if (showSectorDetails) dialog.current?.showModal();
    else dialog.current?.close();
  }, [showSectorDetails]);

  const board = useMemo(() => {
    if (!snap || snapshotMissing) {
      return { cut: currentCut, sectors: [], bulls: [], bears: [], all: [], unmapped: 0 };
    }
    return buildRfacSectorScope(snap, TAPE_SECTOR_MEMBERS);
  }, [snap, snapshotMissing, currentCut]);

  const dayRegime = useMemo(() => {
    // Use 10:00 IST snapshot breadth if available, else active snapshot breadth
    const snap10 = cuts.find(([c,s]) => c >= "10:00" && (s.bull || s.bear))?.[1] ?? snap;
    const b10 = snap10 && (Array.isArray(snap10.bull) || Array.isArray(snap10.bear))
      ? buildRfacSectorScope(snap10, TAPE_SECTOR_MEMBERS)
      : board;
    const nUp = b10.bulls.length;
    const nDn = b10.bears.length;
    const nTot = nUp + nDn;
    const upPct = nTot > 0 ? Math.round((nUp / nTot) * 100) : null;
    const breadthSplit = upPct !== null && upPct >= 42 && upPct <= 58;

    const mktMed = finite(surgeData?.regime?.mkt_med) ? Number(surgeData?.regime?.mkt_med) : null;
    const sqzCnt =
      (surgeData?.squeeze?.confirmed?.length ?? 0) + (surgeData?.squeeze?.armed?.length ?? 0);
    const dryTape = mktMed !== null && mktMed < 0.75 && sqzCnt === 0;

    const vixPinned = Boolean(regimeData?.available && regimeData.vix.pinned);
    const niftyChop = Boolean(regimeData?.available && regimeData.nifty.chop);

    const hasAny = Boolean(regimeData?.available) || nTot > 0 || mktMed !== null;
    if (!hasAny) return null;

    const flags = [vixPinned, niftyChop, breadthSplit, dryTape].filter(Boolean).length;
    const tier: "notrade" | "mixed" | "trend" =
      flags >= 3 ? "notrade" : flags === 2 ? "mixed" : "trend";
    const label =
      tier === "notrade"
        ? "NO-TRADE / CHOP DAY"
        : tier === "mixed"
          ? "SELECTIVE / MIXED"
          : "TREND-FRIENDLY";

    return {
      tier,
      label,
      flags,
      vixPinned,
      niftyChop,
      breadthSplit,
      dryTape,
      nUp,
      nDn,
      upPct,
      mktMed,
      sqzCnt,
      vix: regimeData?.available ? regimeData.vix : null,
      nifty: regimeData?.available ? regimeData.nifty : null,
      windowComplete: Boolean(regimeData?.window_complete || cuts.some(([c]) => c >= "10:00")),
    };
  }, [cuts, snap, board, surgeData, regimeData]);

  const sectors = useMemo(
    () =>
      board.sectors
        .filter((s) => s.available > 0)
        .sort(
          (a, b) =>
            Math.abs(b.sectorScore ?? b.netRfac ?? 0) - Math.abs(a.sectorScore ?? a.netRfac ?? 0) ||
            (b.avgRfac ?? 0) - (a.avgRfac ?? 0) ||
            a.sec.localeCompare(b.sec),
        ),
    [board.sectors],
  );

  const updateFilter = (side: Side, patch: Partial<SideFilters>) => {
    setFilters((cur) => ({ ...cur, [side]: { ...cur[side], ...patch } }));
  };

  const setBothClearSky = (mode: ClearSkyMode) => {
    setFilters((cur) => ({
      bull: { ...cur.bull, clearSky: mode },
      bear: { ...cur.bear, clearSky: mode },
    }));
  };

  const toggleBothNoOb = () => {
    setFilters((cur) => {
      const next = !(cur.bull.noOb && cur.bear.noOb);
      return {
        bull: { ...cur.bull, noOb: next },
        bear: { ...cur.bear, noOb: next },
      };
    });
  };

  const toggleBothSurge = () => {
    setFilters((cur) => {
      const next = !(cur.bull.surgeOnly && cur.bear.surgeOnly);
      return {
        bull: { ...cur.bull, surgeOnly: next },
        bear: { ...cur.bear, surgeOnly: next },
      };
    });
  };

  const toggleBothSqueeze = () => {
    setFilters((cur) => {
      const next = !cur.bull.squeezeOnly;
      return {
        bull: { ...cur.bull, squeezeOnly: next },
        bear: { ...cur.bear, squeezeOnly: false },
      };
    });
  };

  const squeezeBySym = useMemo(() => {
    const m = new Map<string, SqueezeItem>();
    const sqz = surgeData?.squeeze;
    if (!sqz) return m;
    for (const a of sqz.armed || []) {
      if (!a?.sym) continue;
      if (!isLatest && currentCut && a.arm_hm > currentCut) continue;
      m.set(a.sym.toUpperCase(), { ...a, status: "ARMED" });
    }
    for (const c of sqz.confirmed || []) {
      if (!c?.sym) continue;
      const thm = c.trig_hm || c.arm_hm;
      if (!isLatest && currentCut && thm > currentCut) {
        if (aVisible(c.arm_hm, currentCut)) {
          m.set(c.sym.toUpperCase(), { ...c, status: "ARMED" });
        }
        continue;
      }
      m.set(c.sym.toUpperCase(), { ...c, status: "CONFIRMED" });
    }
    return m;
  }, [surgeData, isLatest, currentCut]);

  function aVisible(armHm: string | undefined, cut: string) {
    return Boolean(armHm && armHm <= cut);
  }

  const squeezeConfirmedCount = useMemo(() => {
    let n = 0;
    for (const v of squeezeBySym.values()) if (v.status === "CONFIRMED") n++;
    return n;
  }, [squeezeBySym]);

  const visibleConfirmedSurges = useMemo(() => {
    const list = surgeData?.confirmed || [];
    if (isLatest || !currentCut) return list;
    return list.filter((s) => (s.cut || s.bar_hm) <= currentCut);
  }, [surgeData, isLatest, currentCut]);

  const visibleFormingSurges = useMemo(() => isLatest ? surgeData?.forming || [] : [], [surgeData, isLatest]);

  const surgeBySym = useMemo(() => {
    const m = new Map<string, RvolSurgeItem>();
    for (const s of visibleConfirmedSurges) {
      if (s.sym) m.set(s.sym.toUpperCase(), s);
    }
    return m;
  }, [visibleConfirmedSurges]);

  const setBothPullback = (mode: PullbackMode) => {
    setFilters((cur) => ({
      bull: { ...cur.bull, pullback: mode },
      bear: { ...cur.bear, pullback: mode },
    }));
  };

  const cutToMin = (hm: string): number | null => {
    const m = hm.match(/^(\d{2}):(\d{2})/);
    return m ? Number(m[1]) * 60 + Number(m[2]) : null;
  };
  const currentCutMin = cutToMin(currentCut);
  const isFreshPb = (r: RfacStockRow): boolean => {
    if (r.pbCount <= 0 || !r.pbCut || currentCutMin === null) return false;
    const pm = cutToMin(r.pbCut);
    return pm !== null && currentCutMin - pm >= 0 && currentCutMin - pm <= 15;
  };

  const scores = useMemo(() => new Map(board.sectors.map(s => [s.sec,s.sectorScore ?? s.netRfac])),[board.sectors]);
  const strengthOf = (r:RfacStockRow) => scores.get(stockSector(r.symbol,selectedSector) ?? "") ?? null;
  const sortValue = (r: RfacStockRow, key: SortKey): number | null => {
    if (key === "peakCut") return cutToMin(r.peakCut);
    if (key === "pbCut") return r.pbCount > 0 ? cutToMin(r.pbCut) : null;
    if (key === "pbCount") return r.pbCount > 0 ? r.pbCount : null;
    if (key === "strength") return strengthOf(r);
    const v = r[key];
    return finite(v) ? v : null;
  };

  const filterRows = (source: RfacStockRow[], side: Side, override?: SideFilters) => {
    const f = override ?? filters[side];
    const q = search.trim().toUpperCase();
    const sectorSet = selectedSector ? new Set(TAPE_SECTOR_MEMBERS[selectedSector] || []) : null;
    // When Clear-Sky (3D+ or 5D), No-OB, or Pullback filter is active, evaluate across ALL active stocks so
    // gap-ups or triggered pullbacks aren't hidden by a tiny dip below 09:20 open.
    const pool = f.clearSky > 0 || f.noOb || f.pullback > 0 || f.surgeOnly || f.squeezeOnly ? board.all : source;
    const expectedDir = side === "bull" ? "BULL" : "BEAR";
    return pool
      .filter((r) => {
        if (q && !r.symbol.includes(q)) return false;
        if (sectorSet && !sectorSet.has(r.symbol)) return false;
        if (f.hideStale && r.stale) return false;
        if (f.squeezeOnly) {
          if (side !== "bull" || !squeezeBySym.has(r.symbol)) return false;
        }
        if (f.surgeOnly) {
          const sg = surgeBySym.get(r.symbol);
          const hasSg = Boolean(sg || r.surgeTime);
          if (!hasSg) return false;
          const sgDir = sg?.side || r.direction;
          if (sgDir !== expectedDir) return false;
        }
        if (f.pullback === 1 && (r.pbCount <= 0 || (r.pbDir && r.pbDir !== expectedDir))) return false;
        if (f.pullback === 2 && (!isFreshPb(r) || (r.pbDir && r.pbDir !== expectedDir))) return false;
        const clearVal = side === "bull" ? r.clearBull : r.clearBear;
        if (f.clearSky === 3 && clearVal < 3) return false;
        if (f.clearSky === 5 && clearVal < 5) return false;
        if (f.noOb) {
          const obCnt = side === "bull" ? r.overheadR : r.underlyingS;
          if (obCnt !== 0) return false;
          if (side === "bull" && (r.move ?? 0) <= 0) return false;
          if (side === "bear" && (r.move ?? 0) >= 0) return false;
        }
        if (f.pdBroken && f.clearSky === 0 && r.pdhPdlBroken !== "YES") return false;
        const rf = r.rfac ?? 0;
        if (f.band === "GE1" && rf < 1.0) return false;
        if (f.band === "GE15" && rf < 1.5) return false;
        if (f.band === "GE2" && rf < 2.0) return false;
        if (f.band === "EARLY" && rf >= 1.5) return false;
        return true;
      })
      .sort((a, b) => {
        const av = sortValue(a, f.sort);
        const bv = sortValue(b, f.sort);
        if (av === null) return bv === null ? a.symbol.localeCompare(b.symbol) : 1;
        if (bv === null) return -1;
        return (f.descending ? bv - av : av - bv) || a.symbol.localeCompare(b.symbol);
      });
  };

  const bullRows = useMemo(() => filterRows(board.bulls, "bull"), [board.all, board.bulls, filters, search, selectedSector, surgeBySym, squeezeBySym, scores, currentCut]);
  const bearRows = useMemo(() => filterRows(board.bears, "bear"), [board.all, board.bears, filters, search, selectedSector, surgeBySym, squeezeBySym, scores, currentCut]);
  const boostedBulls = useMemo(() => board.bulls.filter((r) => (r.rfac ?? 0) >= 1.5).length, [board.bulls]);
  const boostedBears = useMemo(() => board.bears.filter((r) => (r.rfac ?? 0) >= 1.5).length, [board.bears]);
  const clearCounts = useMemo(
    () => ({
      b3: board.all.filter((r) => r.clearBull >= 3).length,
      b5: board.all.filter((r) => r.clearBull === 5).length,
      s3: board.all.filter((r) => r.clearBear >= 3).length,
      s5: board.all.filter((r) => r.clearBear === 5).length,
      bOb: board.all.filter((r) => r.overheadR === 0 && (r.move ?? 0) > 0).length,
      sOb: board.all.filter((r) => r.underlyingS === 0 && (r.move ?? 0) < 0).length,
    }),
    [board.all],
  );
  const pbCounts = useMemo(
    () => ({
      bAll: board.all.filter((r) => r.pbCount > 0 && (r.pbDir || r.direction) === "BULL").length,
      sAll: board.all.filter((r) => r.pbCount > 0 && (r.pbDir || r.direction) === "BEAR").length,
      bFresh: board.all.filter((r) => isFreshPb(r) && (r.pbDir || r.direction) === "BULL").length,
      sFresh: board.all.filter((r) => isFreshPb(r) && (r.pbDir || r.direction) === "BEAR").length,
    }),
    [board.all, currentCutMin],
  );

  const renderBoard = (side: Side, rows: RfacStockRow[], totalSide: number, boostedCount: number) => {
    const f = filters[side];
    const isBull = side === "bull";
    return (
      <section className={`ib-side ${side}`} aria-label={`Intraday Boost ${isBull ? "Bulls" : "Bears"}`}>
        <div className="ib-side-strip">
          <div className="ib-side-head">
            <h2>{isBull ? "BULLS" : "BEARS"}</h2>
            <span className="ib-side-meta">
              {rows.length} shown · {boostedCount} ≥ 1.5 · {totalSide} total
            </span>
          </div>
          <div className="ib-side-controls">
            <select
              aria-label={`${side} R.Fac band filter`}
              value={f.band}
              onChange={(e) => updateFilter(side, { band: e.target.value as RfacBand })}
            >
              <option value="ALL">R.Fac: All</option>
              <option value="GE1">R.Fac ≥ 1.0</option>
              <option value="GE15">Boost ≥ 1.5</option>
              <option value="GE2">Extreme ≥ 2.0</option>
              <option value="EARLY">Early &lt; 1.5</option>
            </select>
            <select
              aria-label={`${side} Clear-Sky filter`}
              value={f.clearSky}
              onChange={(e) => updateFilter(side, { clearSky: Number(e.target.value) as ClearSkyMode })}
            >
              <option value={0}>Clear-Sky: Off</option>
              <option value={3}>Clear 3D+ (incl. 5D)</option>
              <option value={5}>Clear 5D Only</option>
            </select>
            <label className="ib-check">
              <input
                type="checkbox"
                checked={f.hideStale}
                onChange={(e) => updateFilter(side, { hideStale: e.target.checked })}
              />
              Fresh only
            </label>
            <label className="ib-check">
              <input
                type="checkbox"
                checked={f.pdBroken}
                onChange={(e) => updateFilter(side, { pdBroken: e.target.checked })}
              />
              {isBull ? "PDH" : "PDL"} broken
            </label>
            <label className="ib-check" title="Zero overhead 5m L=15 R/OB/15d supply (Bulls) or underlying support (Bears)">
              <input
                type="checkbox"
                checked={f.noOb}
                onChange={(e) => updateFilter(side, { noOb: e.target.checked })}
              />
              No OB
            </label>
            <label className="ib-check" title="Dynamic P>=97 RVOL Surge confirmed today (09:30-12:30)">
              <input
                type="checkbox"
                checked={f.surgeOnly}
                onChange={(e) => updateFilter(side, { surgeOnly: e.target.checked })}
              />
              ⚡ Surge
            </label>
            <select
              aria-label={`${side} Pullback filter`}
              value={f.pullback}
              onChange={(e) => updateFilter(side, { pullback: Number(e.target.value) as PullbackMode })}
            >
              <option value={0}>Pullback: All</option>
              <option value={1}>Has Pullback (PB1+)</option>
              <option value={2}>Fresh PB (≤15m)</option>
            </select>
            <select
              aria-label={`${side} sort`}
              value={f.sort}
              onChange={(e) => updateFilter(side, { sort: e.target.value as SortKey })}
            >
              <option value="rfac">Sort: R.Fac</option>
              <option value="pbCut">Sort: PB Time</option>
              <option value="pbCount">Sort: PB Count</option>
              <option value="strength">Sector strength</option>
              <option value="move">Sort: Move %</option>
              <option value="oiBias">Sort: OI Bias</option>
              <option value="rvol">Sort: RVOL</option>
              <option value="peakCut">Sort: Peak time</option>
            </select>
            <button
              type="button"
              aria-label={`${side} sort direction`}
              onClick={() => updateFilter(side, { descending: !f.descending })}
            >
              {f.descending ? "↓" : "↑"}
            </button>
          </div>
        </div>

        <div className="ib-scroll">
          <table>
            <thead>
              <tr>
                <th>#</th>
                <th>Stock</th>
                <th className="num">
                  <button type="button" className={`sort ${f.sort === "rfac" ? "selected" : ""}`} onClick={() => updateFilter(side, { sort: "rfac", descending: f.sort === "rfac" ? !f.descending : true })}>
                    R.Fac{f.sort === "rfac" ? (f.descending ? " ↓" : " ↑") : ""}
                  </button>
                </th>
                <th className="num">
                  <button type="button" className={`sort ${f.sort === "strength" ? "selected" : ""}`} onClick={() => updateFilter(side, { sort: "strength", descending: f.sort === "strength" ? !f.descending : true })}>
                    Strength{f.sort === "strength" ? (f.descending ? " ↓" : " ↑") : ""}
                  </button>
                </th>
                <th className="num">
                  <button type="button" className={`sort ${f.sort === "pbCount" ? "selected" : ""}`} onClick={() => updateFilter(side, { sort: "pbCount", descending: f.sort === "pbCount" ? !f.descending : true })}>
                    Pullback{f.sort === "pbCount" ? (f.descending ? " ↓" : " ↑") : ""}
                  </button>
                </th>
                <th className="num">
                  <button type="button" className={`sort ${f.sort === "pbCut" ? "selected" : ""}`} onClick={() => updateFilter(side, { sort: "pbCut", descending: f.sort === "pbCut" ? !f.descending : true })}>
                    PB Time{f.sort === "pbCut" ? (f.descending ? " ↓" : " ↑") : ""}
                  </button>
                </th>
                <th className="num">
                  <button type="button" className={`sort ${f.sort === "move" ? "selected" : ""}`} onClick={() => updateFilter(side, { sort: "move", descending: f.sort === "move" ? !f.descending : true })}>
                    Move %{f.sort === "move" ? (f.descending ? " ↓" : " ↑") : ""}
                  </button>
                </th>
                <th className="num">
                  <button type="button" className={`sort ${f.sort === "rvol" ? "selected" : ""}`} onClick={() => updateFilter(side, { sort: "rvol", descending: f.sort === "rvol" ? !f.descending : true })}>
                    RVOL{f.sort === "rvol" ? (f.descending ? " ↓" : " ↑") : ""}
                  </button>
                </th>
                <th className="num">
                  <button type="button" className={`sort ${f.sort === "oiBias" ? "selected" : ""}`} onClick={() => updateFilter(side, { sort: "oiBias", descending: f.sort === "oiBias" ? !f.descending : true })}>
                    OI Bias{f.sort === "oiBias" ? (f.descending ? " ↓" : " ↑") : ""}
                  </button>
                </th>
                <th className="num">{isBull ? "PDH" : "PDL"}</th>
              </tr>
            </thead>
            <tbody>
              {rows.length ? (
                rows.map((r, i) => {
                  const rf = r.rfac ?? 0;
                  const rfClass = rf >= 3 ? "extreme" : rf >= 2 ? "hot" : rf >= 1.5 ? "boost" : "";
                  const hasPb = r.pbCount > 0 && (!r.pbDir || r.pbDir === (isBull ? "BULL" : "BEAR"));
                  const freshPb = hasPb && isFreshPb(r);
                  const pbTip = hasPb
                    ? (r.pbHist.length ? r.pbHist.map((t, k) => `PB${k + 1} @ ${t}`).join(" · ") : `PB${r.pbCount} @ ${r.pbCut}`)
                    : undefined;
                  return (
                    <tr key={r.symbol}>
                      <td className="rank">{i + 1}</td>
                      <td>
                        <div className="stock-actions">
                          <span className="stock-name" data-mini-chart={r.symbol}>{r.symbol}</span>
                          {(() => {
                            const sqz = isBull ? squeezeBySym.get(r.symbol) : undefined;
                            if (!sqz) return null;
                            const isConf = sqz.status === "CONFIRMED";
                            const tip = isConf
                              ? `Squeeze Breakout Confirmed @ ${sqz.trig_hm || sqz.arm_hm} (Armed @ ${sqz.arm_hm})`
                              : `Squeeze Armed @ ${sqz.arm_hm} · Watching for breakout`;
                            return (
                              <span
                                className={`sqz-inline-pill ${isConf ? "confirmed" : "armed"}`}
                                title={tip}
                              >
                                {isConf ? `🔥 SQZ ${sqz.trig_hm || sqz.arm_hm}` : "🎯 SQZ"}
                              </span>
                            );
                          })()}
                          {(() => {
                            const sg = surgeBySym.get(r.symbol);
                            const st = sg?.bar_hm || r.surgeTime;
                            if (!st) return null;
                            const ap = Boolean(sg?.a_plus ?? r.surgeAPlus);
                            const sz = sg?.z ?? r.surgeZ;
                            const sp97 = sg?.p97 ?? r.surgeP97;
                            const tip = `Dynamic RVOL Surge @ ${st}${sz !== null && sz !== undefined ? ` · Z=${sz.toFixed(2)}` : ""}${sp97 !== null && sp97 !== undefined ? ` · Live P97=${sp97.toFixed(1)}x` : ""}${ap ? " · A+ Tier" : ""}`;
                            return (
                              <span className={`rs-inline-pill ${ap ? "ap" : ""}`} title={tip}>
                                ⚡{st}
                              </span>
                            );
                          })()}
                          <button
                            type="button"
                            className="watch-add"
                            aria-label={`Add ${r.symbol} to Charts watchlist`}
                            disabled={watchlist.includes(r.symbol)}
                            onClick={() => setWatchlist(addChartWatchlistSymbol(r.symbol))}
                          >
                            {watchlist.includes(r.symbol) ? "✓" : "+"}
                          </button>
                          <a
                            className="tv-link"
                            href={buildTradingChartsUrl(r.symbol, r.symbol)}
                            title={`Open ${r.symbol} on TradingCharts`}
                            aria-label={`Open ${r.symbol} on TradingCharts`}
                            target="_blank"
                            rel="noopener noreferrer"
                          >
                            ↗
                          </a>
                        </div>
                      </td>
                      <td className="num">
                        <span className={`rfac-pill ${rfClass}`}>{fmt(r.rfac)}</span>
                      </td>
                      <td className="num">
                        <span className={(strengthOf(r)??0)>=0?"tape-up":"tape-down"} title={stockSector(r.symbol,selectedSector)}>{fmt(strengthOf(r),true)}</span>
                        {r.stale && <span className="stale-tag" title="Price reversed sharply off R.Fac peak">STALE</span>}
                      </td>
                      <td className="num">
                        {hasPb ? (
                          <span
                            className={`pb-col-pill ${freshPb ? (isBull ? "fresh-bull" : "fresh-bear") : "done"}`}
                            title={pbTip}
                          >
                            {freshPb ? `★ PB${r.pbCount}` : `PB${r.pbCount}`}
                          </span>
                        ) : (
                          <span className="muted-val">—</span>
                        )}
                      </td>
                      <td className="num">
                        {hasPb ? (
                          <span className="pb-time-val" title={pbTip}>
                            {r.pbCut || "—"}
                          </span>
                        ) : (
                          <span className="muted-val">—</span>
                        )}
                      </td>
                      <td className={`num ${(r.move ?? 0) >= 0 ? "positive" : "negative"}`}>{pct(r.move)}</td>
                      <td className="num">
                        {r.rvol !== null ? (
                          <span
                            className={`rfac-pill ${r.rvol >= 5 ? "extreme" : r.rvol >= 3 ? "hot" : r.rvol >= 2 ? "boost" : ""}`}
                            title={`5m Relative Volume (${r.rvolSamples ? `${r.rvolSamples}d slot avg` : "slot avg"})${r.peakCut ? ` · Peak @ ${r.peakCut}` : ""}`}
                          >
                            {r.rvol.toFixed(1)}×
                          </span>
                        ) : (
                          <span className="muted-val">—</span>
                        )}
                      </td>
                      <td className="num">{fmt(r.oiBias)}</td>
                      <td className="num">
                        {(() => {
                          const clearVal = isBull ? r.clearBull : r.clearBear;
                          const lvls = r.clearLevels;
                          const tip = lvls
                            ? isBull
                              ? `Cleared ${clearVal}-day High (3D High: ${fmt(lvls[0])} · 5D High: ${fmt(lvls[1])})`
                              : `Cleared ${clearVal}-day Low (3D Low: ${fmt(lvls[2])} · 5D Low: ${fmt(lvls[3])})`
                            : undefined;
                          const broken = clearVal > 0 || r.pdhPdlBroken === "YES";
                          const obCnt = isBull ? r.overheadR : r.underlyingS;
                          const obPx = isBull ? r.nextRPrice : r.nextSPrice;
                          const obDistPct =
                            obCnt !== null && obCnt > 0 && obPx !== null && r.price !== null && r.price > 0
                              ? ((obPx - r.price) / r.price) * 100
                              : null;
                          const obTip =
                            obCnt === 0
                              ? isBull
                                ? "0 overhead 5m L=15 R / OB / 15d supply levels (Clear Sky)"
                                : "0 underlying 5m L=15 S / OB / 15d support levels (Clear Sky)"
                              : obCnt !== null && obCnt > 0
                                ? `${obCnt} ${isBull ? "overhead R/OB" : "underlying S/OB"}${obPx !== null ? ` · next ₹${obPx.toFixed(1)}` : ""}${obDistPct !== null ? ` (${obDistPct > 0 ? "+" : ""}${obDistPct.toFixed(1)}%)` : ""}`
                                : undefined;
                          return (
                            <>
                              <span className={`pd-pill ${broken ? "yes" : r.pdhPdlBroken === "NO" ? "no" : ""}`}>
                                {broken ? "BRK" : r.pdhPdlBroken === "NO" ? "HOLD" : "—"}
                              </span>
                              {obCnt === 0 && (
                                <span className="cs-pill ob0" title={obTip}>
                                  0-OB
                                </span>
                              )}
                              {obCnt !== null && obCnt > 0 && obDistPct !== null && (
                                <span className="cs-pill ob-warn" title={obTip}>
                                  {obDistPct > 0 ? `+${obDistPct.toFixed(1)}% R` : `${obDistPct.toFixed(1)}% S`}
                                </span>
                              )}
                              {clearVal === 5 && (
                                <span className="cs-pill d5" title={tip}>
                                  5D CLEAR
                                </span>
                              )}
                              {clearVal === 3 && (
                                <span className="cs-pill d3" title={tip}>
                                  3D CLEAR
                                </span>
                              )}
                            </>
                          );
                        })()}
                      </td>
                    </tr>
                  );
                })
              ) : (
                <tr>
                  <td colSpan={10} className="empty">
                    {snapshotMissing
                      ? `Waiting for snapshot ${currentCut}…`
                      : currentCut && currentCut < "09:25"
                        ? "Waiting for 09:20 IST anchor candle (R.Fac activates at 09:25 IST)…"
                        : "No stocks match these filters."}
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </section>
    );
  };

  const patchTape = (patch:Partial<SideFilters>) => setTapeFilters(f=>({...f,...patch}));
  const visibleBot = surgeData?.kairos_sqz &&
    (isLatest || !surgeData.kairos_sqz.cut || !currentCut || surgeData.kairos_sqz.cut <= currentCut) ? surgeData.kairos_sqz : null;
  const tapeBySymbol = new Map<string,TapeRow>();
  if (compact) {
    for (const side of ["bull","bear"] as const) {
      for (const row of filterRows(side==="bull"?board.bulls:board.bears,side,{...tapeFilters,pdBroken:false})) {
        if (tapeFilters.pdBroken && (row.pdhPdlBroken!=="YES" || row.levelSource!==(side==="bull"?"PDH":"PDL"))) continue;
        const previous=tapeBySymbol.get(row.symbol);
        if (!previous || row.direction.toLowerCase()===side) tapeBySymbol.set(row.symbol,{row,side,sector:stockSector(row.symbol,selectedSector),strength:strengthOf(row)});
      }
    }
  }
  const tapeAll=[...tapeBySymbol.values()];
  const tapeCounts={all:tapeAll.length,bull:tapeAll.filter(v=>v.side==="bull").length,bear:tapeAll.filter(v=>v.side==="bear").length};
  const tapeRows=tapeAll.filter(v=>direction==="all"||v.side===direction).sort((a,b)=>{
    const av=sortValue(a.row,tapeFilters.sort),bv=sortValue(b.row,tapeFilters.sort);
    if (av===null) return bv===null?a.row.symbol.localeCompare(b.row.symbol):1;
    if (bv===null) return -1;
    return (tapeFilters.descending?bv-av:av-bv)||a.row.symbol.localeCompare(b.row.symbol);
  });
  const sectorNames=[...new Set([...Object.keys(TAPE_SECTOR_MEMBERS),...(selectedSector?[selectedSector]:[])])].sort();
  const regimeSummary=dayRegime?{
    tier:dayRegime.tier, flags:dayRegime.flags,label:dayRegime.label,
    tip:[
      "10:00 AM regime · "+dayRegime.label,
      "VIX "+fmt(dayRegime.vix?.latest)+" · "+(dayRegime.vixPinned?"pinned":"not pinned"),
      "Nifty efficiency "+fmt(dayRegime.nifty?.efficiency)+" · "+(dayRegime.niftyChop?"chop":"no chop"),
      "Breadth "+(dayRegime.upPct===null?"—":dayRegime.upPct+"% up ("+dayRegime.nUp+"/"+dayRegime.nDn+")"),
      "Dry tape "+(dayRegime.dryTape?"yes":"no")+" · Volume median "+fmt(dayRegime.mktMed)+"×",
    ].join("\n"),
  }:null;

  return (
    <div className={compact?"ib-view tape-view":"ib-view tape-split"} onKeyDown={e=>{
      if(e.key==="Escape" && tapeDrawer) setTapeDrawer(null);
    }}>
      <main className="ib-app">
        {compact ? <TapeCommand
          cuts={cuts.map(([cut])=>cut)} active={active} currentCut={currentCut} selectedCut={selectedCut} select={chooseCut}
          controls={controls} regime={currentCut>="10:00"?regimeSummary:null} boostedBulls={boostedBulls} boostedBears={boostedBears}
          drawer={tapeDrawer} setDrawer={setTapeDrawer} surgeCount={visibleFormingSurges.length+visibleConfirmedSurges.length}
          fundManager={visibleBot?.fund_manager ?? null} dateStr={dateStr} isLive={isLive1m || (isLatest && !!currentCut && sessionPollingDelay(dateStr,60000)===60000)}
          onSectorDetails={()=>setShowSectorDetails(true)}
        /> : (
        <header className="ib-top">
          <NavigationToggle/>
          <div className="ib-logo">⚡</div>
          <div>
            <h1 className="ib-brand">INTRADAY BOOST</h1>
          </div>
          <div className="ib-top-right">
            <LayoutSwitch layout={layout} select={setLayout}/>
            <div className="ib-date">{dateStr}</div>
            <div className="production-controls">{controls}</div>
            <button
              type="button"
              className={`ib-btn ${showSectors ? "active" : ""}`}
              aria-pressed={showSectors}
              onClick={() => setShowSectors((v) => !v)}
            >
              {showSectors ? "Hide Sector Scope" : "Show Sector Scope"}
            </button>
            <a className="ib-link" href={`/sector?date=${encodeURIComponent(dateStr)}`}>
              Sector Scope ↗
            </a>
            <a className="ib-link" href="/charts">
              Charts ↗
            </a>
          </div>
        </header>

        )}

        {status && (
          <div role="status" className="ib-status">
            {status}
          </div>
        )}

        {!cuts.length ? (
          <div className="ib-loading">{emptyMessage || "No Intraday Boost snapshots published for this date yet."}</div>
        ) : (
          <>
            {!compact && <>
            <div className="ib-toolbar">
              <div className="timebox">
                <span className="cut-label">Snapshot</span>
                <button type="button" className="arrow" aria-label="Previous snapshot" disabled={active <= 0} onClick={() => chooseCut(cuts[active - 1][0])}>
                  ‹
                </button>
                <select aria-label="Snapshot time" value={currentCut} onChange={(e) => chooseCut(e.target.value)}>
                  {cuts.map(([cut]) => (
                    <option key={cut}>{cut}</option>
                  ))}
                </select>
                <button type="button" className="arrow" aria-label="Next snapshot" disabled={active >= cuts.length - 1} onClick={() => chooseCut(cuts[active + 1][0])}>
                  ›
                </button>
                <input
                  className="slider"
                  type="range"
                  aria-label="Snapshot timeline"
                  min={0}
                  max={Math.max(0, cuts.length - 1)}
                  value={active}
                  onChange={(e) => chooseCut(cuts[Number(e.target.value)][0])}
                />
              </div>
              <input
                className="search"
                aria-label="Search stocks"
                placeholder="Search a stock…"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
              />
              {selectedSector && (
                <button type="button" className="ib-btn active" onClick={() => setSelectedSector("")}>
                  Sector: {selectedSector} ×
                </button>
              )}
              <button type="button" className={`ib-btn ${selectedCut === null ? "active" : ""}`} onClick={() => chooseCut(null)}>
                {selectedCut === null ? "Latest · auto" : "Jump to latest"}
              </button>
            </div>

            {dayRegime && (
              <div className={`ib-regime-bar ${dayRegime.tier}`} role="status" aria-label="10:00 AM Market Regime">
                <span className={`ib-reg-badge ${dayRegime.tier}`}>
                  {dayRegime.tier === "notrade" ? "🔴" : dayRegime.tier === "mixed" ? "🟡" : "🟢"}{" "}
                  {dayRegime.label} ({dayRegime.flags}/4)
                </span>
                <span className="ib-reg-sub">
                  {dayRegime.windowComplete ? "10:00 AM Regime" : "Pre-10:00 Live"}
                </span>
                <div className="ib-reg-pills">
                  {dayRegime.vix && dayRegime.vix.latest !== null && (
                    <span
                      className={`ib-reg-pill ${dayRegime.vixPinned ? "warn" : "ok"}`}
                      title="Flag 1: India VIX trapped within ±1.5% vs prior close at 10:00 AM (option-buyer theta pin)"
                    >
                      VIX {dayRegime.vix.latest.toFixed(2)} ({pct(dayRegime.vix.chg_latest_pct)})
                      {dayRegime.vixPinned ? " · Pinned" : ""}
                    </span>
                  )}
                  {dayRegime.nifty && dayRegime.nifty.efficiency !== null && (
                    <span
                      className={`ib-reg-pill ${dayRegime.niftyChop ? "warn" : "ok"}`}
                      title={`Flag 2: Nifty 09:15–10:00 Efficiency < 0.25 or 09:15 bar ≥ 65% of morning range (09:15 share: ${dayRegime.nifty.first_bar_share_pct ?? "—"}%, AM range: ${dayRegime.nifty.am_range_pts ?? "—"} pts)`}
                    >
                      Nifty Eff {dayRegime.nifty.efficiency.toFixed(2)}
                      {dayRegime.nifty.first_bar_share_pct !== null ? ` · 1stBar ${Math.round(dayRegime.nifty.first_bar_share_pct)}%` : ""}
                      {dayRegime.niftyChop ? " · Chop" : ""}
                    </span>
                  )}
                  {dayRegime.upPct !== null && (
                    <span
                      className={`ib-reg-pill ${dayRegime.breadthSplit ? "warn" : "ok"}`}
                      title="Flag 3: F&O 10:00 AM breadth stuck between 42% and 58% UP (50/50 split)"
                    >
                      Breadth {dayRegime.upPct}% UP ({dayRegime.nUp}/{dayRegime.nDn})
                      {dayRegime.breadthSplit ? " · Split" : ""}
                    </span>
                  )}
                  {dayRegime.mktMed !== null && (
                    <span
                      className={`ib-reg-pill ${dayRegime.dryTape ? "warn" : "ok"}`}
                      title="Flag 4: Median F&O RVOL < 0.75× normal AND 0 Squeeze runners armed/confirmed"
                    >
                      Vol {dayRegime.mktMed.toFixed(2)}× · SQZ {dayRegime.sqzCnt}
                      {dayRegime.dryTape ? " · Dry" : ""}
                    </span>
                  )}
                </div>
              </div>
            )}

            </>}
            <div id="tape-kairos-panel" className={compact?"tape-drawer":undefined} hidden={compact && tapeDrawer!=="kairos"}>
            {visibleBot?.fund_manager && (() => {
              const ks = visibleBot;
              const fm = ks.fund_manager!;
              const pnl = fm.realized_pnl_rs || 0;
              const inr = (n: number) => `₹${Math.round(n).toLocaleString("en-IN")}`;
              const tierCls = fm.tier.startsWith("DEFENSIVE") ? "def" : fm.tier === "BASE_1X" ? "base" : "scale";
              return (
                <section className="ib-ksqz-bar" aria-label="Kairos SQZ Paper Bot and Adaptive Fund Manager">
                  <div className="ib-ksqz-top">
                    <span className="ib-ksqz-title">
                      🤖 KAIROS SQZ PAPER BOT{" "}
                      <span className="ib-ksqz-tag">
                        {fm.ai_enabled ? "✨ GEMINI AI FUND MGR" : "PAPER"} · 3D-SQZ + BEAR-TRAP
                      </span>
                    </span>
                    <span className={`ib-ksqz-tier ${tierCls}`} title={fm.ai_memo || fm.last_decision || ""}>
                      {fm.ai_enabled ? "✨ " : ""}{fm.tier} · {inr(fm.current_alloc_rs)}/trade
                    </span>
                    <div className="ib-ksqz-stats">
                      <span>Bankroll <b>{inr(fm.equity_rs)}</b></span>
                      <span className={pnl >= 0 ? "pos" : "neg"}>
                        P&amp;L <b>{pnl >= 0 ? "+" : ""}{inr(pnl)}</b>
                      </span>
                      <span>Trades <b>{fm.wins}/{fm.total_trades}</b> ({fm.win_rate_pct.toFixed(0)}%)</span>
                      <span>PF <b>{fm.profit_factor.toFixed(2)}</b></span>
                      <span>DD <b>{fm.drawdown_pct.toFixed(1)}%</b></span>
                      {ks.regime?.chop_skip && <span className="chop-tag">10AM CHOP GUARD ON</span>}
                    </div>
                  </div>
                  <div className="ib-ksqz-sub">
                    <span>
                      Watchlist: {ks.watchlist?.coiled_3d_count ?? 0} Coiled · {ks.watchlist?.bear_trap_count ?? 0} Bear-Trap
                      {" · "}Open: {ks.open_positions.length} · Closed today: {ks.closed_today.length}
                      {ks.skips_today.length > 0 ? ` · Chop-skipped: ${ks.skips_today.length}` : ""}
                    </span>
                    {fm.last_decision && <span className="ib-ksqz-dec">{fm.last_decision}</span>}
                  </div>
                  {(ks.open_positions.length > 0 || ks.closed_today.length > 0) && (
                    <div className="ib-ksqz-trades">
                      {ks.open_positions.map((p) => (
                        <span className="ib-ksqz-pos open" key={`o-${p.sym}`}>
                          OPEN {p.entry_hm} <b>{p.sym}</b> {p.strike}CE ({p.play}) · Alloc {inr(p.alloc_rs)} · MTM {(p.mtm_rs ?? 0) >= 0 ? "+" : ""}{inr(p.mtm_rs ?? 0)} ({(p.mtm_pct ?? 0) >= 0 ? "+" : ""}{p.mtm_pct ?? 0}%)
                        </span>
                      ))}
                      {ks.closed_today.map((p) => (
                        <span className={`ib-ksqz-pos ${(p.pnl_rs ?? 0) >= 0 ? "win" : "loss"}`} key={`c-${p.sym}-${p.entry_hm}`}>
                          CLOSED {p.entry_hm}→{p.exit_hm} <b>{p.sym}</b> {p.strike}CE ({p.play}) · {(p.pnl_rs ?? 0) >= 0 ? "+" : ""}{inr(p.pnl_rs ?? 0)} ({p.exit_reason})
                        </span>
                      ))}
                    </div>
                  )}
                </section>
              );
            })()}

              {compact && tapeDrawer==="kairos" && !visibleBot?.fund_manager && <div className="tape-drawer-empty">No Kairos SQZ report at this cut.</div>}
            </div>
            {!compact && <>
            <div className="ib-cs-bar" role="group" aria-label="Clear-Sky 3-day and 5-day High/Low filter">
              <span className="ib-cs-title">Clear-Sky (No 3–5d Resistance):</span>
              <button
                type="button"
                className={`ib-cs-btn ${filters.bull.clearSky === 0 && filters.bear.clearSky === 0 ? "on" : ""}`}
                onClick={() => setBothClearSky(0)}
              >
                All Stocks
              </button>
              <button
                type="button"
                className={`ib-cs-btn ${filters.bull.clearSky === 3 && filters.bear.clearSky === 3 ? "on" : ""}`}
                onClick={() => setBothClearSky(3)}
                title="Shows stocks trading above prior 3-day High (Bulls) or below prior 3-day Low (Bears) — automatically includes all 5D Clear stocks"
              >
                Clear 3D+ (incl. 5D)
              </button>
              <button
                type="button"
                className={`ib-cs-btn ${filters.bull.clearSky === 5 && filters.bear.clearSky === 5 ? "on" : ""}`}
                onClick={() => setBothClearSky(5)}
                title="Shows stocks trading above prior 5-day High (Bulls) or below prior 5-day Low (Bears)"
              >
                Clear 5D
              </button>
              <button
                type="button"
                className={`ib-cs-btn ${filters.bull.noOb && filters.bear.noOb ? "on" : ""}`}
                onClick={toggleBothNoOb}
                title="Shows stocks with ZERO overhead 5m L=15 R / OB / 15-day supply (Bulls) or zero underlying support (Bears)"
              >
                No OB (0 Supply)
              </button>
              <button
                type="button"
                className={`ib-cs-btn surge-btn ${filters.bull.surgeOnly && filters.bear.surgeOnly ? "on" : ""}`}
                onClick={toggleBothSurge}
                title="Shows stocks that triggered a Dynamic P>=97 RVOL Surge (09:30–12:30)"
              >
                ⚡ RVOL Surge ({visibleConfirmedSurges.length})
              </button>
              <button
                type="button"
                className={`ib-cs-btn sqz-btn ${filters.bull.squeezeOnly ? "on" : ""}`}
                onClick={toggleBothSqueeze}
                title="Shows Squeeze Runner stocks (Armed or Breakout Confirmed)"
              >
                🔥 Squeeze ({squeezeConfirmedCount}/{squeezeBySym.size})
              </button>
              <span className="ib-cs-hint">
                3D+: {clearCounts.b3}B / {clearCounts.s3}S · 5D: {clearCounts.b5}B / {clearCounts.s5}S · 0-OB: {clearCounts.bOb}B / {clearCounts.sOb}S
              </span>
            </div>

            <div className="ib-pb-bar" role="group" aria-label="Pullback filter on R.Fac stocks">
              <span className="ib-pb-title">Pullback (All R.Fac Stocks):</span>
              <button
                type="button"
                className={`ib-cs-btn ${filters.bull.pullback === 0 && filters.bear.pullback === 0 ? "on" : ""}`}
                onClick={() => setBothPullback(0)}
              >
                All Stocks
              </button>
              <button
                type="button"
                className={`ib-cs-btn pb-btn ${filters.bull.pullback === 1 && filters.bear.pullback === 1 ? "on" : ""}`}
                onClick={() => setBothPullback(1)}
                title="Shows all R.Fac stocks with at least one pullback today (PB1, PB2, PB3...)"
              >
                Has Pullback (PB1+)
              </button>
              <button
                type="button"
                className={`ib-cs-btn pb-btn ${filters.bull.pullback === 2 && filters.bear.pullback === 2 ? "on" : ""}`}
                onClick={() => setBothPullback(2)}
                title="Shows stocks with a fresh pullback within the last 15 minutes of the active snapshot"
              >
                Fresh PB (≤15m)
              </button>
              <span className="ib-cs-hint">
                With PB: {pbCounts.bAll}B / {pbCounts.sAll}S · Fresh ≤15m: {pbCounts.bFresh}B / {pbCounts.sFresh}S
              </span>
            </div>

            </>}
            <div id="tape-surge-panel" className={compact?"tape-drawer":undefined} hidden={compact && tapeDrawer!=="surge"}>
            {(visibleFormingSurges.length > 0 || visibleConfirmedSurges.length > 0 || surgeData?.regime?.live_p97) && (
              <section className="ib-surge-strip" aria-label="Live Dynamic RVOL Surge Tape">
                <div className="ib-surge-head">
                  <span className="ib-surge-title">
                    ⚡ LIVE RVOL SURGE <span className="ib-surge-sub">P≥97 · 09:30–12:30</span>
                  </span>
                  {(surgeData?.forming_meta?.live_p97 || surgeData?.regime?.live_p97) && (
                    <span className="ib-surge-regime">
                      Live P97: {Number(surgeData?.forming_meta?.live_p97 ?? surgeData?.regime?.live_p97).toFixed(1)}×
                      {surgeData?.regime?.mkt_med ? ` · Med ${Number(surgeData.regime.mkt_med).toFixed(2)}×` : ""}
                    </span>
                  )}
                  <span className="ib-surge-counts">
                    {visibleFormingSurges.length > 0 ? `${visibleFormingSurges.length} forming · ` : ""}
                    {visibleConfirmedSurges.length} confirmed ({visibleConfirmedSurges.filter((s) => s.a_plus).length} A+)
                  </span>
                  <div className="ib-surge-actions">
                    <button
                      type="button"
                      className={`ib-surge-btn ${surgeStripAPlusOnly ? "on" : ""}`}
                      onClick={() => setSurgeStripAPlusOnly((v) => !v)}
                      title="Show only A+ Clear Sky signals (0-OB — same tier sent to Telegram)"
                    >
                      ★ 0-OB A+ Only
                    </button>
                    <button
                      type="button"
                      className="ib-surge-btn"
                      onClick={() => setShowSurgeStrip((v) => !v)}
                    >
                      {showSurgeStrip ? "Hide" : "Show"}
                    </button>
                  </div>
                </div>

                {showSurgeStrip && (
                  <div className="ib-surge-cards">
                    {visibleFormingSurges
                      .filter((s) => !surgeStripAPlusOnly || s.a_plus)
                      .map((s) => (
                        <div className={`ib-surge-card forming ${s.side.toLowerCase()}`} key={`form-${s.sym}-${s.bar_hm}`}>
                          <div className="ib-sc-top">
                            <span className="ib-sc-badge forming">⚡ FORMING {s.bar_hm}</span>
                            <span className={`ib-sc-side ${s.side.toLowerCase()}`}>{s.side}</span>
                          </div>
                          <div className="ib-sc-mid">
                            <b data-mini-chart={s.sym}>{s.sym}</b>
                            <span className="ib-sc-px">₹{s.entry.toFixed(1)}</span>
                          </div>
                          <div className="ib-sc-meta">
                            <span>Pace {s.rvol.toFixed(1)}× <small>(P97 {s.p97.toFixed(1)}×)</small></span>
                            <span>Z {s.z.toFixed(1)}</span>
                          </div>
                          <div className="ib-sc-foot">
                            <span className="ib-sc-tags">
                              {s.ob_cnt === 0 ? "0-OB" : ""}
                              {s.ob_cnt === 0 && s.z >= 3 ? " · " : ""}
                              {s.z >= 3 ? "Z≥3" : ""}
                              {!s.a_plus ? "P97" : ""}
                              {finite(s.secs_left) ? ` · ${Math.floor(s.secs_left / 60)}m${String(s.secs_left % 60).padStart(2, "0")}s` : ""}
                            </span>
                            <span className="ib-sc-links">
                              <button
                                type="button"
                                className="watch-add"
                                disabled={watchlist.includes(s.sym)}
                                onClick={() => setWatchlist(addChartWatchlistSymbol(s.sym))}
                              >
                                {watchlist.includes(s.sym) ? "✓" : "+"}
                              </button>
                              <a className="tv-link" href={buildTradingChartsUrl(s.sym, s.sym)} target="_blank" rel="noopener noreferrer">
                                ↗
                              </a>
                            </span>
                          </div>
                        </div>
                      ))}

                    {visibleConfirmedSurges
                      .filter((s) => !surgeStripAPlusOnly || s.a_plus)
                      .map((s) => {
                        const ret = finite(s.ret_pct) ? s.ret_pct : null;
                        const mfe = finite(s.mfe_pct) ? s.mfe_pct : null;
                        return (
                          <div className={`ib-surge-card confirmed ${s.side.toLowerCase()} ${s.a_plus ? "ap" : ""}`} key={`conf-${s.sym}-${s.bar_hm}`}>
                            <div className="ib-sc-top">
                              <span className="ib-sc-time">{s.bar_hm}</span>
                              <span className={`ib-sc-side ${s.side.toLowerCase()}`}>{s.side}</span>
                            </div>
                            <div className="ib-sc-mid">
                              <b data-mini-chart={s.sym}>{s.sym}</b>
                              <span className="ib-sc-px">₹{s.entry.toFixed(1)}</span>
                            </div>
                            <div className="ib-sc-meta">
                              <span>{s.rvol.toFixed(1)}× <small>(P97 {s.p97.toFixed(1)}×)</small></span>
                              <span>Z {s.z.toFixed(1)}</span>
                            </div>
                            <div className="ib-sc-foot">
                              <span className="ib-sc-tags">
                                {s.a_plus ? (
                                  <span className="ap-tag">{s.z >= 3 ? "★★ 0-OB·Z≥3" : "★ 0-OB"}</span>
                                ) : (
                                  <span>{s.z >= 3 ? "Z≥3" : "P97"}</span>
                                )}
                                {mfe !== null && mfe > 0 ? (
                                  <span className="mfe-val"> · +{mfe.toFixed(1)}%</span>
                                ) : ret !== null ? (
                                  <span className={ret >= 0 ? "positive" : "negative"}> · {ret >= 0 ? "+" : ""}{ret.toFixed(1)}%</span>
                                ) : null}
                              </span>
                              <span className="ib-sc-links">
                                <button
                                  type="button"
                                  className="watch-add"
                                  disabled={watchlist.includes(s.sym)}
                                  onClick={() => setWatchlist(addChartWatchlistSymbol(s.sym))}
                                >
                                  {watchlist.includes(s.sym) ? "✓" : "+"}
                                </button>
                                <a className="tv-link" href={buildTradingChartsUrl(s.sym, s.sym)} target="_blank" rel="noopener noreferrer">
                                  ↗
                                </a>
                              </span>
                            </div>
                          </div>
                        );
                      })}
                  </div>
                )}
              </section>
            )}

              {compact && tapeDrawer==="surge" && !visibleFormingSurges.length && !visibleConfirmedSurges.length && !surgeData?.regime?.live_p97
                && <div className="tape-drawer-empty">No RVOL surges at this cut.</div>}
            </div>
            {!compact && showSectors && (
              <div className="ib-sector-strip" aria-label="Sector Scope based on R.Fac">
                <div className="ib-sector-title">
                  SECTOR SCOPE
                  <span className="ib-sector-logic">R.FAC LOGIC</span>
                  <button type="button" onClick={() => setShowSectorDetails(true)}>
                    View details ↗
                  </button>
                  {selectedSector && (
                    <button type="button" className="clear-sec" onClick={() => setSelectedSector("")}>
                      All sectors
                    </button>
                  )}
                </div>
                {sectors.map((s) => {
                  const score = s.sectorScore ?? s.netRfac ?? 0;
                  const isActive = selectedSector === s.sec;
                  return (
                    <button
                      type="button"
                      className={`ib-sector-card ${isActive ? "selected" : ""}`}
                      key={s.sec}
                      onClick={() => setSelectedSector((cur) => (cur === s.sec ? "" : s.sec))}
                      title={`${s.sec}: Daily Sector Score ${fmt(s.sectorScore, true)} · Net R.Fac ${fmt(s.netRfac, true)} · Avg R.Fac ${fmt(s.avgRfac)} · ${s.bull} Bull / ${s.bear} Bear · ${s.boosted} boosted (≥1.5). Click to filter Bulls & Bears below.`}
                    >
                      <div className="ib-sec-top">
                        <b>{s.sec}</b>
                        <span className={score >= 0 ? "positive" : "negative"}>{fmt(s.sectorScore ?? s.netRfac, true)}</span>
                      </div>
                      <div className="ib-sec-line">
                        <span>Avg {fmt(s.avgRfac)}</span>
                        <span>
                          <span className="positive">{s.bull}↑</span> <span className="negative">{s.bear}↓</span>
                        </span>
                      </div>
                      <div className="ib-sec-bar">
                        <i style={{ width: `${s.valid ? (s.bull / s.valid) * 100 : 0}%` }} className="b" />
                        <i style={{ width: `${s.valid ? (s.bear / s.valid) * 100 : 0}%` }} className="r" />
                      </div>
                      <small>
                        Boost ≥1.5: {s.boosted} · {s.valid}/{s.total}
                      </small>
                    </button>
                  );
                })}
              </div>
            )}

            {compact ? <>
              <TapeRibbon filters={tapeFilters} patch={patchTape} direction={direction} setDirection={setDirection}
                counts={tapeCounts} sectors={sectorNames} sector={selectedSector} setSector={setSelectedSector}
                search={search} setSearch={setSearch} toSplit={()=>{if(selectedSector && !TAPE_SECTOR_MEMBERS[selectedSector]) setSelectedSector("");setLayout("split");}}/>
              <TapeTable rows={tapeRows} sort={tapeFilters.sort} descending={tapeFilters.descending}
                setSort={key=>patchTape({sort:key,descending:key===tapeFilters.sort?!tapeFilters.descending:true})}
                squeezes={squeezeBySym} surges={surgeBySym} watchlist={watchlist}
                onWatch={symbol=>setWatchlist(addChartWatchlistSymbol(symbol))} isFresh={isFreshPb}/>
            </> : (
            <div className="ib-boards">
              {renderBoard("bull", bullRows, board.bulls.length, boostedBulls)}
              {renderBoard("bear", bearRows, board.bears.length, boostedBears)}
            </div>

            )}

            <footer className="ib-foot">
              <span>
                {active + 1} / {cuts.length} · {currentCut} IST {isLive1m ? "· LIVE 1m" : ""}
              </span>
            </footer>
          </>
        )}
      </main>

      <dialog
        ref={dialog}
        className="ib-dialog"
        aria-label="Sector Scope R.Fac breakdown"
        onCancel={() => setShowSectorDetails(false)}
        onClick={(e) => {
          if (e.target === e.currentTarget) setShowSectorDetails(false);
        }}
      >
        <aside className="ib-drawer">
          <div className="ib-drawer-top">
            <h2>Sector Scope (R.Fac Logic)</h2>
            <button type="button" className="close" autoFocus aria-label="Close details" onClick={() => setShowSectorDetails(false)}>
              ×
            </button>
          </div>

          {showSectorDetails ? (
            <>
              <p className="ib-explain">
                <b>{currentCut} IST</b> · <b>Daily Sector Score</b> ranks sector momentum (positive = Bull leadership, negative = Bear leadership). Click any sector row to filter Bulls &amp; Bears.
              </p>
              {sectors.map((s) => (
                <div
                  className="ib-sec-detail"
                  key={s.sec}
                  onClick={() => {
                    setSelectedSector(s.sec);
                    setShowSectorDetails(false);
                  }}
                >
                  <div className="ib-sec-detail-top">
                    <b>{s.sec}</b>
                    <span className={(s.sectorScore ?? s.netRfac ?? 0) >= 0 ? "positive" : "negative"}>
                      Score {fmt(s.sectorScore ?? s.netRfac, true)}
                    </span>
                  </div>
                  <p>
                    Net R.Fac {fmt(s.netRfac, true)} · Avg R.Fac {fmt(s.avgRfac)} · Bull avg {fmt(s.bullRfac)} ({s.bull}) · Bear avg {fmt(s.bearRfac)} ({s.bear})
                    <br />
                    Boosted ≥ 1.5: {s.boosted} ({s.boostedBull}B / {s.boostedBear}S) · Stale: {s.staleCount} · Coverage {s.valid}/{s.total}
                  </p>
                  <p className="ib-sec-members">
                    {s.stocks.slice(0, 10).map((r) => `${r.symbol} ${fmt(r.rfac)}`).join(" · ")}
                  </p>
                </div>
              ))}
            </>
          ) : null}
        </aside>
      </dialog>
    </div>
  );
}
