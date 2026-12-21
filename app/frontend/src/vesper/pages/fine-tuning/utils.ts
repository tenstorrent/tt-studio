// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import type { StatusIndicatorState } from "@tenstorrent/vesper/status-indicator";
import { trainingTimestampToMs } from "@/src/api/trainingApi";
import { formatDateTime } from "@/src/vesper/utils/format";

/** How each training job status is labelled and drawn. */
export const JOB_STATUS: Record<
  string,
  { label: string; state: StatusIndicatorState; animated?: boolean }
> = {
  queued: { label: "Queued", state: "queued" },
  in_progress: { label: "Running", state: "progress", animated: true },
  completed: { label: "Completed", state: "ready" },
  failed: { label: "Failed", state: "error" },
  cancelling: { label: "Cancelling", state: "progress", animated: true },
  cancelled: { label: "Cancelled", state: "cancelled" },
};

/** Jobs the container is still working on, so the list keeps polling. */
export const ACTIVE_STATUSES = ["queued", "in_progress", "cancelling"];

/** Jobs that can still be cancelled. */
export const CANCELLABLE_STATUSES = ["queued", "in_progress"];

// A cancelling job can be deleted too: the container force-stops its worker first.
export const DELETABLE_STATUSES = [
  "completed",
  "failed",
  "cancelled",
  "cancelling",
];

/**
 * A timestamp from the training container (epoch seconds, epoch milliseconds
 * or ISO text) as `05/15/26, 1:15 PM`, or `---` when it can't be read.
 */
export function formatJobTime(
  value: number | string | null | undefined
): string {
  const ms = trainingTimestampToMs(value);
  return (ms === null ? null : formatDateTime(ms)) ?? "---";
}
