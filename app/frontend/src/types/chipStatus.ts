// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC
// This file incorporates work covered by the following copyright and permission notice:
// SPDX-FileCopyrightText: Copyright (c) 2023 shadcn
// PDX-License-Identifier: MIT

/** Status values returned for an individual chip slot. */
export type ChipSlotStatus = "available" | "occupied";

/**
 * Who holds an occupied slot: a deployment TT-Studio made, or a running
 * container it didn't start (another launcher, a manual `docker run`, ...).
 * Only external occupants are marked; the backend leaves it unset otherwise.
 */
export type ChipSlotSource = "managed" | "external";

/** Runtime occupancy information for one chip slot. */
export interface ChipStatusSlot {
  slot_id: number;
  status: ChipSlotStatus;
  /** The deployed model, or for an external occupant its container name */
  model_name?: string;
  port?: number;
  deployment_id?: number;
  is_multi_chip?: boolean;
  source?: ChipSlotSource;
}

/** Response shape returned by /docker-api/chip-status/. */
export interface ChipStatus {
  board_type: string;
  total_slots: number;
  slots: ChipStatusSlot[];
  /** Chips grouped by the card they sit on (tt-smi board_id), e.g. [[0, 1], [2, 3]]. */
  cards?: number[][];
}
