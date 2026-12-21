// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useEffect, useRef, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { useQueryClient } from "@tanstack/react-query";
import { Admonition } from "@tenstorrent/vesper/admonition";
import { Button } from "@tenstorrent/vesper/button";
import { Close, Reset, Spinner, Trash } from "@tenstorrent/vesper/icons";
import {
  TabPanel,
  TabsList,
  TabsRoot,
  TabTrigger,
} from "@tenstorrent/vesper/tabs";
import { addToast } from "@tenstorrent/vesper/toast";
import { Typography } from "@tenstorrent/vesper/typography";
import {
  cancelTrainingJob,
  deleteMergedModel,
  deleteTrainingJob,
  fetchTrainingJob,
  getApiErrorMessage,
  getJobErrorMessage,
  normalizeMergedCheckpoint,
  promoteCheckpoint,
  type TrainingJob,
} from "@/src/api/trainingApi";
import { cn } from "@/src/lib/utils";
import { BackButton } from "@/src/vesper/components/back-button";
import { EmptyPill } from "@/src/vesper/components/empty-pill";
import { ConfirmModal } from "@/src/vesper/pages/fine-tuning/components/confirm-modal";
import {
  CheckpointsPanel,
  type MergeStatus,
} from "./components/checkpoints-panel";
import { JobSummary } from "./components/job-summary";
import { LogsPanel } from "./components/logs-panel";
import { MetricsPanel } from "./components/metrics-panel";
import {
  describeConnectionError,
  jobDetailQueryKey,
  TERMINAL_STATUSES,
  useJobDetail,
  useMergedCheckpoints,
  type JobDetail,
} from "./hooks";

const TRAINING_PATH = "/training";

