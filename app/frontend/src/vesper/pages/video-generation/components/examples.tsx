// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { AIVideoGen } from "@tenstorrent/vesper/icons";
import { Typography } from "@tenstorrent/vesper/typography";
import { EXAMPLE_PROMPTS } from "../examples";

/** What the page shows before anything has been generated. */
export function Examples({
  modelName,
  onPick,
}: {
  modelName: string | null;
  onPick(prompt: string): void;
}) {
  return (
    <div className="flex-1 min-h-0 overflow-auto flex flex-col items-center justify-center gap-vesper-10 px-vesper-6 py-vesper-10">
      <header className="flex flex-col gap-vesper-2 text-center max-w-xl">
        <Typography
          as="h2"
          variant="heading-sm"
          className="text-vesper-text-primary"
        >
          Create a video
        </Typography>
        <Typography variant="copy-md" className="text-vesper-text-secondary">
          Describe a scene and generate a short clip
          {modelName ? ` with ${modelName}` : ""}. Videos typically take 1–5
          minutes to generate.
        </Typography>
      </header>
      <ul className="w-full max-w-3xl grid grid-cols-1 sm:grid-cols-2 gap-vesper-6">
        {EXAMPLE_PROMPTS.map((prompt) => (
          <li key={prompt} className="flex">
            <button
              type="button"
              onClick={() => onPick(prompt)}
              className="w-full flex items-start gap-vesper-4 p-vesper-4 rounded-vesper-2 border border-vesper-border-secondary bg-vesper-background-secondary text-left transition-colors duration-vesper-fast hover:bg-vesper-tint-neutral-200 focus-visible:outline-none focus-visible:shadow-vesper-focus-ring cursor-pointer"
            >
              <span className="w-8 h-8 shrink-0 flex items-center justify-center rounded-vesper-1 bg-vesper-background-accent-subtle">
                <AIVideoGen
                  className="w-5 h-5 text-vesper-icon-accent"
                  aria-hidden
                />
              </span>
              <Typography
                as="span"
                variant="copy-sm"
                className="line-clamp-4 text-vesper-text-primary"
              >
                {prompt}
              </Typography>
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
}
