// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { Typography } from "@tenstorrent/vesper/typography";
import { SHOWCASE } from "../showcase";

/** What the page shows before anything has been generated: example prompts. */
export function Showcase({ onPick }: { onPick(prompt: string): void }) {
  return (
    <div className="flex-1 min-h-0 overflow-auto">
      <div className="w-full max-w-4xl mx-auto flex flex-col items-center gap-vesper-8 px-vesper-6 py-vesper-8">
        <header className="flex flex-col gap-vesper-2 text-center">
          <Typography
            as="h2"
            variant="heading-sm"
            className="text-vesper-text-primary"
          >
            Create an image
          </Typography>
          <Typography variant="copy-md" className="text-vesper-text-secondary">
            Describe what you want to see, or start from one of these prompts.
          </Typography>
        </header>
        <ul className="w-full grid grid-cols-2 lg:grid-cols-3 gap-vesper-6">
          {SHOWCASE.map((example) => (
            <li key={example.prompt} className="flex">
              <button
                type="button"
                onClick={() => onPick(example.prompt)}
                className="group w-full flex flex-col overflow-hidden rounded-vesper-2 border border-vesper-border-secondary bg-vesper-background-primary text-left transition-colors duration-vesper-fast hover:border-vesper-border-primary hover:bg-vesper-tint-neutral-100 focus-visible:outline-none focus-visible:shadow-vesper-focus-ring cursor-pointer"
              >
                <img
                  src={example.src}
                  alt=""
                  className="w-full aspect-[4/3] object-cover bg-vesper-tint-neutral-200"
                />
                {/* the padding sits outside the clamped text, or the lines
                    past the clamp would show through it */}
                <span className="p-vesper-4">
                  <Typography
                    as="span"
                    variant="copy-xs"
                    className="line-clamp-2 text-vesper-text-secondary group-hover:text-vesper-text-primary"
                  >
                    {example.prompt}
                  </Typography>
                </span>
              </button>
            </li>
          ))}
        </ul>
      </div>
    </div>
  );
}
