// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import type { ChipStatus } from "@/src/types/chipStatus";
import {
  autoPlacementFor,
  deployabilityReason,
  fullBoardSlots,
  minDevicesFor,
  placementFor,
  profileForDevices,
  type ModelPlacement,
} from "@/src/utils/deviceFit";
import type { DeployRequest } from "./hooks/use-deploy-model";
import type { CatalogCardTag } from "./components/catalog-card";
import type { CatalogModel, DeploymentItem } from "@/src/vesper/types";
import type { WeightsOnDisk } from "@/src/vesper/hooks/use-weights-on-disk";
import { formatBytes } from "@/src/lib/deployProgress";
import {
  getModelTask,
  getVerification,
  type Verification,
} from "@/src/vesper/utils/models";

export interface CatalogFilters {
  verification: Verification[];
  tasks: string[];
}

export const DEFAULT_FILTERS: CatalogFilters = {
  verification: [],
  tasks: [],
};

export function countActiveFilters(filters: CatalogFilters) {
  return filters.verification.length + filters.tasks.length;
}

export function applyCatalogFilters(
  models: CatalogModel[],
  filters: CatalogFilters
) {
  return models.filter(
    (model) =>
      (filters.verification.length === 0 ||
        filters.verification.includes(getVerification(model))) &&
      (filters.tasks.length === 0 ||
        filters.tasks.includes(getModelTask(model)))
  );
}

/** Lowercase words, keeping only letters and digits ("Llama-3.1 8B" -> "llama318b"). */
function squash(text: string) {
  return text.toLowerCase().replace(/[^a-z0-9]/g, "");
}

/**
 * Whether a model matches a catalog search: every word of the query must
 * appear in its name, Hugging Face repo or task, ignoring case and punctuation,
 * so "llama 70" and "llama-3.1-70b" both find Llama-3.1-70B-Instruct.
 */
export function matchesCatalogSearch(model: CatalogModel, query: string) {
  const words = query.split(/\s+/).map(squash).filter(Boolean);
  if (words.length === 0) return true;
  const haystack = squash(
    [model.name, model.hf_model_id ?? "", getModelTask(model)].join(" ")
  );
  return words.every((word) => haystack.includes(word));
}

/** Starred models first, keeping the catalog's order otherwise. */
export function favoritesFirst(
  models: CatalogModel[],
  isFavorite: (id: string) => boolean
) {
  return [
    ...models.filter((m) => isFavorite(m.id)),
    ...models.filter((m) => !isFavorite(m.id)),
  ];
}

/** Models that can run on this board, best supported first. */
export function getCompatibleModels(catalog: CatalogModel[]) {
  const STATUS_ORDER: Record<string, number> = {
    COMPLETE: 0,
    FUNCTIONAL: 1,
    EXPERIMENTAL: 2,
  };
  return catalog
    .filter((m) => m.is_compatible !== false)
    .sort(
      (a, b) =>
        (STATUS_ORDER[a.status ?? ""] ?? 3) -
        (STATUS_ORDER[b.status ?? ""] ?? 3)
    );
}

export type Tier = "single" | "pair" | "card" | "board";

export interface TierOption {
  tier: Tier;
  label: string;
  /** Device groups a deployment of this tier can be placed on */
  groups: number[][];
}

/**
 * The device configurations a model can be deployed in on this board, as the
 * deploy panel offers them.
 */
export function getTierOptions(
  placement: ModelPlacement,
  totalSlots: number
): TierOption[] {
  const board = fullBoardSlots(totalSlots);
  const devices = (n: number) => `${n} ${n === 1 ? "device" : "devices"}`;
  const options: TierOption[] = [];
  if (placement.allowsSingle) {
    options.push({
      tier: "single",
      label: "Single device",
      groups: Array.from({ length: totalSlots }, (_, i) => [i]),
    });
  }
  if (placement.pairGroups?.length) {
    options.push({
      tier: "pair",
      label: `One card (${devices(placement.pairGroups[0].length)})`,
      groups: placement.pairGroups,
    });
  }
  if (placement.cardGroups.length > 0) {
    options.push({
      tier: "card",
      label: `One card (${devices(placement.cardGroups[0].length)})`,
      groups: placement.cardGroups,
    });
  }
  if (placement.allowsFullBoard || placement.defaultsFullBoard) {
    options.push({
      tier: "board",
      label: `Full board (${devices(board.length)})`,
      groups: [board],
    });
  }
  return options;
}

/**
 * The fewest devices a model can be deployed on here: its smallest
 * configuration in the deploy panel. This follows the board's placement rules
 * (a model that only runs on a P300 card pair or the whole board can't take
 * one device, even when the catalog says it needs one chip).
 */
export function minDeployableDevices(
  model: CatalogModel,
  boardType: string | undefined,
  totalSlots: number
): number {
  const placement = placementFor(model, boardType, totalSlots);
  const sizes = getTierOptions(placement, totalSlots)
    .map((option) => option.groups[0]?.length ?? 0)
    .filter((size) => size > 0);
  return sizes.length > 0
    ? Math.min(...sizes)
    : Math.min(
        minDevicesFor(model, totalSlots),
        fullBoardSlots(totalSlots).length
      );
}

