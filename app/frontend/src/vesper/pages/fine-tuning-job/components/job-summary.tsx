// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import type { ReactNode } from "react";
import { Admonition } from "@tenstorrent/vesper/admonition";
import { ProgressBar } from "@tenstorrent/vesper/progress-bar";
import { Tag } from "@tenstorrent/vesper/tag";
import { Typography } from "@tenstorrent/vesper/typography";
import {
  getJobDataset,
  getJobErrorMessage,
  type TrainingJob,
} from "@/src/api/trainingApi";
import { JobStatus } from "@/src/vesper/pages/fine-tuning/components/job-status";
import { formatJobTime } from "@/src/vesper/pages/fine-tuning/utils";

const HIDDEN_CONFIG_KEYS = [
  "lora_task_type",
  "ignored_index",
  "column_mapping",
];

// Staged paths are container-internal; only the file name means anything to
// the user.
const DATASET_PATH_LABELS: Record<string, string> = {
  train_dataset_path: "train dataset",
  val_dataset_path: "eval dataset",
};

/** The job's hyperparameters, minus what only the container cares about. */
function visibleConfig(job: TrainingJob): [string, unknown][] {
  const config = job.config ?? job.request_parameters;
  if (!config || Object.keys(config).length === 0) return [];
  return Object.entries(config)
    .filter(([k]) => !HIDDEN_CONFIG_KEYS.includes(k))
    .flatMap(([k, v]): [string, unknown][] => {
      if (!(k in DATASET_PATH_LABELS)) return [[k, v]];
      if (typeof v !== "string" || !v) return [];
      return [[DATASET_PATH_LABELS[k], v.split("/").pop() || v]];
    });
}

function Fact({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex flex-col gap-vesper-1 min-w-0">
      <Typography variant="label-sm" className="text-vesper-text-tertiary">
        {label}
      </Typography>
      <Typography
        as="div"
        variant="copy-sm"
        className="break-words text-vesper-text-primary"
      >
        {children}
      </Typography>
    </div>
  );
}

/** Who the job is, where it stands, and what it was started with. */
export function JobSummary({
  job,
  displayStatus,
}: {
  job: TrainingJob;
  /** The status to show, which may be ahead of the job's own (see the page) */
  displayStatus: string;
}) {
  const entries = visibleConfig(job);
  const progress = job.progress;
  const percent =
    progress && progress.total_steps > 0
      ? Math.min(
          100,
          Math.max(0, (progress.current_step / progress.total_steps) * 100)
        )
      : null;

  return (
    <section
      aria-label="Job summary"
      className="flex flex-col gap-vesper-6 rounded-vesper-4 bg-vesper-background-secondary p-vesper-6"
    >
      <div className="flex flex-wrap items-center justify-between gap-vesper-4">
        <Typography
          as="h2"
          variant="heading-xs"
          className="text-vesper-text-primary"
        >
          Job{" "}
          <span className="font-vesper-mono text-vesper-text-secondary">
            {job.id.slice(0, 12)}
          </span>
        </Typography>
        <JobStatus status={displayStatus} />
      </div>

      <div className="grid grid-cols-2 gap-x-vesper-8 gap-y-vesper-4 sm:grid-cols-4">
        <Fact label="Model">{job.model}</Fact>
        <Fact label="Dataset">{getJobDataset(job)}</Fact>
        <Fact label="Created">{formatJobTime(job.created_at)}</Fact>
        {job.completed_at && (
          <Fact label="Completed">{formatJobTime(job.completed_at)}</Fact>
        )}
        {progress && (
          <Fact label="Progress">
            <span className="flex flex-col gap-vesper-2">
              <span>
                Step {progress.current_step} / {progress.total_steps}
              </span>
              {percent !== null && (
                <ProgressBar
                  size="sm"
                  value={percent}
                  aria-label={`Step ${progress.current_step} of ${progress.total_steps}`}
                />
              )}
            </span>
          </Fact>
        )}
      </div>

      {job.error && (
        <Admonition variant="danger" size="sm" subtle>
          <span className="flex flex-col gap-vesper-1">
            <strong>Error</strong>
            <span className="font-vesper-mono text-xs whitespace-pre-wrap break-words">
              {getJobErrorMessage(job.error)}
            </span>
          </span>
        </Admonition>
      )}

      {/* Hyperparameters summary */}
      {entries.length > 0 && (
        <div className="flex flex-col gap-vesper-3 border-t border-vesper-border-tertiary pt-vesper-4">
          <Typography variant="label-sm" className="text-vesper-text-tertiary">
            Configuration
          </Typography>
          <div className="flex flex-wrap gap-vesper-2">
            {entries.map(([k, v]) => (
              <Tag key={k} size="sm">
                <span className="text-vesper-text-secondary">{k}:</span>{" "}
                {String(v)}
              </Tag>
            ))}
          </div>
        </div>
      )}
    </section>
  );
}
