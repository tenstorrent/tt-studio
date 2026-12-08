// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Admonition } from "@tenstorrent/vesper/admonition";
import { Button } from "@tenstorrent/vesper/button";
import { Modal } from "@tenstorrent/vesper/modal";
import { StatusIndicator } from "@tenstorrent/vesper/status-indicator";
import { Typography } from "@tenstorrent/vesper/typography";
import { deleteModel } from "@/src/api/modelsDeployedApis";
import { useModels } from "@/src/hooks/useModels";
import { useRefresh } from "@/src/hooks/useRefresh";
import { getErrorMessage } from "@/src/utils/errors";
import { DeviceTag } from "@/src/vesper/components/device-tag";
import { CHIP_STATUS_QUERY_KEY } from "@/src/vesper/hooks/use-chip-status";
import { DISCOVERED_CONTAINERS_QUERY_KEY } from "@/src/vesper/hooks/use-external-occupants";
import { useModelActionsPaused } from "@/src/vesper/hooks/use-model-actions-paused";

/** A container TT-Studio didn't start, by name, and the devices it holds. */
export interface ExternalContainerTarget {
  name: string;
  /** Devices it holds, when known */
  deviceIds: number[];
}

type Phase = "confirm" | "stopping" | "stopped" | "failed";

/**
 * Confirms and then stops (and removes) a container TT-Studio didn't start.
 * Unlike stopping a deployment, the devices it held aren't reset afterwards:
 * TT-Studio has no record of how it was using them.
 */
export function StopExternalContainerModal({
  target,
  onClose,
  onStopped,
}: {
  /** The container to stop; the modal is open while this is set */
  target: ExternalContainerTarget | null;
  onClose(): void;
  onStopped?(target: ExternalContainerTarget): void;
}) {
  const queryClient = useQueryClient();
  const { refreshModels } = useModels();
  const { triggerHardwareRefresh } = useRefresh();
  const paused = useModelActionsPaused();
  const [phase, setPhase] = useState<Phase>("confirm");
  const [error, setError] = useState<string | null>(null);

  // keep showing the container while the modal animates closed
  const targetRef = useRef(target);
  if (target) targetRef.current = target;
  const shown = target ?? targetRef.current;

  // a new target starts at the confirmation again
  useEffect(() => {
    if (target) {
      setPhase("confirm");
      setError(null);
    }
  }, [target?.name]); // eslint-disable-line react-hooks/exhaustive-deps

  const refreshViews = () => {
    refreshModels();
    void triggerHardwareRefresh();
    queryClient.invalidateQueries({ queryKey: CHIP_STATUS_QUERY_KEY });
    queryClient.invalidateQueries({
      queryKey: DISCOVERED_CONTAINERS_QUERY_KEY,
    });
  };

  const stop = async () => {
    if (!target) return;
    setPhase("stopping");
    setError(null);
    try {
      // the stop endpoint takes a container id or name
      await deleteModel(target.name);
      setPhase("stopped");
      refreshViews();
      onStopped?.(target);
      setTimeout(onClose, 1200);
    } catch (err) {
      setPhase("failed");
      setError(getErrorMessage(err));
      refreshViews();
    }
  };

  const name = shown?.name ?? "this container";
  const devices = shown?.deviceIds ?? [];

  return (
    <Modal
      open={target !== null}
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
      title={
        phase === "confirm"
          ? "Stop container?"
          : phase === "stopping"
            ? `Stopping ${name}`
            : phase === "stopped"
              ? `Stopped ${name}`
              : `Couldn't stop ${name}`
      }
      description={
        phase === "confirm"
          ? `${name} wasn't started by TT-Studio, so whoever started it will lose it. The container will be stopped and removed.`
          : phase === "stopping"
            ? "Stopping and removing the container."
            : phase === "stopped"
              ? "The container was stopped and removed."
              : "The container may still be running."
      }
      width={520}
      className="text-left"
    >
      <div className="flex flex-col gap-vesper-3 pt-vesper-2">
        {phase === "confirm" && paused && (
          <Admonition variant="info" size="sm">
            {paused}
          </Admonition>
        )}
        {devices.length > 0 && (
          <div className="flex flex-col gap-vesper-2">
            <Typography
              variant="label-sm"
              className="text-vesper-text-secondary"
            >
              {phase === "stopped" ? "Devices freed" : "Devices it holds"}
            </Typography>
            <div className="flex flex-wrap gap-vesper-2">
              {devices.map((id) => (
                <DeviceTag key={id} deviceId={id} />
              ))}
            </div>
          </div>
        )}
        {phase === "confirm" && (
          <Typography variant="copy-xs" className="text-vesper-text-tertiary">
            TT-Studio doesn&apos;t reset these devices afterwards. If a deploy
            onto them fails, reset them from the Hardware page.
          </Typography>
        )}
        {phase !== "confirm" && (
          <div className="flex items-center justify-between gap-vesper-4 rounded-vesper-2 border border-vesper-border-secondary px-vesper-4 py-vesper-3">
            <Typography variant="label-md" className="text-vesper-text-primary">
              Stop and remove container
            </Typography>
            <StatusIndicator
              state={
                phase === "stopping"
                  ? "progress"
                  : phase === "stopped"
                    ? "ready"
                    : "error"
              }
              label={
                phase === "stopping"
                  ? "In progress"
                  : phase === "stopped"
                    ? "Done"
                    : "Failed"
              }
              animated={phase === "stopping"}
            />
          </div>
        )}
        {error && (
          <Admonition variant="danger" size="sm">
            {error}
          </Admonition>
        )}
      </div>
      <div className="flex justify-end gap-vesper-6 mt-vesper-6">
        {phase === "confirm" ? (
          <>
            <Button size="lg" variant="tertiary" onClick={onClose}>
              Cancel
            </Button>
            <Button
              size="lg"
              variant="danger"
              disabled={!!paused}
              onClick={() => void stop()}
            >
              Stop container
            </Button>
          </>
        ) : (
          <Button size="lg" variant="tertiary" onClick={onClose}>
            {phase === "stopping" ? "Minimize" : "Close"}
          </Button>
        )}
      </div>
    </Modal>
  );
}
