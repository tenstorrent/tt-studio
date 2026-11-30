// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useEffect, useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Admonition } from "@tenstorrent/vesper/admonition";
import { Button } from "@tenstorrent/vesper/button";
import {
  CaretDown,
  CaretUp,
  Chip as ChipIcon,
  Link,
  Reset,
} from "@tenstorrent/vesper/icons";
import { Modal } from "@tenstorrent/vesper/modal";
import {
  StatusIndicator,
  type StatusIndicatorState,
} from "@tenstorrent/vesper/status-indicator";
import { TextButton } from "@tenstorrent/vesper/text-button";
import { Typography } from "@tenstorrent/vesper/typography";
import { cn } from "@/src/lib/utils";
import { fetchDeployments } from "@/src/api/modelsDeployedApis";
import { useIsResetting } from "@/src/hooks/useIsResetting";
import { useModels } from "@/src/hooks/useModels";
import { useDeployments } from "@/src/vesper/hooks/use-deployments";
import { chipsForSlot } from "@/src/vesper/hooks/use-hardware";
import { useChipStatus } from "@/src/vesper/hooks/use-chip-status";
import { useDeviceResets } from "@/src/vesper/hooks/use-device-resets";
import {
  externalOccupantOf,
  getExternalOccupants,
  type ExternalOccupant,
} from "@/src/vesper/hooks/use-external-occupants";
import { useDeviceState } from "@/src/hooks/useDeviceState";
import {
  resetTargetKey,
  useHardwareReset,
  type ResetProgress,
  type ResetTarget,
} from "@/src/vesper/hooks/use-hardware-reset";
import { formatDeviceLabel } from "@/src/vesper/utils/models";
import type { DeploymentItem } from "@/src/vesper/types";

interface ResetUnit {
  target: ResetTarget;
  slots: number[];
  label: string;
  boardType: string;
  deployment?: DeploymentItem;
  /** Container holding the slot when TT-Studio didn't start it */
  externalOccupant?: string;
  occupied: boolean;
}

/**
 * The reset units of the board: every deployed model owns all of its slots as
 * one unit (so a multi-device model is never half reset), and every remaining
 * slot is its own unit.
 */
function useResetUnits(): { units: ResetUnit[]; prefix: string } {
  const { chipStatus } = useChipStatus();
  const { deviceState, lastKnownDevices } = useDeviceState();
  const { items } = useDeployments();

  return useMemo(() => {
    const totalSlots = chipStatus?.total_slots ?? 0;
    // a reset reads no devices until it finishes; keep the labels steady
    const current = deviceState?.devices ?? [];
    const chips = current.length > 0 ? current : lastKnownDevices;
    const prefix = totalSlots < chips.length ? "C" : "D";
    // a chip's own type (e.g. p300c), never the board's name (P300x2); none
    // until a chip has been read
    const boardTypeForSlots = (slots: number[]) => {
      const chip = chips.find((c) =>
        chipsForSlot(slots[0], chipStatus, chips.length).includes(c.index)
      );
      return (chip?.board_type ?? "").replace(/\s+[LR]$/i, "");
    };

    const units: ResetUnit[] = [];
    const consumed = new Set<number>();
    for (let slot = 0; slot < totalSlots; slot++) {
      if (consumed.has(slot)) continue;
      const deployment = items.find(
        (item) =>
          item.containerId &&
          item.state !== "download-failed" &&
          item.state !== "deploy-failed" &&
          item.deviceIds.includes(slot)
      );
      if (deployment?.containerId) {
        const slots = deployment.deviceIds
          .filter((s) => s < totalSlots)
          .sort((a, b) => a - b);
        slots.forEach((s) => consumed.add(s));
        units.push({
          target: {
            kind: "model",
            containerId: deployment.containerId,
            slots,
          },
          slots,
          label: slots.map((s) => formatDeviceLabel(s, prefix)).join(" + "),
          boardType: boardTypeForSlots(slots),
          deployment,
          occupied: true,
        });
      } else {
        units.push({
          target: { kind: "slot", slot },
          slots: [slot],
          label: formatDeviceLabel(slot, prefix),
          boardType: boardTypeForSlots([slot]),
          externalOccupant: externalOccupantOf(chipStatus, slot),
          occupied:
            chipStatus?.slots.find((s) => s.slot_id === slot)?.status ===
            "occupied",
        });
      }
    }
    return { units, prefix };
  }, [chipStatus, deviceState, lastKnownDevices, items]);
}

