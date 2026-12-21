// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useQuery } from "@tanstack/react-query";
import {
  fetchMergedCheckpoints,
  fetchTrainingJob,
  fetchTrainingJobCheckpoints,
  fetchTrainingJobLogs,
  fetchTrainingJobMetrics,
  type TrainingCheckpoint,
  type TrainingJob,
  type TrainingLogEntry,
  type TrainingMetricPoint,
} from "@/src/api/trainingApi";

/** Poll while the job is moving; a settled job only refreshes on request. */
const POLL_MS = 5_000;
const POLLING_STATUSES = ["queued", "in_progress", "cancelling"];

export const TERMINAL_STATUSES = ["completed", "failed", "cancelled"];

export interface JobDetail {
  job: TrainingJob;
  metrics: TrainingMetricPoint[];
  logs: TrainingLogEntry[];
  checkpoints: TrainingCheckpoint[];
}

export const jobDetailQueryKey = (jobId: string | undefined) => [
  "training-job",
  jobId,
];
export const mergedCheckpointsQueryKey = ["training-merged-checkpoints"];

async function loadJobDetail(jobId: string): Promise<JobDetail> {
  const [job, metrics, logs, checkpoints] = await Promise.all([
    fetchTrainingJob(jobId),
    fetchTrainingJobMetrics(jobId),
    fetchTrainingJobLogs(jobId),
    fetchTrainingJobCheckpoints(jobId),
  ]);
  return { job, metrics, logs, checkpoints };
}

/** The job, its loss metrics, logs and checkpoints, refreshed while it runs. */
export function useJobDetail(jobId: string | undefined) {
  return useQuery({
    queryKey: jobDetailQueryKey(jobId),
    queryFn: () => loadJobDetail(jobId!),
    enabled: !!jobId,
    refetchInterval: (query) => {
      const job = query.state.data?.job;
      // a job that hasn't loaded yet keeps being retried
      if (!job) return POLL_MS;
      return POLLING_STATUSES.includes(job.status) ? POLL_MS : false;
    },
    // an unreachable container is reported right away, not after retries
    retry: false,
  });
}

/**
 * The checkpoints merged (promoted) into base-model weights on the training
 * volume. Best-effort: when this fails (e.g. the inference server is
 * unreachable) the last known list stays and the page keeps working.
 */
export function useMergedCheckpoints(enabled: boolean, polling: boolean) {
  return useQuery({
    queryKey: mergedCheckpointsQueryKey,
    queryFn: () => fetchMergedCheckpoints(),
    enabled,
    refetchInterval: polling ? POLL_MS : false,
    retry: false,
  });
}

type ErrorShape = {
  response?: { status?: number; data?: { error?: string } };
};

/** What is wrong with reaching the job, if it is the container's fault. */
export function describeConnectionError(err: unknown): string | null {
  const status = (err as ErrorShape)?.response?.status;
  const message = (err as ErrorShape)?.response?.data?.error;
  if (status === 502 || status === 504) {
    return "Fine-tuning container is not reachable. It may have stopped or restarted.";
  }
  if (status === 404 && message?.includes("No running fine-tuning container")) {
    return "Fine-tuning container is no longer running. The job data is unavailable.";
  }
  return null;
}
