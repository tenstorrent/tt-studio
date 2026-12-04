// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useMemo, useSyncExternalStore } from "react";
import { useQuery } from "@tanstack/react-query";
import { getResetAllStatus } from "@/src/api/modelsDeployedApis";
import { useDeviceState } from "@/src/hooks/useDeviceState";

// --- resets started from this tab -------------------------------------------
// The backend reports one RESETTING state (and no devices at all) for any reset,
// whether of one device or the whole board. Which devices a reset covers is
// only known where it was started, so those record it here for every view.

type ResetScope = { board: true } | { board: false; slots: number[] };

const running = new Map<number, ResetScope>();
let nextId = 0;
let snapshot: ResetScope[] = [];
const listeners = new Set<() => void>();

function publish() {
  snapshot = [...running.values()];
  listeners.forEach((listener) => listener());
}

function begin(scope: ResetScope): () => void {
  const id = nextId++;
  running.set(id, scope);
  publish();
  return () => {
    if (running.delete(id)) publish();
  };
}

/**
 * Record that these device slots are being reset. Returns a function that
 * marks the reset finished.
 */
export function beginDeviceReset(slots: number[]): () => void {
  return begin({ board: false, slots: [...slots] });
}

/** Record that the whole board is being reset, until the returned function is called. */
export function beginBoardReset(): () => void {
  return begin({ board: true });
}

function useLocalResets() {
  return useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    () => snapshot
  );
}

export interface DeviceResets {
  /** Whether any device or board reset is running */
  active: boolean;
  /** Whether it's the whole board being reset */
  board: boolean;
  /** Device slots being reset, when only some are (and we know which) */
  slots: number[];
}

// A reset-all job whose status file stops updating has died; the backend
// stops counting it after the same interval.
const STALE_JOB_MS = 120_000;

/**
 * Which devices are being reset right now. Resets started from this tab say
 * which devices they cover; for one started elsewhere, a running reset-all job
 * means the whole board, and anything else is a reset of devices we can't name.
 */
export function useDeviceResets(): DeviceResets {
  const local = useLocalResets();
  const { deviceState } = useDeviceState();
  const backendResetting = deviceState?.state === "RESETTING";

  // only asked when the backend is resetting something this tab didn't start
  const boardJob = useQuery({
    queryKey: ["reset-all-status"],
    queryFn: getResetAllStatus,
    enabled: backendResetting && local.length === 0,
    refetchInterval: 3_000,
    staleTime: 2_000,
  });
  const job = boardJob.data;
  const boardJobRunning =
    !!job &&
    !job.done &&
    job.step !== "idle" &&
    (!job.updated_at || Date.now() - Date.parse(job.updated_at) < STALE_JOB_MS);

  return useMemo(() => {
    const board =
      local.some((scope) => scope.board) ||
      (backendResetting && local.length === 0 && boardJobRunning);
    const slots = board
      ? []
      : [
          ...new Set(
            local.flatMap((scope) => (scope.board ? [] : scope.slots))
          ),
        ].sort((a, b) => a - b);
    return {
      active: backendResetting || local.length > 0,
      board,
      slots,
    };
  }, [local, backendResetting, boardJobRunning]);
}