function unitStatus(
  unit: ResetUnit,
  progress: ResetProgress,
  /** Whether a reset started elsewhere (e.g. a model's stop) covers it */
  resettingElsewhere: boolean
): { state: StatusIndicatorState; label: string; animated?: boolean } {
  if (progress.step === "idle" && resettingElsewhere) {
    return { state: "progress", label: "Resetting", animated: true };
  }
  switch (progress.step) {
    case "stopping":
      return { state: "progress", label: "Stopping", animated: true };
    case "resetting":
      return { state: "progress", label: "Resetting", animated: true };
    case "done":
      return { state: "ready", label: "Reset" };
    case "failed":
      return { state: "error", label: "Reset failed" };
    default:
      break;
  }
  if (unit.deployment?.state === "error")
    return { state: "error", label: "Failed" };
  if (unit.deployment?.state === "stopping")
    return { state: "progress", label: "Stopping", animated: true };
  if (unit.deployment?.state === "active" || unit.occupied)
    return { state: "ready", label: "Busy" };
  if (unit.deployment) return { state: "progress", label: "Deploying" };
  return { state: "cancelled", label: "Idle" };
}

function ResetOutput({ output, failed }: { output: string; failed?: boolean }) {
  const [open, setOpen] = useState(false);
  if (!output) return null;
  return (
    <div className="flex flex-col gap-vesper-2">
      <TextButton
        type="button"
        size="sm"
        variant="subtle"
        iconRight={open ? <CaretUp /> : <CaretDown />}
        onClick={() => setOpen(!open)}
        className="mr-auto"
      >
        {open ? "Hide output" : "Show output"}
      </TextButton>
      {open && (
        <pre
          className={cn(
            "max-h-40 overflow-auto rounded-vesper-1 p-vesper-3 font-vesper-mono text-xs whitespace-pre-wrap bg-vesper-tint-neutral-200",
            failed ? "text-vesper-text-error" : "text-vesper-text-secondary"
          )}
        >
          {output}
        </pre>
      )}
    </div>
  );
}

function ResetUnitCard({
  unit,
  progress,
  resettingElsewhere,
  disabled,
  onReset,
}: {
  unit: ResetUnit;
  progress: ResetProgress;
  resettingElsewhere: boolean;
  disabled: boolean;
  onReset(): void;
}) {
  const status = unitStatus(unit, progress, resettingElsewhere);
  const failed = unit.deployment?.state === "error";
  return (
    <div
      className={cn(
        "flex flex-col gap-vesper-4 rounded-vesper-2 border p-vesper-4 bg-vesper-background-primary",
        failed
          ? "border-vesper-border-error-subtle"
          : "border-vesper-border-secondary"
      )}
    >
      <div className="flex items-center gap-vesper-3">
        <Typography
          variant="label-md-bold"
          className="text-vesper-text-primary"
        >
          {unit.label}
        </Typography>
        {unit.boardType && (
          <Typography
            variant="label-xs"
            className="flex items-center gap-vesper-1 text-vesper-text-secondary"
          >
            <ChipIcon className="w-3.5 h-3.5" />
            {unit.boardType}
          </Typography>
        )}
        <StatusIndicator
          className="ml-auto [&_.vesper-status-indicator-label]:font-vesper-mono [&_.vesper-status-indicator-label]:uppercase [&_.vesper-status-indicator-label]:text-xs"
          state={status.state}
          label={status.label}
          animated={status.animated}
        />
      </div>
      <Typography
        variant="label-sm"
        className={cn(
          "flex items-center gap-vesper-2 min-h-4",
          failed ? "text-vesper-text-error" : "text-vesper-text-accent"
        )}
      >
        {unit.deployment ? (
          <>
            <Link className="w-4 h-4 shrink-0" />
            <span className="truncate">{unit.deployment.modelName}</span>
          </>
        ) : (
          unit.externalOccupant && (
            <span
              className="truncate text-vesper-text-secondary"
              title={`${unit.externalOccupant} (started outside TT-Studio)`}
            >
              {unit.externalOccupant}
              <span className="text-vesper-text-tertiary">
                {" "}
                · outside TT-Studio
              </span>
            </span>
          )
        )}
      </Typography>
      {progress.error && (
        <Typography variant="copy-xs" className="text-vesper-text-error">
          {progress.error}
        </Typography>
      )}
      <ResetOutput
        output={progress.output}
        failed={progress.step === "failed"}
      />
      <Button
        type="button"
        size="xs"
        variant={failed ? "danger" : "tertiary"}
        iconLeft={<Reset />}
        className="mr-auto"
        disabled={disabled || unit.deployment?.state === "stopping"}
        onClick={onReset}
      >
        Reset
      </Button>
    </div>
  );
}