export default function FineTuningJobPage() {
  const { jobId } = useParams<{ jobId: string }>();
  const navigate = useNavigate();
  const queryClient = useQueryClient();

  const detail = useJobDetail(jobId);
  const job = detail.data?.job ?? null;
  const metrics = detail.data?.metrics ?? [];
  const logs = detail.data?.logs ?? [];
  const checkpoints = detail.data?.checkpoints ?? [];
  const connectionError = detail.isError
    ? describeConnectionError(detail.error)
    : null;

  const [cancelRequested, setCancelRequested] = useState(false);
  // Checkpoint id currently being promoted (merged) into a full base-model checkpoint.
  const [promotingCkptId, setPromotingCkptId] = useState<string | null>(null);
  const [deletingJob, setDeletingJob] = useState(false);
  const [confirmDeleteJob, setConfirmDeleteJob] = useState(false);
  // Checkpoint whose promoted (merged) models are being deleted.
  const [deletingCkptId, setDeletingCkptId] = useState<string | null>(null);
  // Per-checkpoint merge outcome, surfaced inline next to the Promote button.
  const [mergeStatus, setMergeStatus] = useState<Record<string, MergeStatus>>(
    {}
  );
  // Merge job ids per promoted checkpoint (several after a re-promote), read from
  // the on-disk merge_info.json sidecars so they persist across refreshes.
  const [mergeIdsByCkpt, setMergeIdsByCkpt] = useState<
    Record<string, string[]>
  >({});
  const promotedCount = Object.values(mergeIdsByCkpt).flat().length;

  const isActive = job?.status === "queued" || job?.status === "in_progress";
  const isTerminal = job ? TERMINAL_STATUSES.includes(job.status) : false;
  // Show "Cancelling" optimistically: the backend keeps reporting the previous
  // status (queued / in_progress) for a few seconds after a cancel request, so
  // we override the displayed status until it reaches a terminal state.
  const displayStatus =
    cancelRequested && !isTerminal ? "cancelling" : (job?.status ?? "queued");

  // Determine which checkpoints are already promoted to inference by scanning
  // merged checkpoints on disk and matching this job. Best-effort: a failure
  // here (e.g. inference server unreachable) must not break the page.
  const merged = useMergedCheckpoints(
    !!job,
    isActive || job?.status === "cancelling"
  );
  useEffect(() => {
    if (!merged.data) return;
    const byCkpt: Record<string, string[]> = {};
    for (const mc of merged.data) {
      if (mc.source_job_id !== jobId || !mc.checkpoint_id) continue;
      (byCkpt[mc.checkpoint_id] ??= []).push(mc.merge_id);
    }
    setMergeIdsByCkpt(byCkpt);
  }, [merged.data, jobId]);

  const loadAll = async () => {
    await Promise.all([detail.refetch(), merged.refetch()]);
  };

  // A job that can't be loaded the first time is reported once, not at every retry.
  const reportedLoadFailure = useRef(false);
  useEffect(() => {
    if (!detail.isError) {
      reportedLoadFailure.current = false;
      return;
    }
    if (job || connectionError || reportedLoadFailure.current) return;
    reportedLoadFailure.current = true;
    console.error("Failed to load job details:", detail.error);
    addToast({ variant: "danger", content: "Failed to load job details" });
  }, [detail.isError, detail.error, job, connectionError]);

  const handleCancel = async () => {
    if (!jobId) return;
    setCancelRequested(true);
    try {
      const result = await cancelTrainingJob(jobId);
      // The server flips the job to "cancelling" and returns the new status in
      // the cancel response. Apply it directly so the UI reflects the server's
      // authoritative status without waiting for the next poll.
      if (result?.status) {
        queryClient.setQueryData<JobDetail>(jobDetailQueryKey(jobId), (prev) =>
          prev
            ? {
                ...prev,
                job: {
                  ...prev.job,
                  status: result.status as TrainingJob["status"],
                },
              }
            : prev
        );
      }
      addToast({
        content:
          "Cancellation requested. If the job is still compiling, it may take a few minutes to take effect.",
        timeout: 6000,
      });
      void loadAll();
    } catch {
      setCancelRequested(false);
      addToast({ variant: "danger", content: "Failed to cancel job" });
    }
  };

  // Promote (merge) a LoRA adapter checkpoint into a full base-model checkpoint
  // that can be served for inference. The merge runs as a job on the training
  // container; we poll that job so its real outcome (completed / failed + error)
  // is surfaced inline instead of a fire-and-forget toast. The result is then
  // discovered by the deploy-step picker.
  const handlePromote = async (ckptId: string) => {
    if (!jobId) return;
    setPromotingCkptId(ckptId);
    setMergeStatus((prev) => ({
      ...prev,
      [ckptId]: { status: "in_progress" },
    }));
    try {
      const mergeJob = await promoteCheckpoint(jobId, ckptId);
      const mergeJobId =
        typeof mergeJob?.id === "string" ? mergeJob.id : undefined;
      if (!mergeJobId) {
        addToast({ content: "Promotion started.", timeout: 4000 });
        return;
      }
      addToast({
        content:
          "Promoting checkpoint — merging adapter into base model (this can take a few minutes)…",
        timeout: 6000,
      });

      // Merging loads the full base model on CPU, so poll for a while. The
      // training container serializes merges, so only one runs at a time.
      const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));
      const deadline = Date.now() + 15 * 60 * 1000;
      let finalStatus: string | null = null;
      let finalMessage: string | undefined;
      while (Date.now() < deadline) {
        await sleep(4000);
        let mj: TrainingJob;
        try {
          mj = await fetchTrainingJob(mergeJobId);
        } catch {
          continue; // transient; keep polling
        }
        if (["completed", "failed", "cancelled"].includes(mj.status)) {
          finalStatus = mj.status;
          finalMessage = getJobErrorMessage(mj.error);
          break;
        }
      }

      if (finalStatus === "completed") {
        // Merge writes weights 0600; ask the backend to make them host-readable.
        // Best-effort: don't fail the promote if it errors.
        try {
          await normalizeMergedCheckpoint(mergeJobId);
        } catch (err) {
          console.error("Failed to normalize merged checkpoint perms:", err);
        }
        setMergeStatus((prev) => ({
          ...prev,
          [ckptId]: { status: "completed" },
        }));
        setMergeIdsByCkpt((prev) => ({
          ...prev,
          [ckptId]: [...(prev[ckptId] ?? []), mergeJobId],
        }));
        addToast({
          variant: "success",
          content:
            "Checkpoint promoted — it will appear in the deploy step for this model.",
          timeout: 6000,
        });
      } else if (finalStatus === "failed") {
        setMergeStatus((prev) => ({
          ...prev,
          [ckptId]: { status: "failed", message: finalMessage },
        }));
        addToast({
          variant: "danger",
          content: `Promotion failed: ${finalMessage || "unknown error"}`,
        });
      } else if (finalStatus === "cancelled") {
        setMergeStatus((prev) => ({
          ...prev,
          [ckptId]: { status: "cancelled" },
        }));
        addToast({ variant: "danger", content: "Promotion was cancelled." });
      } else {
        // Timed out waiting — the merge may still finish in the background.
        setMergeStatus((prev) => ({
          ...prev,
          [ckptId]: { status: "pending" },
        }));
        addToast({
          content:
            "Promotion is still running — check the deploy step again shortly.",
          timeout: 6000,
        });
      }
    } catch {
      setMergeStatus((prev) => ({
        ...prev,
        [ckptId]: { status: "failed", message: "Failed to start promotion" },
      }));
      addToast({
        variant: "danger",
        content: "Failed to start checkpoint promotion",
      });
    } finally {
      setPromotingCkptId(null);
    }
  };

  const handleDeleteJob = async () => {
    if (!jobId) return;
    setDeletingJob(true);
    try {
      await deleteTrainingJob(jobId);
      addToast({
        variant: "success",
        content: "Fine-tuning job deleted",
        timeout: 4000,
      });
      navigate(TRAINING_PATH);
    } catch (err) {
      setDeletingJob(false);
      addToast({
        variant: "danger",
        content: getApiErrorMessage(err, "Failed to delete job"),
      });
    }
  };

  // Removes every merge of the checkpoint, so it can be promoted again from scratch.
  const handleDeleteMerged = async (ckptId: string) => {
    setDeletingCkptId(ckptId);
    try {
      for (const mergeId of mergeIdsByCkpt[ckptId] ?? []) {
        await deleteMergedModel(mergeId);
      }
      setMergeStatus((prev) => {
        const next = { ...prev };
        delete next[ckptId];
        return next;
      });
      addToast({
        variant: "success",
        content: "Promoted model deleted",
        timeout: 4000,
      });
    } catch (err) {
      addToast({
        variant: "danger",
        content: getApiErrorMessage(err, "Failed to delete promoted model"),
      });
    } finally {
      // Keep the spinner until the refresh drops the deleted model's button.
      await loadAll();
      setDeletingCkptId(null);
    }
  };

  if (detail.isPending) {
    return (
      <div className="flex min-h-full items-center justify-center">
        <Typography
          variant="label-md-mono"
          className="flex items-center gap-vesper-2 text-vesper-text-tertiary"
        >
          <Spinner className="w-5 h-5 animate-spin" />
          Loading job…
        </Typography>
      </div>
    );
  }

  if (!job) {
    return (
      <div className="min-h-full flex flex-col gap-vesper-6 px-vesper-16 py-vesper-6 text-left">
        <BackButton
          onClick={() => navigate(TRAINING_PATH)}
          className="self-start"
        >
          Back to Jobs
        </BackButton>
        {connectionError && (
          <Admonition variant="danger" subtle>
            {connectionError}
          </Admonition>
        )}
        <div className="flex flex-col items-center gap-vesper-4 py-vesper-16">
          <EmptyPill>Job not found</EmptyPill>
        </div>
      </div>
    );
  }

  return (
    <div className="min-h-full flex flex-col gap-vesper-6 px-vesper-16 py-vesper-6 text-left">
      {/* Action Bar */}
      <div className="flex flex-wrap items-center justify-between gap-vesper-4">
        <BackButton onClick={() => navigate(TRAINING_PATH)}>
          Back to Jobs
        </BackButton>
        <div className="flex items-center gap-vesper-4">
          <Button
            type="button"
            size="sm"
            variant="subtle"
            iconLeft={
              <Reset className={cn(detail.isFetching && "animate-spin")} />
            }
            disabled={detail.isFetching}
            onClick={() => void loadAll()}
          >
            Refresh
          </Button>
          {isActive && (
            <Button
              type="button"
              size="sm"
              variant="danger"
              iconLeft={
                cancelRequested ? (
                  <Spinner className="animate-spin" />
                ) : (
                  <Close />
                )
              }
              onClick={handleCancel}
              disabled={cancelRequested}
            >
              {cancelRequested ? "Cancelling..." : "Cancel Job"}
            </Button>
          )}
          {isTerminal && (
            <Button
              type="button"
              size="sm"
              variant="danger"
              iconLeft={
                deletingJob ? <Spinner className="animate-spin" /> : <Trash />
              }
              disabled={deletingJob}
              onClick={() => setConfirmDeleteJob(true)}
            >
              {deletingJob ? "Deleting..." : "Delete Job"}
            </Button>
          )}
        </div>
      </div>

      {/* A cancel issued mid-compile only lands once compilation finishes;
          surface this so the wait doesn't look like a broken cancel. */}
      {displayStatus === "cancelling" && (
        <Admonition variant="warning" size="sm" subtle>
          Cancellation requested. If the job is still compiling, it won&apos;t
          stop until compilation finishes — this can take a few minutes. The
          status will update to &quot;Cancelled&quot; once it takes effect.
        </Admonition>
      )}

      {/* Connection error banner */}
      {connectionError && (
        <Admonition variant="danger" size="sm" subtle>
          {connectionError}
        </Admonition>
      )}

      {/* A. Job Info */}
      <JobSummary job={job} displayStatus={displayStatus} />

      {/* Tabbed panels */}
      <TabsRoot defaultValue="metrics">
        <TabsList>
          <TabTrigger value="metrics">Metrics</TabTrigger>
          <TabTrigger value="logs">Logs</TabTrigger>
          <TabTrigger value="checkpoints">
            Checkpoints ({checkpoints.length})
          </TabTrigger>
        </TabsList>

        {/* B. Metrics Chart */}
        <TabPanel value="metrics" className="pt-vesper-6">
          <MetricsPanel metrics={metrics} />
        </TabPanel>

        {/* C. Logs Panel */}
        <TabPanel value="logs" className="pt-vesper-6">
          <LogsPanel logs={logs} />
        </TabPanel>

        {/* D. Checkpoints Table */}
        <TabPanel value="checkpoints" className="pt-vesper-6">
          <CheckpointsPanel
            jobId={jobId ?? job.id}
            checkpoints={checkpoints}
            mergeStatus={mergeStatus}
            mergeIdsByCkpt={mergeIdsByCkpt}
            promotingCkptId={promotingCkptId}
            deletingCkptId={deletingCkptId}
            onPromote={(ckptId) => void handlePromote(ckptId)}
            onDeleteMerged={(ckptId) => void handleDeleteMerged(ckptId)}
          />
        </TabPanel>
      </TabsRoot>

      <ConfirmModal
        open={confirmDeleteJob}
        title="Delete fine-tuning job?"
        description={`This permanently deletes the job and its checkpoints${
          promotedCount > 0
            ? `, plus ${promotedCount} promoted model${promotedCount > 1 ? "s" : ""} made from it`
            : ""
        }.`}
        confirmText="Delete"
        onClose={() => setConfirmDeleteJob(false)}
        onConfirm={() => void handleDeleteJob()}
      />
    </div>
  );
}
