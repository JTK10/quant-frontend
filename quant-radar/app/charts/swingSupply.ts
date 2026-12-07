import type {
  IPrimitivePaneView,
  ISeriesPrimitive,
  SeriesAttachedParameter,
  Time,
  UTCTimestamp,
} from "lightweight-charts";

export type SupplyBar = {
  time: number;
  open: number;
  high: number;
  low: number;
  close: number;
};

export type SwingLevel = {
  kind: "R" | "S";
  price: number;
  startTime: number;
  /** Epoch seconds of the bar that broke this level, or null if still unmitigated. */
  brokenTime: number | null;
};

export type SupplyZone = {
  kind: "BEAR_OB" | "BULL_OB";
  top: number;
  bottom: number;
  startTime: number;
};

export type SwingSupplyResult = {
  levels: SwingLevel[];
  zones: SupplyZone[];
  /** Count of active unmitigated R lines strictly above the latest bar's close. */
  overheadRCount: number;
  /** Nearest active unmitigated R price strictly above the latest bar's close, or null. */
  nextRPrice: number | null;
  /** Count of active unmitigated S lines strictly below the latest bar's close. */
  underlyingSCount: number;
  /** Nearest active unmitigated S price strictly below the latest bar's close, or null. */
  nextSPrice: number | null;
};

const PIVOT_LEN_BY_TF: Record<string, number> = {
  "5m": 15,
  "15m": 5,
  "30m": 3,
  "1h": 3,
  "1D": 3,
};

function istDay(epochSec: number): string {
  return new Date((epochSec + 19_800) * 1000).toISOString().slice(0, 10);
}

/**
 * Pure causal computation of:
 *  1) Unmitigated symmetric swing highs (R, red dotted) & swing lows (S, green dotted),
 *     default L=15 on 5m (matching Quant Screener's 5m L=15 R/S lines), plus levels broken
 *     during the latest visible session so breakout candles show where each R/S terminated.
 *  2) Unmitigated 3-bar supply/demand imbalance (OB) zones (>= 0.20% unfilled gap).
 *
 * Zero lookahead: a pivot at index i is only eligible once i + L < bars.length.
 */
