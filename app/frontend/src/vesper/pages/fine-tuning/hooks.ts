// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useQuery } from "@tanstack/react-query";
import {
  fetchTrainingJobs,
  trainingTimestampToMs,
  type TrainingJob,
} from "@/src/api/trainingApi";
import { ACTIVE_STATUSES } from "./utils";

export const TRAINING_JOBS_QUERY_KEY = ["training-jobs"];

/** Poll faster while a job is moving, slower once everything has settled. */
const ACTIVE_POLL_MS = 10_000;
const IDLE_POLL_MS = 30_000;

type ErrorShape = {
  response?: { status?: number; data?: { error?: string } };
};

/** What is wrong with the fine-tuning service, as the page shows it. */
export type JobsProblem =
  | { kind: "no-container" }
  | { kind: "unavailable"; message: string };

export function describeJobsProblem(err: unknown): JobsProblem {
  const status = (err as ErrorShape)?.response?.status;
  const error = (err as ErrorShape)?.response?.data?.error;
  if (status === 404 && error?.includes("No running fine-tuning container")) {
    return { kind: "no-container" };
  }
  if (status === 502) {
    return {
      kind: "unavailable",
      message:
        "Fine-tuning container is not reachable. It may be starting up or has stopped.",
    };
  }
  return {
    kind: "unavailable",
    message: error || "Failed to connect to fine-tuning service.",
  };
}

async function loadJobs(): Promise<TrainingJob[]> {
  try {
    const data = await fetchTrainingJobs();
    const createdMs = (job: TrainingJob) =>
      trainingTimestampToMs(job.created_at) ?? 0;
    return [...data].sort((a, b) => createdMs(b) - createdMs(a));
  } catch (err) {
    const status = (err as ErrorShape)?.response?.status;
    if (status !== 404 && status !== 502) {
      console.error("Failed to fetch training jobs:", err);
    }
    throw err;
  }
}

/** Every fine-tuning job, newest first. */
export function useTrainingJobs() {
  return useQuery({
    queryKey: TRAINING_JOBS_QUERY_KEY,
    queryFn: loadJobs,
    refetchInterval: (query) =>
      query.state.data?.some((job) => ACTIVE_STATUSES.includes(job.status))
        ? ACTIVE_POLL_MS
        : IDLE_POLL_MS,
    // an unreachable container is reported right away, not after retries
    retry: false,
  });
}
