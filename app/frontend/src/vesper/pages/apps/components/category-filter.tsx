// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { Chip } from "@tenstorrent/vesper/chip";
import { ALL_CATEGORIES } from "../constants";

/** One chip per category, in the order the backend lists them, plus "All". */
export function CategoryFilter({
  categories,
  total,
  active,
  onSelect,
}: {
  categories: readonly (readonly [string, number])[];
  total: number;
  active: string;
  onSelect(category: string): void;
}) {
  const tabs: (readonly [string, number])[] = [
    [ALL_CATEGORIES, total],
    ...categories,
  ];

  return (
    <div
      role="group"
      aria-label="Filter apps by category"
      className="flex flex-wrap items-center gap-vesper-2"
    >
      {tabs.map(([category, count]) => {
        const selected = category === active;
        return (
          <Chip
            key={category}
            type="button"
            size="md"
            variant="default"
            selected={selected}
            onChange={() => onSelect(category)}
          >
            {category}
            <span className="font-vesper-mono text-xs opacity-70">{count}</span>
          </Chip>
        );
      })}
    </div>
  );
}
