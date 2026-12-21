// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useQueryClient } from "@tanstack/react-query";
import { Admonition } from "@tenstorrent/vesper/admonition";
import { Badge } from "@tenstorrent/vesper/badge";
import { Button } from "@tenstorrent/vesper/button";
import { Add, Reset } from "@tenstorrent/vesper/icons";
import { addToast } from "@tenstorrent/vesper/toast";
import { Typography } from "@tenstorrent/vesper/typography";
import {
  cancelTrainingJob,
  deleteTrainingJob,
  getApiErrorMessage,
  type TrainingJob,
} from "@/src/api/trainingApi";
import {
  FINE_TUNE_TOUR_ID,
  TRAINING_DIALOG_TOUR_PREFIX,
} from "@/src/components/tour/tours/fineTuneModel";
import { useTour } from "@/src/hooks/useTour";
import { cn } from "@/src/lib/utils";
import { DEPLOYMENTS_PATH } from "@/src/routes/route-config";
import { ConfirmModal } from "./components/confirm-modal";
import { DatasetPanel } from "./components/dataset-panel";
import { JobsTable } from "./components/jobs-table";
import { NewJobModal } from "./components/new-job-modal";
import {
  describeJobsProblem,
  TRAINING_JOBS_QUERY_KEY,
  useTrainingJobs,
} from "./hooks";

