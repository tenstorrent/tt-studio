// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { Typography } from "@tenstorrent/vesper/typography";
import { cn } from "@/src/lib/utils";
import { confidenceTone, TONE_BORDER, TONE_LABEL } from "../confidence";
import type { Detection } from "../types";

/**
 * Boxes and name tags drawn over a picture or video. Detections come back as
 * fractions of the media's size, so the boxes are positioned in percent: place
 * this inside a wrapper that is exactly as large as the media and it stays
 * aligned however that wrapper is resized.
 */
export function DetectionOverlay({
  detections,
  hoveredIndex,
  onHover,
}: {
  detections: Detection[];
  hoveredIndex: number | null;
  onHover(index: number | null): void;
}) {
  return (
    <div className="absolute inset-0 pointer-events-none">
      {detections.map((detection, index) => {
        const tone = confidenceTone(detection.confidence);
        const hovered = index === hoveredIndex;
        return (
          <div
            key={index}
            data-testid="detection-box"
            className={cn(
              "absolute border-2 rounded-vesper-half pointer-events-auto transition-colors duration-vesper-fast",
              hovered
                ? "z-10 border-vesper-border-accent-base bg-vesper-background-accent-base/25"
                : TONE_BORDER[tone]
            )}
            style={{
              left: `${detection.xmin * 100}%`,
              top: `${detection.ymin * 100}%`,
              width: `${(detection.xmax - detection.xmin) * 100}%`,
              height: `${(detection.ymax - detection.ymin) * 100}%`,
            }}
            onMouseEnter={() => onHover(index)}
            onMouseLeave={() => onHover(null)}
          >
            <Typography
              as="span"
              variant="label-xxs-bold"
              className={cn(
                "absolute top-0 left-0 whitespace-nowrap px-vesper-1 py-vesper-half rounded-br-vesper-1 text-vesper-text-on-color",
                hovered ? "bg-vesper-background-accent-base" : TONE_LABEL[tone]
              )}
            >
              {detection.name} {(detection.confidence * 100).toFixed(0)}%
            </Typography>
          </div>
        );
      })}
    </div>
  );
}
