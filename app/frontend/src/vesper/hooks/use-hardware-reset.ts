// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useCallback, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import {
  getResetAllStatus,
  startResetAll,
  streamResetAction,
} from "@/src/api/modelsDeployedApis";
import { useModels } from "@/src/hooks/useModels";
import { useDeviceState } from "@/src/hooks/useDeviceState";
import { useRefresh } from "@/src/hooks/useRefresh";
import { getErrorMessage } from "@/src/utils/errors";
import { CHIP_STATUS_QUERY_KEY } from "./use-chip-status";
import { beginBoardReset, beginDeviceReset } from "./use-device-resets";
import {
  beginContainerStop,
  useContainerStops,
} from "./use-stopping-containers";

export type ResetStep = "idle" | "stopping" | "resetting" | "done" | "failed";

export interface ResetProgress {
  step: ResetStep;
  output: string;
  error: string | null;
}

const IDLE: ResetProgress = { step: "idle", output: "", error: null };

/**
 * A unit that can be reset: a deployed model (stopped, then all of its devices
 * reset as one) or a single free device slot.
 */
export type ResetTarget =
  | { kind: "model"; containerId: string; slots: number[] }
  | { kind: "slot"; slot: number };

export function resetTargetKey(target: ResetTarget) {
  return target.kind === "model"
    ? `model:${target.containerId}`
    : `slot:${target.slot}`;
}

/**
 * Drives device and board resets, tracking progress per target. Mirrors the
 * behaviour of the original multi-card reset dialog: a model target streams its
 * stop + reset, a free slot streams `tt-smi -r`, and a full board reset runs as
 * a backend job that is polled until done.
 */
export function useHardwareReset() {
  const queryClient = useQueryClient();
  const { models } = useModels();
  const { settle } = useContainerStops();
  const { refresh: refreshDeviceState } = useDeviceState();
  const { triggerResetAll } = useRefresh();

  const [targets, setTargets] = useState<Record<string, ResetProgress>>({});
  const [board, setBoard] = useState<ResetProgress>(IDLE);

  // `settle` refreshes the deployed models (and history), so any containers
  // marked as stopping can be let go once it's done
  const afterReset = useCallback(async () => {
    refreshDeviceState();
    queryClient.invalidateQueries({ queryKey: CHIP_STATUS_QUERY_KEY });
    await settle();
  }, [settle, refreshDeviceState, queryClient]);

  const resetTarget = useCallback(
    async (target: ResetTarget) => {
      const key = resetTargetKey(target);
      const patch = (next: Partial<ResetProgress>) =>
        setTargets((prev) => ({
          ...prev,
          [key]: { ...(prev[key] ?? IDLE), ...next },
        }));

      patch({
        step: target.kind === "model" ? "stopping" : "resetting",
        output: "",
        error: null,
      });

      const url =
        target.kind === "model"
          ? `/docker-api/stop/stream/${target.containerId}/`
          : `/docker-api/reset_device/stream/${target.slot}/`;

      // Tell every view which devices are being reset: the backend only
      // reports that some reset is running. A model's devices are reset once
      // it has stopped, along with the rest of its card when that's idle.
      let endReset =
        target.kind === "slot" ? beginDeviceReset([target.slot]) : null;
      // and that a model's container is on its way out
      const endStop =
        target.kind === "model"
          ? beginContainerStop([target.containerId])
          : null;
      // the backend flags the reset as tt-smi starts, after the step event
      let stateRefreshed = false;
      let resetting = target.kind === "slot";

      let output = "";
      try {
        const { status, message } = await streamResetAction(
          url,
          (line) => {
            output += `${line}\n`;
            patch({ output });
            if (resetting && !stateRefreshed) {
              stateRefreshed = true;
              refreshDeviceState();
            }
          },
          (step, deviceIds) => {
            if (step === "deleting") patch({ step: "stopping" });
            if (step === "resetting") {
              patch({ step: "resetting" });
              resetting = true;
              if (!endReset && target.kind === "model") {
                endReset = beginDeviceReset(
                  deviceIds?.length ? deviceIds : target.slots
                );
              }
            }
          }
        );
        if (status !== "success") {
          throw new Error(
            message || "Reset failed. See the output for details."
          );
        }
        patch({ step: "done", output });
        return true;
      } catch (err) {
        patch({ step: "failed", error: getErrorMessage(err) });
        return false;
      } finally {
        endReset?.();
        void afterReset().finally(() => endStop?.());
      }
    },
    [afterReset, refreshDeviceState]
  );

  const resetBoard = useCallback(async () => {
    setBoard({ step: "stopping", output: "", error: null });
    const endReset = beginBoardReset();
    // the job stops every deployed model first
    const endStop = beginContainerStop(models.map((m) => m.id));
    try {
      // runs as a backend job: it stops every model before resetting the board
      await startResetAll();
      refreshDeviceState();
      for (;;) {
        await new Promise((resolve) => setTimeout(resolve, 2000));
        const status = await getResetAllStatus();
        setBoard((prev) => ({
          ...prev,
          step:
            status.step === "deleting"
              ? "stopping"
              : status.step === "resetting"
                ? "resetting"
                : prev.step,
          output: status.logs.join("\n"),
        }));
        if (status.done) {
          if (!status.ok) {
            throw new Error(
              status.error || "Board reset failed. See the output for details."
            );
          }
          break;
        }
      }
      setBoard((prev) => ({ ...prev, step: "done" }));
      // views drop rows for containers that died before the reset
      triggerResetAll();
      return true;
    } catch (err) {
      setBoard((prev) => ({
        ...prev,
        step: "failed",
        error: getErrorMessage(err),
      }));
      return false;
    } finally {
      endReset();
      void afterReset().finally(endStop);
    }
  }, [afterReset, refreshDeviceState, triggerResetAll, models]);

  const clear = useCallback(() => {
    setTargets({});
    setBoard(IDLE);
  }, []);

  const isRunning =
    board.step === "stopping" ||
    board.step === "resetting" ||
    Object.values(targets).some(
      (t) => t.step === "stopping" || t.step === "resetting"
    );

  return {
    targets,
    board,
    isRunning,
    resetTarget,
    resetBoard,
    getProgress: (target: ResetTarget) =>
      targets[resetTargetKey(target)] ?? IDLE,
    clear,
  };
}
