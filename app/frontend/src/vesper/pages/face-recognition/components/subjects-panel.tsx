// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { Tag } from "@tenstorrent/vesper/tag";
import { Typography } from "@tenstorrent/vesper/typography";
import { cn } from "@/src/lib/utils";
import type { FaceDetection } from "../use-face-recognition";

/** Who is in front of the camera right now, and whether they are enrolled. */
export function SubjectsPanel({ detections }: { detections: FaceDetection[] }) {
  const faces = Array.isArray(detections) ? detections.filter(Boolean) : [];
  return (
    <section
      aria-label="Detected faces"
      className="flex flex-col gap-vesper-4 p-vesper-6 rounded-vesper-4 border border-vesper-border-secondary bg-vesper-background-primary"
    >
      <Typography
        as="h3"
        variant="heading-xs"
        className="text-vesper-text-primary"
      >
        {faces.length === 0
          ? "No faces detected"
          : `${faces.length} ${faces.length === 1 ? "face" : "faces"} detected`}
      </Typography>
      {faces.length === 0 ? (
        <Typography variant="copy-sm" className="text-vesper-text-tertiary">
          Faces show up here with how closely they match an enrolled person.
        </Typography>
      ) : (
        <ul className="flex flex-col gap-vesper-2">
          {faces.map((face, index) => {
            const identity = face.identity || "Unknown";
            const known = identity !== "Unknown";
            const similarity =
              typeof face.similarity === "number" ? face.similarity : 0;
            return (
              <li
                key={index}
                className={cn(
                  "flex items-center gap-vesper-3 px-vesper-3 py-vesper-2 rounded-vesper-2 border",
                  known
                    ? "border-transparent bg-vesper-tint-neutral-100"
                    : "border-vesper-border-error-subtle bg-vesper-background-error-subtle"
                )}
              >
                <Typography
                  as="span"
                  variant="label-sm-bold"
                  className={cn(
                    "flex-1 min-w-0 truncate",
                    known
                      ? "text-vesper-text-primary"
                      : "text-vesper-text-error"
                  )}
                >
                  {known ? identity : "Unidentified"}
                </Typography>
                <Typography
                  as="span"
                  variant="label-xs-mono"
                  className="tabular-nums text-vesper-text-secondary"
                >
                  {(similarity * 100).toFixed(1)}%
                </Typography>
                <Tag
                  size="sm"
                  variant={known ? "accent-subtle" : "danger-subtle"}
                >
                  {known ? "Match" : "No match"}
                </Tag>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
