// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useEffect, useRef } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Admonition } from "@tenstorrent/vesper/admonition";
import { Button } from "@tenstorrent/vesper/button";
import { Modal } from "@tenstorrent/vesper/modal";
import {
  StatusIndicator,
  type StatusIndicatorState,
} from "@tenstorrent/vesper/status-indicator";
import { Typography } from "@tenstorrent/vesper/typography";
import { useDeleteStream } from "@/src/hooks/useDeleteStream";
import { useModels } from "@/src/hooks/useModels";
import { useRefresh } from "@/src/hooks/useRefresh";
import { useDeviceState } from "@/src/hooks/useDeviceState";
import { resetDeviceIdsForStop } from "@/src/utils/deviceIds";
import { DeviceTag } from "@/src/vesper/components/device-tag";
import {
  CHIP_STATUS_QUERY_KEY,
  useChipStatus,
} from "@/src/vesper/hooks/use-chip-status";
import { beginDeviceReset } from "@/src/vesper/hooks/use-device-resets";
import { useModelActionsPaused } from "@/src/vesper/hooks/use-model-actions-paused";
import {
  beginContainerStop,
  useContainerStops,
} from "@/src/vesper/hooks/use-stopping-containers";
import type { DeploymentItem } from "@/src/vesper/types";
import { formatDeviceLabel } from "@/src/vesper/utils/models";

function Step({
  label,
  state,
  logs,
}: {
  label: string;
  state: "pending" | "active" | "done" | "failed";
  logs: string[];
}) {
  const indicator: Record<typeof state, StatusIndicatorState> = {
    pending: "cancelled",
    active: "progress",
    done: "ready",
    failed: "error",
  };
  const text: Record<typeof state, string> = {
    pending: "Pending",
    active: "In progress",
    done: "Done",
    failed: "Failed",
  };
  return (
    <div className="flex flex-col gap-vesper-3 rounded-vesper-2 border border-vesper-border-secondary p-vesper-4">
      <div className="flex items-center justify-between gap-vesper-4">
        <Typography variant="label-md" className="text-vesper-text-primary">
          {label}
        </Typography>
        <StatusIndicator
          state={indicator[state]}
          label={text[state]}
          animated={state === "active"}
        />
      </div>
      {logs.length > 0 && (
        <pre className="max-h-32 overflow-auto rounded-vesper-1 p-vesper-3 font-vesper-mono text-xs whitespace-pre-wrap bg-vesper-tint-neutral-200 text-vesper-text-secondary">
          {logs.join("\n")}
        </pre>
      )}
    </div>
  );
}

/**
 * Confirms and then streams the stop of a deployment's container, which also
 * resets the devices it ran on.
 */
