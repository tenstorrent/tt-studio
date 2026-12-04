// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import type { ReactNode } from "react";
import { Link, useNavigate } from "react-router-dom";
import { Button } from "@tenstorrent/vesper/button";
import { IconButton } from "@tenstorrent/vesper/icon-button";
import { Close, Spinner, Trash } from "@tenstorrent/vesper/icons";
import { ProgressBar } from "@tenstorrent/vesper/progress-bar";
import { Skeleton } from "@tenstorrent/vesper/skeleton";
import { Table } from "@tenstorrent/vesper/table";
import { Tooltip } from "@tenstorrent/vesper/tooltip";
import { Typography } from "@tenstorrent/vesper/typography";
import { getJobDataset, type TrainingJob } from "@/src/api/trainingApi";
import { EmptyPill } from "@/src/vesper/components/empty-pill";
import {
  CANCELLABLE_STATUSES,
  DELETABLE_STATUSES,
  formatJobTime,
} from "../utils";
import { JobStatus } from "./job-status";

const COLUMNS = ["Job ID", "Model", "Dataset", "Status", "Created", "Progress"];

function Cell({
  children,
  className,
}: {
  children: ReactNode;
  className?: string;
}) {
  return (
    <td className={className}>
      <Typography
        as="span"
        variant="copy-sm"
        className="text-vesper-text-primary"
      >
        {children}
      </Typography>
    </td>
  );
}

function Progress({ job }: { job: TrainingJob }) {
  if (!job.progress) {
    return <span className="text-vesper-text-tertiary">---</span>;
  }
  const { current_step, total_steps } = job.progress;
  const percent =
    total_steps > 0
      ? Math.min(100, Math.max(0, (current_step / total_steps) * 100))
      : 0;
  return (
    <span className="flex flex-col gap-vesper-2 w-28">
      <span className="font-vesper-mono text-xs text-vesper-text-secondary">
        {current_step} / {total_steps}
      </span>
      <ProgressBar
        size="sm"
        value={percent}
        aria-label={`Step ${current_step} of ${total_steps}`}
      />
    </span>
  );
}

/** The fine-tuning jobs, newest first; selecting one opens its detail page. */
export function JobsTable({
  jobs,
  loading,
  deletingJobId,
  onCancel,
  onDelete,
}: {
  jobs: TrainingJob[];
  loading: boolean;
  /** The job being deleted right now, if any; deleting is one at a time */
  deletingJobId: string | null;
  onCancel(jobId: string): void;
  onDelete(job: TrainingJob): void;
}) {
  const navigate = useNavigate();

  return (
    <div data-tour="training-jobs-table" className="overflow-x-auto">
      <Table aria-label="Fine-tuning jobs" className="w-full min-w-[56rem]">
        <thead>
          <tr>
            {COLUMNS.map((column) => (
              <th key={column} scope="col">
                <Typography as="span" variant="label-md">
                  {column}
                </Typography>
              </th>
            ))}
            <th scope="col">
              <span className="sr-only">Actions</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {loading &&
            Array.from({ length: 3 }).map((_, i) => (
              <tr key={i}>
                <td colSpan={COLUMNS.length + 1}>
                  <Skeleton height={32} />
                </td>
              </tr>
            ))}
          {!loading && jobs.length === 0 && (
            <tr className="[&>td]:bg-transparent!">
              <td colSpan={COLUMNS.length + 1} className="h-56 text-center">
                <div className="flex flex-col items-center gap-vesper-3">
                  <EmptyPill>No fine-tuning jobs yet</EmptyPill>
                  <Typography
                    variant="copy-sm"
                    className="text-vesper-text-secondary"
                  >
                    Start one with &quot;New fine-tuning job&quot;.
                  </Typography>
                </div>
              </td>
            </tr>
          )}
          {jobs.map((job) => {
            const deleting = deletingJobId === job.id;
            return (
              <tr
                key={job.id}
                className={
                  "cursor-pointer hover:[&>td]:bg-vesper-state-neutral-hover" +
                  (deleting ? " opacity-50" : "")
                }
                onClick={() => navigate(`/training/${job.id}`)}
              >
                <td className="whitespace-nowrap">
                  <Link
                    to={`/training/${job.id}`}
                    onClick={(e) => e.stopPropagation()}
                    className="font-vesper-mono text-xs text-vesper-text-primary underline decoration-vesper-border-primary underline-offset-2 hover:decoration-vesper-border-strong"
                  >
                    {job.id.slice(0, 8)}
                  </Link>
                </td>
                <Cell className="font-medium">{job.model}</Cell>
                <Cell>{getJobDataset(job)}</Cell>
                <td className="whitespace-nowrap">
                  <JobStatus status={job.status} />
                </td>
                <Cell className="whitespace-nowrap text-vesper-text-secondary">
                  {formatJobTime(job.created_at)}
                </Cell>
                <td>
                  <Progress job={job} />
                </td>
                {/* Clicks here must not open the job. */}
                <td onClick={(e) => e.stopPropagation()}>
                  <div className="flex items-center justify-end gap-vesper-4">
                    {CANCELLABLE_STATUSES.includes(job.status) && (
                      <Button
                        type="button"
                        size="xs"
                        variant="subtle"
                        iconLeft={<Close />}
                        onClick={() => onCancel(job.id)}
                      >
                        Cancel
                      </Button>
                    )}
                    {DELETABLE_STATUSES.includes(job.status) && (
                      <Tooltip content={deleting ? "Deleting…" : "Delete job"}>
                        <IconButton
                          type="button"
                          size="xs"
                          variant="danger"
                          icon={
                            deleting ? (
                              <Spinner className="animate-spin" />
                            ) : (
                              <Trash />
                            )
                          }
                          aria-label={`Delete job ${job.id.slice(0, 8)}`}
                          disabled={deletingJobId !== null}
                          onClick={() => onDelete(job)}
                        />
                      </Tooltip>
                    )}
                  </div>
                </td>
              </tr>
            );
          })}
        </tbody>
      </Table>
    </div>
  );
}