export default function FineTuningPage() {
  const queryClient = useQueryClient();
  const query = useTrainingJobs();
  const jobs = query.data ?? [];
  const problem = query.isError ? describeJobsProblem(query.error) : null;

  const [dialogOpen, setDialogOpen] = useState(false);
  const [deletingJobId, setDeletingJobId] = useState<string | null>(null);
  // the job whose deletion is waiting on the user's confirmation
  const [confirmDelete, setConfirmDelete] = useState<TrainingJob | null>(null);

  const setJobs = (update: (jobs: TrainingJob[]) => TrainingJob[]) =>
    queryClient.setQueryData<TrainingJob[]>(TRAINING_JOBS_QUERY_KEY, (prev) =>
      prev ? update(prev) : prev
    );
  const loadJobs = () => query.refetch();

  // Guided tour: the "New Fine-tuning Job" dialog must be open while the active
  // step points at something inside it, and closed again afterwards.
  const {
    run: tourRun,
    activeTourId,
    steps: tourSteps,
    stepIndex: tourStepIndex,
  } = useTour();
  const isFineTuneTour = tourRun && activeTourId === FINE_TUNE_TOUR_ID;
  const wasFineTuneTourRef = useRef(false);

  useEffect(() => {
    if (isFineTuneTour) {
      wasFineTuneTourRef.current = true;
      const target = tourSteps[tourStepIndex]?.target;
      const wantsDialog =
        typeof target === "string" &&
        target.startsWith(TRAINING_DIALOG_TOUR_PREFIX);
      setDialogOpen(wantsDialog);
      if (typeof target === "string" && target !== "body") {
        // Joyride's own scrolling is disabled for these steps (see the tour
        // definition), so bring the highlighted element into view here. A
        // tooltip placed above a tall target needs the room above it.
        const placement = tourSteps[tourStepIndex]?.placement ?? "";
        const block = placement.startsWith("top") ? "end" : "center";
        const scrollToTarget = () =>
          document
            .querySelector(target)
            ?.scrollIntoView({ block, behavior: "instant" });
        // A dialog step's target only mounts once the dialog has opened.
        if (document.querySelector(target)) scrollToTarget();
        else requestAnimationFrame(scrollToTarget);
      }
    } else if (wasFineTuneTourRef.current) {
      // Tour finished, skipped, or closed: never leave the dialog dangling.
      wasFineTuneTourRef.current = false;
      setDialogOpen(false);
    }
  }, [isFineTuneTour, tourSteps, tourStepIndex]);

  const handleCancel = async (jobId: string) => {
    try {
      await cancelTrainingJob(jobId);
      setJobs((prev) =>
        prev.map((j) => (j.id === jobId ? { ...j, status: "cancelling" } : j))
      );
      addToast({
        content:
          "Cancellation requested. If the job is still compiling, it may take a few minutes to take effect.",
        timeout: 6000,
      });
      void loadJobs();
    } catch {
      addToast({ variant: "danger", content: "Failed to cancel job" });
    }
  };

  const handleDelete = async (jobId: string) => {
    setDeletingJobId(jobId);
    try {
      await deleteTrainingJob(jobId);
      setJobs((prev) => prev.filter((j) => j.id !== jobId));
      addToast({
        variant: "success",
        content: "Fine-tuning job deleted",
        timeout: 4000,
      });
    } catch (err) {
      addToast({
        variant: "danger",
        content: getApiErrorMessage(err, "Failed to delete job"),
      });
    } finally {
      setDeletingJobId(null);
    }
  };

  const handleJobCreated = () => {
    setDialogOpen(false);
    void loadJobs();
    addToast({
      variant: "success",
      content: "Fine-tuning job submitted",
      timeout: 4000,
    });
  };

  return (
    <div className="min-h-full flex flex-col gap-vesper-6 px-vesper-16 py-vesper-6 text-left">
      <div className="flex flex-wrap items-center justify-between gap-vesper-4 pt-vesper-4">
        <div
          data-tour="training-page-header"
          className="flex items-center gap-vesper-3"
        >
          <Badge size="sm" variant="warning" subtle>
            Beta
          </Badge>
          <Typography variant="copy-sm" className="text-vesper-text-secondary">
            Fine-tune models on Tenstorrent hardware
          </Typography>
        </div>
        <div className="flex shrink-0 items-center gap-vesper-4">
          <Button
            type="button"
            size="sm"
            variant="subtle"
            iconLeft={
              <Reset className={cn(query.isFetching && "animate-spin")} />
            }
            disabled={query.isFetching}
            onClick={() => void loadJobs()}
          >
            Refresh
          </Button>
          <Button
            type="button"
            size="sm"
            iconLeft={<Add />}
            onClick={() => setDialogOpen(true)}
            data-tour="training-new-job-button"
          >
            New fine-tuning job
          </Button>
        </div>
      </div>

      {/* No training container deployed */}
      {problem?.kind === "no-container" && (
        <Admonition
          variant="warning"
          subtle
          ctaAs={Link}
          cta={{ to: DEPLOYMENTS_PATH, children: "Go to Deployments" }}
        >
          <strong>No fine-tuning container is running.</strong> Deploy a
          fine-tuning model first to start jobs.
        </Admonition>
      )}

      {/* API connectivity error */}
      {problem?.kind === "unavailable" && (
        <Admonition variant="danger" subtle>
          <strong>Fine-tuning service unavailable.</strong> {problem.message}
        </Admonition>
      )}

      <section
        aria-labelledby="jobs-title"
        className="flex flex-col gap-vesper-3"
      >
        <Typography
          as="h2"
          id="jobs-title"
          variant="heading-xs"
          className="text-vesper-text-primary"
        >
          Jobs
        </Typography>
        <JobsTable
          jobs={jobs}
          loading={query.isPending}
          deletingJobId={deletingJobId}
          onCancel={(jobId) => void handleCancel(jobId)}
          onDelete={setConfirmDelete}
        />
      </section>

      <DatasetPanel />

      <NewJobModal
        open={dialogOpen}
        onOpenChange={setDialogOpen}
        onJobCreated={handleJobCreated}
      />
      <ConfirmModal
        open={confirmDelete !== null}
        title="Delete fine-tuning job?"
        description="This permanently deletes the job, its checkpoints, and any models promoted from it."
        confirmText="Delete"
        onClose={() => setConfirmDelete(null)}
        onConfirm={() => {
          if (confirmDelete) void handleDelete(confirmDelete.id);
        }}
      />
    </div>
  );
}
