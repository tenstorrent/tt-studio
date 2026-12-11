// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import React, { useState, useCallback, useEffect, useRef } from "react";
import {
  DeviceStateContext,
  type DeviceInfo,
  type DeviceStateData,
} from "../contexts/DeviceStateContext";

/**
 * Adaptive poll intervals by device state.
 * Fast polling during recovery states so the UI updates promptly.
 */
const POLL_INTERVALS: Record<string, number> = {
  HEALTHY: 30_000,
  BAD_STATE: 5_000,
  RESETTING: 2_000,
  NOT_PRESENT: 30_000,
  UNKNOWN: 10_000,
};

export const DeviceStateProvider: React.FC<{ children: React.ReactNode }> = ({
  children,
}) => {
  const [deviceState, setDeviceState] = useState<DeviceStateData | null>(null);
  const [lastKnownDevices, setLastKnownDevices] = useState<DeviceInfo[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  // Store the current state in a ref so the scheduled callback always reads
  // the latest value without creating stale closures.
  const stateRef = useRef<string>("UNKNOWN");
  // Remember the last real value so the board badge doesn't vanish and reappear during a reset.
  const lastBoardRef = useRef<{ board_type: string; board_name: string } | null>(
    null,
  );
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  // pollRef lets us call poll() from the refresh callback without circular deps.
  const pollRef = useRef<() => Promise<void>>(async () => {});

  const scheduleNext = useCallback(() => {
    if (timerRef.current) clearTimeout(timerRef.current);
    const interval = POLL_INTERVALS[stateRef.current] ?? 10_000;
    timerRef.current = setTimeout(() => pollRef.current(), interval);
  }, []);

  useEffect(() => {
    const poll = async () => {
      try {
        const response = await fetch("/board-api/device-state/");
        if (!response.ok)
          throw new Error(`HTTP ${response.status}: ${response.statusText}`);
        const data: DeviceStateData = await response.json();

        // Carry the last known board identity through transient "unknown"
        // readings (e.g. during a tt-smi reset) so the board badge stays put.
        const hasKnownBoard =
          !!data.board_type && data.board_type.toLowerCase() !== "unknown";
        if (hasKnownBoard) {
          lastBoardRef.current = {
            board_type: data.board_type,
            board_name: data.board_name,
          };
        } else if (lastBoardRef.current) {
          data.board_type = lastBoardRef.current.board_type;
          data.board_name = lastBoardRef.current.board_name;
        }

        // Readings during a reset list no devices; keep the last ones that did.
        // With no board present there's nothing to keep.
        if (data.devices?.length > 0) setLastKnownDevices(data.devices);
        else if (data.state === "NOT_PRESENT") setLastKnownDevices([]);

        stateRef.current = data.state;
        setDeviceState(data);
        setError(null);
      } catch (err) {
        setError(err instanceof Error ? err.message : "Unknown error");
      } finally {
        setLoading(false);
        scheduleNext();
      }
    };

    pollRef.current = poll;
    poll();

    return () => {
      if (timerRef.current) clearTimeout(timerRef.current);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const refresh = useCallback(() => {
    if (timerRef.current) clearTimeout(timerRef.current);
    pollRef.current();
  }, []);

  return (
    <DeviceStateContext.Provider
      value={{ deviceState, lastKnownDevices, loading, error, refresh }}
    >
      {children}
    </DeviceStateContext.Provider>
  );
};
