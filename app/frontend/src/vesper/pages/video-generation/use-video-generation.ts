// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useCallback } from "react";
import { addToast } from "@tenstorrent/vesper/toast";
import { getErrorMessage } from "@/src/utils/errors";
import { downloadVideo, getVideoStatus, submitVideoGeneration } from "./api";
import { videoGenerationStore, useVideoGenerationState } from "./store";
import type { VideoGeneration, VideoGenPhase } from "./types";

const POLL_INTERVAL_MS = 2000;
const MAX_GENERATION_MS = 15 * 60 * 1000;

const isGenerating = () => videoGenerationStore.get().progress !== null;

const patchGeneration = (id: string, patch: Partial<VideoGeneration>) =>
  videoGenerationStore.update((s) => ({
    ...s,
    generations: s.generations.map((g) =>
      g.id === id ? { ...g, ...patch } : g
    ),
  }));

const setPhase = (phase: VideoGenPhase) =>
  videoGenerationStore.update((s) =>
    s.progress ? { ...s, progress: { ...s.progress, phase } } : s
  );

const endJob = (id: string, patch: Partial<VideoGeneration>) => {
  patchGeneration(id, patch);
  videoGenerationStore.update((s) => ({ ...s, progress: null }));
};

const fail = (id: string, reason: string) => {
  const message = `Couldn't generate the video: ${reason}`;
  endJob(id, { status: "error", error: message });
  addToast({ variant: "danger", content: message });
};

// Runs outside the component, see store.ts.
async function runGeneration(prompt: string, modelID: string) {
  if (prompt.trim() === "" || isGenerating()) return;

  const id = Date.now().toString();
  const startedAt = Date.now();
  videoGenerationStore.update((s) => ({
    generations: [...s.generations, { id, prompt, status: "pending" }],
    progress: { phase: "queued", startedAt },
  }));

  try {
    const result = await submitVideoGeneration(prompt, modelID);

    // Sync mode: the video came back immediately, no polling needed.
    if (result.kind === "video") {
      endJob(id, { status: "done", video: result.videoUrl });
      return;
    }

    const { jobId } = result;
    let settled = false;
    let polling = false;
    const timer = setInterval(async () => {
      // a slow status call must not pile up behind the next tick
      if (settled || polling) return;
      if (Date.now() - startedAt > MAX_GENERATION_MS) {
        settled = true;
        clearInterval(timer);
        fail(id, "it took longer than 15 minutes.");
        return;
      }
      polling = true;
      try {
        const phase = await getVideoStatus(jobId, modelID);
        if (settled) return;

        // Advance the label once the job is actually running.
        if (phase === "in_progress") setPhase("in_progress");

        if (phase === "completed") {
          settled = true;
          clearInterval(timer);
          try {
            const video = await downloadVideo(jobId, modelID);
            endJob(id, { status: "done", video });
          } catch {
            fail(id, "the finished video could not be downloaded.");
          }
        } else if (phase === "failed") {
          settled = true;
          clearInterval(timer);
          fail(id, "the model reported a failure.");
        } else if (phase === "cancelled") {
          settled = true;
          clearInterval(timer);
          endJob(id, { status: "cancelled" });
          addToast({
            variant: "warning",
            content: "Video generation was cancelled.",
            timeout: 5000,
          });
        }
      } catch {
        // Transient poll error: keep polling until the max-duration guard fires.
      } finally {
        polling = false;
      }
    }, POLL_INTERVAL_MS);
  } catch (error) {
    fail(id, getErrorMessage(error));
  }
}

/** Drops the history and frees the videos it was holding. */
function clearGenerations() {
  if (isGenerating()) return;
  videoGenerationStore
    .get()
    .generations.forEach((g) => g.video && URL.revokeObjectURL(g.video));
  videoGenerationStore.update((s) => ({ ...s, generations: [] }));
}

export function useVideoGeneration(modelID: string) {
  const { generations, progress } = useVideoGenerationState();
  const generate = useCallback(
    (prompt: string) => runGeneration(prompt, modelID),
    [modelID]
  );
  return {
    generations,
    progress,
    isGenerating: progress !== null,
    generate,
    clear: clearGenerations,
  };
}
