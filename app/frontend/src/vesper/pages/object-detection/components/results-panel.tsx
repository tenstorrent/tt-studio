// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useState, type ReactNode } from "react";
import { IconButton } from "@tenstorrent/vesper/icon-button";
import { CaretDown, CaretUp } from "@tenstorrent/vesper/icons";
import { Table } from "@tenstorrent/vesper/table";
import { Typography } from "@tenstorrent/vesper/typography";
import { cn } from "@/src/lib/utils";
import { confidenceTone, TONE_TEXT } from "../confidence";
import type { DetectionResult } from "../types";

function Stat({ label, value }: { label: string; value: ReactNode }) {
  return (
    <div className="flex flex-col gap-vesper-1 p-vesper-3 rounded-vesper-2 bg-vesper-tint-neutral-100">
      <Typography
        as="span"
        variant="label-xs"
        className="text-vesper-text-tertiary"
      >
        {label}
      </Typography>
      <Typography
        as="span"
        variant="label-md-bold"
        className="font-vesper-mono tabular-nums whitespace-nowrap text-vesper-text-primary"
      >
        {value}
      </Typography>
    </div>
  );
}

function Coordinate({ label, value }: { label: string; value: number }) {
  return (
    <span className="whitespace-nowrap">
      {label} {value.toFixed(3)}
    </span>
  );
}

/** The numbers behind a detection run: image size, speed and a row per box. */
export function ResultsPanel({
  result,
  hoveredIndex,
  onHover,
  emptyText,
}: {
  result: DetectionResult;
  hoveredIndex: number | null;
  onHover(index: number | null): void;
  /** Shown while there is nothing to list yet */
  emptyText: string;
}) {
  const [expanded, setExpanded] = useState<Set<number>>(new Set());
  const { boxes, metadata } = result;

  const toggle = (index: number) =>
    setExpanded((prev) => {
      const next = new Set(prev);
      if (!next.delete(index)) next.add(index);
      return next;
    });

  return (
    <section
      aria-label="Detection results"
      className="flex flex-col gap-vesper-6 p-vesper-6 rounded-vesper-4 border border-vesper-border-secondary bg-vesper-background-primary"
    >
      <Typography
        as="h3"
        variant="heading-xs"
        className="text-vesper-text-primary"
      >
        Detection results
      </Typography>

      {metadata && (
        <div className="grid grid-cols-3 gap-vesper-3">
          <Stat label="Size" value={`${metadata.width} × ${metadata.height}`} />
          <Stat label="FPS" value={Number(metadata.inferenceTime).toFixed(1)} />
          <Stat label="Objects" value={boxes.length} />
        </div>
      )}

      {boxes.length === 0 ? (
        <Typography
          variant="copy-sm"
          className="py-vesper-8 text-center text-vesper-text-tertiary"
        >
          {metadata ? "No objects were detected." : emptyText}
        </Typography>
      ) : (
        <div className="max-h-[28rem] overflow-auto -mx-vesper-2">
          <Table aria-label="Detected objects" className="w-full">
            <thead>
              <tr>
                <th className="w-10">
                  <span className="sr-only">Details</span>
                </th>
                <th>Object</th>
                <th className="text-right">Confidence</th>
              </tr>
            </thead>
            <tbody>
              {boxes.map((detection, index) => {
                const open = expanded.has(index);
                return (
                  <tr
                    key={index}
                    data-testid="detection-row"
                    className={cn(
                      "align-top",
                      index === hoveredIndex &&
                        "[&>td]:bg-vesper-background-accent-subtle!"
                    )}
                    onMouseEnter={() => onHover(index)}
                    onMouseLeave={() => onHover(null)}
                  >
                    <td>
                      <IconButton
                        type="button"
                        size="xs"
                        variant="ghost"
                        icon={open ? <CaretUp /> : <CaretDown />}
                        aria-expanded={open}
                        aria-label={`${open ? "Hide" : "Show"} details for ${detection.name}`}
                        onClick={() => toggle(index)}
                      />
                    </td>
                    <td>
                      <div className="flex flex-col gap-vesper-2">
                        <span>{detection.name}</span>
                        {open && (
                          <Typography
                            as="span"
                            variant="label-xs-mono"
                            className="flex flex-wrap gap-x-vesper-3 gap-y-vesper-1 text-vesper-text-tertiary"
                          >
                            <span className="whitespace-nowrap">
                              ID {detection.class}
                            </span>
                            <Coordinate label="x-min" value={detection.xmin} />
                            <Coordinate label="y-min" value={detection.ymin} />
                            <Coordinate label="x-max" value={detection.xmax} />
                            <Coordinate label="y-max" value={detection.ymax} />
                          </Typography>
                        )}
                      </div>
                    </td>
                    <td
                      className={cn(
                        "text-right font-vesper-mono tabular-nums",
                        TONE_TEXT[confidenceTone(detection.confidence)]
                      )}
                    >
                      {(detection.confidence * 100).toFixed(1)}%
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </Table>
        </div>
      )}
    </section>
  );
}
