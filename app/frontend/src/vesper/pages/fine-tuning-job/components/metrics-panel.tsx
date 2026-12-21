// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import type { ReactNode } from "react";
import {
  CartesianGrid,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { Typography } from "@tenstorrent/vesper/typography";
import type { TrainingMetricPoint } from "@/src/api/trainingApi";
import { EmptyPill } from "@/src/vesper/components/empty-pill";

// Series colours are Vesper palette tokens, which Vesper re-maps per theme, so
// the lines stay readable on the light and the dark surface. Blue and amber
// stay apart for common colour-vision deficiencies; the legend and the hover
// tooltip name each line, so colour is never the only cue.
const TRAIN_LOSS = "var(--vesper-color-sky-600)";
const VAL_LOSS = "var(--vesper-color-amber-600)";
const LEARNING_RATE = "var(--vesper-color-mint-600)";

const AXIS_TICK = {
  fill: "var(--vesper-color-text-tertiary)",
  fontSize: 12,
  fontFamily: "var(--vesper-font-mono)",
};
const AXIS_LINE = { stroke: "var(--vesper-color-border-secondary)" };
const GRID_STROKE = "var(--vesper-color-border-tertiary)";
const SURFACE = "var(--vesper-color-background-secondary)";

/** `0.123456` -> `0.123`, `0.00006` -> `6.00e-5` */
function formatValue(value: unknown, exponential = false): string {
  if (typeof value !== "number") return String(value ?? "");
  if (exponential) return value.toExponential(2);
  return String(Number(value.toPrecision(4)));
}

interface TooltipRow {
  name?: string | number;
  value?: unknown;
  color?: string;
}

/** The hover card of a chart: the step, then each line's value. */
function ChartTooltip({
  active,
  payload,
  label,
  exponential,
}: {
  active?: boolean;
  payload?: readonly TooltipRow[];
  label?: string | number;
  exponential?: boolean;
}) {
  if (!active || !payload || payload.length === 0) return null;
  return (
    <div className="flex flex-col gap-vesper-2 rounded-vesper-2 border border-vesper-border-primary bg-vesper-background-primary px-vesper-3 py-vesper-2 shadow-vesper-200">
      <Typography variant="label-xs-mono" className="text-vesper-text-tertiary">
        Step {label}
      </Typography>
      {payload.map((row) => (
        <div
          key={String(row.name)}
          className="flex items-center gap-vesper-3 whitespace-nowrap"
        >
          <span
            aria-hidden
            className="h-0.5 w-3 rounded-full"
            style={{ background: row.color }}
          />
          <Typography
            as="span"
            variant="label-sm"
            className="text-vesper-text-secondary"
          >
            {row.name}
          </Typography>
          <Typography
            as="span"
            variant="label-sm-mono"
            className="ml-auto pl-vesper-3 text-vesper-text-primary"
          >
            {formatValue(row.value, exponential)}
          </Typography>
        </div>
      ))}
    </div>
  );
}

function LegendItem({ color, label }: { color: string; label: string }) {
  return (
    <span className="flex items-center gap-vesper-2">
      <span
        aria-hidden
        className="h-0.5 w-4 rounded-full"
        style={{ background: color }}
      />
      <Typography
        as="span"
        variant="label-sm"
        className="text-vesper-text-secondary"
      >
        {label}
      </Typography>
    </span>
  );
}

function ChartCard({
  title,
  legend,
  children,
}: {
  title: string;
  legend?: ReactNode;
  children: ReactNode;
}) {
  return (
    <section className="flex flex-col gap-vesper-4 rounded-vesper-4 bg-vesper-background-secondary p-vesper-6">
      <div className="flex flex-wrap items-center justify-between gap-vesper-4">
        <Typography
          as="h3"
          variant="heading-xs"
          className="text-vesper-text-primary"
        >
          {title}
        </Typography>
        {legend && (
          <div className="flex items-center gap-vesper-6">{legend}</div>
        )}
      </div>
      {children}
    </section>
  );
}

/** One line over the steps; a lone point is drawn as a dot. */
function SeriesLine({
  metrics,
  dataKey,
  name,
  color,
}: {
  metrics: TrainingMetricPoint[];
  dataKey: string;
  name: string;
  color: string;
}) {
  const single = metrics.filter((m) => m[dataKey] != null).length === 1;
  return (
    <Line
      type="monotone"
      dataKey={dataKey}
      name={name}
      stroke={color}
      strokeWidth={2}
      dot={
        single ? { r: 3, fill: color, stroke: SURFACE, strokeWidth: 2 } : false
      }
      activeDot={{ r: 4, fill: color, stroke: SURFACE, strokeWidth: 2 }}
      connectNulls
      // polled data redraws every few seconds; animating each would flicker
      isAnimationActive={false}
    />
  );
}

function StepAxis() {
  return (
    <XAxis
      dataKey="global_step"
      tick={AXIS_TICK}
      tickLine={false}
      axisLine={AXIS_LINE}
      height={48}
      label={{
        value: "Step",
        position: "insideBottom",
        offset: 0,
        fill: "var(--vesper-color-text-tertiary)",
        fontSize: 12,
      }}
    />
  );
}

const CURSOR = { stroke: "var(--vesper-color-border-strong)", strokeWidth: 1 };

/** The loss curves, and the learning rate when the job records it. */
export function MetricsPanel({ metrics }: { metrics: TrainingMetricPoint[] }) {
  const hasLearningRate = metrics.some((m) => m.learning_rate != null);

  return (
    <div className="flex flex-col gap-vesper-6">
      <ChartCard
        title="Loss"
        legend={
          metrics.length > 0 && (
            <>
              <LegendItem color={TRAIN_LOSS} label="Train Loss" />
              <LegendItem color={VAL_LOSS} label="Val Loss" />
            </>
          )
        }
      >
        {metrics.length === 0 ? (
          <div className="flex h-56 items-center justify-center">
            <EmptyPill>No metrics data yet</EmptyPill>
          </div>
        ) : (
          <div role="img" aria-label="Train and validation loss by step">
            <ResponsiveContainer width="100%" height={350}>
              <LineChart data={metrics}>
                <CartesianGrid vertical={false} stroke={GRID_STROKE} />
                <StepAxis />
                <YAxis
                  tick={AXIS_TICK}
                  tickLine={false}
                  axisLine={false}
                  tickFormatter={(v) => formatValue(v)}
                />
                <Tooltip
                  content={<ChartTooltip />}
                  cursor={CURSOR}
                  isAnimationActive={false}
                />
                <SeriesLine
                  metrics={metrics}
                  dataKey="train_loss"
                  name="Train Loss"
                  color={TRAIN_LOSS}
                />
                <SeriesLine
                  metrics={metrics}
                  dataKey="val_loss"
                  name="Val Loss"
                  color={VAL_LOSS}
                />
              </LineChart>
            </ResponsiveContainer>
          </div>
        )}
      </ChartCard>

      {/* Learning rate (separate chart: its scale is nothing like the loss's) */}
      {hasLearningRate && (
        <ChartCard title="Learning Rate">
          <div role="img" aria-label="Learning rate by step">
            <ResponsiveContainer width="100%" height={250}>
              <LineChart data={metrics}>
                <CartesianGrid vertical={false} stroke={GRID_STROKE} />
                <StepAxis />
                <YAxis
                  width={70}
                  tick={AXIS_TICK}
                  tickLine={false}
                  axisLine={false}
                  tickFormatter={(v) => formatValue(v, true)}
                />
                <Tooltip
                  content={<ChartTooltip exponential />}
                  cursor={CURSOR}
                  isAnimationActive={false}
                />
                <SeriesLine
                  metrics={metrics}
                  dataKey="learning_rate"
                  name="Learning Rate"
                  color={LEARNING_RATE}
                />
              </LineChart>
            </ResponsiveContainer>
          </div>
        </ChartCard>
      )}
    </div>
  );
}
