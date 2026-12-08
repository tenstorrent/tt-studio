// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

/** Shapes and pure helpers for the Hardware page's history section. */

export type HistoryRange = "1h" | "24h";

export const RANGE_SECONDS: Record<HistoryRange, number> = {
  "1h": 3600,
  "24h": 24 * 3600,
};

export interface ChipSample {
  temp_c: number | null;
  power_w: number | null;
  aiclk_mhz: number | null;
}

export interface HistoryPoint {
  /** Unix seconds */
  t: number;
  chips: ChipSample[];
  /** Sum of the chips' ASIC power (not board or wall power) */
  box_power_w: number | null;
}

export interface HistoryResponse {
  range: HistoryRange;
  /** Server time the response was made, unix seconds */
  now: number;
  /** Seconds each point covers */
  step_s: number;
  points: HistoryPoint[];
}

export interface EnergyResponse {
  all_time_wh: number;
  hour_s: number;
  /** Energy per UTC hour (`t` = hour start, unix seconds), the last ~32 days */
  hours: { t: number; wh: number }[];
  /** Energy per UTC date, oldest first */
  days: { date: string; wh: number }[];
}

export interface SeriesPoint {
  t: number;
  v: number | null;
}

const finite = (v: unknown): number | null =>
  typeof v === "number" && Number.isFinite(v) ? v : null;

export function boxPowerSeries(points: HistoryPoint[]): SeriesPoint[] {
  return points.map((p) => ({ t: p.t, v: finite(p.box_power_w) }));
}

/** The hottest chip's temperature at each point. */
export function hottestChipSeries(points: HistoryPoint[]): SeriesPoint[] {
  return points.map((p) => {
    const temps = (p.chips ?? [])
      .map((c) => finite(c?.temp_c))
      .filter((v): v is number => v !== null);
    return { t: p.t, v: temps.length ? Math.max(...temps) : null };
  });
}

/** Latest, min and max of the values within `[start, end]` seconds. */
export function seriesStats(
  series: SeriesPoint[],
  start = -Infinity,
  end = Infinity
) {
  const values = series
    .filter((p) => p.t >= start && p.t <= end)
    .map((p) => p.v)
    .filter((v): v is number => v !== null);
  if (values.length === 0) return null;
  return {
    latest: values[values.length - 1],
    min: Math.min(...values),
    max: Math.max(...values),
  };
}

/**
 * An SVG path through `series` in a `width` x `height` box spanning
 * `[start, end]` seconds. The line breaks at missing values and at gaps longer
 * than `maxGap` seconds rather than drawing across them.
 */
export function sparklinePath(
  series: SeriesPoint[],
  opts: {
    start: number;
    end: number;
    width: number;
    height: number;
    maxGap: number;
  }
): string {
  const values = series.map((p) => p.v).filter((v): v is number => v !== null);
  if (values.length === 0 || opts.end <= opts.start) return "";
  let min = Math.min(...values);
  let max = Math.max(...values);
  if (max - min < 1e-6) {
    // a flat line sits in the middle
    min -= 1;
    max += 1;
  }
  const pad = 2;
  const x = (t: number) =>
    ((t - opts.start) / (opts.end - opts.start)) * opts.width;
  const y = (v: number) =>
    pad + (1 - (v - min) / (max - min)) * (opts.height - pad * 2);

  // one string per unbroken run; a run of one point is drawn as a dot
  const runs: string[] = [];
  let run = "";
  let runLength = 0;
  let prevT: number | null = null;
  const endRun = () => {
    if (runLength === 1) run += "l0,0";
    if (run) runs.push(run);
    run = "";
    runLength = 0;
  };
  for (const p of series) {
    if (p.v === null || p.t < opts.start || p.t > opts.end) {
      prevT = null;
      continue;
    }
    if (prevT === null || p.t - prevT > opts.maxGap) endRun();
    const xy = `${x(p.t).toFixed(1)},${y(p.v).toFixed(1)}`;
    run += runLength === 0 ? `M${xy}` : `L${xy}`;
    runLength += 1;
    prevT = p.t;
  }
  endRun();
  return runs.join("");
}

/**
 * Today's and this month's energy in the browser's timezone, from hourly UTC
 * buckets. Each bucket counts toward the local day its hour starts in.
 */
export function localEnergyTotals(
  hours: { t: number; wh: number }[],
  now: Date
): { todayWh: number; monthWh: number } {
  let todayWh = 0;
  let monthWh = 0;
  for (const { t, wh } of hours ?? []) {
    if (!Number.isFinite(t) || !Number.isFinite(wh)) continue;
    const at = new Date(t * 1000);
    if (
      at.getFullYear() !== now.getFullYear() ||
      at.getMonth() !== now.getMonth()
    )
      continue;
    monthWh += wh;
    if (at.getDate() === now.getDate()) todayWh += wh;
  }
  return { todayWh, monthWh };
}

export const whToKwh = (wh: number) => wh / 1000;

export function formatKwh(wh: number): string {
  const kwh = whToKwh(Number.isFinite(wh) ? wh : 0);
  if (kwh === 0) return "0 kWh";
  if (kwh < 1) return `${kwh.toFixed(3)} kWh`;
  if (kwh < 100) return `${kwh.toFixed(2)} kWh`;
  return `${Math.round(kwh).toLocaleString()} kWh`;
}

/** Largest electricity price accepted, per kWh. */
export const MAX_RATE = 100_000;

/** A user-entered price per kWh, or `null` if it's empty or not sensible. */
export function parseRate(input: string | null | undefined): number | null {
  const text = (input ?? "").trim();
  if (!/^\d{1,6}(\.\d{1,4})?$|^\.\d{1,4}$/.test(text)) return null;
  const rate = Number(text);
  return Number.isFinite(rate) && rate > 0 && rate <= MAX_RATE ? rate : null;
}

export function formatCost(wh: number, rate: number): string {
  const cost = whToKwh(wh) * rate;
  return cost < 0.01 && cost > 0 ? "<0.01" : cost.toFixed(2);
}
