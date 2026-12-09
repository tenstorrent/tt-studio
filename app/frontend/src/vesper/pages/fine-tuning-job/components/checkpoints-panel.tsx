// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useState, type ReactNode } from "react";
import { Button } from "@tenstorrent/vesper/button";
import { IconButton } from "@tenstorrent/vesper/icon-button";
import { Bolt, Download, Spinner, Trash } from "@tenstorrent/vesper/icons";
import { StatusIndicator } from "@tenstorrent/vesper/status-indicator";
import { Table } from "@tenstorrent/vesper/table";
import { Tag } from "@tenstorrent/vesper/tag";
import { Tooltip } from "@tenstorrent/vesper/tooltip";
import { Typography } from "@tenstorrent/vesper/typography";
import {
  getCheckpointDownloadUrl,
  type TrainingCheckpoint,
} from "@/src/api/trainingApi";
import { EmptyPill } from "@/src/vesper/components/empty-pill";
import { ConfirmModal } from "@/src/vesper/pages/fine-tuning/components/confirm-modal";
import { formatJobTime } from "@/src/vesper/pages/fine-tuning/utils";
import { formatFileSize } from "@/src/vesper/utils/format";

/** The outcome of promoting (merging) a checkpoint during this visit. */
export type MergeStatus = { status: string; message?: string };

const MONO_STATUS =
  "[&_.vesper-status-indicator-label]:font-vesper-mono [&_.vesper-status-indicator-label]:text-xs";

/** Where a checkpoint stands as an inference-ready (promoted) model. */
function PromotionState({
  status,
  promoted,
}: {
  status: MergeStatus | undefined;
  promoted: boolean;
}) {
  // No live merge activity this session: fall back to the persistent on-disk
  // promotion state.
  if (!status) {
    return promoted ? (
      <StatusIndicator className={MONO_STATUS} state="ready" label="Promoted" />
    ) : null;
  }
  if (status.status === "in_progress" || status.status === "pending") {
    return (
      <StatusIndicator
        className={MONO_STATUS}
        state="progress"
        label={status.status === "pending" ? "Still merging…" : "Merging…"}
        animated
      />
    );
  }
  if (status.status === "completed") {
    return (
      <StatusIndicator className={MONO_STATUS} state="ready" label="Promoted" />
    );
  }
  if (status.status === "failed" || status.status === "cancelled") {
    const label = status.status === "cancelled" ? "Cancelled" : "Merge failed";
    return status.message ? (
      <Tooltip content={status.message} maxWidth={420}>
        <Tag size="sm" variant="danger-subtle" as="button" type="button">
          {label}
        </Tag>
      </Tooltip>
    ) : (
      <Tag size="sm" variant="danger-subtle">
        {label}
      </Tag>
    );
  }
  return null;
}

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

