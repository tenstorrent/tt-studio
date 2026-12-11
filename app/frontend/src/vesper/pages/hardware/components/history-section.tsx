// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useMemo, useState, type ReactNode } from "react";
import { TextInput } from "@tenstorrent/vesper/text-input";
import { Toggle } from "@tenstorrent/vesper/toggle";
import { Typography } from "@tenstorrent/vesper/typography";
import { cn } from "@/src/lib/utils";
import {
  useEnergyTotals,
  useHardwareHistory,
} from "@/src/vesper/hooks/use-hardware-history";
import {
  boxPowerSeries,
  formatCost,
  formatKwh,
  hottestChipSeries,
  localEnergyTotals,
  parseRate,
  RANGE_SECONDS,
  seriesStats,
  sparklinePath,
  type HistoryRange,
  type SeriesPoint,
} from "../history-data";

const RATE_STORAGE_KEY = "tt-studio:energy-price-per-kwh";
const CHART_WIDTH = 240;
const CHART_HEIGHT = 56;

function readStoredRate(): string {
  try {
    return localStorage.getItem(RATE_STORAGE_KEY) ?? "";
  } catch {
    return "";
  }
}

function storeRate(value: string) {
  try {
    if (value) localStorage.setItem(RATE_STORAGE_KEY, value);
    else localStorage.removeItem(RATE_STORAGE_KEY);
  } catch {
    // storage unavailable (private mode): the price just isn't remembered
  }
}

function Card({
  title,
  children,
  className,
}: {
  title: string;
  children: ReactNode;
  className?: string;
}) {
  return (
    <div
      className={cn(
        "flex flex-col gap-vesper-3 p-vesper-5 rounded-vesper-2 border border-vesper-border-secondary bg-vesper-background-primary",
        className
      )}
    >
      <Typography variant="label-xs" className="text-vesper-text-secondary">
        {title}
      </Typography>
      {children}
    </div>
  );
}

function SparklineCard({
  title,
  series,
  unit,
  digits,
  start,
  end,
  maxGap,
  colorClass,
  loading,
}: {
  title: string;
  series: SeriesPoint[];
  unit: string;
  digits: number;
  start: number;
  end: number;
  maxGap: number;
  colorClass: string;
  loading: boolean;
}) {
  const stats = seriesStats(series, start, end);
  const path = sparklinePath(series, {
    start,
    end,
    width: CHART_WIDTH,
    height: CHART_HEIGHT,
    maxGap,
  });
  const fmt = (v: number) => `${v.toFixed(digits)}${unit}`;

  return (
    <Card title={title}>
      <Typography
        variant="label-md-mono"
        className="text-vesper-text-primary"
        aria-live="polite"
      >
        {stats ? fmt(stats.latest) : "---"}
      </Typography>
      {path ? (
        <svg
          viewBox={`0 0 ${CHART_WIDTH} ${CHART_HEIGHT}`}
          preserveAspectRatio="none"
          className={cn("w-full h-14", colorClass)}
          role="img"
          aria-label={
            stats ? `${title}: ${fmt(stats.min)} to ${fmt(stats.max)}` : title
          }
        >
          <path
            d={path}
            fill="none"
            stroke="currentColor"
            strokeWidth={1.5}
            strokeLinejoin="round"
            strokeLinecap="round"
            vectorEffect="non-scaling-stroke"
          />
        </svg>
      ) : (
        <div className="h-14 flex items-center">
          <Typography variant="copy-xs" className="text-vesper-text-tertiary">
            {loading ? "Loading…" : "No samples recorded yet"}
          </Typography>
        </div>
      )}
      {stats && (
        <Typography
          variant="label-xs-mono"
          className="text-vesper-text-tertiary"
        >
          min {fmt(stats.min)} · max {fmt(stats.max)}
        </Typography>
      )}
    </Card>
  );
}

