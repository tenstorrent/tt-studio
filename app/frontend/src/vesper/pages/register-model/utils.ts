// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import type { CatalogModel } from "@/src/api/modelsDeployedApis";

export const MODEL_TYPE_OPTIONS = [
  { value: "chat", label: "Chat (LLM)" },
  { value: "vlm", label: "VLM (Vision-Language)" },
  { value: "tts", label: "Text-to-Speech" },
  { value: "speech_recognition", label: "Speech-to-Text" },
  { value: "image_generation", label: "Image Generation" },
  { value: "video_generation", label: "Video Generation" },
  { value: "embedding", label: "Embedding" },
  { value: "cnn", label: "CNN" },
  { value: "object_detection", label: "Object Detection" },
] as const;

/**
 * What is sent for one container. All optional: the backend derives the model's
 * identity, routes, port and devices from the running container, so these only
 * carry what detection found or the user typed as a last resort.
 */
export interface Identity {
  modelType: string;
  modelName: string;
  hfModelId: string;
  catalogMatch: string | null;
}

export const EMPTY_IDENTITY: Identity = {
  modelType: "",
  modelName: "",
  hfModelId: "",
  catalogMatch: null,
};

/** The catalog entry an HF model id names: its display name and model type. */
export function matchCatalog(
  catalog: CatalogModel[],
  hfModelId: string
): Partial<Identity> {
  const id = hfModelId.trim().toLowerCase();
  const match = id
    ? catalog.find((m) => m.hf_model_id?.toLowerCase() === id)
    : undefined;
  if (!match) return { catalogMatch: null };
  return {
    catalogMatch: match.model_name,
    modelName: match.model_name,
    ...(match.model_type ? { modelType: match.model_type.toLowerCase() } : {}),
  };
}

export function typeLabel(modelType: string): string {
  return (
    MODEL_TYPE_OPTIONS.find((o) => o.value === modelType)?.label ?? modelType
  );
}
