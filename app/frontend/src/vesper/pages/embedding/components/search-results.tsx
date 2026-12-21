// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { Typography } from "@tenstorrent/vesper/typography";
import type { CollectionQueryResult } from "@/src/components/rag";

/**
 * The chunks closest to the question, nearest first. `distance` is how far a
 * chunk's embedding is from the question's, so smaller means more similar.
 */
export function SearchResults({ results }: { results: CollectionQueryResult }) {
  const rows = results.documents?.[0] ?? [];
  if (rows.length === 0) {
    return (
      <Typography variant="copy-sm" className="text-vesper-text-tertiary">
        No matches found.
      </Typography>
    );
  }
  return (
    <ul className="flex flex-col gap-vesper-3 max-h-96 overflow-auto">
      {rows.map((chunk, i) => (
        <li
          key={results.ids[0][i]}
          data-testid="search-result"
          className="flex flex-col gap-vesper-2 p-vesper-4 rounded-vesper-2 border border-vesper-border-secondary bg-vesper-background-secondary"
        >
          <div className="flex items-center justify-between gap-vesper-3">
            <Typography
              as="span"
              variant="label-xs-mono"
              className="truncate text-vesper-text-accent"
            >
              {(results.metadatas[0][i]?.source as string) || "chunk"}
            </Typography>
            <Typography
              as="span"
              variant="label-xs-mono"
              className="shrink-0 tabular-nums text-vesper-text-tertiary"
            >
              distance {results.distances[0][i].toFixed(4)}
            </Typography>
          </div>
          <Typography
            variant="copy-sm"
            className="line-clamp-3 text-vesper-text-primary"
          >
            {chunk}
          </Typography>
        </li>
      ))}
    </ul>
  );
}
