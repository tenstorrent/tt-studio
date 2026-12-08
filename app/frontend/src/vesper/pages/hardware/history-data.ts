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
  box_power_w: number | null;
}

export interface HistoryResponse {
  range: HistoryRange;
  /** Seconds each point covers */
  step_s: number;
  points: HistoryPoint[];
}

export interface EnergyResponse {
  today_wh: number;
  month_wh: number;
  all_time_wh: number;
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

export function seriesStats(series: SeriesPoint[]) {
  const values = series.map((p) => p.v).filter((v): v is number => v !== null);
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

export const whToKwh = (wh: number) => wh / 1000;

export function formatKwh(wh: number): string {
  const kwh = whToKwh(Number.isFinite(wh) ? wh : 0);
  if (kwh === 0) return "0 kWh";
  if (kwh < 1) return `${kwh.toFixed(3)} kWh`;
  if (kwh < 100) return `${kwh.toFixed(2)} kWh`;
  return `${Math.round(kwh).toLocaleString()} kWh`;
}

/** Largest electricity price accepted, per kWh. */
export const MAX_RATE = 100;

/** A user-entered price per kWh, or `null` if it's empty or not sensible. */
export function parseRate(input: string | null | undefined): number | null {
  const text = (input ?? "").trim();
  if (!/^\d{1,3}(\.\d{1,4})?$|^\.\d{1,4}$/.test(text)) return null;
  const rate = Number(text);
  return Number.isFinite(rate) && rate > 0 && rate <= MAX_RATE ? rate : null;
}

export function formatCost(wh: number, rate: number): string {
  const cost = whToKwh(wh) * rate;
  return cost < 0.01 && cost > 0 ? "<0.01" : cost.toFixed(2);
}
