// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import axios from "axios";
import { useQuery } from "@tanstack/react-query";
import type { CatalogModel } from "@/src/vesper/types";

/** What Hugging Face says about a repo; every fact is null when unknown */
export interface HfRepoFacts {
  exists: boolean | null;
  gated: boolean | null;
  /** Whether the saved token (or no token, for an open repo) can download it */
  has_access: boolean | null;
  /** `granted`, `denied`, `no_token`, `auth_failed`, `not_found` or `error` */
  access_status: string | null;
  size_bytes: number | null;
  pipeline_tag: string | null;
  license: string | null;
  /** Why the Hub couldn't be asked, e.g. a timeout */
  error: string | null;
}

/** A model in tt-cli's released catalog, which may be newer than TT-Studio's */
export interface TtCliModel {
  name: string;
  /** tt-cli device configs that can serve it, e.g. `p300x2` */
  boards: string[];
  /** `COMPLETE`, `FUNCTIONAL` or `EXPERIMENTAL`; null when unknown */
  status: string | null;
  /** Whether it fits this board; null when that can't be told */
  fits: boolean | null;
  serve_command: string;
}

/** A tt-model-manager bundle on the Hugging Face Hub */
export interface CommunityBundle {
  repo: string;
  url: string;
  /** Boards its Hub tags name; empty when none do */
  boards: string[];
  /** Its model card names the looked-up repo as its base model */
  linked: boolean;
  /** In Tenstorrent's verified community catalog */
  verified: boolean;
  fits: boolean | null;
  serve_command: string;
}

/** Other ways to run the model on Tenstorrent hardware, outside TT-Studio */
export interface HfLookupElsewhere {
  /**
   * Whether tt-cli is installed on the host; null when that couldn't be found
   * out (inference-api unreachable or too old, or `tt` failed)
   */
  tt_cli_available: boolean | null;
  tt_cli: TtCliModel[];
  community: CommunityBundle[];
  /** Why the Hub couldn't be searched for community builds */
  community_error: string | null;
}

export interface HfLookup {
  repo: string;
  hf_url: string;
  /** Catalog models built from this repo, with their fit on this board */
  matches: CatalogModel[];
  catalog_error: string | null;
  hf: HfRepoFacts;
  /** Missing from a backend that predates it */
  elsewhere?: HfLookupElsewhere;
}

async function fetchHfLookup(repo: string) {
  const { data } = await axios.get<HfLookup>("/docker-api/hf-lookup/", {
    params: { repo },
  });
  return data;
}

/** Catalog matches and Hub facts for `repo` (an `owner/name`), once it's set. */
export function useHfLookup(repo: string | null) {
  return useQuery({
    queryKey: ["hf-lookup", repo?.toLowerCase()],
    queryFn: () => fetchHfLookup(repo!),
    enabled: !!repo,
    // An answer that couldn't reach the Hub or the catalog is worth asking
    // again at once (the backend doesn't cache those either)
    staleTime: (query) => {
      const data = query.state.data;
      return data &&
        !data.hf.error &&
        !data.catalog_error &&
        !data.elsewhere?.community_error
        ? 5 * 60_000
        : 0;
    },
    retry: false,
  });
}
