// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useSyncExternalStore } from "react";
import type { ChipStatus } from "@/src/types/chipStatus";
import type { DeploymentItem } from "@/src/vesper/types";

/**
 * A running container that made a deploy fail, and keeps a redeploy failing
 * for as long as it runs.
 */
export interface DeployBlocker {
  /** Container name, or for a device held by a TT-Studio deployment its model */
  name: string;
  /** Devices it holds, when known */
  deviceIds: number[];
  /**
   * A container TT-Studio didn't start (or has no record of), which can only
   * be stopped by its name
   */
  external: boolean;
  /** The TT-Studio deployment it is, when it's one of ours */
  deployment?: DeploymentItem;
}

// "tt-model-fish-s2-pro-p150 is already running; stop it before redeploying"
// (inference-api/tt_model_runner.py): a container already holds the name the
// deploy would give its own.
const ALREADY_RUNNING = /([\w.:/-]+?)['"`]? is already running/i;
// "chip(s) 0 already in use by another container", "chips 0, 1 are already in
// use ...": the devices the deploy was placed on are held by someone else.
const CHIPS_IN_USE =
  /chips?(?:\(s\))?\s+((?:\d+\s*(?:,|and)\s*)*\d+)\s+(?:(?:is|are)\s+)?already in use/i;

const isLive = (item: DeploymentItem) =>
  !!item.containerId &&
  !item.dead &&
  item.state !== "download-failed" &&
  item.state !== "deploy-failed";

// --- containers stopped from here -------------------------------------------
// When each was stopped, so a failure from before then stops pointing at it.
// Kept for the session: a container chip status doesn't list (one that binds
// no device) is otherwise never seen to go away.
const stoppedAt = new Map<string, number>();
let stoppedSnapshot: ReadonlyMap<string, number> = new Map();
const stoppedListeners = new Set<() => void>();

/** Note that a container was stopped, so deploys it blocked can be retried. */
export function markContainerStopped(name: string) {
  stoppedAt.set(name, Date.now());
  stoppedSnapshot = new Map(stoppedAt);
  stoppedListeners.forEach((listener) => listener());
}

/** When each container stopped from TT-Studio this session was stopped. */
export function useStoppedContainers(): ReadonlyMap<string, number> {
  return useSyncExternalStore(
    (listener) => {
      stoppedListeners.add(listener);
      return () => stoppedListeners.delete(listener);
    },
    () => stoppedSnapshot
  );
}

/**
 * The containers keeping a failed deploy from succeeding if it were simply
 * redeployed, read off its failure message and current device occupancy.
 * Empty when it didn't fail because of a container, or that container has
 * since gone away.
 */
export function findDeployBlockers(
  item: DeploymentItem,
  chipStatus: ChipStatus | null,
  items: DeploymentItem[],
  stopped: ReadonlyMap<string, number>
): DeployBlocker[] {
  if (item.state !== "deploy-failed" && item.state !== "download-failed") {
    return [];
  }
  const message = item.errorMessage ?? "";
  const slots = chipStatus?.slots ?? [];
  const blockers = new Map<string, DeployBlocker>();

  const running = ALREADY_RUNNING.exec(message);
  if (running) {
    const name = running[1];
    const held = slots.filter(
      (s) =>
        s.status === "occupied" &&
        s.source === "external" &&
        s.model_name === name
    );
    // our own deployment of the same model would carry the same name
    const ours =
      held.length === 0
        ? items.find(
            (other) =>
              other.key !== item.key &&
              isLive(other) &&
              ((!!item.catalogModelId &&
                other.catalogModelId === item.catalogModelId) ||
                other.modelName === item.modelName)
          )
        : undefined;
    blockers.set(name, {
      name: ours?.modelName ?? name,
      deviceIds: ours?.deviceIds ?? held.map((s) => s.slot_id),
      external: !ours,
      deployment: ours,
    });
  }

  const chips = CHIPS_IN_USE.exec(message);
  if (chips) {
    const ids = chips[1].match(/\d+/g)?.map(Number) ?? [];
    for (const id of ids) {
      const slot = slots.find((s) => s.slot_id === id);
      // freed since: the device no longer stands in the way
      if (slot?.status !== "occupied") continue;
      const deployment =
        slot.source === "external"
          ? undefined
          : items.find(
              (other) =>
                other.key !== item.key &&
                isLive(other) &&
                other.deviceIds.includes(id)
            );
      const name =
        deployment?.modelName ?? slot.model_name ?? `device ${slot.slot_id}`;
      const existing = blockers.get(name);
      blockers.set(name, {
        name,
        deviceIds: [...new Set([...(existing?.deviceIds ?? []), id])].sort(
          (a, b) => a - b
        ),
        external: existing?.external ?? slot.source === "external",
        deployment: deployment ?? existing?.deployment,
      });
    }
  }

  return [...blockers.values()].filter((blocker) => {
    if (!blocker.external) return true;
    // stopped from here after this deploy started
    const at = stopped.get(blocker.name);
    return at === undefined || at < (item.startedAt ?? 0);
  });
}
