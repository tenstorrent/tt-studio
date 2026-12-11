// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import type { ComponentType, SVGProps } from "react";
import {
  AIAgent,
  Chat,
  Document,
  Globe,
  Grid,
} from "@tenstorrent/vesper/icons";
import type { StatusIndicatorState } from "@tenstorrent/vesper/status-indicator";
import type { MarketplaceApp } from "@/src/api/marketplaceApis";
import type { DeployedModelSummary } from "@/src/api/modelsDeployedApis";

export const POLL_INTERVAL_MS = 3000;
export const PLACEHOLDER_MODEL = "your-model-name";

/**
 * Sentinel for "use the app's own built-in embedder/STT/TTS" (or no image
 * generation) in a launch picker. It is never sent to the backend as a model;
 * see `resolveChoice` in the page.
 */
export const NATIVE_CHOICE = "native";

export const ALL_CATEGORIES = "All";

type IconComponent = ComponentType<SVGProps<SVGSVGElement>>;

/** Fallback icon per category, used until an app has a logo in src/assets/app-logos/. */
export const CATEGORY_ICONS: Record<string, IconComponent> = {
  Chat,
  Code: Document,
  Automation: AIAgent,
  Search: Globe,
};

export const DEFAULT_CATEGORY_ICON: IconComponent = Grid;

export const STATUS_LABELS: Record<MarketplaceApp["status"], string> = {
  guide: "Setup guide",
  not_installed: "Not installed",
  pulling: "Downloading",
  starting: "Starting",
  running: "Running",
  stopped: "Stopped",
  error: "Error",
};

/** How each app status is drawn by the Vesper status indicator. */
export const STATUS_STATE: Record<
  MarketplaceApp["status"],
  StatusIndicatorState
> = {
  guide: "cancelled",
  not_installed: "cancelled",
  pulling: "progress",
  starting: "progress",
  running: "ready",
  stopped: "cancelled",
  error: "error",
};

export const formatBytes = (bytes: number) =>
  `${(bytes / 1024 ** 3).toFixed(1)} GB`;

/** The kinds of deployed model an app can be wired to instead of its own. */
export type CompanionKind = "embedding" | "stt" | "tts" | "image";

export type CompanionChoices = Partial<Record<CompanionKind, string>>;
export type CompanionModels = Record<CompanionKind, DeployedModelSummary[]>;

export const COMPANIONS: {
  kind: CompanionKind;
  /** The flag on the app that says it can use this kind of model */
  flag: "embedding_choice" | "stt_choice" | "tts_choice" | "image_choice";
  label: string;
  nativeLabel: string;
}[] = [
  {
    kind: "embedding",
    flag: "embedding_choice",
    label: "Embedding model",
    nativeLabel: "Native (built-in embedder)",
  },
  {
    kind: "stt",
    flag: "stt_choice",
    label: "Speech-to-text model",
    nativeLabel: "Native (built-in speech-to-text)",
  },
  {
    kind: "tts",
    flag: "tts_choice",
    label: "Text-to-speech model",
    nativeLabel: "Native (built-in text-to-speech)",
  },
  {
    kind: "image",
    flag: "image_choice",
    label: "Image generation model",
    nativeLabel: "Off (no image generation)",
  },
];
