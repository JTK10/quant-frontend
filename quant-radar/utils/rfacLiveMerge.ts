import type { Snap } from "@/app/rusty/RustyClient";

type Stock = NonNullable<Snap["bull"]>[number];

export type RfacLiveDoc = {
  date?: string;
  cut?: string;
  time?: string;
  ts?: number;
  cols?: string[];
  rows?: unknown[][];
};

/**
 * Overlay a compact 1-minute rfac_live snapshot onto the latest 5-minute Rusty snapshot.
 * - Updates R.Fac, Curr R.Fac, SGN, LTP, Move%, Peak Cut, Option-1 PDH/PDL break, and Clear-Sky 3D/5D.
 * - Preserves 5-minute confirmed PB1/PB2/PB3 and OI Bias / CE / PE % fields untouched.
 * - Only applies when liveDoc.cut is strictly newer than snap.cut.
 */
export function mergeRfacLiveIntoSnap(snap: Snap | null | undefined, liveDoc: RfacLiveDoc | null | undefined): Snap | null {
  if (!snap) return null;
  if (!liveDoc || !Array.isArray(liveDoc.rows) || !liveDoc.rows.length) return snap;

  const baseCut = String(snap.cut || snap.time || "").slice(0, 5);
  const liveCut = String(liveDoc.cut || liveDoc.time || "").slice(0, 5);
  if (!liveCut || (baseCut && liveCut <= baseCut)) return snap;

  const bySym = new Map<string, Stock>();
  for (const r of snap.bull || []) {
    if (r?.s) bySym.set(String(r.s).trim().toUpperCase(), r);
  }
  for (const r of snap.bear || []) {
    if (r?.s) bySym.set(String(r.s).trim().toUpperCase(), r);
  }

  const nextBull: Stock[] = [];
  const nextBear: Stock[] = [];
  const seen = new Set<string>();

  for (const raw of liveDoc.rows) {
    if (!Array.isArray(raw) || raw.length < 12) continue;
    const sym = String(raw[0] || "").trim().toUpperCase();
    if (!sym) continue;
    seen.add(sym);

    const cClose = Number(raw[1]);
    const mv = Number(raw[2]);
    const rf = Number(raw[3]);
    const rfc = Number(raw[4]);
    const sgn = raw[5] === "B" ? "BULL" : "BEAR";
    const pk = String(raw[6] || liveCut);
    const o20 = Number(raw[7]);
    const brkFlag = Number(raw[8]) === 1;
    const bt = String(raw[9] || "");
    const csb = Number(raw[10]) || 0;
    const css = Number(raw[11]) || 0;

    const prev = bySym.get(sym);
    const merged: Stock = {
      ...(prev || { s: sym }),
      s: sym,
      c_close: Number.isFinite(cClose) ? cClose : prev?.c_close,
      mv: Number.isFinite(mv) ? mv : prev?.mv,
      rfac: Number.isFinite(rf) ? Math.max(rf, Number(prev?.rfac ?? 0)) : prev?.rfac,
      rfac_c: Number.isFinite(rfc) ? rfc : prev?.rfac_c,
      rfac_s: sgn,
      rfac_pk: pk || prev?.rfac_pk,
      rfac_o20: Number.isFinite(o20) ? o20 : prev?.rfac_o20,
      // Option 1: 1m close past PDH/PDL triggers broken immediately while preserving earlier 5m break time
      brk: Boolean(prev?.brk) || brkFlag,
      bt: prev?.bt || bt || undefined,
      ls: prev?.ls || (sgn === "BULL" ? "PDH" : "PDL"),
      cs_b: csb > 0 ? csb : undefined,
      cs_s: css > 0 ? css : undefined,
    };

    if (sgn === "BULL") nextBull.push(merged);
    else nextBear.push(merged);
  }

  // Keep any 5m symbols not present in liveDoc untouched
  for (const r of snap.bull || []) {
    const sym = String(r?.s || "").trim().toUpperCase();
    if (sym && !seen.has(sym)) nextBull.push(r);
  }
  for (const r of snap.bear || []) {
    const sym = String(r?.s || "").trim().toUpperCase();
    if (sym && !seen.has(sym)) nextBear.push(r);
  }

  return {
    ...snap,
    cut: liveCut,
    time: liveCut,
    bull: nextBull,
    bear: nextBear,
  };
}