export function computeSwingSupply(
  bars: SupplyBar[],
  timeframe = "5m",
  pivotLen?: number,
): SwingSupplyResult {
  const empty: SwingSupplyResult = {
    levels: [],
    zones: [],
    overheadRCount: 0,
    nextRPrice: null,
    underlyingSCount: 0,
    nextSPrice: null,
  };
  if (bars.length < 10) return empty;

  // Guard against unadjusted corporate-action splits in historical bars (>35% overnight jump).
  let splitIdx = 0;
  for (let i = 1; i < bars.length; i += 1) {
    const prevC = bars[i - 1].close;
    const curC = bars[i].close;
    if (prevC > 0 && (curC / prevC < 0.65 || curC / prevC > 1.55)) {
      splitIdx = i;
    }
  }
  const clean = splitIdx > 0 ? bars.slice(splitIdx) : bars;
  const n = clean.length;
  const L = pivotLen ?? PIVOT_LEN_BY_TF[timeframe] ?? 15;
  if (n < 2 * L + 1) return empty;

  const latestDay = istDay(clean[n - 1].time);
  const latestClose = clean[n - 1].close;
  const levels: SwingLevel[] = [];

  for (let i = L; i < n - L; i += 1) {
    const hi = clean[i].high;
    let isHigh = true;
    for (let j = i - L; j <= i + L; j += 1) {
      if (clean[j].high > hi) {
        isHigh = false;
        break;
      }
    }
    if (isHigh) {
      let brokenTime: number | null = null;
      for (let j = i + 1; j < n; j += 1) {
        if (clean[j].high > hi) {
          brokenTime = clean[j].time;
          break;
        }
      }
      if (brokenTime === null || istDay(brokenTime) === latestDay) {
        levels.push({ kind: "R", price: hi, startTime: clean[i].time, brokenTime });
      }
    }

    const lo = clean[i].low;
    let isLow = true;
    for (let j = i - L; j <= i + L; j += 1) {
      if (clean[j].low < lo) {
        isLow = false;
        break;
      }
    }
    if (isLow) {
      let brokenTime: number | null = null;
      for (let j = i + 1; j < n; j += 1) {
        if (clean[j].low < lo) {
          brokenTime = clean[j].time;
          break;
        }
      }
      if (brokenTime === null || istDay(brokenTime) === latestDay) {
        levels.push({ kind: "S", price: lo, startTime: clean[i].time, brokenTime });
      }
    }
  }

  // Unmitigated bearish / bullish imbalance (OB) zones (>= 0.20% unfilled gap).
  const zones: SupplyZone[] = [];
  const suffixMaxHigh = new Float64Array(n);
  const suffixMinLow = new Float64Array(n);
  suffixMaxHigh[n - 1] = clean[n - 1].high;
  suffixMinLow[n - 1] = clean[n - 1].low;
  for (let i = n - 2; i >= 0; i -= 1) {
    suffixMaxHigh[i] = Math.max(clean[i].high, suffixMaxHigh[i + 1]);
    suffixMinLow[i] = Math.min(clean[i].low, suffixMinLow[i + 1]);
  }

  for (let i = 2; i < n; i += 1) {
    const prevLow = clean[i - 2].low;
    const curHigh = clean[i].high;
    if (prevLow > curHigh && curHigh > 0 && (prevLow - curHigh) / curHigh >= 0.002) {
      const futureMax = i + 1 < n ? suffixMaxHigh[i + 1] : curHigh;
      if (futureMax < prevLow && prevLow > latestClose) {
        zones.push({
          kind: "BEAR_OB",
          top: prevLow,
          bottom: Math.max(curHigh, futureMax),
          startTime: clean[i - 1].time,
        });
      }
    }

    const prevHigh = clean[i - 2].high;
    const curLow = clean[i].low;
    if (curLow > prevHigh && prevHigh > 0 && (curLow - prevHigh) / prevHigh >= 0.002) {
      const futureMin = i + 1 < n ? suffixMinLow[i + 1] : curLow;
      if (futureMin > prevHigh && prevHigh < latestClose) {
        zones.push({
          kind: "BULL_OB",
          top: Math.min(curLow, futureMin),
          bottom: prevHigh,
          startTime: clean[i - 1].time,
        });
      }
    }
  }

  // Keep only the 6 nearest zones per side so the chart stays clean and uncluttered.
  const bearZones = zones
    .filter((z) => z.kind === "BEAR_OB")
    .sort((a, b) => a.bottom - b.bottom)
    .slice(0, 6);
  const bullZones = zones
    .filter((z) => z.kind === "BULL_OB")
    .sort((a, b) => b.top - a.top)
    .slice(0, 6);

  const activeOverheadR = levels
    .filter((lv) => lv.kind === "R" && lv.brokenTime === null && lv.price > latestClose)
    .map((lv) => lv.price)
    .sort((a, b) => a - b);
  const activeUnderS = levels
    .filter((lv) => lv.kind === "S" && lv.brokenTime === null && lv.price < latestClose)
    .map((lv) => lv.price)
    .sort((a, b) => b - a);

  return {
    levels,
    zones: [...bearZones, ...bullZones],
    overheadRCount: activeOverheadR.length + bearZones.length,
    nextRPrice: activeOverheadR[0] ?? bearZones[0]?.bottom ?? null,
    underlyingSCount: activeUnderS.length + bullZones.length,
    nextSPrice: activeUnderS[0] ?? bullZones[0]?.top ?? null,
  };
}

export class SwingSupplyPrimitive implements ISeriesPrimitive<Time> {
  private attachment?: SeriesAttachedParameter<Time>;
  private data: SwingSupplyResult = {
    levels: [],
    zones: [],
    overheadRCount: 0,
    nextRPrice: null,
    underlyingSCount: 0,
    nextSPrice: null,
  };

