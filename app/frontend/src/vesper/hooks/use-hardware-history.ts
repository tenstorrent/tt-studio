// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import axios from "axios";
import { useQuery } from "@tanstack/react-query";
import type {
  EnergyResponse,
  HistoryRange,
  HistoryResponse,
} from "@/src/vesper/pages/hardware/history-data";

async function fetchHistory(range: HistoryRange) {
  const { data } = await axios.get<HistoryResponse>("/board-api/history/", {
    params: { range },
  });
  return data;
}

async function fetchEnergy() {
  const { data } = await axios.get<EnergyResponse>("/board-api/energy/");
  return data;
}

/** Recorded chip power/temperature for the last hour or day. */
export function useHardwareHistory(range: HistoryRange) {
  return useQuery({
    queryKey: ["hardware-history", range],
    queryFn: () => fetchHistory(range),
    refetchInterval: range === "1h" ? 15_000 : 60_000,
    staleTime: 5_000,
  });
}

/** Chip energy: all time, plus hourly UTC buckets to total by local day/month. */
export function useEnergyTotals() {
  return useQuery({
    queryKey: ["hardware-energy"],
    queryFn: fetchEnergy,
    refetchInterval: 60_000,
    staleTime: 10_000,
  });
}