/**
 * What a reset does to containers TT-Studio didn't start that hold the devices
 * being reset. Reset all stops every model server it finds, including ones
 * TT-Studio didn't start; any other container keeps running while its devices
 * are reset under it. A single device's reset never stops anything.
 */
function OutsideContainersNotice({
  occupants,
  prefix,
  stoppedNames,
}: {
  occupants: ExternalOccupant[];
  prefix: string;
  /** Containers the reset stops, or `null` while that isn't known */
  stoppedNames: ReadonlySet<string> | null;
}) {
  if (occupants.length === 0) return null;
  const outcome = (occupant: ExternalOccupant) => {
    const several = occupant.deviceIds.length > 1;
    if (!stoppedNames)
      return `will lose ${several ? "its devices" : "its device"}.`;
    if (stoppedNames.has(occupant.name)) return "will be stopped and removed.";
    return `keeps running, but ${several ? "its devices are" : "its device is"} reset under it.`;
  };
  return (
    <Admonition variant="warning" size="sm">
      <div className="flex flex-col gap-vesper-2">
        <span>
          {occupants.length === 1 ? "A container" : "Containers"} TT-Studio
          didn't start {occupants.length === 1 ? "is" : "are"} using{" "}
          {occupants.length === 1 ? "a device" : "devices"} that will be reset:
        </span>
        <ul className="flex flex-col gap-vesper-1 list-disc pl-vesper-5">
          {occupants.map((occupant) => (
            <li key={occupant.name}>
              <span className="font-vesper-mono break-all">
                {occupant.name}
              </span>{" "}
              on{" "}
              {occupant.deviceIds
                .map((slot) => formatDeviceLabel(slot, prefix))
                .join(", ")}{" "}
              {outcome(occupant)}
            </li>
          ))}
        </ul>
      </div>
    </Admonition>
  );
}

/**
 * Resets devices individually or the whole board at once. Every reset is
 * confirmed first, since it interrupts anything running on those devices.
 */
