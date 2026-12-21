// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

/** How sure the model is: green above 70%, amber above 50%, red below. */
export type ConfidenceTone = "high" | "medium" | "low";

export function confidenceTone(confidence: number): ConfidenceTone {
  if (confidence > 0.7) return "high";
  if (confidence > 0.5) return "medium";
  return "low";
}

/** Outline of a box drawn over the picture */
export const TONE_BORDER: Record<ConfidenceTone, string> = {
  high: "border-vesper-border-success-base",
  medium: "border-vesper-border-warning-base",
  low: "border-vesper-border-error-base",
};

/** Filled name tag of a box drawn over the picture */
export const TONE_LABEL: Record<ConfidenceTone, string> = {
  high: "bg-vesper-background-success-base",
  medium: "bg-vesper-background-warning-base",
  low: "bg-vesper-background-error-base",
};

/** Confidence figure in the results list */
export const TONE_TEXT: Record<ConfidenceTone, string> = {
  high: "text-vesper-text-success",
  medium: "text-vesper-text-warning",
  low: "text-vesper-text-error",
};
