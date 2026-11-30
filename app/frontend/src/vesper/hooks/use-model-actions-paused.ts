// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useIsResetting } from "@/src/hooks/useIsResetting";
import { useModels } from "@/src/hooks/useModels";
import { formatDeviceLabel } from "@/src/vesper/utils/models";
import { useDeviceResets } from "./use-device-resets";

const PAUSED = "Deploying and stopping models are paused until it finishes.";

/**
 * Why deploying and stopping models are paused right now, or `null` when they
 * aren't. While any reset runs, even of one device, the backend refuses
 * deploys and holds stops until it finishes; while the Docker control service
 * is unreachable neither can run at all (deployed models keep serving).
 */
export function useModelActionsPaused(): string | null {
  const isResetting = useIsResetting();
  const resets = useDeviceResets();
  const { controlPlaneDegraded } = useModels();
  if (isResetting) {
    if (resets.board) return `A board reset is in progress. ${PAUSED}`;
    if (resets.slots.length > 0) {
      const devices = resets.slots.map((slot) => formatDeviceLabel(slot));
      return `Resetting ${devices.join(", ")}. ${PAUSED}`;
    }
    return `A device reset is in progress. ${PAUSED}`;
  }
  if (controlPlaneDegraded) {
    return "The Docker control service is unreachable. Deploying and stopping models are paused until it's back; deployed models keep working.";
  }
  return null;
}
