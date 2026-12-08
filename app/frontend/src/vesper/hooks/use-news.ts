// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import axios from "axios";
import { useQuery } from "@tanstack/react-query";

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
  /** The feed is turned off (TT_NEWS_FEED_URL is empty) */
  disabled?: boolean;
  error?: string;
}

export const NEWS_QUERY_KEY = ["news"];

async function fetchNews() {
  const { data } = await axios.get<NewsFeed>("/board-api/news/");
  return data;
}

/** What's new in the Tenstorrent ecosystem. The backend caches it for 30 min. */
export function useNews() {
  return useQuery({
    queryKey: NEWS_QUERY_KEY,
    queryFn: fetchNews,
    staleTime: 15 * 60_000,
    refetchInterval: 30 * 60_000,
    refetchOnWindowFocus: false,
  });
}
