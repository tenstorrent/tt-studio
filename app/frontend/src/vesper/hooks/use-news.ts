// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import axios from "axios";
import { useMutation, useQueryClient, useQuery } from "@tanstack/react-query";

export type NewsKind = "release" | "entry" | "article";

/** An item from `/board-api/news/`: plain text, https links only. */
export interface NewsItem {
  id: string;
  url: string;
  kind: NewsKind;
  title: string;
  summary: string;
  date: string | null;
  official: boolean;
  topics: string[];
  /** `owner/repo` of a GitHub release */
  project: string | null;
  /** The release tag, e.g. `v2.13.0` */
  version: string | null;
  /** A TT-Studio release newer than the build running here (null: not one, or unknown) */
  update: boolean | null;
}

export interface NewsFeed {
  items: NewsItem[];
  /** Unix seconds the shown copy was fetched */
  updated: number | null;
  /** The feed couldn't be reached; this is the last good copy */
  stale: boolean;
  /** The feed's home page */
  source: string | null;
  current_version?: string | null;
  /** The backend is fetching a newer copy; ask again shortly */
  refreshing?: boolean;
  /** The feed is turned off (TT_NEWS_FEED_URL is empty) */
  disabled?: boolean;
  error?: string;
}

export const NEWS_QUERY_KEY = ["news"];

/** While the backend refreshes, poll this often for the new copy */
const REFRESHING_POLL_MS = 3_000;

async function fetchNews(refresh = false) {
  const { data } = await axios.get<NewsFeed>("/board-api/news/", {
    params: refresh ? { refresh: 1 } : undefined,
  });
  return data;
}

/**
 * What's new in the Tenstorrent ecosystem. The backend answers from its copy
 * at once and refreshes in the background; while `refreshing`, this polls
 * until the new copy is in.
 */
export function useNews() {
  return useQuery({
    queryKey: NEWS_QUERY_KEY,
    queryFn: () => fetchNews(),
    staleTime: 15 * 60_000,
    refetchInterval: (query: { state: { data?: NewsFeed } }) =>
      query.state.data?.refreshing ? REFRESHING_POLL_MS : 30 * 60_000,
    refetchOnWindowFocus: false,
  });
}

/** Ask the backend to fetch the feed now (it rate-limits how often). */
export function useRefreshNews() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () => fetchNews(true),
    onSuccess: (data) => queryClient.setQueryData(NEWS_QUERY_KEY, data),
  });
}