function EnergyRow({
  label,
  wh,
  rate,
}: {
  label: string;
  wh: number | undefined;
  rate: number | null;
}) {
  return (
    <div className="flex items-baseline justify-between gap-vesper-3">
      <Typography variant="label-xs" className="text-vesper-text-secondary">
        {label}
      </Typography>
      <Typography
        variant="label-xs-mono"
        className="text-vesper-text-primary text-right"
      >
        {wh === undefined ? "---" : formatKwh(wh)}
        {wh !== undefined && rate !== null && (
          <span className="text-vesper-text-tertiary">
            {" "}
            · cost {formatCost(wh, rate)}
          </span>
        )}
      </Typography>
    </div>
  );
}

function EnergyCard() {
  const energy = useEnergyTotals();
  const local = useMemo(
    () =>
      energy.data
        ? localEnergyTotals(energy.data.hours, new Date(energy.dataUpdatedAt))
        : null,
    [energy.data, energy.dataUpdatedAt]
  );
  const [rateInput, setRateInput] = useState(readStoredRate);
  const rate = parseRate(rateInput);
  const invalid = rateInput.trim() !== "" && rate === null;

  return (
    <Card title="Energy">
      <div className="flex flex-col gap-vesper-2">
        <EnergyRow label="Today" wh={local?.todayWh} rate={rate} />
        <EnergyRow label="This month" wh={local?.monthWh} rate={rate} />
        <EnergyRow label="All time" wh={energy.data?.all_time_wh} rate={rate} />
      </div>
      <TextInput
        size="sm"
        type="text"
        inputMode="decimal"
        maxLength={11}
        placeholder="Price per kWh"
        aria-label="Electricity price per kWh"
        variant={invalid ? "error" : "default"}
        value={rateInput}
        onChange={(e) => {
          setRateInput(e.target.value);
          storeRate(e.target.value.trim());
        }}
      />
      <Typography variant="copy-xs" className="text-vesper-text-tertiary">
        Chip (ASIC) power only. Excludes the host, fans and board overhead.
      </Typography>
    </Card>
  );
}

/** Chip power and temperature over the last hour or day, plus energy used. */
export function HistorySection() {
  const [range, setRange] = useState<HistoryRange>("1h");
  const history = useHardwareHistory(range);

  const { power, temp, start, end, maxGap } = useMemo(() => {
    const points = history.data?.points ?? [];
    // the server's clock, so a skewed browser clock doesn't shift the chart
    const end = history.data?.now ?? Date.now() / 1000;
    const step = history.data?.step_s ?? 10;
    return {
      power: boxPowerSeries(points),
      temp: hottestChipSeries(points),
      start: end - RANGE_SECONDS[range],
      end,
      // matches the server's energy gap rule
      maxGap: Math.max(step * 3, step + 35),
    };
  }, [history.data, range]);

  return (
    <section
      aria-label="Hardware history"
      className="w-full max-w-4xl mx-auto flex flex-col gap-vesper-4"
    >
      <div className="flex items-center justify-between gap-vesper-4">
        <Typography
          as="h2"
          variant="label-sm-mono"
          className="font-normal text-vesper-text-secondary"
        >
          History
        </Typography>
        <Toggle
          size="sm"
          options={[
            { value: "1h", text: "1 hour" },
            { value: "24h", text: "24 hours" },
          ]}
          value={range}
          onValueChange={(value) => setRange(value as HistoryRange)}
        />
      </div>
      {history.isError ? (
        <Typography variant="copy-xs" className="text-vesper-text-secondary">
          Couldn't load the hardware history.
        </Typography>
      ) : null}
      <div className="grid grid-cols-1 md:grid-cols-3 gap-vesper-4">
        <SparklineCard
          title="Chip power"
          series={power}
          unit=" W"
          digits={0}
          start={start}
          end={end}
          maxGap={maxGap}
          colorClass="text-vesper-icon-accent"
          loading={history.isPending}
        />
        <SparklineCard
          title="Hottest chip"
          series={temp}
          unit="°C"
          digits={1}
          start={start}
          end={end}
          maxGap={maxGap}
          colorClass="text-vesper-icon-warning"
          loading={history.isPending}
        />
        <EnergyCard />
      </div>
    </section>
  );
}
