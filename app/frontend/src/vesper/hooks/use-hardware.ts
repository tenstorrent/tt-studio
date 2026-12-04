// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useMemo } from "react";
import { useDeviceState } from "@/src/hooks/useDeviceState";
import type { ChipStatus } from "@/src/types/chipStatus";
import type { DeploymentItem } from "@/src/vesper/types";
import { useChipStatus } from "./use-chip-status";
import { useDeployments } from "./use-deployments";
import { useDeviceResets } from "./use-device-resets";
import { externalOccupantOf } from "./use-external-occupants";

export type DeviceStatus =
  | "idle"
  | "busy"
  | "deploying"
  | "error"
  | "resetting";

export interface HardwareDevice {
  /** Chip index as reported by tt-smi */
  index: number;
  boardType: string;
  temperature: number | null;
  power: number | null;
  voltage: number | null;
  status: DeviceStatus;
  /** The deployment running on (or deploying onto) this device */
  deployment?: DeploymentItem;
  /** Name of the container holding this device when TT-Studio didn't start it */
  externalOccupant?: string;
  /** Device slot that drives this chip, used for resets */
  slot: number;
}

export interface HardwareCard {
  index: number;
  /** e.g. `n300`, `p300c` */
  boardType: string;
  devices: HardwareDevice[];
}

/** Map a device slot (what deployments and resets address) onto chip indices. */
export function chipsForSlot(
  slot: number,
  chipStatus: Pick<ChipStatus, "total_slots" | "cards"> | null,
  chipCount: number
): number[] {
  const totalSlots = chipStatus?.total_slots ?? chipCount;
  if (totalSlots >= chipCount) return [slot];
  // fewer slots than chips: each slot drives a whole card (e.g. an n300 has two
  // chips behind one PCIe device)
  const cards = chipStatus?.cards;
  if (cards && cards.length === totalSlots) return cards[slot] ?? [slot];
  const perSlot = Math.max(1, Math.floor(chipCount / Math.max(totalSlots, 1)));
  return Array.from({ length: perSlot }, (_, i) => slot * perSlot + i);
}

function slotForChip(
  chip: number,
  chipStatus: Pick<ChipStatus, "total_slots" | "cards"> | null,
  chipCount: number
) {
  const totalSlots = chipStatus?.total_slots ?? chipCount;
  for (let slot = 0; slot < totalSlots; slot++) {
    if (chipsForSlot(slot, chipStatus, chipCount).includes(chip)) return slot;
  }
  return chip;
}

/** `n300 L` -> `n300` */
function cardBoardType(boardType: string) {
  return boardType.replace(/\s+[LR]$/i, "").trim() || boardType;
}

/**
 * The detected Tenstorrent hardware grouped into cards and devices, with each
 * device's status derived from the deployments running on it.
 */
export function useHardware() {
  const { deviceState, lastKnownDevices, loading, error, refresh } =
    useDeviceState();
  const {
    chipStatus,
    isLoading: chipStatusLoading,
    refetch: refetchChipStatus,
  } = useChipStatus();
  const { items, isLoading: deploymentsLoading } = useDeployments();
  const resets = useDeviceResets();

  // A reset reads no devices until it finishes. Keep the ones last seen on
  // screen through it, without their (now stale) telemetry.
  const boardResetting = deviceState?.state === "RESETTING";
  const chips = useMemo(() => {
    const current = deviceState?.devices ?? [];
    if (current.length > 0 || !boardResetting) return current;
    return lastKnownDevices;
  }, [deviceState, boardResetting, lastKnownDevices]);
  const telemetryLive = (deviceState?.devices ?? []).length > 0;

  const cards = useMemo<HardwareCard[]>(() => {
    if (chips.length === 0) return [];

    // the chips being reset: every one for a board reset, else those of the
    // slots being reset
    const resettingChips = new Set(
      resets.board
        ? chips.map((c) => c.index)
        : resets.slots.flatMap((slot) =>
            chipsForSlot(slot, chipStatus, chips.length)
          )
    );

    // which deployment owns each chip
    const deploymentByChip = new Map<number, DeploymentItem>();
    for (const item of items) {
      if (item.state === "download-failed" || item.state === "deploy-failed")
        continue;
      for (const slot of item.deviceIds) {
        for (const chip of chipsForSlot(slot, chipStatus, chips.length)) {
          // prefer showing a live deployment over a dead one
          const existing = deploymentByChip.get(chip);
          if (!existing || existing.state === "error") {
            deploymentByChip.set(chip, item);
          }
        }
      }
    }
    const occupiedSlots = new Set(
      (chipStatus?.slots ?? [])
        .filter((s) => s.status === "occupied")
        .map((s) => s.slot_id)
    );

    const boardState = deviceState?.state;
    const toDevice = (index: number): HardwareDevice => {
      const chip = chips.find((c) => c.index === index);
      const slot = slotForChip(index, chipStatus, chips.length);
      const deployment = deploymentByChip.get(index);
      let status: DeviceStatus = "idle";
      if (resettingChips.has(index)) status = "resetting";
      else if (boardState === "BAD_STATE") status = "error";
      // a container being stopped holds its chip until it's gone, after which
      // the chip shows as resetting
      else if (deployment?.state === "active") status = "busy";
      else if (deployment?.state === "stopping") status = "busy";
      else if (deployment?.state === "error") status = "error";
      else if (deployment) status = "deploying";
      else if (occupiedSlots.has(slot)) status = "busy";
      return {
        index,
        boardType: chip?.board_type ?? "unknown",
        temperature: telemetryLive ? (chip?.temperature ?? null) : null,
        power: telemetryLive ? (chip?.power ?? null) : null,
        voltage: telemetryLive ? (chip?.voltage ?? null) : null,
        status,
        deployment,
        externalOccupant: deployment
          ? undefined
          : externalOccupantOf(chipStatus, slot),
        slot,
      };
    };

    const indices = chips.map((c) => c.index).sort((a, b) => a - b);
    const groups =
      chipStatus?.cards && chipStatus.cards.length > 0
        ? chipStatus.cards
        : indices.map((i) => [i]);
    // chips the card grouping doesn't mention still need to be shown
    const grouped = new Set(groups.flat());
    const allGroups = [
      ...groups.map((g) => g.filter((i) => indices.includes(i))),
      ...indices.filter((i) => !grouped.has(i)).map((i) => [i]),
    ].filter((g) => g.length > 0);

    return allGroups.map((group, index) => {
      const devices = group.map(toDevice);
      return {
        index,
        boardType: cardBoardType(devices[0]?.boardType ?? "unknown"),
        devices,
      };
    });
  }, [deviceState, chips, telemetryLive, resets, chipStatus, items]);

  // Which chips share a card, and which deployment runs on each, come from
  // chip status and the deployment list. Drawn before both are in, a card's
  // devices show apart and idle, then deploying, before settling, so keep
  // detecting until they are. With no chips there's nothing to wait for.
  const hasChips = chips.length > 0;
  const isDetecting =
    (loading && !deviceState) ||
    (hasChips && (chipStatusLoading || deploymentsLoading));

  return {
    cards,
    /** What's being reset right now, if anything */
    resets,
    boardName: deviceState?.board_name ?? null,
    boardState: deviceState?.state ?? null,
    resetSuggested: deviceState?.reset_suggested ?? false,
    chipStatus,
    isDetecting,
    error,
    rescan: () => {
      refresh();
      refetchChipStatus();
    },
  };
}