  private view: IPrimitivePaneView = {
    zOrder: () => "bottom",
    renderer: () => ({
      draw: (target) => {
        const a = this.attachment;
        if (!a) return;
        const { levels, zones } = this.data;
        if (!levels.length && !zones.length) return;
        const ts = a.chart.timeScale();
        const series = a.series;

        target.useMediaCoordinateSpace(({ context: ctx, mediaSize }) => {
          const width = mediaSize.width;
          ctx.save();

          // 1. Shaded unmitigated OB / imbalance zones
          for (const z of zones) {
            const yTop = series.priceToCoordinate(z.top);
            const yBot = series.priceToCoordinate(z.bottom);
            if (yTop == null || yBot == null) continue;
            const xRaw = ts.timeToCoordinate(z.startTime as UTCTimestamp);
            const xStart = xRaw == null ? 0 : Math.max(0, xRaw);
            if (xStart >= width) continue;
            const h = Math.max(2, yBot - yTop);
            const isBear = z.kind === "BEAR_OB";
            ctx.fillStyle = isBear ? "rgba(239, 68, 68, 0.16)" : "rgba(16, 185, 129, 0.15)";
            ctx.fillRect(xStart, yTop, width - xStart, h);
            ctx.strokeStyle = isBear ? "rgba(248, 113, 113, 0.42)" : "rgba(52, 211, 153, 0.42)";
            ctx.lineWidth = 1;
            ctx.beginPath();
            ctx.moveTo(xStart, yTop);
            ctx.lineTo(width, yTop);
            ctx.moveTo(xStart, yBot);
            ctx.lineTo(width, yBot);
            ctx.stroke();
          }

          // 2. Red dotted R lines & Green dotted S lines
          ctx.font = "600 9px ui-monospace, SFMono-Regular, Menlo, monospace";
          for (const lv of levels) {
            const y = series.priceToCoordinate(lv.price);
            if (y == null) continue;
            const xStartRaw = ts.timeToCoordinate(lv.startTime as UTCTimestamp);
            const xStart = xStartRaw == null ? 0 : Math.max(0, xStartRaw);
            const xEndRaw = lv.brokenTime != null ? ts.timeToCoordinate(lv.brokenTime as UTCTimestamp) : null;
            const xEnd = lv.brokenTime != null ? (xEndRaw == null ? width : xEndRaw) : width;
            if (xEnd <= 0 || xStart >= width || xEnd <= xStart) continue;

            const isR = lv.kind === "R";
            ctx.strokeStyle = isR
              ? lv.brokenTime != null
                ? "rgba(244, 63, 94, 0.72)"
                : "rgba(244, 63, 94, 0.92)"
              : lv.brokenTime != null
                ? "rgba(34, 197, 94, 0.65)"
                : "rgba(34, 197, 94, 0.88)";
            ctx.lineWidth = lv.brokenTime != null ? 1.25 : 1.5;
            ctx.setLineDash([3, 3]);
            ctx.beginPath();
            ctx.moveTo(xStart, y);
            ctx.lineTo(xEnd, y);
            ctx.stroke();

            // Stamp small R / S tag at termination or right edge
            ctx.setLineDash([]);
            ctx.fillStyle = isR ? "#fb7185" : "#4ade80";
            const labelX = lv.brokenTime != null ? Math.max(xStart + 2, xEnd - 10) : width - 12;
            const labelY = isR ? y + 10 : y - 3;
            ctx.fillText(lv.kind, labelX, labelY);
          }

          ctx.restore();
        });
      },
    }),
  };

  attached(parameters: SeriesAttachedParameter<Time>) {
    this.attachment = parameters;
  }

  detached() {
    this.attachment = undefined;
  }

  paneViews() {
    return [this.view];
  }

  update(data: SwingSupplyResult) {
    this.data = data;
    this.attachment?.requestUpdate();
  }
}