export interface Deployability {
  /** Whether a deploy could be placed on the free devices right now */
  fits: boolean;
  /** Why it can't be, when it can't */
  reason: string | null;
  /** Devices the model needs at minimum on this board */
  devices: number;
}

/** Whether a model can be deployed onto the currently free devices. */
export function getDeployability(
  model: CatalogModel,
  chipStatus: ChipStatus | null
): Deployability {
  const totalSlots = chipStatus?.total_slots ?? 4;
  const devices = minDeployableDevices(
    model,
    chipStatus?.board_type,
    totalSlots
  );
  if (!chipStatus) return { fits: true, reason: null, devices };
  const placement = placementFor(model, chipStatus.board_type, totalSlots);
  const fits =
    autoPlacementFor(model, placement, chipStatus.slots, totalSlots) !== null;
  return {
    fits,
    reason: fits
      ? null
      : deployabilityReason(
          placement,
          minDevicesFor(model, totalSlots),
          chipStatus.slots,
          totalSlots
        ),
    devices,
  };
}

/**
 * What choosing a catalog model does: follow its deploy already in flight, or
 * start one, which is only offered when a deploy would fit on the free devices.
 * Shared by the catalog cards and the Hugging Face lookup so both agree.
 */
export function getCatalogAction(
  model: CatalogModel,
  chipStatus: ChipStatus | null,
  inFlight: DeploymentItem | undefined
) {
  const deployability = getDeployability(model, chipStatus);
  return {
    inFlight,
    devices: deployability.devices,
    disabled: !inFlight && !deployability.fits,
    disabledReason: inFlight ? null : deployability.reason,
  };
}

/**
 * Tags flagging what to know before deploying a model, from catalog fields
 * only: currently, experimental support on this hardware.
 */
export function getModelTags(
  model: CatalogModel,
  weights?: WeightsOnDisk
): CatalogCardTag[] {
  const tags: CatalogCardTag[] = [];
  if (weights?.state === "complete") {
    tags.push({
      label: "On disk",
      variant: "success-subtle",
      tooltip: `Its weights are already downloaded (${formatBytes(weights.bytes)}), so deploying skips the download.`,
    });
  } else if (weights?.state === "partial") {
    tags.push({
      label: "Partly downloaded",
      variant: "info-subtle",
      tooltip: `${formatBytes(weights.bytes)} of its weights are downloaded. Deploying picks the download up where it stopped.`,
    });
  }
  if (typeof model.param_count === "number" && model.param_count > 0) {
    tags.push({
      label: `${model.param_count}B`,
      tooltip: `About ${model.param_count} billion parameters.`,
    });
  }
  if (model.tool_calling) {
    tags.push({
      label: "Tool calling",
      tooltip:
        "Served with tool-call parsing, so agents and coding tools can call functions through the OpenAI-compatible API.",
    });
  }
  if (model.reasoning) {
    tags.push({
      label: "Reasoning",
      tooltip:
        "Thinks before answering; its reasoning comes back separately from the answer.",
    });
  }
  if (model.status === "EXPERIMENTAL") {
    tags.push({
      label: "Experimental",
      variant: "warning-subtle",
      tooltip:
        "Support for this model on Tenstorrent hardware is experimental, so it may not deploy or run reliably.",
    });
  }
  return tags;
}

/** Large weights that Hugging Face often stalls on mid-deploy. */
export const LARGE_WEIGHTS_MODELS: Record<string, string> = {
  "FLUX.1-dev": "black-forest-labs/FLUX.1-dev",
  "FLUX.1-schnell": "black-forest-labs/FLUX.1-schnell",
  "Wan2.2-T2V-A14B-Diffusers": "Wan-AI/Wan2.2-T2V-A14B-Diffusers",
};

/**
 * A deploy request that lets the model land wherever it fits right now, exactly
 * as the original deploy wizard sent it in its default (non-advanced) mode.
 */
export function buildAutoDeployRequest(
  model: CatalogModel,
  chipStatus: ChipStatus | null
): DeployRequest {
  const totalSlots = chipStatus?.total_slots ?? 4;
  const placement = placementFor(model, chipStatus?.board_type, totalSlots);
  const auto = chipStatus
    ? autoPlacementFor(model, placement, chipStatus.slots, totalSlots)
    : null;
  const isFlexible = placement.cardGroups.length > 0;
  const fullBoardOptIn = placement.allowsSingle && placement.allowsFullBoard;
  const forceFullBoard = (isFlexible || fullBoardOptIn) && !!auto?.fullBoard;
  const deviceId =
    !forceFullBoard && isFlexible && auto && auto.deviceIds.length > 1
      ? auto.deviceIds.join(",")
      : undefined;
  const profile = auto?.deviceIds.length
    ? profileForDevices(model, auto.deviceIds.length, totalSlots)
    : undefined;
  return {
    modelId: model.id,
    modelName: model.name,
    deployModelId: profile?.id,
    deviceId,
    forceFullBoard,
    deviceIds: auto?.deviceIds ?? [],
  };
}