export function ResetHardwareModal({
  open,
  onOpenChange,
  initialSlot,
  onResetFinished,
}: {
  open: boolean;
  onOpenChange(open: boolean): void;
  /** When set, the modal opens straight to confirming a reset of this slot */
  initialSlot?: number | null;
  /** Called with the slots that were reset, once a reset succeeds */
  onResetFinished?(slots: number[]): void;
}) {
  const { units, prefix } = useResetUnits();
  const reset = useHardwareReset();
  const boardResetting = useIsResetting();
  // what's being reset, wherever it was started from
  const resets = useDeviceResets();
  // a model's stop resets its devices as its last step; let it finish first
  const { isDeleteInFlight: stopInFlight } = useModels();
  const [confirming, setConfirming] = useState<ResetUnit | "all" | null>(null);

  // containers TT-Studio didn't start that hold devices; a reset affects them
  // too, so the confirmation names them
  const { chipStatus } = useChipStatus();
  const outsideOccupants = useMemo(
    () => getExternalOccupants(chipStatus),
    [chipStatus]
  );
  // Reset all stops every container the deployments endpoint lists: TT-Studio's
  // own, and model servers it didn't start (listed as `docker_only`)
  const resetAllStops = useQuery({
    queryKey: ["reset-all-outside-stops"],
    queryFn: async () =>
      (await fetchDeployments())
        .filter((d) => d.source === "docker_only")
        .map((d) => (d.name ?? "").replace(/^\//, "")),
    enabled: open && confirming === "all" && outsideOccupants.length > 0,
    staleTime: 0,
  });
  const outsideNotice =
    confirming === "all" ? (
      <OutsideContainersNotice
        occupants={outsideOccupants}
        prefix={prefix}
        stoppedNames={
          resetAllStops.isSuccess ? new Set(resetAllStops.data) : null
        }
      />
    ) : confirming?.externalOccupant ? (
      <OutsideContainersNotice
        occupants={[
          { name: confirming.externalOccupant, deviceIds: confirming.slots },
        ]}
        prefix={prefix}
        // resetting one device stops nothing
        stoppedNames={new Set()}
      />
    ) : null;

  // open straight into the confirmation for a specific device
  useEffect(() => {
    if (!open || initialSlot === null || initialSlot === undefined) return;
    const unit = units.find((u) => u.slots.includes(initialSlot));
    if (unit) setConfirming(unit);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, initialSlot]);

  const boardStep = reset.board.step;
  const showBoardProgress = boardStep !== "idle";
  const { deviceState } = useDeviceState();
  const boardState = deviceState?.state;
  // with no device to reset, tt-smi has nothing to act on
  const noDevice = boardState === "NOT_PRESENT";
  const busy =
    reset.isRunning ||
    boardResetting ||
    resets.active ||
    stopInFlight ||
    noDevice;
  // what a reset started elsewhere covers, in a sentence
  const resettingLabel = resets.board
    ? "A board reset is in progress."
    : resets.slots.length > 0
      ? `Resetting ${resets.slots
          .map((slot) => formatDeviceLabel(slot, prefix))
          .join(", ")}.`
      : "A device reset is in progress.";
  // why a reset can't start right now, for the confirmation step
  const busyReason = reset.isRunning
    ? "Another reset is still running."
    : resets.active
      ? `${resettingLabel} Wait for it to finish.`
      : stopInFlight
        ? "A model is being stopped. Resets are paused until it finishes."
        : noDevice
          ? "No Tenstorrent device is detected."
          : null;

  const confirmTitle =
    confirming === "all"
      ? "Are you sure you want to reset every card?"
      : "Are you sure you want to reset this processor?";
  const confirmDescription =
    confirming === "all"
      ? "This action cannot be undone. Every deployed model will be stopped, and all devices will be reset."
      : "This action cannot be undone. Resetting will interrupt any ongoing processes on this device.";

  return (
    <>
      <Modal
        open={open && confirming === null}
        onOpenChange={(next) => {
          if (!next && confirming === null) {
            onOpenChange(false);
            if (!reset.isRunning) reset.clear();
          }
        }}
        title="Reset cards"
        description="Reset individually or all at once"
        width={640}
        className="text-left"
      >
        {/* scrolls once the modal would outgrow 760px or the viewport; spans the
            modal's full width so the scrollbar sits at its edge */}
        <div className="-mx-vesper-6 px-vesper-6 overflow-y-auto max-h-[calc(min(100vh-4rem,47.5rem)-12.5rem)]">
          <div className="flex flex-col gap-vesper-4 pt-vesper-2">
            {resets.active && !reset.isRunning && (
              <Admonition variant="info" size="sm">
                {resettingLabel} Other resets are paused until it finishes,
                which takes about{" "}
                {resets.board ? "a minute or two" : "a minute"}.
              </Admonition>
            )}
            {stopInFlight && !resets.active && !reset.isRunning && (
              <Admonition variant="info" size="sm">
                A model is being stopped. Resets are paused until it finishes.
              </Admonition>
            )}
            {!showBoardProgress && (
              <>
                {boardState === "BAD_STATE" && (
                  <Admonition variant="danger" size="sm">
                    The board isn't responding. A reset is strongly recommended.
                  </Admonition>
                )}
                {boardState === "NOT_PRESENT" && (
                  <Admonition variant="danger" size="sm">
                    No Tenstorrent device detected: /dev/tenstorrent wasn't
                    found. Check the hardware connection.
                  </Admonition>
                )}
                {boardState === "HEALTHY" &&
                  !resets.active &&
                  !reset.isRunning && (
                    <Admonition variant="success" size="sm" subtle>
                      The board is healthy. A reset is available if you need it.
                    </Admonition>
                  )}
                <Admonition variant="danger" size="sm" subtle>
                  Warning: Resetting a chip will interrupt any ongoing processes
                  on that device.
                </Admonition>
                {units.length === 0 ? (
                  <Typography
                    variant="copy-sm"
                    className="text-vesper-text-secondary"
                  >
                    No devices detected.
                  </Typography>
                ) : (
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-vesper-4">
                    {units.map((unit) => (
                      <ResetUnitCard
                        key={resetTargetKey(unit.target)}
                        unit={unit}
                        progress={reset.getProgress(unit.target)}
                        resettingElsewhere={
                          resets.board ||
                          unit.slots.some((slot) => resets.slots.includes(slot))
                        }
                        disabled={busy}
                        onReset={() => setConfirming(unit)}
                      />
                    ))}
                  </div>
                )}
              </>
            )}
            {showBoardProgress && (
              <div className="flex flex-col gap-vesper-4">
                <BoardResetStep
                  label="Stop all deployed models"
                  state={
                    boardStep === "stopping"
                      ? "active"
                      : boardStep === "failed" && !reset.board.output
                        ? "failed"
                        : "done"
                  }
                />
                <BoardResetStep
                  label="Reset all devices"
                  state={
                    boardStep === "resetting"
                      ? "active"
                      : boardStep === "done"
                        ? "done"
                        : boardStep === "failed"
                          ? "failed"
                          : "pending"
                  }
                />
                {reset.board.error && (
                  <Admonition variant="danger" size="sm">
                    {reset.board.error}
                  </Admonition>
                )}
                {reset.board.output && (
                  <pre className="max-h-48 overflow-auto rounded-vesper-1 p-vesper-3 font-vesper-mono text-xs whitespace-pre-wrap bg-vesper-tint-neutral-200 text-vesper-text-secondary">
                    {reset.board.output}
                  </pre>
                )}
              </div>
            )}
          </div>
        </div>
        <div className="flex justify-end gap-vesper-6 mt-vesper-6">
          {showBoardProgress ? (
            <Button
              size="lg"
              variant="tertiary"
              onClick={() => {
                onOpenChange(false);
                if (!reset.isRunning) reset.clear();
              }}
            >
              {reset.isRunning ? "Minimize" : "Done"}
            </Button>
          ) : (
            <>
              <Button
                size="lg"
                variant="tertiary"
                onClick={() => onOpenChange(false)}
              >
                Cancel
              </Button>
              <Button
                size="lg"
                variant="danger"
                disabled={busy || units.length === 0}
                onClick={() => setConfirming("all")}
              >
                Reset all cards
              </Button>
            </>
          )}
        </div>
      </Modal>
      <Modal
        open={open && confirming !== null}
        onOpenChange={(next) => {
          if (!next) setConfirming(null);
        }}
        title={confirmTitle}
        description={confirmDescription}
        width={500}
        className="text-left"
      >
        {(busyReason || outsideNotice) && (
          <div className="flex flex-col gap-vesper-3 pt-vesper-2 mb-vesper-6">
            {outsideNotice}
            {busyReason && (
              <Admonition variant="info" size="sm">
                {busyReason}
              </Admonition>
            )}
          </div>
        )}
        <div className="flex gap-vesper-6">
          <Button
            size="lg"
            variant="tertiary"
            className="w-full"
            onClick={() => setConfirming(null)}
          >
            Nevermind
          </Button>
          <Button
            size="lg"
            variant="danger"
            className="w-full"
            disabled={busy}
            onClick={() => {
              const target = confirming;
              setConfirming(null);
              if (target === "all") {
                void reset.resetBoard().then((ok) => {
                  if (ok) onResetFinished?.(units.flatMap((u) => u.slots));
                });
              } else if (target) {
                void reset.resetTarget(target.target).then((ok) => {
                  if (ok) onResetFinished?.(target.slots);
                });
              }
            }}
          >
            Reset
          </Button>
        </div>
      </Modal>
    </>
  );
}

function BoardResetStep({
  label,
  state,
}: {
  label: string;
  state: "pending" | "active" | "done" | "failed";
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
    <div className="flex items-center justify-between gap-vesper-4 rounded-vesper-2 border border-vesper-border-secondary px-vesper-4 py-vesper-3">
      <Typography variant="label-md" className="text-vesper-text-primary">
        {label}
      </Typography>
      <StatusIndicator
        state={indicator[state]}
        label={text[state]}
        animated={state === "active"}
      />
    </div>
  );
}
