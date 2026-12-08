// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useCallback, useEffect, useMemo, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  READ_STATE_STORAGE_KEY,
  loadReadState,
  mergeFeed,
  parseFeed,
  reconcileReadState,
  saveReadState,
  unreadCount,
  visibleEvents,
  type NotificationEvent,
  type NotificationFeed,
  type ReadState,
} from "@/src/vesper/utils/notifications";

const QUERY_KEY = ["notifications"] as const;
const POLL_MS = 10_000;

async function fetchSince(since: number): Promise<NotificationFeed> {
  const response = await fetch(`/docker-api/events/?since=${since}`);
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return parseFeed(await response.json());
}

export interface Notifications {
  /** Listed events, newest first */
  events: NotificationEvent[];
  unread: number;
  readUpTo: number;
  /** Newest seq the server has issued */
  latest: number;
  /** Which server feed the events belong to */
  feedId: string | null;
  loaded: boolean;
  error: boolean;
  markAllRead: () => void;
  dismiss: (seq: number) => void;
}

/**
 * The notifications feed, polled every 10s. Each poll asks only for events
 * newer than the last one seen and merges them into the cached feed. What has
 * been read or dismissed is kept per browser in localStorage.
 */
export function useNotifications(): Notifications {
  const queryClient = useQueryClient();
  const query = useQuery<NotificationFeed>({
    queryKey: QUERY_KEY,
    queryFn: async () => {
      const prev = queryClient.getQueryData<NotificationFeed>(QUERY_KEY);
      const next = await fetchSince(prev?.latest ?? 0);
      // A recreated feed (new id, or its counter went backwards): start over.
      if (prev && (next.feedId !== prev.feedId || next.latest < prev.latest))
        return fetchSince(0);
      return mergeFeed(prev, next);
    },
    refetchInterval: POLL_MS,
  });

  const [stored, setStored] = useState<ReadState>(loadReadState);
  const update = useCallback((next: ReadState) => {
    setStored(next);
    saveReadState(next);
  }, []);

  // Other tabs marking things read.
  useEffect(() => {
    const onStorage = (e: StorageEvent) => {
      if (e.key === READ_STATE_STORAGE_KEY) setStored(loadReadState());
    };
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, []);

  const latest = query.data?.latest ?? 0;
  const feedId = query.data?.feedId ?? null;
  // The first feed this browser sees, or one recreated on the server, resets the
  // markers. Applied while rendering (so the badge never flashes a stale count)
  // and saved right after.
  const reconciled = query.data ? reconcileReadState(stored, query.data) : null;
  const readState = reconciled ?? stored;
  useEffect(() => {
    if (reconciled) update(reconciled);
  }, [reconciled, update]);

  // Re-evaluated every poll, which also ages items out of the 24h window.
  const now = Math.floor((query.dataUpdatedAt || Date.now()) / 1000);
  const events = useMemo(
    () => visibleEvents(query.data?.events ?? [], readState.dismissed, now),
    [query.data, readState.dismissed, now]
  );

  const markAllRead = useCallback(() => {
    if (latest > readState.readUpTo) update({ ...readState, readUpTo: latest });
  }, [latest, readState, update]);

  const dismiss = useCallback(
    (seq: number) => {
      if (readState.dismissed.includes(seq)) return;
      update({ ...readState, dismissed: [...readState.dismissed, seq] });
    },
    [readState, update]
  );

  return {
    events,
    unread: unreadCount(events, readState.readUpTo),
    readUpTo: readState.readUpTo,
    latest,
    feedId,
    loaded: query.data !== undefined,
    error: query.isError,
    markAllRead,
    dismiss,
  };
}
