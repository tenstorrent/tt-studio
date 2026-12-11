// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { Admonition } from "@tenstorrent/vesper/admonition";
import { Button } from "@tenstorrent/vesper/button";
import { Download, Spinner } from "@tenstorrent/vesper/icons";
import { Skeleton } from "@tenstorrent/vesper/skeleton";
import { TextButton } from "@tenstorrent/vesper/text-button";
import { Typography } from "@tenstorrent/vesper/typography";
import { useFollowEnd } from "@/src/vesper/hooks/use-follow-end";
import type { ImageGeneration } from "../store";

function Generation({ generation }: { generation: ImageGeneration }) {
  return (
    <li className="flex flex-col gap-vesper-4">
      <Typography
        variant="copy-md"
        className="self-end max-w-[min(36rem,85%)] px-vesper-4 py-vesper-3 rounded-vesper-2 bg-vesper-background-accent-base text-vesper-text-primary whitespace-pre-wrap break-words"
      >
        {generation.prompt}
      </Typography>
      {generation.status === "pending" && (
        <div className="flex flex-col gap-vesper-3">
          <Typography
            variant="label-sm"
            className="flex items-center gap-vesper-2 text-vesper-text-secondary"
          >
            <Spinner className="w-4 h-4 animate-spin" />
            Generating your image…
          </Typography>
          <Skeleton
            className="w-full max-w-md aspect-square rounded-vesper-2"
            aria-hidden
          />
        </div>
      )}
      {generation.status === "done" && generation.image && (
        <div className="flex flex-col items-start gap-vesper-3">
          <img
            src={generation.image}
            alt={`Generated image for: ${generation.prompt}`}
            className="w-full max-w-md h-auto rounded-vesper-2 border border-vesper-border-secondary bg-vesper-tint-neutral-200"
          />
          <Button
            as="a"
            href={generation.image}
            download={`generated-image-${generation.id}.jpg`}
            size="sm"
            variant="subtle"
            iconLeft={<Download />}
            aria-label="Download image"
          >
            Download
          </Button>
        </div>
      )}
      {generation.status === "error" && (
        <Admonition variant="danger" size="sm" subtle>
          {generation.error ?? "Failed to generate the image."}
        </Admonition>
      )}
    </li>
  );
}

/** The prompts so far and the images they produced, oldest first. */
export function GenerationList({
  generations,
  canClear,
  onClear,
}: {
  generations: ImageGeneration[];
  canClear: boolean;
  onClear(): void;
}) {
  const { contentRef, endRef, scrollProps } = useFollowEnd(generations);

  return (
    <div {...scrollProps} className="flex-1 min-h-0 overflow-auto">
      <div
        ref={contentRef}
        className="w-full max-w-3xl mx-auto flex flex-col gap-vesper-8 px-vesper-6 py-vesper-8"
      >
        <div className="flex items-center justify-between">
          <Typography
            as="h2"
            variant="heading-xs"
            className="text-vesper-text-primary"
          >
            Generated images
          </Typography>
          <TextButton
            type="button"
            size="sm"
            variant="subtle"
            disabled={!canClear}
            onClick={onClear}
          >
            Clear all
          </TextButton>
        </div>
        <ul className="flex flex-col gap-vesper-10">
          {generations.map((generation) => (
            <Generation key={generation.id} generation={generation} />
          ))}
        </ul>
        <div ref={endRef} />
      </div>
    </div>
  );
}
