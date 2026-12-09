// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { Tooltip } from "@tenstorrent/vesper/tooltip";
import { cn } from "@/src/lib/utils";

/** Vesper has no star icon; this matches its 16px line icons. */
function StarIcon({ filled }: { filled: boolean }) {
  return (
    <svg
      viewBox="0 0 16 16"
      width="16"
      height="16"
      aria-hidden="true"
      fill={filled ? "currentColor" : "none"}
      stroke="currentColor"
      strokeWidth="1.25"
      strokeLinejoin="round"
    >
      <path d="M8 1.75l1.86 3.86 4.22.57-3.08 2.94.77 4.19L8 11.27l-3.77 2.04.77-4.19L1.92 6.18l4.22-.57L8 1.75z" />
    </svg>
  );
}

/** Stars or unstars a model. */
export function FavoriteStar({
  name,
  on,
  onToggle,
  className,
}: {
  /** The model's name, for the button's label */
  name: string;
  on: boolean;
  onToggle(): void;
  className?: string;
}) {
  const label = on
    ? `Remove ${name} from favorites`
    : `Add ${name} to favorites`;
  return (
    <Tooltip content={on ? "Remove from favorites" : "Add to favorites"}>
      <button
        type="button"
        aria-label={label}
        aria-pressed={on}
        onClick={(event) => {
          event.stopPropagation();
          onToggle();
        }}
        className={cn(
          "inline-flex items-center justify-center w-7 h-7 rounded-vesper-1 cursor-pointer",
          "transition-colors duration-vesper-fast focus-visible:outline-none focus-visible:shadow-vesper-focus-ring",
          on
            ? "text-vesper-icon-warning"
            : "text-vesper-icon-tertiary hover:text-vesper-icon-primary hover:bg-vesper-tint-neutral-200",
          className
        )}
      >
        <StarIcon filled={on} />
      </button>
    </Tooltip>
  );
}