/** The job's saved checkpoints, with promoting to inference and download. */
export function CheckpointsPanel({
  jobId,
  checkpoints,
  mergeStatus,
  mergeIdsByCkpt,
  promotingCkptId,
  deletingCkptId,
  onPromote,
  onDeleteMerged,
}: {
  jobId: string;
  checkpoints: TrainingCheckpoint[];
  mergeStatus: Record<string, MergeStatus>;
  /** Merge job ids per promoted checkpoint (several after a re-promote) */
  mergeIdsByCkpt: Record<string, string[]>;
  /** The checkpoint being promoted right now, if any */
  promotingCkptId: string | null;
  /** The checkpoint whose promoted models are being deleted, if any */
  deletingCkptId: string | null;
  onPromote(ckptId: string): void;
  onDeleteMerged(ckptId: string): void;
}) {
  // the checkpoint whose promoted model is waiting on delete confirmation
  const [confirmDelete, setConfirmDelete] = useState<string | null>(null);

  return (
    <section className="flex flex-col gap-vesper-4">
      <Typography
        as="h3"
        variant="heading-xs"
        className="text-vesper-text-primary"
      >
        Checkpoints
      </Typography>
      {checkpoints.length === 0 ? (
        <div className="flex h-56 items-center justify-center rounded-vesper-4 bg-vesper-background-secondary">
          <EmptyPill>No checkpoints saved yet</EmptyPill>
        </div>
      ) : (
        <div className="overflow-x-auto">
          <Table aria-label="Checkpoints" className="w-full min-w-[56rem]">
            <thead>
              <tr>
                {["Step", "Epoch", "Metrics", "Size", "Created"].map(
                  (column) => (
                    <th key={column} scope="col">
                      <Typography as="span" variant="label-md">
                        {column}
                      </Typography>
                    </th>
                  )
                )}
                <th scope="col">
                  <span className="sr-only">Actions</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {checkpoints.map((ckpt) => {
                const promoted = ckpt.id in mergeIdsByCkpt;
                return (
                  <tr key={ckpt.id}>
                    <td className="font-vesper-mono">
                      <Typography as="span" variant="copy-sm-mono">
                        {ckpt.step}
                      </Typography>
                    </td>
                    <Cell>{ckpt.epoch ?? "---"}</Cell>
                    <td>
                      {ckpt.metrics ? (
                        <span className="flex flex-wrap gap-vesper-1">
                          {Object.entries(ckpt.metrics).map(([k, v]) => (
                            <Tag key={k} size="sm">
                              {k}:{" "}
                              {typeof v === "number" ? v.toFixed(4) : String(v)}
                            </Tag>
                          ))}
                        </span>
                      ) : (
                        <span className="text-vesper-text-tertiary">---</span>
                      )}
                    </td>
                    <Cell className="whitespace-nowrap text-vesper-text-secondary">
                      {ckpt.size_bytes != null
                        ? formatFileSize(ckpt.size_bytes)
                        : "---"}
                    </Cell>
                    <Cell className="whitespace-nowrap text-vesper-text-secondary">
                      {formatJobTime(ckpt.created_at)}
                    </Cell>
                    <td>
                      <div className="flex items-center justify-end gap-vesper-4">
                        <PromotionState
                          status={mergeStatus[ckpt.id]}
                          promoted={promoted}
                        />
                        {promoted && (
                          <Tooltip content="Delete promoted model">
                            <IconButton
                              type="button"
                              size="xs"
                              variant="danger"
                              icon={
                                deletingCkptId === ckpt.id ? (
                                  <Spinner className="animate-spin" />
                                ) : (
                                  <Trash />
                                )
                              }
                              aria-label={`Delete promoted model for step ${ckpt.step}`}
                              disabled={
                                promotingCkptId !== null ||
                                deletingCkptId !== null
                              }
                              onClick={() => setConfirmDelete(ckpt.id)}
                            />
                          </Tooltip>
                        )}
                        <Tooltip content="Merge this adapter into its base model so it can be deployed for inference">
                          <Button
                            type="button"
                            size="xs"
                            variant="subtle"
                            iconLeft={
                              promotingCkptId === ckpt.id ? (
                                <Spinner className="animate-spin" />
                              ) : (
                                <Bolt />
                              )
                            }
                            onClick={() => onPromote(ckpt.id)}
                            disabled={
                              promotingCkptId !== null ||
                              deletingCkptId === ckpt.id
                            }
                          >
                            {promoted ? "Re-promote" : "Promote for inference"}
                          </Button>
                        </Tooltip>
                        <Button
                          as="a"
                          size="xs"
                          variant="subtle"
                          iconLeft={<Download />}
                          href={getCheckpointDownloadUrl(jobId, ckpt.id)}
                          download={`training_job_${jobId.slice(0, 6)}_${ckpt.id}.zip`}
                          className="whitespace-nowrap"
                        >
                          Download
                        </Button>
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </Table>
        </div>
      )}
      <ConfirmModal
        open={confirmDelete !== null}
        title="Delete promoted model?"
        description="This permanently deletes the merged model made from this checkpoint. The checkpoint itself is kept and can be promoted again."
        confirmText="Delete"
        onClose={() => setConfirmDelete(null)}
        onConfirm={() => {
          if (confirmDelete) onDeleteMerged(confirmDelete);
        }}
      />
    </section>
  );
}
