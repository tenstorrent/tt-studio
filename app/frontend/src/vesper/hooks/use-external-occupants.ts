// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useMemo } from "react";
import { useQuery } from "@tanstack/react-query";
import { discoverContainers } from "@/src/api/modelsDeployedApis";
import type { ChipStatus } from "@/src/types/chipStatus";
import { useChipStatus } from "./use-chip-status";

/** A running container that TT-Studio didn't start, holding device slots. */
export interface ExternalOccupant {
  /** Container name (the backend falls back to a short id when it has none) */
  name: string;
  /** Device slots it holds, ascending */
  deviceIds: number[];
}

/**
 * The containers TT-Studio didn't start that hold devices, one entry per
 * container, as chip status reports them.
 */
export function getExternalOccupants(
  chipStatus: Pick<ChipStatus, "slots"> | null | undefined
): ExternalOccupant[] {
  const byName = new Map<string, number[]>();
  for (const slot of chipStatus?.slots ?? []) {
    if (slot.status !== "occupied" || slot.source !== "external") continue;
    const name = slot.model_name || `device ${slot.slot_id}`;
    byName.set(name, [...(byName.get(name) ?? []), slot.slot_id]);
  }
  return [...byName.entries()]
    .map(([name, deviceIds]) => ({
      name,
      deviceIds: [...deviceIds].sort((a, b) => a - b),
    }))
    .sort((a, b) => a.deviceIds[0] - b.deviceIds[0]);
}

/** The external occupant holding a device slot, if any. */
export function externalOccupantOf(
  chipStatus: Pick<ChipStatus, "slots"> | null | undefined,
  slotId: number
): string | undefined {
  const slot = chipStatus?.slots.find((s) => s.slot_id === slotId);
  return slot?.status === "occupied" && slot.source === "external"
    ? slot.model_name || `device ${slot.slot_id}`
    : undefined;
}

export const DISCOVERED_CONTAINERS_QUERY_KEY = ["discovered-containers"];

const containerName = (name: string) => name.replace(/^\//, "");

/**
 * Containers TT-Studio didn't start that hold devices, and which of them can
 * be adopted through Register External Model (only model servers can be).
 */
export function useExternalOccupants() {
  const { chipStatus } = useChipStatus();
  const occupants = useMemo(
    () => getExternalOccupants(chipStatus),
    [chipStatus]
  );

  // only worth asking while something outside TT-Studio holds a device
  const discovered = useQuery({
    queryKey: DISCOVERED_CONTAINERS_QUERY_KEY,
    queryFn: discoverContainers,
    enabled: occupants.length > 0,
    staleTime: 10_000,
    refetchInterval: occupants.length > 0 ? 30_000 : false,
  });

  const registerable = useMemo(
    () => new Set((discovered.data ?? []).map((c) => containerName(c.name))),
    [discovered.data]
  );

  return {
    occupants,
    /** Whether a container can be adopted through Register External Model */
    isRegisterable: (name: string) => registerable.has(containerName(name)),
  };
}