export function StopDeploymentModal({
  item,
  redeploy = false,
  onClose,
  onStopped,
}: {
  /** The deployment to stop; the modal is open while this is set */
  item: DeploymentItem | null;
  /** Whether the page redeploys the model once it's stopped; passed back to `onStopped` */
  redeploy?: boolean;
  onClose(): void;
  /** Called once per successful stop, with what it was started for */
  onStopped?(item: DeploymentItem, options: { redeploy: boolean }): void;
}) {
  const queryClient = useQueryClient();
  const deleteStream = useDeleteStream();
  const { setUserStoppedModel, setIsDeleteInFlight } = useModels();
  const { settle } = useContainerStops();
  const { triggerHardwareRefresh } = useRefresh();
  const { refresh: refreshDeviceState } = useDeviceState();
  const paused = useModelActionsPaused();
  const running = deleteStream.status === "running";
  const finished =
    deleteStream.status === "success" ||
    deleteStream.status === "partial" ||
    deleteStream.status === "error";

  const itemRef = useRef(item);
  if (item) itemRef.current = item;

  // What the running (or last) stop was started for. Kept apart from the
  // props, which change once the modal is minimized or another stop opens.
  const stopRef = useRef<{
    item: DeploymentItem;
    redeploy: boolean;
    reported: boolean;
  } | null>(null);
  const onStoppedRef = useRef(onStopped);
  onStoppedRef.current = onStopped;
  // Tell the page once per successful stop, whether the modal closes itself
  // or the user closes it first; e.g. "Remove and redeploy" redeploys here
  const reportStopped = () => {
    const stop = stopRef.current;
    if (!stop || stop.reported) return;
    stop.reported = true;
    onStoppedRef.current?.(stop.item, { redeploy: stop.redeploy });
  };

  useEffect(() => {
    setIsDeleteInFlight(running);
  }, [running, setIsDeleteInFlight]);
  // the stream closes with this modal (e.g. on leaving the page), and the UI
  // loses track of the stop; don't leave resets blocked behind it
  useEffect(() => () => setIsDeleteInFlight(false), [setIsDeleteInFlight]);

  // While the stop runs, every view shows the container as stopping. Once it
  // ends, refresh what the deployment list is built from before dropping that,
  // so the card doesn't fall back to its old state before it's gone.
  const endStopRef = useRef<(() => void) | null>(null);
  const startStop = (target: DeploymentItem) => {
    if (!target.containerId) return;
    stopRef.current = { item: target, redeploy, reported: false };
    endStopRef.current?.();
    endStopRef.current = beginContainerStop([target.containerId]);
    deleteStream.start(target.containerId);
  };
  useEffect(() => {
    if (!finished) return;
    refreshDeviceState();
    void triggerHardwareRefresh();
    queryClient.invalidateQueries({ queryKey: CHIP_STATUS_QUERY_KEY });
    const end = endStopRef.current;
    endStopRef.current = null;
    if (end) void settle().finally(end);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [finished]);
  useEffect(
    () => () => {
      endStopRef.current?.();
      endStopRef.current = null;
    },
    []
  );

  // close shortly after a successful stop
  useEffect(() => {
    if (deleteStream.status !== "success") return;
    setUserStoppedModel(true);
    const timer = setTimeout(() => {
      reportStopped();
      onClose();
      // ready for the next stop, rather than reopening on this one's result
      deleteStream.reset();
    }, 1500);
    return () => clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [deleteStream.status]);

  // the stream reached its reset step: other views should know about it
  useEffect(() => {
    if (deleteStream.step === "resetting") refreshDeviceState();
  }, [deleteStream.step, refreshDeviceState]);

  const handleClose = () => {
    // closed before the modal got to close itself
    if (deleteStream.status === "success") reportStopped();
    if (!running) deleteStream.reset();
    onClose();
  };

  const stepState = (step: "deleting" | "resetting") => {
    if (deleteStream.status === "idle") return "pending";
    if (deleteStream.status === "error" && deleteStream.step === step)
      return "failed";
    if (deleteStream.step === step && running) return "active";
    if (step === "deleting") return "done";
    return deleteStream.status === "success" ? "done" : "pending";
  };

  const name = item?.modelName ?? itemRef.current?.modelName ?? "this model";

  // The devices the stop resets: the model's own, plus the rest of its card
  // when nothing else is on it (the backend resets an idle card as a whole).
  // A preview until the backend says which devices it is resetting.
  const { chipStatus, refetch: refetchChipStatus } = useChipStatus();
  useEffect(() => {
    // chip status can be a while old; preview against current occupancy
    if (item) void refetchChipStatus();
  }, [item, refetchChipStatus]);
  const ownDevices = (item ?? itemRef.current)?.deviceIds ?? [];
  const devicesToReset =
    deleteStream.resetDeviceIds ??
    resetDeviceIdsForStop(ownDevices, chipStatus) ??
    ownDevices;
  const cardSiblings = devicesToReset.filter((id) => !ownDevices.includes(id));

  // while the stop resets its devices, tell every view which ones those are
  const resettingKey =
    running && deleteStream.step === "resetting"
      ? devicesToReset.join(",")
      : null;
  useEffect(() => {
    if (!resettingKey) return;
    return beginDeviceReset(resettingKey.split(",").map(Number));
  }, [resettingKey]);

  return (
    <Modal
      open={item !== null}
      onOpenChange={(open) => {
        if (!open) handleClose();
      }}
      title={
        deleteStream.status === "idle" ? "Stop container?" : `Stopping ${name}`
      }
      description={
        deleteStream.status === "idle"
          ? `${name} will be stopped and the devices it runs on will be reset. Anything it's processing will be interrupted.`
          : "Stopping the container, then resetting its devices. This can take up to a minute."
      }
      width={520}
      className="text-left"
    >
      <div className="flex flex-col gap-vesper-3 pt-vesper-2">
        {deleteStream.status === "idle" && paused && (
          <Admonition variant="info" size="sm">
            {paused}
          </Admonition>
        )}
        {devicesToReset.length > 0 && deleteStream.status !== "success" && (
          <div className="flex flex-col gap-vesper-2">
            <Typography
              variant="label-sm"
              className="text-vesper-text-secondary"
            >
              {deleteStream.status === "idle"
                ? "Devices that will be reset"
                : "Devices being reset"}
            </Typography>
            <div className="flex flex-wrap gap-vesper-2">
              {devicesToReset.map((id) => (
                <DeviceTag key={id} deviceId={id} />
              ))}
            </div>
            {cardSiblings.length > 0 && (
              <Typography
                variant="copy-xs"
                className="text-vesper-text-tertiary"
              >
                {cardSiblings.map((id) => formatDeviceLabel(id)).join(" and ")}{" "}
                {cardSiblings.length === 1 ? "is" : "are"} on the same card and
                idle, so the whole card is reset together.
              </Typography>
            )}
          </div>
        )}
        {deleteStream.status !== "idle" && (
          <>
            <Step
              label="Stop container"
              state={stepState("deleting")}
              logs={deleteStream.stepLogs.deleting}
            />
            <Step
              label="Reset devices"
              state={stepState("resetting")}
              logs={deleteStream.stepLogs.resetting}
            />
            {deleteStream.errorMessage && (
              <Admonition
                variant={
                  deleteStream.status === "partial" ? "warning" : "danger"
                }
                size="sm"
              >
                {deleteStream.errorMessage}
              </Admonition>
            )}
          </>
        )}
      </div>
      <div className="flex justify-end gap-vesper-6 mt-vesper-6">
        {deleteStream.status === "idle" ? (
          <>
            <Button size="lg" variant="tertiary" onClick={handleClose}>
              Cancel
            </Button>
            <Button
              size="lg"
              variant="danger"
              disabled={!!paused}
              onClick={() => {
                if (item) startStop(item);
              }}
            >
              Stop container
            </Button>
          </>
        ) : (
          <Button size="lg" variant="tertiary" onClick={handleClose}>
            {running ? "Minimize" : "Close"}
          </Button>
        )}
      </div>
    </Modal>
  );
}
