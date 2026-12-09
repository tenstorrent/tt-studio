// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import axios from "axios";
import { useQuery } from "@tanstack/react-query";

export type WeightsState = "complete" | "partial" | "missing";

export interface WeightsOnDisk {
  state: WeightsState;
  /** Bytes of this model's weights already on disk */
  bytes: number;
}

interface WeightsStatusResponse {
  models: Record<string, WeightsOnDisk>;
  error: string | null;
}

export const WEIGHTS_ON_DISK_QUERY_KEY = ["weights-on-disk"];

async function fetchWeightsOnDisk() {
  const { data } = await axios.get<WeightsStatusResponse>(
    "/docker-api/weights-status/"
  );
  return data?.models ?? {};
}

/**
 * Which catalog models already have their weights downloaded on this host, by
 * catalog id. Models the host can't tell about (audio models, which download
 * inside their own container) are absent. Rechecked every minute, so a model
 * reads as on disk soon after its first deploy downloads it.
 */
export function useWeightsOnDisk() {
  return useQuery({
    queryKey: WEIGHTS_ON_DISK_QUERY_KEY,
    queryFn: fetchWeightsOnDisk,
    staleTime: 30_000,
    refetchInterval: 60_000,
  });
}
