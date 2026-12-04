// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

export type VideoGenPhase =
  | "queued"
  | "in_progress"
  | "completed"
  | "failed"
  | "cancelled";

/** One prompt and what became of it. */
export interface VideoGeneration {
  id: string;
  prompt: string;
  status: "pending" | "done" | "error" | "cancelled";
  /** Object URL of the finished video */
  video?: string;
  error?: string;
}

/** The running job: the phase the server last reported and when it started. */
export interface VideoGenProgress {
  phase: VideoGenPhase;
  startedAt: number;
}
