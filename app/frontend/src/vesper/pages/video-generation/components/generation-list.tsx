// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useEffect, useState } from "react";
import { Admonition } from "@tenstorrent/vesper/admonition";
import { Button } from "@tenstorrent/vesper/button";
import { Download, Spinner } from "@tenstorrent/vesper/icons";
import { Skeleton } from "@tenstorrent/vesper/skeleton";
import { TextButton } from "@tenstorrent/vesper/text-button";
import { Typography } from "@tenstorrent/vesper/typography";
import { useFollowEnd } from "@/src/vesper/hooks/use-follow-end";
import type { VideoGenProgress, VideoGeneration } from "../types";

const formatClock = (totalSeconds: number) => {
  const s = Math.max(0, Math.floor(totalSeconds));
  const mins = Math.floor(s / 60);
  const secs = s % 60;
  return `${mins}:${secs.toString().padStart(2, "0")}`;
};

// Generation time isn't known ahead of time, so show a placeholder for the
// video plus the true elapsed clock instead of a percentage against a made-up
// estimate.
function Progress({ progress }: { progress: VideoGenProgress | null }) {
  const startedAt = progress?.startedAt;
  const [now, setNow] = useState(() => Date.now());

  // the clock is derived from the start time so it is right after a remount
  useEffect(() => {
    if (startedAt == null) return;
    setNow(Date.now());
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [startedAt]);

  return (
    <div
      role="status"
      aria-label="Video generation progress"
      className="w-full max-w-xl flex flex-col gap-vesper-3"
    >
      <div className="flex items-center justify-between gap-vesper-3">
        <Typography
          variant="label-sm"
          className="flex items-center gap-vesper-2 text-vesper-text-secondary"
        >
          <Spinner className="w-4 h-4 animate-spin" />
          {!progress || progress.phase === "queued"
            ? "Queued…"
            : "Generating your video…"}
        </Typography>
        <Typography
          variant="label-xs-mono"
          className="tabular-nums text-vesper-text-secondary"
        >
          {startedAt == null
            ? "Waiting for the model…"
            : formatClock((now - startedAt) / 1000)}
        </Typography>
      </div>
      <Skeleton className="w-full aspect-video rounded-vesper-2" aria-hidden />
      <Typography variant="copy-xs" className="text-vesper-text-tertiary">
        This can take a few minutes. It keeps running if you leave this page.
      </Typography>
    </div>
  );
}

function Generation({
  generation,
  progress,
}: {
  generation: VideoGeneration;
  progress: VideoGenProgress | null;
}) {
  return (
    <li className="flex flex-col gap-vesper-4">
      <Typography
        variant="copy-md"
        className="self-end max-w-[min(36rem,85%)] px-vesper-4 py-vesper-3 rounded-vesper-2 bg-vesper-background-accent-base text-vesper-text-primary whitespace-pre-wrap break-words"
      >
        {generation.prompt}
      </Typography>
      {generation.status === "pending" && <Progress progress={progress} />}
      {generation.status === "done" && generation.video && (
        <div className="flex flex-col items-start gap-vesper-3">
          <video
            src={generation.video}
            controls
            preload="metadata"
            aria-label="Generated video"
            className="w-full max-w-xl max-h-[28rem] rounded-vesper-2 border border-vesper-border-secondary bg-vesper-background-static-black"
          />
          <Button
            as="a"
            href={generation.video}
            download={`generated-video-${generation.id}.mp4`}
            size="sm"
            variant="subtle"
            iconLeft={<Download />}
            aria-label="Download video"
          >
            Download
          </Button>
        </div>
      )}
      {generation.status === "error" && (
        <Admonition variant="danger" size="sm" subtle>
          {generation.error ?? "Failed to generate the video."}
        </Admonition>
      )}
      {generation.status === "cancelled" && (
        <Admonition variant="warning" size="sm" subtle>
          Video generation was cancelled.
        </Admonition>
      )}
    </li>
  );
}

/** The prompts so far and the videos they produced, oldest first. */
export function GenerationList({
  generations,
  progress,
  canClear,
  onClear,
}: {
  generations: VideoGeneration[];
  progress: VideoGenProgress | null;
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
            Generated videos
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
            <Generation
              key={generation.id}
              generation={generation}
              progress={progress}
            />
          ))}
        </ul>
        <div ref={endRef} />
      </div>
    </div>
  );
}
