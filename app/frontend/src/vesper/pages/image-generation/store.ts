// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useSyncExternalStore } from "react";

/** One prompt and what became of it. */
export interface ImageGeneration {
  id: string;
  prompt: string;
  status: "pending" | "done" | "error";
  /** Object URL of the generated image */
  image?: string;
  error?: string;
}

// The generations live outside React so they survive the page being unmounted.
// The app tears its whole tree down while the backend looks unreachable and
// rebuilds it once /up/ answers again, and a slow generation can easily outlast
// that. With the history and the in-flight request kept here, the remounted
// page picks up where it left off and the image still lands when the request
// returns.
interface ImageGenerationState {
  generations: ImageGeneration[];
}

let state: ImageGenerationState = { generations: [] };

const listeners = new Set<() => void>();

export const imageGenerationStore = {
  get: (): ImageGenerationState => state,
  update(change: (current: ImageGenerationState) => ImageGenerationState) {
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

export const useImageGenerationState = (): ImageGenerationState =>
  useSyncExternalStore(
    imageGenerationStore.subscribe,
    imageGenerationStore.get
  );
