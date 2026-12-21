// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useSyncExternalStore } from "react";
import type { VideoGenProgress, VideoGeneration } from "./types";

// A video takes minutes, so the history and the job being polled live outside
// React. Leaving the page (or the app tearing its tree down while the backend
// looks unreachable) neither drops the videos made so far nor abandons a job
// in flight: the remounted page picks the progress back up and the video still
// lands when the job completes.
interface VideoGenerationState {
  generations: VideoGeneration[];
  /** Set while a job is running */
  progress: VideoGenProgress | null;
}

let state: VideoGenerationState = { generations: [], progress: null };

const listeners = new Set<() => void>();

export const videoGenerationStore = {
  get: (): VideoGenerationState => state,
  update(change: (current: VideoGenerationState) => VideoGenerationState) {
    state = change(state);
    listeners.forEach((listener) => listener());
  },
  subscribe(listener: () => void) {
    listeners.add(listener);
    return () => {
      listeners.delete(listener);
    };
  },
};

export const useVideoGenerationState = (): VideoGenerationState =>
  useSyncExternalStore(
    videoGenerationStore.subscribe,
    videoGenerationStore.get
  );
