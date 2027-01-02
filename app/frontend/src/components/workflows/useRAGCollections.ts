// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2027 Tenstorrent AI ULC

import { useQuery } from "@tanstack/react-query";
import axios from "axios";

interface Collection {
  id: string;
  name: string;
}

export function useRAGCollections(enabled = true) {
  const query = useQuery({
    queryKey: ["collectionsList", "workflows"],
    enabled,
    retry: false,
    queryFn: async ({ signal }): Promise<Collection[]> => {
      const { data } = await axios.get("/collections-api/", { signal });
      const collections = Array.isArray(data) ? data : data?.results;
      if (!Array.isArray(collections)) {
        throw new Error("Unexpected collections response");
      }
      return collections;
    },
  });

  const collections = query.data ?? [];
  const status =
    query.isFetching || query.isPending
      ? "loading"
      : query.isError
        ? "error"
        : collections.length === 0
          ? "empty"
          : "ready";

  return { collections, status } as const;
}
