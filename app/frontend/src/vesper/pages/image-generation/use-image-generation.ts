// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useCallback } from "react";
import { addToast } from "@tenstorrent/vesper/toast";
import { getErrorMessage } from "@/src/utils/errors";
import { generateImage } from "./api";
import {
  imageGenerationStore,
  useImageGenerationState,
  type ImageGeneration,
} from "./store";

const patchGeneration = (id: string, patch: Partial<ImageGeneration>) =>
  imageGenerationStore.update((s) => ({
    generations: s.generations.map((g) =>
      g.id === id ? { ...g, ...patch } : g
    ),
  }));

const isGenerating = () =>
  imageGenerationStore.get().generations.some((g) => g.status === "pending");

// Runs outside the component so the result still lands (and the failure toast
// still shows) if the page was unmounted and remounted while the request ran.
async function runGeneration(prompt: string, modelID: string) {
  if (prompt.trim() === "" || isGenerating()) return;

  const id = Date.now().toString();
  imageGenerationStore.update((s) => ({
    generations: [...s.generations, { id, prompt, status: "pending" }],
  }));
  try {
    const image = await generateImage(prompt, modelID);
    patchGeneration(id, { status: "done", image });
  } catch (error) {
    const message = `Couldn't generate the image: ${getErrorMessage(error)}`;
    patchGeneration(id, { status: "error", error: message });
    addToast({ variant: "danger", content: message });
  }
}

/** Drops the history and frees the images it was holding. */
function clearGenerations() {
  if (isGenerating()) return;
  imageGenerationStore
    .get()
    .generations.forEach((g) => g.image && URL.revokeObjectURL(g.image));
  imageGenerationStore.update(() => ({ generations: [] }));
}

export function useImageGeneration(modelID: string) {
  const { generations } = useImageGenerationState();
  const generate = useCallback(
    (prompt: string) => runGeneration(prompt, modelID),
    [modelID]
  );
  return {
    generations,
    isGenerating: generations.some((g) => g.status === "pending"),
    generate,
    clear: clearGenerations,
  };
}
