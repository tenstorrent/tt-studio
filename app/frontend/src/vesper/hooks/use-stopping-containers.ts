// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useCallback, useMemo, useSyncExternalStore } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { useModels } from "@/src/hooks/useModels";
import { DEPLOYMENT_HISTORY_QUERY_KEY } from "./use-deployment-history";

// --- containers being stopped -----------------------------------------------
// A stopped container only drops out of the deployed models list on its next
// refresh, and refreshing is paused while the stop resets its devices. Until
// then its health check fails, which reads as a container warming up. Whatever
// starts a stop records its containers here, so every view shows them as
// stopping instead.

// how many stops in flight cover each container
const counts = new Map<string, number>();
let snapshot: ReadonlySet<string> = new Set();
const listeners = new Set<() => void>();

function publish() {
  snapshot = new Set(counts.keys());
  listeners.forEach((listener) => listener());
}

/**
 * Record that these containers are being stopped. Returns a function that
 * clears the mark; call it once the deployment list's sources have been
 * refreshed (see `useContainerStops`), so a stopped container isn't shown in
 * its old state, or as having died, before it drops out.
 */
export function beginContainerStop(containerIds: string[]): () => void {
  const ids = [...containerIds];
  if (ids.length === 0) return () => {};
  ids.forEach((id) => counts.set(id, (counts.get(id) ?? 0) + 1));
  publish();
  let ended = false;
  return () => {
    if (ended) return;
    ended = true;
    ids.forEach((id) => {
      const remaining = (counts.get(id) ?? 1) - 1;
      if (remaining > 0) counts.set(id, remaining);
      else counts.delete(id);
    });
    publish();
  };
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/** Containers being stopped right now, wherever the stop was started from. */
export function useStoppingContainers(): ReadonlySet<string> {
  return useSyncExternalStore(subscribe, () => snapshot);
}

/**
 * Helpers for starting stops. `settle` refreshes what the deployment list is
 * built from (the deployed models and the deployment history, which tells a
 * stopped container from one that died); `track` marks containers as stopping
 * while `stop` runs, and settles before clearing the mark.
 */
export function useContainerStops() {
  const { refreshModels } = useModels();
  const queryClient = useQueryClient();

  const settle = useCallback(async () => {
    await Promise.allSettled([
      refreshModels(),
      queryClient.invalidateQueries({ queryKey: DEPLOYMENT_HISTORY_QUERY_KEY }),
    ]);
  }, [refreshModels, queryClient]);

  const track = useCallback(
    async <T>(containerIds: string[], stop: () => Promise<T>): Promise<T> => {
      const end = beginContainerStop(containerIds);
      try {
        return await stop();
      } finally {
        await settle();
        end();
      }
    },
    [settle]
  );

  return useMemo(() => ({ track, settle }), [track, settle]);
}
